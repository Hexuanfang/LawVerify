from dataclasses import dataclass, field, replace
import json
import re

from evidence_harness.core.contracts import Evidence, HarnessError, get_array, get_object, get_text, require
from .supplement_search import MAX_ROUNDS
from evidence_harness.legal.legal_references import Reference
from .facts import _Run


MAX_EVIDENCE_SPANS = 32
MAX_MODEL_GROUP_CHARS = 17000
MAX_GROUP_FRAGMENT_CHARS = 300
MAX_GROUP_WORK = 105
MAX_GROUP_CLAIMS = 10
MAX_REASSESS_GROUP_CLAIMS = 4
MAX_EVIDENCE_SPAN_CHARS = 320
# OCR 普通换行可能出现在一个词语或句子中间，按句末及空行建立引句。
EVIDENCE_BREAK = re.compile(r"[。！？；!?;]+|(?<!\d)\.(?=\s|$)|\r?\n(?:[ \t]*\r?\n)*")
CLAIM_BOUNDARY = re.compile(r"[。！？；!?;，,\r\n]+")
REPAIRABLE_INITIAL = {"INVALID_SPLIT", "UNPROCESSED_FRAGMENT", "INVALID_EVIDENCE_REFERENCE",
                      "INVALID_ASSESSMENT", "EVIDENCE_REVIEW_INCOMPLETE", "ASSESSMENT_MISSING_OR_DUPLICATE",
                      "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE"}
REPAIRABLE_SPLIT = {"INVALID_SPLIT", "UNPROCESSED_FRAGMENT", "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE"}
REPAIRABLE_INITIAL_ASSESSMENT = REPAIRABLE_INITIAL - REPAIRABLE_SPLIT
REPAIRABLE_REASSESS = {"INVALID_BATCH_MODEL_RESULT", "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE",
                     "INVALID_ASSESSMENTS", "INVALID_ASSESSMENT", "ASSESSMENT_MISSING_OR_DUPLICATE",
                     "UNKNOWN_CLAIM"}


def reference_key(reference):
    return reference["evidence_id"], reference["start"], reference["end"]


@dataclass
class BatchItem:
    fragment_id: str
    slot: str
    run: _Run
    fragment: str
    evidence: list[Evidence]
    references: list[Reference] = field(default_factory=list)
    reassess_claims: list[dict] = field(default_factory=list)

    def by_alias(self):
        return {f"{self.slot}e{index}": evidence for index, evidence in enumerate(self.evidence, 1)}

    def anchors(self, by_alias):
        result = {}
        for alias, evidence in by_alias.items():
            start = 0
            spans = []
            for hit in EVIDENCE_BREAK.finditer(evidence.text):
                if len(spans) == MAX_EVIDENCE_SPANS - 1:
                    break
                end = hit.end()
                if hit[0].count("\n") == 1 and end - start < MAX_EVIDENCE_SPAN_CHARS:
                    continue
                if evidence.text[start:end].strip():
                    spans.append((start, end))
                start = end
            if evidence.text[start:].strip():
                spans.append((start, len(evidence.text)))
            result[alias] = {f"{alias}s{index}": {"evidence_id": alias, "start": start, "end": end,
                                                   "quote": evidence.text[start:end]}
                             for index, (start, end) in enumerate(spans, 1)}
        return result

    def apply_assessments(self, response, stage, *, claims=None):
        by_alias = self.by_alias()
        anchors = {span_id: anchor for spans in self.anchors(by_alias).values() for span_id, anchor in spans.items()}
        def resolve(row):
            code = "INVALID_EVIDENCE_REFERENCE"
            references = []
            for reference in get_array(row.get("references"), code, 200):
                reference = get_object(reference, code)
                anchor = anchors.get(get_text(reference.get("span_id"), code, 64))
                require(anchor is not None, code)
                references.append({**anchor, "relation": reference.get("relation"), "reason": reference.get("reason")})
            return {**row, "references": references}

        self.run.apply_assessments(response, by_alias, stage, claims=claims, resolve=resolve,
                                   scoped_reassessment=stage == "reassess")

    def model_input(self, initial):
        by_alias = self.by_alias()
        anchors = self.anchors(by_alias)
        evidence = [{"evidence_id": key, "document_id": item.document.document_id,
                     "document_version": item.document.document_version,
                     "spans": [{"span_id": span_id, "text": span["quote"]} for span_id, span in anchors[key].items()]}
                    for key, item in by_alias.items()]
        value = {"fragment_id": self.slot, "evidence": evidence}
        if initial:
            return {**value, "fragment": self.run.model_fragment(self.fragment)}

        span_ids = {(by_alias[alias].evidence_id, anchor["start"], anchor["end"]): span_id
                    for alias, spans in anchors.items() for span_id, anchor in spans.items()}
        prior = {claim["claim_id"]: [
            {"span_id": span_ids[reference_key(ref)], "relation": ref["relation"]}
            for ref in claim["references"] if ref["relation"] in {"SUPPORT", "OPPOSE"}
        ] for claim in self.reassess_claims}
        value["claims"] = [{key: claim[key] for key in ("claim_id", "quote", "statement")}
                           for claim in self.reassess_claims]
        prior = {key: refs for key, refs in prior.items() if refs}
        if prior:
            value["prior_references"] = prior
        return value


def model_groups(items, *, initial):
    """兼顾原文长度、证据锚点及预计评估项数，提前隔离重请求。"""
    groups = []
    current, chars, fragments, work, claims = [], 0, 0, 0, 0
    for item in items:
        payload = item.model_input(initial)
        length = len(json.dumps(payload, ensure_ascii=False))
        spans = sum(len(evidence["spans"]) for evidence in payload["evidence"])
        complexity = (min(10, max(1, sum(len(piece.strip()) >= 6 for piece in CLAIM_BOUNDARY.split(item.fragment))))
                      if initial else len(payload["claims"]))
        cost = spans + 4 * complexity
        if current and (chars + length > MAX_MODEL_GROUP_CHARS or fragments + len(item.fragment) > MAX_GROUP_FRAGMENT_CHARS
                        or work + cost > MAX_GROUP_WORK or claims + complexity > MAX_GROUP_CLAIMS):
            groups.append(current)
            current, chars, fragments, work, claims = [], 0, 0, 0, 0
        current.append(item)
        chars += length
        fragments += len(item.fragment)
        work += cost
        claims += complexity
    if current:
        groups.append(current)
    return groups


def model_results(coordinator, items, *, initial):
    stage = "batch_initial" if initial else "batch_reassess"
    groups = model_groups(items, initial=initial)

    rows, errors = {}, {}
    while groups:
        group = groups.pop(0)
        result, error = model_group(coordinator, group, stage, initial=initial)
        if not result and len(group) > 1 and error in {"TIMEOUT", "HTTP_400", "MODEL_OUTPUT_INCOMPLETE", "INVALID_BATCH_MODEL_RESULT"}:
            middle = len(group) // 2
            groups[0:0] = [group[:middle], group[middle:]]
            continue
        rows.update(result)
        errors.update((item.slot, error) for item in group if result.get(item.slot) is None)
    return rows, errors


def model_group(coordinator, items, stage, *, initial):
    try:
        result = coordinator.model_call(stage, {"items": [item.model_input(initial) for item in items]}, retry=len(items) == 1)
        rows = get_array(result.get("items"), "INVALID_BATCH_MODEL_RESULT", len(items))
    except HarnessError as error:
        return {}, error.code

    expected = {item.slot for item in items}
    returned = {}
    for row in rows:
        slot = row.get("fragment_id") if isinstance(row, dict) else None
        if isinstance(slot, str) and slot in expected:
            returned[slot] = None if slot in returned else row
    return returned, "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE"


def apply_initial(items, rows, error):
    for item in items:
        row = rows.get(item.slot)
        run = item.run
        try:
            require(row is not None, error.get(item.slot, "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE"))
            claim_indices = run.initialize_claims(item.fragment, row)
        except HarnessError as fault:
            run.issue(fault.code, "split")
            run.unprocessed = [{"start": 0, "end": len(item.fragment), "quote": item.fragment}]
            continue

        assessments = []
        for claim, index in zip(run.claims, claim_indices, strict=True):
            assessment = row["claims"][index].get("assessment")
            if isinstance(assessment, dict):
                assessments.append({**assessment, "claim_id": claim["claim_id"]})
        item.apply_assessments({"assessments": assessments}, "initial_assessment")


def apply_reassessment(items, rows, error):
    repair = []
    for item in items:
        run = item.run
        previous_count = len(run.issues)
        row = rows.get(item.slot)
        if row is None:
            for claim in item.reassess_claims:
                run.issue(error.get(item.slot, "BATCH_ITEM_RESULT_MISSING_OR_DUPLICATE"), "reassess", claim)
        else:
            item.apply_assessments(row, "reassess", claims=item.reassess_claims)
        failures = {issue["claim_id"] for issue in run.issues[previous_count:]
                    if issue["code"] in REPAIRABLE_REASSESS}
        if failures:
            repair.append((replace(item, reassess_claims=[
                claim for claim in item.reassess_claims if claim["claim_id"] in failures
            ]), previous_count, failures))
    return repair


def verify_batch_evidence(coordinator, items):
    if not coordinator.settings.allow_model_transfer:
        for item in items:
            item.run.issue("MODEL_TRANSFER_NOT_ALLOWED", "split")
        return

    rows, error = model_results(coordinator, items, initial=True)
    apply_initial(items, rows, error)
    # 保留已经确认的反证，避免首轮重做拆解时替换这些主张。
    repair, assessments = [], []
    if rows:
        for item in items:
            if any(issue["code"] == "UNPROCESSED_FRAGMENT" for issue in item.run.issues):
                item.run.recover_unprocessed()
            issues = item.run.issues
            issue_codes = {issue["code"] for issue in issues}
            opposition = any(ref["relation"] == "OPPOSE" for claim in item.run.claims for ref in claim["references"])
            if issue_codes & REPAIRABLE_SPLIT and not opposition and not item.run.claims:
                repair.append(item)
            elif item.run.claims:
                failed_ids = {issue.get("claim_id") for issue in issues if issue["code"] in REPAIRABLE_INITIAL_ASSESSMENT}
                failed_claims = [claim for claim in item.run.claims if claim["claim_id"] in failed_ids]
                if failed_claims:
                    assessments.append(replace(item, reassess_claims=failed_claims))
    if repair:
        repaired, reason = model_results(coordinator, repair, initial=True)
        usable = [item for item in repair if repaired.get(item.slot) is not None]
        for item in usable:
            item.run.claims = []
            item.run.excluded = []
            item.run.unprocessed = []
            item.run.issues = []
        apply_initial(usable, repaired, reason)
        for item in usable:
            if any(issue["code"] == "UNPROCESSED_FRAGMENT" for issue in item.run.issues):
                item.run.recover_unprocessed()
    if assessments:
        repaired, reason = model_results(coordinator, assessments, initial=False)
        for item in assessments:
            previous_count = len(item.run.issues)
            apply_reassessment([item], repaired, reason)
            succeeded = {claim["claim_id"] for claim in item.reassess_claims if claim["assessment_complete"]}
            item.run.issues[:previous_count] = [issue for issue in item.run.issues[:previous_count]
                                                if not (issue["code"] in REPAIRABLE_INITIAL_ASSESSMENT
                                                        and issue.get("claim_id") in succeeded)]

    can_repair_reassessment = True
    for index in range(MAX_ROUNDS):
        plans = [(item, item.run.supplement_plan(index)) for item in items]
        started = [item.run.start_recall(index, [choices for _, choices in plan]) for item, plan in plans]
        coordinator.supplement_lookup.fetch(coordinator, (
            query for _, plan in plans for _, choices in plan for query in choices
        ))
        pending = []
        for (item, plan), began in zip(plans, started, strict=True):
            count = len(item.evidence)
            item.evidence, item.reassess_claims = item.run.apply_supplement_round(item.evidence, plan)
            item.run.finish_recall(index, began, len(item.evidence) - count, len(item.reassess_claims))
            if item.reassess_claims:
                scoped = item.evidence
                if len(item.run.claims) > 2 and item.run.reassess_source_keys:
                    scoped = [entry for entry in item.evidence if entry.source_key() in item.run.reassess_source_keys]
                for offset in range(0, len(item.reassess_claims), MAX_REASSESS_GROUP_CLAIMS):
                    group = item.reassess_claims[offset:offset + MAX_REASSESS_GROUP_CLAIMS]
                    slot = item.slot if len(item.reassess_claims) <= MAX_REASSESS_GROUP_CLAIMS else f"{item.slot}r{offset + 1}"
                    pending.append(replace(item, slot=slot, evidence=scoped, reassess_claims=group))
        if not pending:
            continue
        reassessed, error = model_results(coordinator, pending, initial=False)
        repair = apply_reassessment(pending, reassessed, error)
        if can_repair_reassessment and repair and coordinator.clock() < coordinator.deadline:
            can_repair_reassessment = False
            repaired_items = [item for item, _, _ in repair]
            repaired, reason = model_results(coordinator, repaired_items, initial=False)
            for item, previous_count, failures in repair:
                # 补做覆盖本轮这些主张的临时响应错误，保留查到的材料及其他错误。
                issues = item.run.issues
                issues[previous_count:] = [issue for issue in issues[previous_count:]
                                           if issue["claim_id"] not in failures]
            apply_reassessment(repaired_items, repaired, reason)
    for item in items:
        item.run.complete_search(item.run.supplement_errors)
