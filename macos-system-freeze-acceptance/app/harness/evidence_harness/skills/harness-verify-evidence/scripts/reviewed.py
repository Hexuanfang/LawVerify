from evidence_harness.core.contracts import MAX_CLAIMS, MAX_EVIDENCE, TOP_K, Evidence, HarnessError, get_text, require
from evidence_harness.verification.procedure_review import statement_document_ids, statement_evidence

from .evidence_rules import SETTLED
from .facts import _Run
from .material_usage import summarize_materials
from .supplement_search import MAX_ROUNDS, mark_search, queries_for, unresolved_claim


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
            candidates, seen = {}, set()
            for item in self.evidence.values():
                if self.private_evidence(item):
                    continue
                if not req.accepts(item, self.authority.materials[item.document.document_id]):
                    continue
                key = item.source_key()
                if key not in seen:
                    candidates[item.evidence_id] = item
                    seen.add(key)
            row["eligible_ids"] = list(candidates)
            if not candidates:
                row.update(coverage="NONE", assessment_complete=True, reason="当前范围内未取得对应材料。")
                continue
            active.append(row)
            evidence.update(candidates)
            routes[row["claim_id"]] = (candidates, {
                "purpose": req.purpose, "kinds": req.kinds, "subject": req.subject,
                "matter": req.matter, "account": req.account, "channel": req.channel,
                "period": req.period.label() if req.period else None,
            })
        if active:
            self.assess(evidence.values(), stage, claims=active, scopes=routes)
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
                hits = self.call(lambda budget: self.retrieval.search(query, budget), self.settings.retrieval.timeout)
                require(len(hits) <= TOP_K, "INVALID_SEARCH_RESPONSE")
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
            self.evaluate("reassess")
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
