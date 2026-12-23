from dataclasses import dataclass, field, replace
import json
import re

from evidence_harness.core.contracts import Evidence, HarnessError, get_array, get_object, get_text, require
from evidence_harness.core.transaction_record import project_transaction_record
from .supplement_search import MAX_ROUNDS
from evidence_harness.legal.legal_references import Reference
from .facts import _Run
from .direct_payment_recovery import numbered_record_references, recover_exact_payment, recover_numbered_record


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
        prior = {}
        for claim in self.reassess_claims:
            for ref in claim.get("references", []):
                if ref["relation"] in {"SUPPORT", "OPPOSE"}:
                    prior.setdefault(ref["evidence_id"], []).append(ref)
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
            # 护栏可将已定位的引证扩展到同一原文上下文。复判仍须传递可精确回切的既有引证，
            # 不能以覆盖其中一段的普通句子锚点代替完整原文。
            for ref in prior.get(evidence.evidence_id, []):
                start, end = ref["start"], ref["end"]
                if ((start, end) not in spans and 0 <= start < end <= len(evidence.text)
                        and ref["document_id"] == evidence.document.document_id
                        and ref["document_version"] == evidence.document.document_version
                        and evidence.text[start:end] == ref["quote"]):
                    spans.append((start, end))
            result[alias] = {f"{alias}s{index}": {"evidence_id": alias, "start": start, "end": end,
                                                   "quote": evidence.text[start:end]}
                             for index, (start, end) in enumerate(spans, 1)}
        return result

    def apply_assessments(self, response, stage, *, claims=None, strict_direct=False):
        by_alias = self.by_alias()
        anchors = {span_id: anchor for spans in self.anchors(by_alias).values() for span_id, anchor in spans.items()}
        assessment_claims = {claim["claim_id"]: claim for claim in (self.run.claims if claims is None else claims)}
        def resolve(row):
            code = "INVALID_EVIDENCE_REFERENCE"
            references = []
            for reference in get_array(row.get("references"), code, 200):
                reference = get_object(reference, code)
                anchor = anchors.get(get_text(reference.get("span_id"), code, 64))
                require(anchor is not None, code)
                references.append({**anchor, "relation": reference.get("relation"), "reason": reference.get("reason")})
            if strict_direct:
                from .single_slot_relations import check_single_slot_relations, exact_disposition_assessment
                for ref in references:
                    require(get_text(ref["relation"], code, 16) in {"SUPPORT", "OPPOSE", "CONTEXT"}, code)
                    get_text(ref["reason"], code)
                claim = assessment_claims[row["claim_id"]]
                checked = check_single_slot_relations(claim["statement"], references, by_alias)
                added_opposition = any(before["relation"] != "OPPOSE" and after["relation"] == "OPPOSE"
                                       for before, after in zip(references, checked, strict=True))
                references = checked
                # 在可能更正实际证明关系前，先验证被替换的模型字段，原校验随后照常执行。
                row_code = "INVALID_ASSESSMENT"
                require(get_text(row.get("coverage"), row_code, 16) in {"FULL", "PARTIAL", "NONE", "UNCERTAIN"}, row_code)
                get_text(row.get("reason"), row_code)
                for missing in get_array(row.get("missing"), row_code, 20):
                    get_text(missing, row_code, 500)
                if added_opposition:
                    reason = "实际引文明示同一付款义务已全部实际履行，与所核未付款主张相反。"
                    row = {**row, "reason": reason}
                    if not any(ref["relation"] == "SUPPORT" for ref in references):
                        row = {**row, "coverage": "NONE", "missing": []}
                completed = exact_disposition_assessment(claim, row, references, by_alias)
                if completed is not None:
                    return completed
            recovered = recover_exact_payment(self.run, assessment_claims[row["claim_id"]],
                                               row, references, by_alias, anchors)
            if recovered is not None:
                return recovered
            recovered = recover_numbered_record(self.run, assessment_claims[row["claim_id"]],
                                               row, references, by_alias)
            if recovered is not None:
                return recovered
            return {**row, "references": references}

        return self.run.apply_assessments(response, by_alias, stage, claims=claims, resolve=resolve,
                                          scoped_reassessment=stage == "reassess" and not strict_direct)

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


def single_reassessment(run, evidence, stage, claims):
    """普通直接核验使用同一批量原文跨度；仅发送前可退回原直接入口。"""
    from evidence_harness.adapters.qwen import Qwen, batch_schema

    if (not isinstance(run.model, Qwen) or not run.model.supports_combined_evidence
            or not run.procedure or not run.preserve_prior or not evidence or not claims
            or len(claims) > MAX_GROUP_CLAIMS or len(run.fragment) > MAX_GROUP_FRAGMENT_CHARS):
        return None
    by_id = {source.evidence_id: source for source in evidence}
    if len(by_id) != len(evidence):
        return None
    for claim in claims:
        for ref in claim.get("references", []):
            if ref["relation"] not in {"SUPPORT", "OPPOSE"}:
                continue
            source = by_id.get(ref["evidence_id"])
            if (source is None or source.document.document_id != ref["document_id"]
                    or source.document.document_version != ref["document_version"]
                    or not 0 <= ref["start"] < ref["end"] <= len(source.text)
                    or source.text[ref["start"]:ref["end"]] != ref["quote"]):
                return None
    item = BatchItem(run.fragment_id or "single", "b1", run, run.fragment, list(evidence), reassess_claims=claims)
    model_item = item.model_input(False)
    for model_source, source in zip(model_item["evidence"], evidence, strict=True):
        model_source["locator"] = source.locator
    from .single_slot_relations import candidate_semantic_hints
    anchor_texts = {span["span_id"]: {"quote": span["text"]}
                    for source in model_item["evidence"] for span in source["spans"]}
    for claim in model_item["claims"]:
        hints = candidate_semantic_hints(claim["statement"], anchor_texts)
        if hints:
            claim["semantic_hints"] = hints
    spans = sum(len(source["spans"]) for source in model_item["evidence"])
    if (len(json.dumps(model_item, ensure_ascii=False)) > MAX_MODEL_GROUP_CHARS
            or spans + 4 * len(claims) > MAX_GROUP_WORK):
        return None
    payload = {"items": [model_item]}
    model_payload = {**payload, "procedure": run.procedure}
    if run.case_context:
        model_payload["case_context"] = run.case_context
    schema = batch_schema(payload["items"], initial=False)
    # 网关的字符串及 JSON Schema 限制以 UTF-16 码元计数。
    if (len(json.dumps(model_payload, ensure_ascii=False).encode("utf-16-le")) // 2 > 150000
            or len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-16-le")) // 2 > 150000):
        return None

    # 单次替换有且仅有一次模型网络请求；失败保留本轮待核状态。
    phase = "model_reassess" if stage == "reassess" else "model_initial"
    try:
        result = run.model_call("single_reassess", payload, phase=phase, retry=False)
        rows = get_array(result.get("items"), "INVALID_ASSESSMENTS", 1)
        require(len(rows) == 1, "ASSESSMENT_MISSING_OR_DUPLICATE")
        row = get_object(rows[0], "INVALID_ASSESSMENTS")
        require(row.get("fragment_id") == item.slot, "ASSESSMENT_MISSING_OR_DUPLICATE")
    except HarnessError as error:
        for claim in claims:
            run.issue(error.code, stage, claim)
        return False
    return item.apply_assessments(row, stage, claims=claims, strict_direct=True)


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


def deterministic_record_result(item):
    """已分类凭证、明确交易流水身份及完整引文可直接进入现有正式回包校验。"""
    run = item.run
    record = project_transaction_record(item.fragment)
    if record is None or record.label == "编号" or run.redactions or run.citation_spans:
        return None
    by_alias = item.by_alias()
    references = numbered_record_references(run, record, by_alias, require_classified=True)
    if not references:
        return None
    spans = {reference_key(anchor): span_id for group in item.anchors(by_alias).values()
             for span_id, anchor in group.items()}
    if any(reference_key(reference) not in spans for reference in references):
        return None
    support = any(reference["relation"] == "SUPPORT" for reference in references)
    assessment = {"reviewed_evidence_ids": list(by_alias), "coverage": "FULL" if support else "NONE",
                  "references": [{"span_id": spans[reference_key(reference)], "relation": reference["relation"],
                                  "reason": reference["reason"]} for reference in references],
                  "missing": [], "reason": "明确交易流水的原文与主张已完成本机逐字段核验。"}
    return {"fragment_id": item.slot, "overflow": False, "excluded_spans": [],
            "claims": [{"quote": item.fragment, "statement": item.fragment, "assessment": assessment}]}


def verify_batch_evidence(coordinator, items):
    if not coordinator.settings.allow_model_transfer:
        for item in items:
            item.run.issue("MODEL_TRANSFER_NOT_ALLOWED", "split")
        return

    local_rows = {}
    semantic = []
    for item in items:
        row = deterministic_record_result(item)
        if row is None:
            semantic.append(item)
        else:
            local_rows[item.slot] = row
    rows, error = model_results(coordinator, semantic, initial=True)
    rows.update(local_rows)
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
