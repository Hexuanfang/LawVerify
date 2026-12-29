from importlib import import_module
from collections import Counter
from itertools import groupby
import re
from unicodedata import category

from evidence_harness.core.contracts import (
    MAX_CLAIMS, MAX_EVIDENCE, HarnessError, exact_span, get_array, get_object, get_text, require,
)
from evidence_harness.runtime.model_execution import RunContext
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.core.calculation_inputs import field_anchor, field_value

from .evidence_rules import (check_cited_opposition, check_cited_support, check_fraud_support, factual_exclusion,
                             missing_materials, quantitative_coverage, source_words)
statement_evidence = import_module("...harness-source-projection.scripts.source_scope", __package__).statement_evidence
_scope = import_module("...harness-event-identification.scripts.evidence_scope", __package__)
payment_in, sentence_text = _scope.payment_in, _scope.sentence_text
from .payment_proof import verify_amount
_search = import_module("evidence_harness.skills.harness-evidence-retrieval.scripts.supplement_search")
MAX_ROUNDS = _search.MAX_ROUNDS
SupplementSearch = _search.SupplementSearch
fresh_queries = _search.fresh_queries
mark_search = _search.mark_search
queries_for = _search.queries_for
unresolved_claim = _search.unresolved_claim


SEARCH_OK = {"OK_WITH_NEW", "OK_NO_NEW"}
V2_SEARCH_QUERY_LIMIT = 512
SECTION_PREFIX = re.compile(r"\s*(?:[（(][一二三四五六七八九十百0-9]+[）)]|第[一二三四五六七八九十百]+[，,、]|[一二三四五六七八九十百0-9]+[、.．])\s*")
DISCOURSE_CUES = {"答辩人认为", "原告认为", "被告认为", "申请人认为", "被申请人认为", "需要特别强调的是"}
SOURCE_INTRO = re.compile(r"\s*(?:但|而)?(?:聊天记录|证据|材料|书面记录)(?:显示|表明|载明)[，,:：]\s*")
ATTRIBUTED_GAP = re.compile(r"^(?:原告|被告|答辩人|被答辩人|申请人|被申请人|上诉人|被上诉人)(?:主张|认为|称)[“「][^”」\n]+[”」]")
FACT_GAP = re.compile(r"(?:实际|持仓|买入|卖出|交易|签订|约定|亏损|盈亏|盈利|付款|转账|交付|收到|承担|提供资金|出资|遭遇|发生了)")
QUOTE_OMISSION = re.compile(r"\.{3,}|…+")


def recover_original_reference(text, quote):
    """仅恢复同一原文句内两端均唯一的截短引证，返回包含中间事实的完整原文。"""
    parts = QUOTE_OMISSION.split(quote)
    if len(parts) != 2:
        return None
    left, right = (part.strip() for part in parts)
    if len(left) < 8 or len(right) < 8:
        return None
    start, right_start = text.find(left), text.find(right)
    if (start < 0 or right_start < 0 or text.find(left, start+1) >= 0
            or text.find(right, right_start+1) >= 0):
        return None
    middle = text[start + len(left):right_start]
    end = right_start + len(right)
    if (right_start < start + len(left) or not middle or end-start > 320
            or re.search(r"[。！？；!?;\r\n]", middle)):
        return None
    return {"start":start,"end":end,"quote":text[start:end]}


def locate(text, item, code):
    try:
        return exact_span(text, item, code)
    except HarnessError:
        quote = get_text(item.get("quote"), code)
        start = text.find(quote)
        if start >= 0:
            require(text.find(quote, start + 1) == -1, code)
            return {"start": start, "end": start + len(quote), "quote": quote}
        if code == "INVALID_EVIDENCE_REFERENCE" and QUOTE_OMISSION.search(quote):
            recovered = recover_original_reference(text, quote)
            require(recovered is not None, code)
            return recovered
        # 模型偶尔合并了 OCR 空格或换行；仅在去除空白后唯一匹配时恢复原文。
        positions = [index for index, char in enumerate(text) if not char.isspace()]
        compact = "".join(text[index] for index in positions)
        target = re.sub(r"\s+", "", quote)
        start = compact.find(target)
        require(start >= 0 and compact.find(target, start + 1) == -1, code)
        first, end = positions[start], positions[start + len(target) - 1] + 1
        return {"start": first, "end": end, "quote": text[first:end]}


def split_fragment(fragment, result, citation_spans=()):
    code = "INVALID_SPLIT"
    claims, claim_indices, excluded = [], [], []
    assessments = {}
    overflow = result.get("overflow")
    require(type(overflow) is bool, code)
    rejected_claim = False
    for index, item in enumerate(get_array(result.get("claims"), code, MAX_CLAIMS)):
        try:
            item = get_object(item, code)
            anchor = locate(fragment, item, code)
            statement = get_text(item.get("statement"), code)
        except HarnessError:
            # 不能定位的候选不能建立事实或覆盖。已有真实主张保留，缺失原文进入覆盖补核。
            rejected_claim = True
            continue
        normalized = invoke_skill("F3", "statement", statement)
        key = (anchor["start"], anchor["end"], normalized)
        assessment = item.get("assessment")
        if key in assessments:
            # 同一主张的首判不一致时，交给批量修复流程重做拆解和首判。
            require(assessments[key] == assessment, code)
            continue
        assessments[key] = assessment
        claims.append({"claim_id": f"c{len(claims) + 1}", **anchor, "statement": statement})
        claim_indices.append(index)
    require(not rejected_claim or bool(claims), code)
    claim_positions = {index for span in claims for index in range(span["start"], span["end"])}
    citations = {index for start, end in citation_spans for index in range(start, end)}
    for item in get_array(result.get("excluded_spans"), code, len(fragment)):
        item = get_object(item, code)
        quote = item.get("quote")
        if isinstance(quote, str) and quote and not any(not char.isspace() and not category(char).startswith("P") for char in quote):
            # 覆盖校验本就忽略标点和空白；重复标点无需强行定位到唯一位置。
            continue
        try:
            anchor = locate(fragment, item, code)
            reason = get_text(item.get("reason"), code)
        except HarnessError:
            # 模型概括或省略的排除引句不能建立原文覆盖，但也不应抹去其他有效主张。
            continue
        # 先保留已定位的实质主张，再从排除范围扣除重叠字符。
        for covered, positions in groupby(range(anchor["start"], anchor["end"]), key=claim_positions.__contains__):
            start, *tail = positions
            end = (tail[-1] if tail else start) + 1
            if not covered:
                quote = fragment[start:end]
                if factual_exclusion(quote) and any(index not in citations for index in range(start, end)):
                    # 留作待拆解并触发现有修复流程，不能把实际期间或金额认作已核的排除项。
                    continue
                excluded.append({"start": start, "end": end, "quote": quote, "reason": reason})
    excluded_positions = {index for span in excluded for index in range(span["start"], span["end"])}
    covered = claim_positions | excluded_positions
    unprocessed = []
    # 仅补记独立识别的引证坐标，引用的来源与正确性仍由法源分支判定。
    for (already_covered, citation), indices in groupby(range(len(fragment)),
                                                      key=lambda index: (index in covered, index in citations)):
        if already_covered:
            continue
        positions = list(indices)
        start, end = positions[0], positions[-1] + 1
        quote = fragment[start:end]
        substantive = invoke_skill("F2", "substance", quote)
        if not substantive:
            continue
        span = {"start": start, "end": end, "quote": quote}
        if citation:
            excluded.append({**span, "reason": "已识别引证，由法源分支核对。"})
        elif start == 0 and SECTION_PREFIX.fullmatch(quote):
            excluded.append({**span, "reason": "文书段落序号。"})
        elif substantive in DISCOURSE_CUES:
            excluded.append({**span, "reason": "引出作者意见的表述，具体主张仍逐项核验。"})
        elif substantive == "应当严格按照" and end in covered:
            excluded.append({**span, "reason": "法律论证的规范性连接语，后续原文已定位。"})
        elif end in claim_positions and SOURCE_INTRO.fullmatch(quote):
            excluded.append({**span, "reason": "引出后续事实的来源提示，具体内容由相邻主张核验。"})
        elif substantive in {"中", "的", "且", "并"} and start - 1 in covered and end in covered:
            # 两个已定位的实质主张之间的结构助词不构成独立待证事实。
            excluded.append({**span, "reason": "相邻已定位原文之间的结构助词。"})
        else:
            unprocessed.append(span)
    if citations:
        excluded.sort(key=lambda item: item["start"])
    return claims, claim_indices, excluded, unprocessed, overflow


def references_for(item, by_id):
    code = "INVALID_EVIDENCE_REFERENCE"
    references = []
    for citation in get_array(item.get("references"), code, 200):
        citation = get_object(citation, code)
        evidence_id = get_text(citation.get("evidence_id"), code, 160)
        evidence = by_id.get(evidence_id)
        require(evidence is not None, code)
        relation = get_text(citation.get("relation"), code, 16)
        require(relation in {"SUPPORT", "OPPOSE", "CONTEXT"}, code)
        source = evidence.public()
        del source["text"]
        references.append({
            **source, **locate(evidence.text, citation, code), "relation": relation,
            "reason": get_text(citation.get("reason"), code),
        })
    return references


def sale_due_reference(claim, requirement, sources, references):
    """模型已确认全量支持、仅引到合同上下文时，回切同一份已批准合同的唯一金额行。"""
    if (not requirement or not requirement.necessary or not requirement.evidence_id
            or requirement.kinds != ("买卖合同",) or not requirement.matter
            or requirement.purpose != "货款余额复算 · " + requirement.matter
            or len(sources) != 1 or not references or any(ref["relation"] != "CONTEXT" for ref in references)):
        return None
    source = next(iter(sources.values()))
    if source.evidence_id != requirement.evidence_id or source.evidence_id != references[0]["evidence_id"]:
        return None
    text = claim["statement"]
    if (text != claim["quote"] or not re.fullmatch(r"已到期货款[：:][0-9]{1,16}(?:\.[0-9]{1,2})?", text)
            or field_value(source.text, "买卖合同编号") != requirement.matter
            or field_value(source.text, "币种") != "CNY" or not field_value(source.text, "买方")):
        return None
    anchor = field_anchor(source.text, "已到期货款")
    if not anchor or anchor["quote"] != text or source.text.count(text) != 1:
        return None
    return {**references[0], **{key: anchor[key] for key in ("start", "end", "quote")},
            "relation": "SUPPORT", "reason": "已在同一合同原文中逐字核对唯一到期货款金额行。"}


def read_assessment(item, by_id, prior, *, claim=None, scoped=False, requirement=None):
    code = "INVALID_ASSESSMENT"
    reviewed = get_array(item.get("reviewed_evidence_ids"), code, len(by_id))
    require(len(reviewed) == len(by_id) and {
        get_text(value, code, 160) for value in reviewed
    } == set(by_id), "EVIDENCE_REVIEW_INCOMPLETE")
    coverage = get_text(item.get("coverage"), code, 16)
    require(coverage in {"FULL", "PARTIAL", "NONE", "UNCERTAIN"}, code)
    references = references_for(item, by_id)
    missing = [get_text(value, code, 500) for value in get_array(item.get("missing"), code, 20)]
    reason = get_text(item.get("reason"), code)
    if claim is not None:
        references, coverage, missing, reason = check_fraud_support(claim["statement"], references, coverage, missing, reason)
    if claim is not None and not scoped:
        # 批量回包使用临时别名；已回切引证和原文护栏统一使用材料的真实证据 ID。
        evidence = {source.evidence_id: source for source in by_id.values()}
        references, coverage, missing, reason = check_cited_support(claim, references, coverage, missing, reason, evidence)
        references, coverage, missing, reason = check_cited_opposition(claim, references, coverage, missing, reason, evidence)
    if scoped and claim is not None and coverage == "FULL" and not missing:
        direct = sale_due_reference(claim, requirement, by_id, references)
        if direct is not None:
            references.append(direct)
    support = any(ref["relation"] == "SUPPORT" for ref in references)
    oppose = any(ref["relation"] == "OPPOSE" for ref in references)
    if coverage in {"FULL", "PARTIAL"} and not support:
        coverage = "UNCERTAIN"
        reason = "模型未提供可定位的支持性引文。" + (" " + reason if reason else "")
        missing = missing or ["能够直接支持本条主张的原始证据。"]
    elif coverage == "NONE" and support:
        # 回包的覆盖结论与关系相矛盾，保留原文供复核，不将其升级为支持。
        references = [{**ref, "relation": "CONTEXT", "reason": "模型的覆盖判断与该引文关系不一致。"}
                      if ref["relation"] == "SUPPORT" else ref for ref in references]
        support = False
        coverage = "UNCERTAIN"
        reason = "模型的覆盖判断与引文关系不一致，需复核实际证明内容。"
    if coverage == "PARTIAL" and not missing:
        missing = ["未覆盖的事实要素及对应原始记录。"]
    prior_opposition = {ref["evidence_id"] for ref in prior if ref["relation"] == "OPPOSE"}
    require(prior_opposition <= {ref["evidence_id"] for ref in references}, "PRIOR_OPPOSITION_OMITTED")
    if support and oppose:
        verdict = "CONFLICT"
    elif oppose:
        verdict = "CONTRADICTED"
    else:
        verdict = {"FULL": "SUPPORTED", "PARTIAL": "PARTIAL", "NONE": "INDETERMINATE",
                   "UNCERTAIN": "INDETERMINATE"}[coverage]
    return {
        "verdict": verdict, "coverage": coverage, "references": references, "missing": missing,
        "reason": reason, "assessment_complete": True, "search_hint": "",
    }


def preserve_references(prior, current):
    keys = {(ref["evidence_id"], ref["start"], ref["end"], ref["relation"]) for ref in current}
    for ref in prior:
        relation = ref["relation"]
        if relation in {"SUPPORT", "OPPOSE"}:
            code = "PRIOR_SUPPORT_OMITTED" if relation == "SUPPORT" else "PRIOR_OPPOSITION_OMITTED"
            require((ref["evidence_id"], ref["start"], ref["end"], relation) in keys, code)


def retain_prior_assessment(prior, assessment, evidence):
    """复判增量合并经过验证的原文锚点。遗漏不销毁既有证据，关系变化保持待核。"""
    refs = list(assessment["references"])
    omitted, changed = False, False
    for previous in prior:
        relation = previous["relation"]
        if relation not in {"SUPPORT", "OPPOSE"}:
            continue
        source = evidence.get(previous["evidence_id"])
        code = "PRIOR_SUPPORT_OMITTED" if relation == "SUPPORT" else "PRIOR_OPPOSITION_OMITTED"
        require(source is not None and source.document.document_id == previous["document_id"]
                and source.document.document_version == previous["document_version"]
                and source.text[previous["start"]:previous["end"]] == previous["quote"], code)
        anchor = (previous["evidence_id"], previous["start"], previous["end"])
        matched = [index for index, ref in enumerate(refs)
                   if (ref["evidence_id"], ref["start"], ref["end"]) == anchor]
        if any(refs[index]["relation"] == relation for index in matched):
            continue
        if matched:
            changed = True
            for index in matched:
                refs[index] = {**refs[index], "relation": "CONTEXT", "reason": "复判改变了既有引证关系，需核对证明范围。"}
        else:
            omitted = True
        refs.append(previous)
    def key(ref):
        return ref["evidence_id"], ref["start"], ref["end"], ref["relation"]

    previous_keys = {key(ref) for ref in prior if ref["relation"] in {"SUPPORT", "OPPOSE"}}
    refs = [ref for ref in prior if key(ref) in previous_keys] + [ref for ref in refs if key(ref) not in previous_keys]
    if not omitted and not changed:
        return {**assessment, "references": refs}
    support = any(ref["relation"] == "SUPPORT" for ref in refs)
    oppose = any(ref["relation"] == "OPPOSE" for ref in refs)
    coverage = assessment["coverage"]
    verdict = assessment["verdict"]
    gap = "已保留此前核验的原文引证，复判未重新列示所有既有依据。"
    if changed:
        gap = "复判对同一原文的证明关系发生变化，保留既有引证及复判意见，需核对。"
        coverage, verdict = "UNCERTAIN", "INDETERMINATE"
    elif support and oppose:
        verdict = "CONFLICT"
    elif oppose:
        verdict = "CONTRADICTED"
    elif coverage not in {"FULL", "PARTIAL"} and support:
        coverage, verdict = "UNCERTAIN", "INDETERMINATE"
    return {**assessment, "references": refs, "coverage": coverage, "verdict": verdict,
            "reason": gap + assessment["reason"], "missing": list(dict.fromkeys([gap, *assessment["missing"]]))[:20]}


class _Run(RunContext):
    def __init__(self, verifier, value, procedure=None, *, citation_spans=()):
        super().__init__(verifier, procedure)
        self.value = value
        self.payment_proofs = getattr(verifier, "payment_proofs", {})
        self.citation_spans = citation_spans
        self.issues = []
        self.claims = []
        self.excluded = []
        self.unprocessed = []
        self.fragment = ""
        self.authority = None
        self.private_documents = set()
        self.redactions = ()
        self.supplement_lookup = SupplementSearch()
        self.supplement_used = {}
        self.supplement_errors = {}
        self.preserve_prior = procedure is not None
        self.recovered_claims = set()
        self.reassess_source_keys = set()

    def private_evidence(self, item):

        return item.document.document_id in self.private_documents or statement_evidence(self.authority, item)

    def issue(self, code, stage, claim=None):
        item = {"code": code, "stage": stage}
        if claim is not None:
            item["claim_id"] = claim["claim_id"]
            claim["assessment_complete"] = False
        self.issues.append(item)

    def start_recall(self, index, plans, *, scope="facts"):
        if plans and self.progress is not None:
            queries = {query for plan in plans for query in plan}
            self.emit("recall", "started", scope=scope, round=index + 1, query_count=len(queries))
            return self.clock()
        return None

    def finish_recall(self, index, started, added, affected, *, scope="facts"):
        if started is not None:
            self.emit("recall", "completed", scope=scope, round=index + 1, new_evidence_count=added,
                      affected_claim_count=affected, duration_ms=self.duration_ms(started))

    def model_fragment(self, fragment):
        if not self.redactions:
            return fragment
        characters = list(fragment)
        for start, end in self.redactions:
            characters[start:end] = [character if character.isspace() else " " for character in characters[start:end]]
        return "".join(characters)

    def assess(self, evidence, stage, *, claims=None, scopes=None):
        claims = self.claims if claims is None else claims
        if scopes is None:
            from .batch_evidence import single_reassessment

            evidence = list(evidence)
            result = single_reassessment(self, evidence, stage, claims)
            if result is not None:
                return result
        by_id = {item.evidence_id: item for item in evidence}
        payload = {
            "claims": [{key: claim[key] for key in ("claim_id", "quote", "statement")} for claim in claims],
            "evidence": [
                {"evidence_id": item.evidence_id, "document_id": item.document.document_id,
                 "document_version": item.document.document_version, "text": item.text}
                for item in evidence
            ],
            "prior_opposition": {
                claim["claim_id"]: [
                    {key: ref[key] for key in ("evidence_id", "quote", "reason")}
                    for ref in claim["references"] if ref["relation"] == "OPPOSE"
                ]
                for claim in claims
            },
        }
        if scopes is not None:
            for claim in payload["claims"]:
                evidence_ids, requirement = scopes[claim["claim_id"]]
                claim["allowed_evidence_ids"] = list(evidence_ids)
                claim["source_requirement"] = requirement
        if self.preserve_prior:
            prior = {claim["claim_id"]: [ref for ref in claim["references"] if ref["relation"] in {"SUPPORT", "OPPOSE"}]
                     for claim in claims if claim["references"]}
            if prior:
                payload["prior_references"] = prior
        try:
            phase = "model_reassess" if stage == "reassess" else "model_initial"
            response = self.model_call("assess" if scopes is None else "assess_requirements", payload, phase=phase)
        except HarnessError as error:
            for claim in claims:
                self.issue(error.code, stage, claim)
            return False
        return self.apply_assessments(response, by_id, stage, claims=claims, scopes=scopes)

    def apply_assessments(self, response, by_id, stage, *, claims=None, scopes=None, resolve=None,
                          scoped_reassessment=False):
        claims = self.claims if claims is None else claims
        audit_sources = {item.evidence_id: item for item in by_id.values()}
        original_evidence = audit_sources if self.procedure is not None else None
        try:
            limit = MAX_CLAIMS if scoped_reassessment else len(claims)
            assessments = get_array(response.get("assessments"), "INVALID_ASSESSMENTS", limit)
            rows, duplicates = {}, set()
            claim_ids = {claim["claim_id"] for claim in claims}
            other_claim_ids = {claim["claim_id"] for claim in self.claims} - claim_ids if scoped_reassessment else set()
            for item in assessments:
                item = get_object(item, "INVALID_ASSESSMENT")
                key = get_text(item.get("claim_id"), "INVALID_ASSESSMENT", 20)
                # 本轮未送入的同片段主张保留原结论和引证，不应用额外回包。
                if key in other_claim_ids:
                    continue
                require(key in claim_ids, "UNKNOWN_CLAIM")
                if key in rows:
                    duplicates.add(key)
                rows[key] = item
        except HarnessError as error:
            for claim in claims:
                self.issue(error.code, stage, claim)
            return False
        for claim in claims:
            key = claim["claim_id"]
            try:
                require(key in rows and key not in duplicates, "ASSESSMENT_MISSING_OR_DUPLICATE")
                allowed = by_id if scopes is None else {
                    item_id: by_id[item_id] for item_id in scopes[key][0]
                }
                row = rows[key] if resolve is None else resolve(rows[key])
                prior = claim["references"]
                # 专项来源要求另有已确认的字段、账户和完整期间约束；普通主张仅以实际引文核对。
                validation_claim = claim
                if scopes is None:
                    # 独占原文区间中被模型释义省略的金额、日期等仍属于待核主张。
                    # 多条独立事实共享原文时，各自按拆出的 statement 核对。
                    if not any(other is not claim and other["start"] < claim["end"] and other["end"] > claim["start"]
                               for other in self.claims):
                        validation_claim = {**claim, "statement": claim["statement"] + "\n" + claim["quote"]}
                assessment = read_assessment(row, allowed, () if self.preserve_prior else prior,
                                             claim=validation_claim, scoped=scopes is not None,
                                             requirement=getattr(self, "requirements", {}).get(key) if scopes is not None else None)
                if original_evidence is not None:
                    assessment = invoke_skill("F6", "scope", self.fragment, claim, assessment, original_evidence)
                    if scopes is None:
                        assessment = verify_amount(self, claim, assessment, original_evidence)
                if self.preserve_prior:
                    if scopes is None:
                        assessment = retain_prior_assessment(prior, assessment, original_evidence)
                    else:
                        preserve_references(prior, assessment["references"])
                for ref in assessment["references"]:
                    source = audit_sources.get(ref["evidence_id"])
                    require(source is not None and source.evidence_id == ref["evidence_id"], "INVALID_EVIDENCE_REFERENCE")
                    invoke_skill("F9", "quote", source.text, {"spans": [ref]})
                claim.update(assessment)
            except HarnessError as error:
                self.issue(error.code, stage, claim)
        return True

    def search(self, evidence):
        if self.procedure is not None:
            for index in range(MAX_ROUNDS):
                plan = self.supplement_plan(index)
                started = self.start_recall(index, [choices for _, choices in plan])
                count = len(evidence)
                self.supplement_lookup.fetch(self, (query for _, choices in plan for query in choices))
                evidence, claims = self.apply_supplement_round(evidence, plan)
                self.finish_recall(index, started, len(evidence) - count, len(claims))
                if claims:
                    self.assess(evidence, "reassess", claims=claims)
            self.complete_search(self.supplement_errors)
            return
        merged, failed = self.supplement(evidence)
        if merged is not None:
            if self.authority is None:
                claims = self.claims
            else:
                initial = {item.source_key() for item in evidence}
                added = [item for item in merged if item.source_key() not in initial]
                claims = invoke_skill("F4", "affected", self.fragment, self.claims, added, self.authority)
            if claims:
                self.assess(merged, "reassess", claims=claims)
        self.complete_search(failed)

    def supplement_choices(self, row, choices):
        if any(issue["stage"] == "reassess" and issue.get("claim_id") == row["claim_id"] for issue in self.issues):
            return ()
        return fresh_queries(row, choices, self.supplement_used,
                             errors=self.supplement_errors.get(row["claim_id"], set()))

    def supplement_error(self, row, code):
        errors = self.supplement_errors.setdefault(row["claim_id"], set())
        if code not in errors:
            self.issue(code, "search", row)
            errors.add(code)

    def supplement_plan(self, index):
        plan = []
        for claim in self.claims:
            if not unresolved_claim(claim):
                if claim["search_status"] == "NOT_RUN":
                    claim["search_status"] = "NOT_NEEDED"
                continue
            suffix = " " + claim["search_hint"] if claim.get("search_hint") else ""
            first = claim["quote"].strip()[:V2_SEARCH_QUERY_LIMIT - len(suffix)] + suffix
            choices = queries_for(claim["quote"], first, index)
            if claim["claim_id"] in self.recovered_claims and index == 0:
                # 原文漏拆时直接从明确的期间、金额或事项召回，再审查该补入主张。
                choices = (*queries_for(claim["quote"], first, 2), *queries_for(claim["quote"], first, 1), *choices)
            choices = self.supplement_choices(claim, choices)
            if choices:
                plan.append((claim, choices))
        return plan

    def apply_supplement_round(self, evidence, plan):
        initial = {item.source_key() for item in evidence}
        merged = {item.source_key(): item for item in evidence}
        originating = set()
        for claim, queries in plan:
            discovered, errors = False, set()
            for query in queries:
                hits, error = self.supplement_lookup.result(query)
                if error:
                    errors.add(error)
                for hit in hits:
                    if self.private_evidence(hit):
                        continue
                    key = hit.source_key()
                    if key not in merged and len(merged) >= MAX_EVIDENCE:
                        errors.add("EVIDENCE_LIMIT")
                        continue
                    merged.setdefault(key, hit)
                    discovered |= key not in initial
                    if key not in initial:
                        originating.add(claim["claim_id"])
            for error in sorted(errors):
                self.supplement_error(claim, error)
            mark_search(claim, discovered, errors)
        added = [item for key, item in merged.items() if key not in initial]
        if added and (len(self.claims) <= 2 or any(payment_in(sentence_text(claim["quote"])) is not None for claim in self.claims)):
            affected = invoke_skill("F4", "affected", self.fragment, self.claims, added, self.authority)
        else:
            affected = [claim for claim in self.claims if claim["claim_id"] in originating
                        or any(self.related_new_evidence(claim, item) for item in added)]
        for claim in self.claims:
            if claim["claim_id"] in self.recovered_claims and not claim["assessment_complete"] and claim not in affected:
                affected.append(claim)
        # 新材料及拟复判主张的既有引证必须入模，已核且无关的旧候选无需重复审查。
        previous_ids = {ref["evidence_id"] for claim in affected for ref in claim["references"]}
        self.reassess_source_keys = {item.source_key() for item in merged.values()
                                     if item in added or item.evidence_id in previous_ids}
        if any(not claim["assessment_complete"] for claim in affected):
            self.reassess_source_keys.update(merged)
        return list(merged.values()), affected

    @staticmethod
    def related_new_evidence(claim, evidence):
        for ref in claim["references"]:
            if ref["document_id"] == evidence.document.document_id:
                previous = ref.get("locator", {}).get("location", {}).get("pages", [])
                current = evidence.locator.get("location", {}).get("pages", [])
                if set(previous).intersection(current):
                    return True
        statement = claim["statement"]
        words = source_words(statement)
        overlap = words.intersection(source_words(evidence.text))
        quantities = quantitative_coverage(statement, [evidence.text])
        return bool(overlap and quantities and quantities[0]) or len(overlap) >= max(3, min(5, len(words) // 3))

    def supplement(self, evidence):
        merged = {item.source_key(): item for item in evidence}
        seen_initial = set(merged)
        failed = set()
        for claim in self.claims:
            if claim["coverage"] == "FULL" and claim["assessment_complete"]:
                claim["search_status"] = "NOT_NEEDED"
                continue
            query = " ".join(dict.fromkeys([claim["quote"], claim["statement"], *claim["missing"]]))[:1200]
            try:
                hits, error = invoke_skill("F5", "supplement", self, query)
                if error:
                    raise HarnessError(error)
                has_new = False
                for hit in hits:
                    if self.private_evidence(hit):
                        continue
                    key = hit.source_key()
                    has_new = has_new or key not in seen_initial
                    merged.setdefault(key, hit)
                claim["search_status"] = "OK_WITH_NEW" if has_new else "OK_NO_NEW"
            except HarnessError as error:
                claim["search_status"] = "NOT_RUN" if error.code == "RUN_DEADLINE" else "ERROR"
                failed.add(claim["claim_id"])
                self.issue(error.code, "search", claim)
        return (list(merged.values()) if len(merged) > len(seen_initial) else None), failed

    def complete_search(self, failed):
        for claim in self.claims:
            if claim["claim_id"] in failed:
                claim["assessment_complete"] = False
            if (claim["coverage"] == "NONE" and claim["verdict"] == "INDETERMINATE"
                    and claim["assessment_complete"] and claim["search_status"] in SEARCH_OK):
                claim["verdict"] = "NOT_FOUND"
                claim["missing"] = missing_materials(claim)

    def execute(self):
        try:
            fragment, evidence = self.settings.catalog.request(self.value)
        except HarnessError as error:
            self.issue(error.code, "input")
            return self.finish("INVALID_INPUT")
        return self.evaluate(fragment, evidence)

    def evaluate(self, fragment, evidence):
        evidence = [item for item in evidence if not self.private_evidence(item)]
        if not self.settings.allow_model_transfer:
            self.issue("MODEL_TRANSFER_NOT_ALLOWED", "split")
            return self.finish()
        try:
            result = self.model_call("split", {"fragment": self.model_fragment(fragment)})
            self.initialize_claims(fragment, result)
            self.recover_unprocessed()
        except HarnessError as error:
            self.issue(error.code, "split")
            self.unprocessed = [{"start": 0, "end": len(fragment), "quote": fragment}]
            return self.finish()
        if self.claims:
            if not evidence:
                for claim in self.claims:
                    claim.update(coverage="NONE", assessment_complete=True, reason="首轮没有可用证据。")
            else:
                self.assess(evidence, "initial_assessment")
            self.search(evidence)
        return self.finish()

    def initialize_claims(self, fragment, result):
        masked = self.model_fragment(fragment)
        claims, claim_indices, excluded, unprocessed, overflow = split_fragment(masked, result, self.citation_spans)
        for claim in claims:
            require(not any(start < claim["end"] and end > claim["start"] for start, end in self.redactions),
                    "INVALID_SPLIT")
        if self.redactions:
            for row in (*excluded, *unprocessed):
                row["quote"] = fragment[row["start"]:row["end"]]
        self.claims, self.excluded, self.unprocessed = claims, excluded, unprocessed
        self.fragment = fragment
        if self.unprocessed or overflow:
            self.issue("CLAIM_LIMIT" if overflow else "UNPROCESSED_FRAGMENT", "split")
        for claim in self.claims:
            claim.update(verdict="INDETERMINATE", coverage=None, references=[], missing=[], reason="",
                         assessment_complete=False, search_status="NOT_RUN")

        return claim_indices

    def recover_unprocessed(self):
        """对未拆出的明确事实原文建立待评估主张，不重写已经核验的主张。"""
        remaining = []
        for original in self.unprocessed:
            span = original
            quote = span["quote"]
            if quote.startswith("的") and FACT_GAP.search(quote):
                # 依附在已拆主张后的范围或分配限定仍有独立证明意义，恢复其完整原文语境。
                start = max((match.end() for match in re.finditer(r"[。；！？\n]", self.fragment[:span["start"]])), default=0)
                if not any(left < span["end"] and right > start for left, right in self.citation_spans):
                    span = {**span, "start": start, "quote": self.fragment[start:span["end"]]}
                    quote = span["quote"]
            if (len(self.claims) >= MAX_CLAIMS or not (FACT_GAP.search(quote) or factual_exclusion(quote)
                    or ATTRIBUTED_GAP.match(quote) or (span["start"] == 0 and re.match(SECTION_PREFIX, quote)
                                                       and quote.rstrip().endswith(("：", ":"))))
                    or any(start < span["end"] and end > span["start"] for start, end in self.redactions)):
                remaining.append(original)
                continue
            key = f"c{len(self.claims) + 1}"
            self.claims.append({"claim_id": key, **span, "statement": quote, "verdict": "INDETERMINATE",
                                "coverage": None, "references": [], "missing": [], "reason": "",
                                "assessment_complete": False, "search_status": "NOT_RUN"})
            self.recovered_claims.add(key)
        self.unprocessed = remaining
        if not remaining:
            self.issues = [issue for issue in self.issues if issue["code"] != "UNPROCESSED_FRAGMENT"]

    def finish(self, status=None):
        incomplete = sum(not claim["assessment_complete"] for claim in self.claims)
        has_global_issue = any("claim_id" not in issue for issue in self.issues)
        status = status or ("INCOMPLETE" if incomplete or has_global_issue else "COMPLETE")
        counts = dict(Counter(claim["verdict"] for claim in self.claims))
        if status != "COMPLETE":
            summary = status
        elif not self.claims:
            summary = "NO_CLAIMS"
        elif counts.get("SUPPORTED") == len(self.claims):
            summary = "ALL_SUPPORTED"
        else:
            summary = "REVIEW_REQUIRED"
        return {
            "schema_version": 1, "run_id": self.run_id, "model_id": self.settings.model_id,
            "run_status": status, "summary": {"status": summary, "counts": counts, "incomplete": incomplete},
            "claims": [{key: value for key, value in claim.items() if key not in {"coverage", "search_hint"}}
                       for claim in self.claims],
            "excluded_spans": self.excluded, "unprocessed_spans": self.unprocessed, "issues": self.issues,
        }
