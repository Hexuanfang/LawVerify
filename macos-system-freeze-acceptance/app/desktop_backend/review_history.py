"""案卷内不可变核验回执与追加的人工复核记录。"""

from datetime import datetime, timezone
from hashlib import sha256
import json
from uuid import uuid4

from .files import MAX_MESSAGE, RequestError, directory, encode, is_digest, is_id, publish, read_file


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


def source_summary(value):
    """历史保留外部检索身份和引证核验状态，去掉供应商原文。"""
    if isinstance(value, list):
        return [source_summary(row) for row in value]
    if not isinstance(value, dict):
        return value
    if isinstance(value.get("source"), dict) and (value["source"].get("provider") or value.get("source_type") == "EXTERNAL_CASE"):
        summary = {key: value[key] for key in ("source_status", "source_type", "law_id", "name", "provision", "case_number", "court",
                                                "providers", "temporal_status", "case_status", "comparability", "status", "error") if key in value}
        summary["source"] = {key: val for key, val in value["source"].items() if key in {"authority", "url", "version", "provider",
                             "source_id", "locator", "effective_from", "effective_until"}}
        if isinstance(value.get("citation"), dict):
            summary["citation"] = {"status": value["citation"].get("status"), "spans": [
                {key: span[key] for key in ("start", "end", "unit") if key in span} for span in value["citation"].get("spans", [])]}
        return summary
    result = {}
    for key, item in value.items():
        if key == "target_text":
            continue
        if key == "case_comparison" and isinstance(item, dict):
            result[key] = {name: item[name] for name in ("status", "search_status") if name in item} | {"history_scope": "SOURCE_CONTENT_OMITTED"}
        else:
            result[key] = source_summary(item)
    return result


def public_history_receipt(value):
    return source_summary(value)


def unchanged_related_findings(previous, current, check_ids, fragment_id):
    if not previous or not current or current.get("status") == "INVALID":
        return False
    def related(report):
        def matches(ids):
            return bool(check_ids.intersection(ids or []))
        events = [row for row in report.get("events", []) if matches(row.get("check_ids"))]
        event_ids = {row.get("event_id") for row in events}
        return {"events": events,
                "conflicts": [row for row in report.get("conflicts", []) if matches(row.get("check_ids")) or row.get("event_id") in event_ids or event_ids.intersection(row.get("event_ids", []))],
                "calculations": [row for row in report.get("calculations", []) if row.get("target_check_id") in check_ids or matches(row.get("check_ids"))],
                "issues": [row for row in report.get("issues", []) if matches(row.get("check_ids"))],
                "facts": [row for row in report.get("facts", []) if row.get("check_id") in check_ids],
                "limitations": [row for row in report.get("limitations", []) if row.get("check_id") in check_ids or row.get("fragment_id") == fragment_id or fragment_id in row.get("fragment_ids", [])]}
    findings = related(current)
    return (not findings["conflicts"] and not findings["limitations"] and findings == related(previous)
            and all(row.get("status") == state for category, state in (("events", "VERIFIED"), ("facts", "VERIFIED"),
                    ("issues", "COMPLETE"), ("calculations", "SUPPORTED")) for row in findings[category]))


class ReviewHistory:
    def __init__(self, workspace):
        self.workspace = workspace

    def folder(self, case_id, *, create=False):
        self.workspace.require_live(case_id)
        if self.workspace.latest(case_id) is None:
            raise RequestError("案卷核验历史不可用。")
        root = directory(self.workspace.root / "cases" / case_id)
        return directory(root / "reviews", create=create)

    def read(self, case_id, run_id, *, detailed=True):
        if not is_id(run_id):
            raise RequestError("核验历史标识无效。")
        try:
            record = json.loads(read_file(self.folder(case_id) / f"{run_id}.json", MAX_MESSAGE))
            if (record.get("schema_version") != 1 or record.get("run_id") != run_id or record.get("case_id") != case_id
                    or digest(record["receipt"]) != record["receipt_sha256"]
                    or record.get("record_sha256") != digest({key: value for key, value in record.items() if key != "record_sha256"})
                    or record["receipt"]["scope"]["case_id"] != case_id
                    or record["receipt"]["document"]["sha256"] != record["document_sha256"]
                    or record["receipt"]["scope"]["snapshot_id"] != f"app-{record['revision']}"):
                raise ValueError("wrong review identity")
            old = self.workspace.read_version(self.workspace.root / "cases" / case_id, record["revision"])
            if not any(row["id"] == record["document_id"] for row in old["snapshot"]["documents"]):
                raise ValueError("wrong historical document")
            if detailed:
                current = self.workspace.latest(case_id)["snapshot"]
                if not any(row["id"] == record["document_id"] for row in current["documents"]):
                    raise RequestError("当前案卷已撤去对应文书。")
                materials = {row.get("id") for row in current["materials"] if row.get("file") is not None}
                if set(record.get("materials", {})) - materials:
                    raise RequestError("当前案卷已撤去历史核验所用材料。")
            return record
        except FileNotFoundError as error:
            raise RequestError("核验历史不存在。") from error
        except (ValueError, OSError, TypeError, KeyError) as error:
            if isinstance(error, RequestError):
                raise
            raise RequestError("核验历史回执已损坏或身份不符。") from error

    def list(self, case_id, document_id=None):
        if document_id is not None and not is_id(document_id):
            raise RequestError("文书标识无效。")
        try:
            folder = self.folder(case_id)
        except FileNotFoundError:
            return []
        rows = []
        for path in sorted(folder.glob("*.json")):
            if not is_id(path.stem):
                continue
            try:
                value = self.read(case_id, path.stem, detailed=False)
                if document_id is not None and value["document_id"] != document_id:
                    continue
                rows.append({key: value[key] for key in ("run_id", "document_id", "revision", "document_sha256", "created_at", "status")})
            except RequestError:
                rows.append({"run_id": path.stem, "status": "INVALID", "reason": "HISTORY_RECEIPT_INVALID"})
        return sorted(rows, key=lambda row: (row.get("revision", 0), row.get("created_at", ""), row["run_id"]), reverse=True)

    def select(self, case_id, document_id, revision, *, include_partial=False):
        statuses = {"COMPLETE", "PARTIAL"} if include_partial else {"COMPLETE"}
        for row in self.list(case_id, document_id):
            if row.get("status") not in statuses or row.get("revision", 0) > revision:
                continue
            try:
                record = self.read(case_id, row["run_id"])
            except RequestError:
                continue
            if record.get("dependencies", {}).get("fragments"):
                return record
            if include_partial and record["status"] == "PARTIAL":
                # 最新部分回执缺少依赖时也应全量核验，避免绕回更早的一轮。
                return None
        return None

    def save(self, case_id, document_id, revision, run_id, receipt, dependencies, materials):
        if not is_id(document_id) or not is_id(run_id) or not is_digest(receipt["document"]["sha256"]):
            raise RequestError("核验历史身份无效。")
        old = self.workspace.read_version(self.workspace.root / "cases" / case_id, revision)
        if not any(row["id"] == document_id for row in old["snapshot"]["documents"]):
            raise RequestError("历史核验文书身份不符。")
        sanitized = public_history_receipt(receipt)
        record = {"schema_version": 1, "case_id": case_id, "document_id": document_id, "revision": revision,
                  "run_id": run_id, "document_sha256": receipt["document"]["sha256"], "created_at": datetime.now(timezone.utc).isoformat(),
                  "status": "COMPLETE" if receipt["summary"]["complete"] else "PARTIAL",
                  "snapshot": receipt["snapshot"], "scope": receipt["scope"], "procedure": receipt["procedure"],
                  "profile_sha256": dependencies.get("profile_sha256"), "runtime_sha256": dependencies.get("runtime_sha256"),
                  "materials": materials, "receipt_sha256": digest(sanitized), "receipt": sanitized,
                  "dependencies": dependencies, "reuse": receipt.get("reuse"), "limitations": [{"reason": "EXTERNAL_SOURCE_HISTORY_SUMMARY_ONLY"}]}
        record["record_sha256"] = digest(record)
        data = encode(record)
        if len(data) >= MAX_MESSAGE - 1024:
            raise RequestError("核验历史回执超过大小限制。")
        path = self.folder(case_id, create=True) / f"{run_id}.json"
        try:
            publish(path, data)
        except FileExistsError:
            prior = self.read(case_id, run_id, detailed=False)
            if (prior["document_id"], prior["revision"], prior["receipt_sha256"], prior["dependencies"]) != (
                    document_id, revision, record["receipt_sha256"], dependencies):
                raise RequestError("核验运行标识已存在且内容不符。") from None
        return run_id

    def decisions(self, case_id, run_id):
        try:
            folder = directory(self.folder(case_id) / f"{run_id}.decisions")
        except FileNotFoundError:
            return []
        rows = []
        for path in sorted(folder.glob("*.json")):
            if not is_id(path.stem):
                continue
            value = json.loads(read_file(path, 16 * 1024))
            if value.get("decision_id") != path.stem or value.get("run_id") != run_id or value.get("decision_sha256") != digest(
                    {key: row for key, row in value.items() if key != "decision_sha256"}):
                raise RequestError("人工复核记录损坏。")
            rows.append(value)
        return sorted(rows, key=lambda row: (row["created_at"], row["decision_id"]))

    def inherit_claim_decisions(self, case_id, document_id, run_id, snapshot, result):
        """仅为已安全复用且当前仍完全有效的主张生成本轮追加审计。调用方持有工作区锁。"""
        reuse = result.get("reuse") or {}
        scope = reuse.get("claimSelection")
        cached = snapshot.get("harnessReceipts", {}).get(document_id, {})
        source_id = reuse.get("source_run_id")
        if not scope or not result.get("summary", {}).get("complete") or not source_id or source_id != cached.get("historyRunId"):
            return []
        try:
            previous = self.read(case_id, source_id)
            current = self.read(case_id, run_id)
            old = previous["receipt"]
            new = current["receipt"]
            if previous["document_id"] != document_id or current["document_id"] != document_id or old.get("claim_review") != cached.get("claimReview"):
                return []
            prior_decisions = {row["checkId"]: row for row in self.decisions(case_id, source_id) if row.get("targetType") == "CLAIM"}
            current_decisions = {row["checkId"]: row for row in self.decisions(case_id, run_id) if row.get("targetType") == "CLAIM"}
        except (RequestError, OSError, KeyError, ValueError):
            return []
        old_rows = {row["check_id"]: row for row in old.get("claim_review", {}).get("checks", [])}
        old_items = {row["fragment_id"]: row for row in old.get("items", [])}
        new_items = {row["fragment_id"]: row for row in new.get("items", [])}
        affected = set(scope.get("affected_check_ids", []))
        inherited = []
        for row in new.get("claim_review", {}).get("checks", []):
            cid, fragment = row["check_id"], row.get("fragment_id")
            decision = prior_decisions.get(cid)
            cache = cached.get("claimDecisions", {}).get(cid, {})
            if (cid in affected or row.get("status") != "SUPPORTED" or old_rows.get(cid) != row or not fragment
                    or reuse.get("reasons", {}).get(fragment) != "CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH"
                    or not decision or decision.get("decision") != "CONFIRMED" or decision.get("claimBinding") != row["binding"]
                    or cache.get("decisionId") != decision.get("decision_id") or cache.get("runId") != source_id
                    or cache.get("claimBinding") != row["binding"] or cache.get("decision") != "CONFIRMED"):
                continue
            old_result = old_items.get(fragment, {}).get("result", {})
            new_result = new_items.get(fragment, {}).get("result", {})
            if not old_result.get("run_id") or old_result.get("run_id") != new_result.get("run_id"):
                continue
            ids = {cid} | {check["check_id"] for check in new_result.get("review", {}).get("checks", []) if check.get("check_id")}
            if not unchanged_related_findings(old.get("case_review"), new.get("case_review"), ids, fragment):
                continue
            existing = current_decisions.get(cid)
            if existing:
                if existing.get("inheritedFrom", {}).get("decisionId") == decision["decision_id"] and existing.get("claimBinding") == row["binding"]:
                    inherited.append(existing)
                continue
            value = {"schema_version": 1, "decision_id": uuid4().hex, "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(),
                     "identity_basis": "VERIFIED_REUSE", "targetType": "CLAIM", "checkId": cid, "claimBinding": row["binding"],
                     "decision": "CONFIRMED", "reviewer": decision["reviewer"], "reason": decision["reason"],
                     "inheritedFrom": {"runId": source_id, "decisionId": decision["decision_id"], "claimBinding": decision["claimBinding"]}}
            value["decision_sha256"] = digest(value)
            try:
                folder = directory(self.folder(case_id) / f"{run_id}.decisions", create=True)
                publish(folder / f"{value['decision_id']}.json", encode(value))
            except (RequestError, OSError, ValueError):
                continue
            inherited.append(value)
        return inherited

    def append_decision(self, case_id, run_id, decision):
        record = self.read(case_id, run_id)
        checks = {row["check_id"] for row in record["receipt"].get("review_plan", {}).get("checks", [])}
        target = decision.get("targetType", "CHECK") if isinstance(decision, dict) else None
        if (not isinstance(decision, dict) or not {"checkId", "decision", "reviewer", "reason"} <= decision.keys()
                or set(decision) - {"checkId", "decision", "reviewer", "reason", "value", "targetType", "claimBinding"}
                or target not in ("CHECK", "CLAIM") or not isinstance(decision["checkId"], str)
                or target == "CHECK" and (decision["checkId"] not in checks or "claimBinding" in decision)
                or decision["decision"] not in ("CONFIRMED", "CORRECTED", "NEEDS_REVIEW")
                or any(not isinstance(decision[key], str) or not decision[key].strip() or len(decision[key]) > limit
                       for key, limit in (("reviewer", 160), ("reason", 2000))) or len(encode(decision)) > 8192):
            raise RequestError("人工复核记录无效。")
        if target == "CLAIM":
            claims = record["receipt"].get("claim_review", {}).get("checks", [])
            matches = [row for row in claims if row["check_id"] == decision["checkId"]]
            current = self.workspace.latest(case_id)["snapshot"]
            prior = self.workspace.read_version(self.workspace.root / "cases" / case_id, record["revision"])["snapshot"]
            document = next((row for row in current["documents"] if row["id"] == record["document_id"]), {})
            earlier = next((row for row in prior["documents"] if row["id"] == record["document_id"]), {})
            receipt = current.get("harnessReceipts", {}).get(record["document_id"], {})
            ledger = document.get("claimEdits")
            binding = record["receipt"].get("claim_review", {}).get("binding", {})
            if (len(matches) != 1 or not is_digest(decision.get("claimBinding")) or matches[0].get("binding") != decision["claimBinding"]
                    or receipt.get("historyRunId") != run_id or receipt.get("claimReview") != record["receipt"].get("claim_review")
                    or (document.get("workingFile") or document.get("file") or {}).get("hash") != record["document_sha256"]
                    or current["materials"] != prior["materials"] or document.get("reviewContext") != earlier.get("reviewContext")
                    or document.get("claimEdits") != earlier.get("claimEdits")
                    or ledger and (binding.get("edit_revision") != ledger["revision"] or binding.get("edit_digest") != ledger["digest"])
                    or decision["decision"] == "CONFIRMED" and matches[0]["status"] != "SUPPORTED"):
                raise RequestError("主张、案卷或本轮核验依据已变化，或该主张仍存在待核风险。")
        elif target == "CHECK":
            current = self.workspace.latest(case_id)["snapshot"]
            document = next((row for row in current["documents"] if row["id"] == record["document_id"]), {})
            if document.get("claimEdits"):
                binding = record["receipt"].get("claim_review", {}).get("binding", {})
                if (binding.get("edit_digest") != document["claimEdits"]["digest"] or
                        any(row["check_id"] == decision["checkId"] for row in record["receipt"].get("claim_review", {}).get("checks", []))):
                    raise RequestError("当前主张编辑版本须使用独立复核审计入口。")
        decision_id = uuid4().hex
        value = {"schema_version": 1, "decision_id": decision_id, "run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(),
                 "identity_basis": "SELF_REPORTED", **decision}
        value["decision_sha256"] = digest(value)
        folder = directory(self.folder(case_id) / f"{run_id}.decisions", create=True)
        publish(folder / f"{decision_id}.json", encode(value))
        return value
