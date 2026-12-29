"""案卷内不可变核验回执与追加的人工复核记录。"""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import re
import sqlite3
from contextlib import closing
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as ZipError

from .files import MAX_FILE, MAX_MESSAGE, RequestError, directory, encode, is_digest, is_id, publish, read_file, read_object


def validate_export(data):
    """导出文件须可重新读取，正文、批注及包清单须完整。"""
    from document_review.docx import DocumentTree, NAMESPACES, PART

    try:
        with ZipFile(BytesIO(data)) as archive:
            names = archive.namelist()
            if (not data.startswith(b"PK\x03\x04") or len(set(names)) != len(names)
                    or sum(entry.file_size for entry in archive.infolist()) > MAX_FILE
                    or not {"[Content_Types].xml", "_rels/.rels", PART} <= set(names)
                    or archive.testzip() is not None):
                raise ValueError
            for name in names:
                if not name.endswith((".xml", ".rels")):
                    continue
                root = ElementTree.fromstring(archive.read(name), parser=ElementTree.XMLParser(target=DocumentTree()))
                if name == PART and not any(root.tag == f"{{{ns}}}document" and root.find(f"{{{ns}}}body") is not None
                                            for ns in NAMESPACES):
                    raise ValueError
    except (ValueError, KeyError, RuntimeError, OSError, BadZipFile, ZipError, ElementTree.ParseError) as error:
        raise RequestError("无效的 Word 文件，请重新生成后导出。") from error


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
            record = read_object(read_file(self.folder(case_id) / f"{run_id}.json", MAX_MESSAGE))
            if (type(record.get("schema_version")) is not int or record["schema_version"] != 1
                    or type(record.get("revision")) is not int or record["revision"] < 1
                    or not isinstance(record.get("created_at"), str) or record.get("status") not in ("COMPLETE", "PARTIAL")
                    or not is_id(record.get("document_id")) or not is_digest(record.get("document_sha256"))
                    or record.get("run_id") != run_id or record.get("case_id") != case_id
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
                materials = {row.get("id"): row for row in current["materials"] if row.get("file") is not None}
                prior = {row.get("id"): row for row in old["snapshot"]["materials"] if row.get("file") is not None}
                for key, source in record.get("materials", {}).items():
                    if key not in materials:
                        raise RequestError("当前案卷已撤去历史核验所用材料。")
                    material = materials[key]
                    original = prior[key]
                    version = str(material.get("parseRevision") or 1)
                    if (material["file"]["hash"] != original["file"]["hash"]
                            or source.get("sha256", original["file"]["hash"]) != material["file"]["hash"]
                            or version != str(original.get("parseRevision") or 1)
                            or source.get("document_version", version) != version):
                        raise RequestError("历史核验所用材料版本已变化。")
                    if (material.get("evidenceScope") == "exclude"
                            or set(material.get("evidenceExcludedPages", [])) - set(original.get("evidenceExcludedPages", []))):
                        raise RequestError("当前案卷已缩小历史核验所用材料的授权范围。")
            return record
        except FileNotFoundError as error:
            raise RequestError("核验历史不存在。") from error
        except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError) as error:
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

    def publication_states(self, case_id):
        """一次读取同案运行状态，保留升级前无审计记录的历史兼容路径。"""
        from .task_audit import _DB

        self.workspace.require_live(case_id)
        path = directory(self.workspace.root / "cases" / case_id) / _DB
        if path.is_symlink() or path.is_junction():
            raise RequestError("任务审计路径无效。")
        if not path.exists():
            return {}
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return dict(db.execute("SELECT run_id, state FROM runs"))
        except sqlite3.Error as error:
            raise RequestError("任务审计不可用，请核对核验记录。") from error

    @staticmethod
    def published(record, states):
        # 完整文件可能已写入，但登记失败后运行仅部分完成。此时不能把文件当作正式回执。
        state = states.get(record["run_id"])
        return state in (None, "completed") or (state == "partial" and record["status"] == "PARTIAL")

    @staticmethod
    def candidate_metadata(data):
        # save 将排序字段写在 snapshot 前。旧文件的字段顺序或空白格式不同，回退到完整解析。
        boundary = data.find(b',"snapshot":', 0, 4096)
        if boundary > 0:
            try:
                fields = json.loads(data[:boundary] + b"}")
                if {"run_id", "document_id", "revision", "created_at", "status"} <= fields.keys():
                    return fields
            except ValueError:
                pass
        return read_object(data)

    def candidates(self, case_id, document_id, revision, statuses):
        """排序只使用候选元数据。返回前重新核对完整回执、原版本和当前材料授权。"""
        if not is_id(document_id):
            raise RequestError("文书标识无效。")
        states = self.publication_states(case_id)
        try:
            folder = self.folder(case_id)
        except FileNotFoundError:
            return
        order = []
        for path in folder.glob("*.json"):
            if not is_id(path.stem):
                continue
            try:
                row = self.candidate_metadata(read_file(path, MAX_MESSAGE))
                if (row["run_id"] != path.stem or row["document_id"] != document_id
                        or type(row["revision"]) is not int or row["revision"] > revision
                        or not isinstance(row["created_at"], str) or row["status"] not in statuses
                        or not self.published(row, states)):
                    continue
                order.append((row["revision"], row["created_at"], path.stem))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        for version, created, run_id in sorted(order, reverse=True):
            try:
                record = self.read(case_id, run_id)
            except RequestError:
                continue
            if (record["document_id"] == document_id and record["revision"] == version
                    and record.get("created_at") == created and record.get("status") in statuses
                    and self.published(record, states)):
                yield record

    def select(self, case_id, document_id, revision, *, include_partial=False):
        statuses = {"COMPLETE", "PARTIAL"} if include_partial else {"COMPLETE"}
        for record in self.candidates(case_id, document_id, revision, statuses):
            if record.get("dependencies", {}).get("fragments"):
                return record
            if include_partial and record["status"] == "PARTIAL":
                # 最新部分回执缺少依赖时也应全量核验，避免绕回更早的一轮。
                return None
        return None

    def earlier_payment_review(self, current, manifest):
        """只找同稿件、当前仍可读取的完整历史。实际复用由 D7 重新证明。"""
        case_id, doc_id = current["case_id"], current["document_id"]
        sources = {item["document_id"]: (item["sha256"], item["document_version"]) for item in manifest["documents"]}
        for record in self.candidates(case_id, doc_id, current["revision"] - 1, {"COMPLETE"}):
            if record["document_sha256"] != current["document_sha256"]:
                continue
            dependencies = record.get("dependencies", {})
            if (not any(entry.get("eligible") and entry.get("payment_claim") for entry in dependencies.get("fragments", {}).values())
                    or record["receipt"].get("omitted_materials") or dependencies.get("projection")):
                continue
            if all(sources.get(key) == (value.get("sha256"), value.get("document_version"))
                   for key, value in record["materials"].items()):
                return record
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

    def verify_review_files(self, document_hash, materials, checked):
        """历史回执只证明当时的输入。当前复核和导出还须核对受管原件的实际内容。"""
        hashes = {document_hash}
        hashes.update(row["file"]["hash"] for row in materials if row.get("file"))
        for value in hashes - checked:
            try:
                self.workspace.blob(value)
            except (OSError, ValueError) as error:
                raise RequestError("文书或材料原件缺失或损坏，请恢复原件后重新核验。") from error
            checked.add(value)

    def current_review(self, record, snapshot, *, require_projection, checked_files=None):
        """复核和导出共用当前输入约束。历史读取仍允许查看已失效的旧版本。"""
        from document_review.upstream import CASE_FIELDS

        case_id, doc_id = record["case_id"], record["document_id"]
        if not self.published(record, self.publication_states(case_id)):
            raise RequestError("核验任务未完成发布，请重新核验当前版本。")
        folder = self.workspace.root / "cases" / case_id
        prior = self.workspace.read_version(folder, record["revision"])["snapshot"]
        document = next((row for row in snapshot["documents"] if row["id"] == doc_id), {})
        earlier = next((row for row in prior["documents"] if row["id"] == doc_id), {})
        receipt = snapshot.get("harnessReceipts", {}).get(doc_id, {})
        original = record["receipt"]
        context = document.get("reviewContext") or {}
        working = document.get("workingFile") or document.get("file") or {}
        if (working.get("hash") != record["document_sha256"]
                or document.get("evidenceScopeStale") or context.get("claimConfirmationPending")
                or snapshot["materials"] != prior["materials"]
                or any(snapshot.get(key) != prior.get(key) for key in CASE_FIELDS)
                or any(document.get(key) != earlier.get(key) for key in ("documentType", "reviewContext", "claimEdits"))
                or (require_projection or receipt) and receipt.get("historyRunId") != record["run_id"]
                or receipt.get("claimReview") != original.get("claim_review")
                or receipt.get("recheck") != original.get("recheck")
                or any(key in receipt and receipt[key] != original.get(key) for key in ("document", "scope", "coverage"))):
            raise RequestError("文书、材料或核验依据已变化，请重新核验当前版本。")
        sources = record.get("materials", {})
        materials = (row for row in snapshot["materials"] if row.get("id") in sources)
        self.verify_review_files(record["document_sha256"], materials, checked_files if checked_files is not None else set())
        return document, receipt

    @staticmethod
    def require_export_approval(record, receipt, rows):
        """依据落盘的复核记录核对主张与缺项，防止以空意见列表通过导出。"""
        original = record["receipt"]
        for key, source in (("caseReview", "case_review"), ("specialtyConfiguration", "specialty_configuration"),
                            ("reuse", "reuse"), ("reviewPlan", "review_plan")):
            expected = original.get(source)
            if key == "specialtyConfiguration":
                expected = expected or []
            if key == "reuse" and not (expected or {}).get("claimSelection"):
                expected = None
            if key == "reviewPlan" and key not in receipt:
                continue
            if public_history_receipt(receipt.get(key, [] if key == "specialtyConfiguration" else None)) != expected:
                raise RequestError("核验报告的专项结果或重核范围已变化，请重新核验后导出。")
        if any(row.get("state") not in ("BOUND", "NOT_REQUESTED")
               for row in original.get("specialty_configuration", [])):
            raise RequestError("专项核验仍有待确认事项，请完成后再导出。")
        if record["status"] != "COMPLETE" or original["summary"]["complete"] is not True:
            raise RequestError("核验尚未完成，请完成核验后再导出。")
        audit = original.get("recheck")
        if audit is not None and (not isinstance(audit, dict)
                                  or not isinstance(audit.get("tasks"), list)
                                  or audit.get("uncovered") != []
                                  or original.get("coverage", {}).get("status") != "COMPLETE"):
            raise RequestError("独立审计仍有未覆盖原文或审计记录不完整，请重新核验。")
        review = original.get("claim_review")
        if review is None:
            return
        binding = review.get("binding", {})
        diagnostics = review.get("diagnostics", [])
        if (original.get("coverage", {}).get("status") != "COMPLETE"
                or binding.get("document_version") != record["document_sha256"]
                or binding.get("index_generation") != original["scope"].get("index_generation")
                or review.get("status") != ("PARTIAL" if diagnostics else "COMPLETE")):
            raise RequestError("主张或覆盖范围未完成核验。")
        latest = {(row.get("targetType", "CHECK"), row["checkId"]): row for row in rows}
        for claim in review["checks"]:
            key = claim["check_id"]
            decision = latest.get(("CLAIM", key), {})
            cached = receipt.get("claimDecisions", {}).get(key, {})
            if (claim["status"] != "SUPPORTED" or decision.get("decision") != "CONFIRMED"
                    or decision.get("claimBinding") != claim["binding"]
                    or decision["decision_id"] != cached.get("decisionId")
                    or cached.get("runId") != record["run_id"] or cached.get("decision") != "CONFIRMED"
                    or cached.get("claimBinding") != claim["binding"] or cached.get("reason") != decision["reason"]):
                raise RequestError("当前主张缺少有效的律师复核记录。")
        for field in diagnostics:
            key = field.get("field_id")
            decision = latest.get(("FIELD", key), {})
            cached = receipt.get("fieldDecisions", {}).get(key, {})
            if (field.get("kind") != "MISSING_FIELD" or not key or not field.get("field")
                    or decision.get("decision") != "NOT_APPLICABLE" or decision["decision_id"] != cached.get("decisionId")
                    or cached.get("runId") != record["run_id"] or cached.get("decision") != "NOT_APPLICABLE"
                    or cached.get("reason") != decision["reason"]):
                raise RequestError("缺项复核记录已变化或尚未完成。")

    @staticmethod
    def checked_filing_materials(record, task):
        selection = (record.get("reuse") or {}).get("claimSelection") or {}
        filings = selection.get("filing_supplements", {}).get(task["id"], {})
        if not filings or record["document_id"] != task["documentId"]:
            return set()
        receipt = record["receipt"]
        claims = [row for row in (receipt.get("claim_review") or {}).get("checks", [])
                  if row.get("anchors") == task.get("anchors") and row.get("status") == "SUPPORTED"]
        if len(claims) != 1:
            return set()
        claim = claims[0]
        sources = {eid for row in claim["source_results"] if row["source_kind"] == "PROCEDURE_SOURCE"
                   and row["status"] == "SUPPORTED" for eid in row["reference_ids"]}
        references = {(ref["document_id"], ref["evidence_id"]) for item in receipt["items"]
                      if item["fragment_id"] == claim["fragment_id"]
                      for check in item["result"].get("review", {}).get("first_instance", {}).get("checks", [])
                      if check["check_id"] == claim["check_id"] and check["verdict"] == "SUPPORTED"
                      for ref in check["references"]}
        return {doc_id for doc_id, ids in filings.items() if ids and all(
            eid in sources and (doc_id, eid) in references for eid in ids)}

    def require_supplements_complete(self, snapshot, document_ids, revision):
        from .claim_operations import supplement_checked

        materials = {row["id"]: row for row in snapshot["materials"]}
        records = {}
        states = None
        for task in snapshot.get("supplementTasks", []):
            affected = document_ids.intersection(task["affectedDocuments"])
            if not affected:
                continue
            attached = [materials[key] for key in task["attachments"]]
            if not attached or any(row.get("evidenceScope") == "exclude" or row.get("status") not in ("ready", "error")
                                   or not any(region.get("text", "").strip() for region in row.get("regions", []))
                                   for row in attached):
                raise RequestError("补证材料尚待取得、解析或纳入范围，请完成后再导出。")
            for key in affected:
                if not supplement_checked(snapshot, task, key):
                    raise RequestError("补证材料尚待定向重核，请完成后再导出。")
                checked = task["checked"][key]
                run_id = checked["runId"]
                if states is None:
                    states = self.publication_states(snapshot["id"])
                if run_id not in records:
                    records[run_id] = self.read(snapshot["id"], run_id)
                record = records[run_id]
                selection = (record.get("reuse") or {}).get("claimSelection")
                if (record["document_id"] != key or record["revision"] > revision
                        or record["status"] != "COMPLETE" or not self.published(record, states)
                        or not set(task["attachments"]).issubset(record["materials"].keys() | self.checked_filing_materials(record, task))
                        or (selection and selection.get("supplement_bindings", {}).get(task["id"]) != checked["binding"])):
                    raise RequestError("补证重核回执与文书或材料不符，请重新核验后导出。")

    def publish_word(self, request, downloads):
        """将最后一次案卷和审阅核对与文件发布放在同一工作区锁内。"""
        name = request["name"]
        stem = name.removesuffix(".docx")
        if (name == stem or not stem or len(stem.encode("utf8")) >= 160
                or stem.startswith(".") or stem.endswith((" ", "."))
                or re.search(r'[\\/:*?"<>|\x00-\x1f\x7f-\x9f]', stem)):
            raise RequestError("无效的 Word 文件名。")
        if not re.fullmatch(r"word-[0-9]+\.bin", request["file"]):
            raise RequestError("导出暂存文件无效。")
        data = read_file(self.workspace.staging / request["file"], MAX_FILE)
        validate_export(data)
        guard = request["guard"]
        case_id, revision, reviews = guard["caseId"], guard["revision"], guard["reviews"]
        if not is_id(case_id) or type(revision) is not int or not isinstance(reviews, dict):
            raise RequestError("导出核对信息无效。")
        with self.workspace.lock():
            current = self.workspace.latest(case_id)
            if not current or current["revision"] != revision:
                raise RequestError("案卷在导出期间已更新，请重新确认后导出。")
            snapshot = current["snapshot"]
            receipts = snapshot.get("harnessReceipts", {})
            required = {}
            checked_files = set()
            for doc in snapshot["documents"]:
                context = doc.get("reviewContext") or {}
                if (context.get("confirmed") is True and
                        (context.get("caseDetails") or {}).get("documentPurpose") in ("historical", "opponent")):
                    continue
                receipt = receipts.get(doc["id"]) or {}
                run_id = receipt.get("historyRunId")
                if run_id:
                    if run_id in required:
                        raise RequestError("核验历史与文书对应关系无效。")
                    required[run_id] = doc["id"]
                else:
                    # 旧案卷可能仅有工作稿指纹，尚未写入独立的复核历史。
                    file = doc.get("workingFile") or doc.get("file") or {}
                    if (not is_digest(file.get("hash")) or (receipt.get("document") or {}).get("sha256") != file["hash"]
                            or receipt.get("claimReview") or receipt.get("recheck") is not None
                            or doc.get("phase") == "awaiting"):
                        raise RequestError("导出核验范围已变化，请重新确认。")
                    self.verify_review_files(file["hash"], snapshot["materials"], checked_files)
            if not snapshot["documents"] or required.keys() != reviews.keys():
                raise RequestError("导出核验范围已变化，请重新确认。")
            self.require_supplements_complete(snapshot, set(required.values()), revision)
            for run_id, doc_id in required.items():
                history = self.read(case_id, run_id)
                rows = self.decisions(case_id, run_id)
                if (history["document_id"] != doc_id or rows != reviews[run_id]
                        or self.decision_conflicts(rows)):
                    raise RequestError("导出期间复核记录已变化或存在冲突，请重新确认。")
                document, receipt = self.current_review(history, snapshot, require_projection=True, checked_files=checked_files)
                if document.get("phase") == "awaiting":
                    raise RequestError("当前文书仍待核验。")
                self.require_export_approval(history, receipt, rows)
            for index in range(100):
                path = downloads / (name if not index else f"{stem} ({index}).docx")
                try:
                    publish(path, data)
                except FileExistsError:
                    continue
                return str(path)
        raise RequestError("下载目录下的同名文件过多，请先整理目录。")

    def decisions(self, case_id, run_id):
        try:
            folder = directory(self.folder(case_id) / f"{run_id}.decisions")
        except FileNotFoundError:
            return []
        rows = []
        for path in sorted(folder.glob("*.json")):
            if not is_id(path.stem):
                continue
            try:
                value = read_object(read_file(path, 16 * 1024))
                if (value.get("decision_id") != path.stem or value.get("run_id") != run_id
                        or not all(isinstance(value.get(key), str) and value[key].strip()
                                   for key in ("checkId", "decision", "reviewer", "created_at"))
                        or value.get("decision_sha256") != digest(
                            {key: row for key, row in value.items() if key != "decision_sha256"})):
                    raise ValueError
            except (OSError, ValueError, RecursionError) as error:
                raise RequestError("人工复核记录损坏。") from error
            rows.append(value)
        return sorted(rows, key=lambda row: (row["created_at"], row["decision_id"]))

    @staticmethod
    def decision_conflicts(rows):
        """保留每位复核人的最新意见。自报姓名用于识别冲突，不能证明签署身份。"""
        latest = {}
        for row in rows:
            key = (row.get("targetType", "CHECK"), row["checkId"])
            reviewer = row["reviewer"].strip().casefold()
            latest.setdefault(key, {})[reviewer] = row
        conflicts = []
        for (target, check_id), reviewers in latest.items():
            opinions = {(row["decision"], digest(row.get("value"))) for row in reviewers.values()}
            if len(opinions) > 1:
                conflicts.append({"targetType": target, "checkId": check_id,
                                  "decisionIds": [row["decision_id"] for row in reviewers.values()]})
        return conflicts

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
            if not self.published(previous, self.publication_states(case_id)):
                return []
            current = self.read(case_id, run_id)
            old = previous["receipt"]
            new = current["receipt"]
            if previous["document_id"] != document_id or current["document_id"] != document_id or old.get("claim_review") != cached.get("claimReview"):
                return []
            prior_rows = self.decisions(case_id, source_id)
            current_rows = self.decisions(case_id, run_id)
            conflicts = {row["checkId"] for row in self.decision_conflicts(prior_rows) + self.decision_conflicts(current_rows)
                         if row["targetType"] == "CLAIM"}
            prior_decisions = {row["checkId"]: row for row in prior_rows if row.get("targetType") == "CLAIM"
                               and row["checkId"] not in conflicts}
            current_decisions = {row["checkId"]: row for row in current_rows if row.get("targetType") == "CLAIM"}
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
            prior_row = old_rows.get(cid, {})
            rebinding = (scope.get("supplement_task_ids") and fragment
                         and previous.get("dependencies", {}).get("fragments", {}).get(fragment, {}).get("payment_source")
                         and previous["dependencies"]["fragments"][fragment] == current.get("dependencies", {}).get("fragments", {}).get(fragment)
                         and {**prior_row, "binding": row.get("binding")} == row)
            if (cid in affected or row.get("status") != "SUPPORTED" or not (prior_row == row or rebinding) or not fragment
                    or reuse.get("reasons", {}).get(fragment) != "CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH"
                    or not decision or decision.get("decision") != "CONFIRMED" or decision.get("claimBinding") != prior_row.get("binding")
                    or cache.get("decisionId") != decision.get("decision_id") or cache.get("runId") != source_id
                    or cache.get("claimBinding") != prior_row.get("binding") or cache.get("decision") != "CONFIRMED"):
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
                or target not in ("CHECK", "CLAIM", "FIELD") or not isinstance(decision["checkId"], str)
                or target == "CHECK" and (decision["checkId"] not in checks or "claimBinding" in decision)
                or decision["decision"] not in (("NOT_APPLICABLE", "NEEDS_REVIEW") if target == "FIELD" else ("CONFIRMED", "CORRECTED", "NEEDS_REVIEW"))
                or any(not isinstance(decision[key], str) or not decision[key].strip() or len(decision[key]) > limit
                       for key, limit in (("reviewer", 160), ("reason", 2000))) or len(encode(decision)) > 8192):
            raise RequestError("人工复核记录无效。")
        current = self.workspace.latest(case_id)["snapshot"]
        document, _ = self.current_review(record, current, require_projection=target != "CHECK")
        if target in ("CLAIM", "FIELD"):
            review = record["receipt"].get("claim_review", {})
            if target == "FIELD":
                matches = [row for row in review.get("diagnostics", []) if row.get("kind") == "MISSING_FIELD"
                           and row.get("field_id") == decision["checkId"] and row.get("field")]
                if (not record["receipt"]["summary"]["complete"] or record["receipt"].get("coverage", {}).get("status") != "COMPLETE"
                        or "claimBinding" in decision or not decision["checkId"]):
                    raise RequestError("当前回执缺少完整原文覆盖，不能确认缺项适用性。")
            else:
                matches = [row for row in review.get("checks", []) if row["check_id"] == decision["checkId"]]
            ledger = document.get("claimEdits")
            binding = record["receipt"].get("claim_review", {}).get("binding", {})
            if (len(matches) != 1 or target == "CLAIM" and (not is_digest(decision.get("claimBinding")) or matches[0].get("binding") != decision["claimBinding"])
                    or ledger and (binding.get("edit_revision") != ledger["revision"] or binding.get("edit_digest") != ledger["digest"])
                    or decision["decision"] == "CONFIRMED" and matches[0]["status"] != "SUPPORTED"):
                raise RequestError("主张、案卷或本轮核验依据已变化，或该主张仍存在待核风险。")
        elif target == "CHECK":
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
