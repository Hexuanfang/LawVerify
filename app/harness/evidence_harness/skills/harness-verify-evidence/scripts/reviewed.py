from importlib import import_module
import re
from evidence_harness.core.calculation_inputs import anchored_reference, field_anchor, field_value
from evidence_harness.core.contracts import MAX_CLAIMS, MAX_EVIDENCE, HarnessError, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.runtime.skill_runtime import invoke_skill

_scope = import_module("...harness-source-projection.scripts.source_scope", __package__)
statement_document_ids, statement_evidence = _scope.statement_document_ids, _scope.statement_evidence

from .evidence_rules import SETTLED
from .facts import _Run
from .material_usage import summarize_materials
from .payment_proof import local_payment
_search = import_module("evidence_harness.skills.harness-evidence-retrieval.scripts.supplement_search")
MAX_ROUNDS = _search.MAX_ROUNDS
mark_search = _search.mark_search
queries_for = _search.queries_for
unresolved_claim = _search.unresolved_claim


def loan_contract_inputs(kind, row, req, candidates):
    """仅核实计算所用合同字段。全案复算继续独立核对借款人、完整流水及金额。"""
    label = {"loan_balance": "借款本金余额", "loan_interest": "利息合计"}.get(kind)
    if (not label or row["quote"] != row["statement"]
            or not re.fullmatch(label + r"\s*[:：]\s*[0-9]{1,16}(?:\.[0-9]{1,2})?\s*元", row["quote"])
            or not req.necessary or not req.evidence_id or len(candidates) != 1
            or req.kinds != ("借款合同",) or not req.matter or req.purpose != "借款复算 · " + req.matter):
        return None
    source = candidates.get(req.evidence_id)
    if (not source or field_value(source.text, "借款编号") != req.matter
            or not field_value(source.text, "借款人") or field_value(source.text, "币种") != "CNY"):
        return None
    fields = ["合同本金"] if kind == "loan_balance" else ["合同本金", "年利率"]
    anchors = [field_anchor(source.text, field) for field in fields]
    if not all(anchors):
        return None
    reason = "已定位合同复算输入，结果须结合放款及还本流水按全案规则核对。"
    return {"coverage": "FULL", "verdict": "SUPPORTED", "assessment_complete": True, "reason": reason,
            "missing": [], "references": [anchored_reference(source, anchor, "SUPPORT", reason) for anchor in anchors]}


def deadline_judgment_inputs(row, req, candidates):
    """仅回查裁判输入。签收、期限及日历由全案复算独立核验。"""
    if (row["quote"] != row["statement"] or not re.fullmatch(r"上诉期限\s*[:：]\s*(?:[0-9]{4}-[0-9]{2}-[0-9]{2}|待核验|待复算)", row["quote"])
            or not req.necessary or not req.evidence_id or len(candidates) != 1
            or req.kinds not in (("民事判决书",), ("民事裁定书",))):
        return None
    source = candidates.get(req.evidence_id)
    if (not source or field_value(source.text, "可上诉") != "是"
            or field_value(source.text, "裁判类型") != req.kinds[0] or not field_value(source.text, "案号")):
        return None
    reason = "已核对原审案号、裁判类型和可上诉性，期限须结合签收回证及日历复算。"
    return {"coverage": "FULL", "verdict": "SUPPORTED", "assessment_complete": True, "reason": reason,
            "missing": [], "references": [anchored_reference(source, field_anchor(source.text, label), "SUPPORT", reason)
                                           for label in ("案号", "裁判类型", "可上诉")]}


def deadline_recipient(row, req, candidates, document, party, number):
    """仅核对期限复算的签收对象，诉讼资格不在该输入的核验范围内。"""
    if (not party or not number or row["quote"] != row["statement"]
            or not re.fullmatch(r"上诉人\s*[:：]\s*" + re.escape(party), row["quote"])
            or field_value(document, "上诉人") != party
            or identity_text(field_value(document, "原审案号") or field_value(document, "一审案号")) != identity_text(number)
            or not req.necessary or not req.evidence_id or len(candidates) != 1
            or req.kinds not in (("送达回证",), ("民事送达回证",))):
        return None
    source = candidates.get(req.evidence_id)
    if (not source or identity_text(field_value(source.text, "案号")) != identity_text(number)
            or field_value(source.text, "受送达人") != party or field_value(source.text, "签收状态") != "已签收"
            or field_value(source.text, "送达方式") != "直接送达"):
        return None
    reason = "上诉状所列上诉人与同案回证的受送达人一致，仅用于核对期限复算的签收对象。"
    return {"coverage": "FULL", "verdict": "SUPPORTED", "assessment_complete": True, "reason": reason,
            "missing": [], "references": [anchored_reference(source, field_anchor(source.text, label), "SUPPORT", reason)
                                           for label in ("案号", "受送达人", "签收状态")]}


class _ReviewedRun(_Run):
    def __init__(self, verifier, request, authority, *, parent=None):
        super().__init__(verifier, request)
        self.parent = parent
        if parent is not None:
            self.deadline = parent.deadline
            self.preserve_prior = True
            self.progress = parent.progress
            self.supplement_lookup = parent.supplement_lookup
        self.authority = authority
        self.statement_documents = statement_document_ids(authority)
        self.private_documents = set(self.statement_documents)
        self.evidence = {}
        self.rows_by_check = {}
        self.requirements = {}
        self.anchors = {}
        self.calculation_targets = {}
        self.deadline_parties = {}

    def model_call(self, stage, payload, *, phase=None):
        if self.parent is not None:
            return self.parent.model_call(stage, payload, phase=phase, fragment_id=self.fragment_id)
        return super().model_call(stage, payload, phase=phase)

    def validate(self):
        request, authority = self.value, self.authority
        require(request.snapshot == authority.snapshot, "SNAPSHOT_MISMATCH")
        ref = authority.snapshot
        for value in (ref.case_id, ref.snapshot_id, ref.document_version, ref.parse_version, ref.rule_version):
            get_text(value, "INVALID_SNAPSHOT", 160)
        catalog = self.settings.catalog
        require(ref.case_id == catalog.case_id, "CASE_SCOPE_MISMATCH")
        for doc in catalog.by_path.values():
            scope = authority.materials.get(doc.document_id)
            require(scope is not None and scope.document == doc, "CATALOG_SCOPE_MISMATCH")
        require(0 < len(authority.text) <= 100_000, "INVALID_SNAPSHOT_TEXT")
        require(len(request.initial_ids) <= MAX_EVIDENCE and len(request.checks) <= 50, "REVIEWED_INPUT_LIMIT")
        for item_id in request.initial_ids:
            item = self.settings.catalog.initial.get(item_id)
            require(item is not None, "UNVERIFIED_INITIAL_EVIDENCE")
            self.add_evidence([item])
        for check in request.checks:
            check_id = get_text(check.check_id, "INVALID_CHECK", 160)
            get_text(check.statement, "INVALID_CHECK")
            require(check_id not in self.rows_by_check and 0 < len(check.anchors) <= 20
                    and 0 < len(check.requirements) <= 10, "INVALID_CHECK")
            self.anchors[check_id] = [
                {"utf16": anchor.utf16(), "codepoints": anchor.codepoints(authority.text)} for anchor in check.anchors
            ]
            self.rows_by_check[check_id] = []
            seen = set()
            for req in check.requirements:
                req.validate()
                require(req.requirement_id not in seen, "DUPLICATE_SOURCE_REQUIREMENT")
                seen.add(req.requirement_id)
                if req.evidence_id and req.evidence_id in self.settings.catalog.initial:
                    self.add_evidence([self.settings.catalog.initial[req.evidence_id]])
                row_id = f"r{len(self.claims) + 1}"
                row = {
                    "claim_id": row_id, "quote": check.anchors[0].quote, "statement": check.statement,
                    "verdict": "INDETERMINATE", "coverage": None, "references": [], "missing": [],
                    "reason": "", "assessment_complete": False, "retrieval_error": None,
                    "search_status": "NOT_RUN", "eligible_ids": [],
                }
                self.requirements[row_id] = req
                self.claims.append(row)
                self.rows_by_check[check_id].append(row)
        require(len(self.claims) <= 50 and len(self.evidence) <= MAX_EVIDENCE, "REVIEWED_INPUT_LIMIT")

    def add_evidence(self, items):
        new = {}
        for item in items:
            scope = self.authority.materials.get(item.document.document_id)
            require(scope is not None and scope.document == item.document, "UNAUTHORIZED_SEARCH_RESULT")
            if statement_evidence(self.authority, item):
                continue
            previous = new.get(item.evidence_id, self.evidence.get(item.evidence_id))
            require(previous is None or previous.source_key() == item.source_key(), "EVIDENCE_ID_COLLISION")
            new[item.evidence_id] = item
        self.evidence.update(new)

    def evaluate(self, stage, rows=None):
        routes, active, evidence = {}, [], {}
        for row in self.claims if rows is None else rows:
            if row.get("procedural"):
                continue
            req = self.requirements[row["claim_id"]]
            candidates = invoke_skill("F5", "candidates", self.authority, self.evidence, req, self.private_evidence)
            row["eligible_ids"] = list(candidates)
            if not candidates:
                row.update(coverage="NONE", assessment_complete=True, reason="当前范围内未取得对应材料。")
                continue
            if (self.calculation_targets or self.deadline_parties) and len(self.value.checks) == len(self.claims) == 1:
                check = self.value.checks[0]
                if len(check.anchors) == 1:
                    kind = self.calculation_targets.get(check.check_id)
                    result = (deadline_judgment_inputs(row, req, candidates) if kind == "appeal_deadline"
                              else loan_contract_inputs(kind, row, req, candidates))
                    if check.check_id in self.deadline_parties:
                        result = deadline_recipient(row, req, candidates, self.authority.text, *self.deadline_parties[check.check_id])
                    if result:
                        row.update(result)
                        continue
            if (self.parent is not None and self.payment_proofs and len(self.value.checks) == 1
                    and len(self.claims) == len(candidates) == 1 and req.necessary and req.evidence_id
                    and not req.period and not req.complete_period and not req.evidence_fields):
                check = self.value.checks[0]
                if len(check.anchors) == 1 and row["statement"].rstrip("。.") == row["quote"].rstrip("。."):
                    result = local_payment(self, row["quote"], candidates, check_id=check.check_id)
                    if result:
                        row.update(result)
                        continue
            active.append(row)
            evidence.update(candidates)
            routes[row["claim_id"]] = (candidates, {
                "purpose": req.purpose, "kinds": req.kinds, "subject": req.subject,
                "matter": req.matter, "account": req.account, "channel": req.channel,
                "period": req.period.label() if req.period else None,
            })
        if active:
            from .batch_evidence import MAX_GROUP_CLAIMS, MAX_REASSESS_GROUP_CLAIMS

            # 每次请求只携带该组所有主张均获准使用的材料，隔离跨账户、期间和事项的失败。
            groups = {}
            for row in active:
                groups.setdefault(tuple(row["eligible_ids"]), []).append(row)
            limit = MAX_REASSESS_GROUP_CLAIMS if stage == "reassess" else MAX_GROUP_CLAIMS
            for ids, group in groups.items():
                for start in range(0, len(group), limit):
                    self.assess([evidence[key] for key in ids], stage,
                                claims=group[start:start + limit], scopes=routes)
        for row in active:
            req = self.requirements[row["claim_id"]]
            supports = [evidence[ref["evidence_id"]] for ref in row["references"] if ref["relation"] == "SUPPORT"]
            if (self.parent is not None and row["verdict"] == "SUPPORTED"
                    and SETTLED.search(row["quote"]) and supports
                    and all(self.authority.materials[item.document.document_id].kind == "银行回单" for item in supports)):
                reason = "回单仅证明单笔付款。请补充同一债务的结清或余额记录。"
                row.update(coverage="PARTIAL", verdict="PARTIAL", reason=reason, missing=[*row["missing"], reason])
            if req.complete_period and row["verdict"] == "SUPPORTED":
                periods = self.authority.complete_periods
                support_keys = [item.source_key() for item in supports]
                if not req.period.covers(periods[key] for key in support_keys if key in periods):
                    row.update(coverage="PARTIAL", verdict="PARTIAL")
                    row["reason"] += " 已核材料不能证明目标账户与渠道的完整期间。"
                    row["missing"] = [*row["missing"], *req.period.label()]

    def supplement(self):
        if self.parent is not None:
            self.supplement_reviewed()
            return
        initial_keys = {item.source_key() for item in self.evidence.values()}
        used_queries = 0
        for rows in self.rows_by_check.values():
            pending = []
            for row in rows:
                if row.get("procedural"):
                    continue
                req = self.requirements[row["claim_id"]]
                if row["coverage"] == "FULL" and row["assessment_complete"]:
                    row["search_status"] = "NOT_NEEDED"
                elif req.evidence_id or not any(req.matches(scope) for scope in self.authority.materials.values()):
                    row["search_status"] = "NOT_REQUESTED"
                else:
                    pending.append(row)
            if not pending:
                continue
            if used_queries >= MAX_CLAIMS:
                for row in pending:
                    row["retrieval_error"] = "QUERY_LIMIT"
                    self.issue("QUERY_LIMIT", "search", row)
                continue
            used_queries += 1
            words = []
            for row in pending:
                req = self.requirements[row["claim_id"]]
                words.extend([req.purpose, *req.kinds, req.subject, req.matter, req.account, req.channel,
                              *(req.period.label() if req.period else ()), *row["missing"]])
            words.extend([pending[0]["statement"], pending[0]["quote"]])
            query = " ".join(dict.fromkeys(word for word in words if word))[:1200]
            try:
                hits, error = invoke_skill("F5", "supplement", self, query)
                if error:
                    # 独立核验接口沿用未授权来源的统一错误码。
                    raise HarnessError("UNAUTHORIZED_SEARCH_RESULT" if error == "SEARCH_DOCUMENT_VERSION_MISMATCH" else error)
                self.add_evidence(hits)
                for row in pending:
                    req = self.requirements[row["claim_id"]]
                    has_new = any(item.source_key() not in initial_keys and
                                  req.accepts(item, self.authority.materials[item.document.document_id]) for item in hits)
                    row["search_status"] = "OK_WITH_NEW" if has_new else "OK_NO_NEW"
            except HarnessError as error:
                for row in pending:
                    row["search_status"] = "NOT_RUN" if error.code == "RUN_DEADLINE" else "ERROR"
                    row["retrieval_error"] = error.code
                    self.issue(error.code, "search", row)
        added = [item for item in self.evidence.values() if item.source_key() not in initial_keys]
        if added:
            affected = [row for row in self.claims if not row.get("procedural") and any(
                self.requirements[row["claim_id"]].accepts(item, self.authority.materials[item.document.document_id])
                for item in added)]
            self.evaluate("reassess", affected)
        for row in self.claims:
            if row["retrieval_error"]:
                row["assessment_complete"] = False

    def execute(self):
        try:
            self.validate()
        except HarnessError as error:
            return {"run_id": self.run_id, "status": "INVALID_INPUT", "checks": [],
                    "issues": [{"stage": "input", "code": error.code}]}
        return self.execute_validated()

    def supplement_reviewed(self):
        eligible_rows = []
        for row in self.claims:
            req = self.requirements[row["claim_id"]]
            if row.get("procedural"):
                continue
            if req.evidence_id or not any(req.matches(scope) for scope in self.authority.materials.values()):
                row["search_status"] = "NOT_NEEDED" if not unresolved_claim(row) else "NOT_REQUESTED"
                continue
            eligible_rows.append((row, req))
        for index in range(MAX_ROUNDS):
            plan = []
            for row, req in eligible_rows:
                if not unresolved_claim(row):
                    if row["search_status"] == "NOT_RUN":
                        row["search_status"] = "NOT_NEEDED"
                    continue
                first = row["quote"].strip()[:512]
                terms = tuple(value for _, value in req.evidence_fields)
                choices = self.supplement_choices(row, queries_for(row["quote"], first, index, terms=terms))
                if choices:
                    plan.append((row, req, choices))
            started = self.start_recall(index, [choices for _, _, choices in plan], scope="reviewed")
            self.supplement_lookup.fetch(self, (query for _, _, choices in plan for query in choices))
            seen = {item.source_key() for item in self.evidence.values()}
            added = {}
            for row, req, choices in plan:
                discovered, errors = False, set()
                for query in choices:
                    hits, error = self.supplement_lookup.result(query)
                    if error:
                        errors.add(error)
                    for item in hits:
                        scope = self.authority.materials[item.document.document_id]
                        if self.private_evidence(item):
                            continue
                        if not any(candidate.accepts(item, scope) for _, candidate in eligible_rows):
                            continue
                        key = item.source_key()
                        if key in seen:
                            continue
                        if key not in added and len(seen) + len(added) >= MAX_EVIDENCE:
                            if req.accepts(item, scope):
                                errors.add("EVIDENCE_LIMIT")
                            continue
                        added.setdefault(key, item)
                        discovered |= req.accepts(item, scope)
                for error in sorted(errors):
                    self.supplement_error(row, error)
                    if row["retrieval_error"] is None:
                        row["retrieval_error"] = error
                mark_search(row, discovered, errors)
            affected = [row for row, req in eligible_rows if any(
                req.accepts(item, self.authority.materials[item.document.document_id]) for item in added.values()
            )] if added else []
            self.finish_recall(index, started, len(added), len(affected), scope="reviewed")
            if added:
                self.add_evidence(added.values())
                self.evaluate("reassess", affected)
        for row, _ in eligible_rows:
            if row["retrieval_error"]:
                row["assessment_complete"] = False

    def execute_validated(self, procedural=()):
        for result in procedural:
            verdict = result["verdict"]
            relation = {"SUPPORTED": "SUPPORT", "CONTRADICTED": "OPPOSE"}.get(verdict, "CONTEXT")
            for row in self.rows_by_check[result["check_id"]]:
                req = self.requirements[row["claim_id"]]
                refs = []
                for ref in result["references"]:
                    item = self.evidence.get(ref["evidence_id"])
                    if (item is not None and not statement_evidence(self.authority, item)
                            and req.accepts(item, self.authority.materials[item.document.document_id])):
                        refs.append(ref | {"relation": relation})
                concluded = verdict if refs else "INDETERMINATE"
                row.update(procedural=True, assessment_complete=True, search_status="NOT_REQUESTED",
                           verdict=concluded, reason=result["code"], references=refs,
                           missing=[] if concluded == "SUPPORTED" else [result["code"]],
                           eligible_ids=list(dict.fromkeys(ref["evidence_id"] for ref in refs)))
        if any(not row.get("procedural") for row in self.claims):
            if not self.settings.allow_model_transfer:
                self.issue("MODEL_TRANSFER_NOT_ALLOWED", "assess")
            else:
                self.evaluate("initial_assessment")
                self.supplement()
        return self.result()

    def result(self):
        checks = []
        for check_id, rows in self.rows_by_check.items():
            results = []
            for row in rows:
                req = self.requirements[row["claim_id"]]
                authorized_kind = any(req.matches(scope) for scope in self.authority.materials.values())
                if row["retrieval_error"] in {"HTTP_403", "HTTP_401", "UNAUTHORIZED_SEARCH_RESULT"}:
                    source_state = "access_denied"
                elif row["retrieval_error"] and row["search_status"] == "ERROR":
                    source_state = "unavailable"
                elif row["eligible_ids"]:
                    source_state = "resolved"
                elif row["search_status"] in {"OK_WITH_NEW", "OK_NO_NEW"}:
                    source_state = "no_match"
                elif row["search_status"] == "NOT_REQUESTED" and (req.evidence_id or not authorized_kind):
                    source_state = "missing_input"
                else:
                    source_state = "not_requested"
                results.append({
                    "requirement_id": req.requirement_id, "necessary": req.necessary, "purpose": req.purpose,
                    "source_state": source_state, "search_status": row["search_status"],
                    "error": row["retrieval_error"], "verdict": row["verdict"],
                    "assessment_complete": row["assessment_complete"], "reason": row["reason"],
                    "missing": row["missing"], "references": [*row["references"], *self.context(req)],
                    "evaluated_evidence_ids": row["eligible_ids"] if row["assessment_complete"] else [],
                    "scope": {"case_id": self.authority.snapshot.case_id, "period": req.period.label() if req.period else None,
                              "document_id": req.document_id or None, "document_version": req.document_version or None,
                              "kinds": list(req.kinds), "subject": req.subject, "matter": req.matter,
                              "account": req.account, "channel": req.channel},
                })
            checks.append({
                "check_id": check_id, "anchors": self.anchors[check_id], "sources": results,
                "all_necessary_supported": any(source["necessary"] for source in results) and all(
                    not source["necessary"] or source["assessment_complete"] and source["verdict"] == "SUPPORTED"
                    for source in results
                ) and not any(source["verdict"] in {"CONFLICT", "CONTRADICTED"} for source in results),
            })
        ref = self.authority.snapshot
        incomplete = any(not row["assessment_complete"] for row in self.claims)
        pending = {item_id for row in self.claims if not row["assessment_complete"] for item_id in row["eligible_ids"]}
        return {
            "run_id": self.run_id,
            "status": "INCOMPLETE" if incomplete else "COMPLETE",
            "snapshot": {"case_id": ref.case_id, "snapshot_id": ref.snapshot_id,
                         "document_version": ref.document_version, "parse_version": ref.parse_version,
                         "rule_version": ref.rule_version},
            "checks": checks, "issues": self.issues,
            "material_usage": summarize_materials(
                (scope.document for scope in self.authority.materials.values()),
                self.evidence, checks, pending, incomplete, self.issues,
            ),
        }

    def context(self, req):
        if not self.settings.allow_model_transfer or req.evidence_id or not (req.subject and req.matter):
            return []
        references = {}
        for item in self.evidence.values():
            if self.private_evidence(item):
                continue
            scope = self.authority.materials[item.document.document_id]
            if scope.kind not in req.kinds and req.same_scope(scope):
                details = item.public()
                quote = details.pop("text")
                references.setdefault(item.source_key(), {
                    **details, "start": 0, "end": len(quote), "quote": quote,
                    "relation": "CONTEXT", "reason": "归属相同，材料类型不满足本项来源要求。",
                })
        return list(references.values())
