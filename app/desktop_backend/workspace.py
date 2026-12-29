import json
import os
import shutil
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Lock

from .files import MAX_FILE, MAX_MESSAGE, STAGED, RequestError, directory, encode, is_digest, is_id, publish, read_file, read_object, sync_directory


@contextmanager
def exclusive_lock(path, *, blocking=True):
    if path.is_symlink() or path.is_junction():
        raise ValueError("invalid workspace lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "r+b", buffering=0) as stream:
        try:
            if os.name == "nt":
                from msvcrt import LK_LOCK, LK_NBLCK, locking

                locking(stream.fileno(), LK_LOCK if blocking else LK_NBLCK, 1)
            else:
                from fcntl import LOCK_EX, LOCK_NB, flock

                flock(stream.fileno(), LOCK_EX if blocking else LOCK_EX | LOCK_NB)
        except OSError as error:
            if blocking:
                raise
            raise RequestError("同一案卷已有任务正在运行，请等待结束后再提交。") from error
        yield


def version_of(name):
    stem, suffix = os.path.splitext(name)
    if suffix == ".json" and stem.isascii() and stem.isdecimal() and len(stem) <= 19 and not stem.startswith("0"):
        return int(stem)
    return 0


def references(snapshot):
    for material in snapshot["materials"]:
        if material.get("file") is not None:
            yield material["file"]["hash"]
    for document in snapshot["documents"]:
        for name in ("file", "workingFile"):
            if document.get(name) is not None:
                yield document[name]["hash"]


class Workspace:
    def __init__(self, root, staging):
        root = Path(root)
        root.parent.mkdir(parents=True, exist_ok=True)
        self.root = directory(root, create=True)
        self.staging = directory(Path(staging))
        self._workspace_lock = Lock()
        for name in ("cases", "blobs", "trash", "deleted"):
            directory(root / name, create=True)

    @contextmanager
    def lock(self):
        # Windows 的阻塞文件锁按秒重试。同一实例的线程先在进程内等待，
        # 取得文件锁后才进入临界区，其他进程仍通过同一文件互斥。
        with self._workspace_lock, exclusive_lock(self.root / ".workspace-lock"):
            yield

    def task_lock(self, case_id):
        if not is_id(case_id):
            raise RequestError("案卷标识无效。")
        # 独立于可归档的案卷目录，进程异常退出时由操作系统释放。
        return exclusive_lock(self.root / (".task-" + case_id.lower() + ".lock"), blocking=False)

    def cases(self, folder="cases"):
        return sorted(path.name for path in directory(self.root / folder).iterdir()
                      if is_id(path.name) and stat.S_ISDIR(path.lstat().st_mode) and not path.is_junction())

    @staticmethod
    def versions(folder):
        return sorted(version_of(file.name) for file in directory(folder).iterdir()
                      if version_of(file.name) and stat.S_ISREG(file.lstat().st_mode))

    def read_version(self, folder, revision):
        value = read_object(read_file(folder / f"{revision}.json", MAX_MESSAGE))
        snapshot = value.get("snapshot")
        if (type(value.get("revision")) is not int or value["revision"] != revision
                or not isinstance(snapshot, dict) or snapshot.get("id") != folder.name
                or type(snapshot.get("schemaVersion")) is not int or snapshot["schemaVersion"] != 1
                or not isinstance(snapshot.get("name"), str) or not snapshot["name"].strip()
                or not isinstance(snapshot.get("materials"), list) or not isinstance(snapshot.get("documents"), list)
                or value.get("digest") != sha256(encode(snapshot)).hexdigest()):
            raise RequestError("案卷快照损坏或版本不符，请核对原始文件。")
        return value

    def latest(self, case_id):
        self.validate_id(case_id)
        folder = self.root / "cases" / case_id
        try:
            versions = self.versions(folder)
        except FileNotFoundError:
            return None
        return self.read_version(folder, versions[-1]) if versions else None

    @staticmethod
    def validate_id(case_id):
        if not is_id(case_id):
            raise ValueError("invalid case ID")

    def blob(self, digest):
        if not is_digest(digest):
            raise ValueError("invalid blob digest")
        data = read_file(directory(self.root / "blobs") / digest, MAX_FILE)
        if sha256(data).hexdigest() != digest:
            raise ValueError("invalid blob content")
        return data

    def require_live(self, case_id):
        self.validate_id(case_id)
        for folder in ("trash", "deleted"):
            if os.path.lexists(directory(self.root / folder) / case_id):
                raise RequestError("VERSION_CONFLICT")

    def store_blob(self, name, case_id):
        data = read_file(self.staging / name, MAX_FILE)
        if not data:
            raise RequestError("原件为空，请重新选择文件。")
        digest = sha256(data).hexdigest()
        if case_id:
            self.require_live(case_id)
            case = directory(self.root / "cases" / case_id, create=True)
            try:
                publish(directory(case / "files", create=True) / digest, b"")
            except FileExistsError:
                pass
        try:
            publish(self.root / "blobs" / digest, data)
        except FileExistsError:
            self.blob(digest)
        return digest

    def validate_snapshot(self, case_id, snapshot, *, existing=()):
        if (type(snapshot.get("schemaVersion")) is not int or snapshot["schemaVersion"] != 1
                or snapshot.get("id") != case_id or not isinstance(snapshot.get("name"), str)
                or not snapshot["name"].strip() or not isinstance(snapshot.get("materials"), list)
                or not isinstance(snapshot.get("documents"), list)):
            raise ValueError("invalid snapshot")
        for digest in set(references(snapshot)):
            if not is_digest(digest) or not stat.S_ISREG((directory(self.root / "blobs") / digest).lstat().st_mode):
                raise ValueError("missing workspace file")
            # 新绑定的原件必须与摘要一致，普通复核保存无需反复读取整卷原件。
            if digest not in existing and not self.blob(digest):
                raise RequestError("原件为空，请重新选择文件。")
        material_ids = set()
        for material in snapshot["materials"]:
            identity = material.get("id")
            # 旧版仅保存文件引用的材料允许缺省 id，但不能作为补证目标。
            if "id" in material or not material.get("file"):
                if not is_id(identity) or identity in material_ids:
                    raise ValueError("invalid or duplicate material")
                material_ids.add(identity)
            revision = material.get("parseRevision", 0)
            if type(revision) is not int or revision < 0:
                raise ValueError("invalid parse revision")
            if material.get("evidenceScope", "auto") not in ("auto", "include", "exclude"):
                raise ValueError("invalid evidence scope")
            if material.get("evidenceScopeMatch") is not None and not is_digest(material["evidenceScopeMatch"]):
                raise ValueError("invalid evidence scope match")
            pages = material.get("evidenceExcludedPages", [])
            if (not isinstance(pages, list) or len(pages) > 500
                    or any(type(page) is not int or not 1 <= page <= 500 for page in pages)
                    or len(set(pages)) != len(pages)):
                raise ValueError("invalid evidence excluded pages")
        documents = snapshot["documents"]
        if len({document["id"] for document in documents}) != len(documents):
            raise ValueError("duplicate document")
        tasks = snapshot.get('supplementTasks', [])
        document_ids = {row['id'] for row in documents}
        if not isinstance(tasks, list) or any(not isinstance(task, dict) or not is_id(task.get('id')) for task in tasks):
            raise ValueError('invalid supplement tasks')
        if len({task['id'] for task in tasks}) != len(tasks):
            raise ValueError('duplicate supplement task')
        for task in tasks:
            attachments, affected = task.get('attachments'), task.get('affectedDocuments')
            if (task.get('documentId') not in document_ids or not isinstance(attachments, list)
                    or any(not is_id(key) or key not in material_ids for key in attachments)
                    or not isinstance(affected, list) or any(not is_id(key) or key not in document_ids for key in affected)
                    or task['documentId'] not in affected or not isinstance(task.get('requirement'), str)
                    or not task['requirement'].strip() or not isinstance(task.get('anchors'), list)
                    or not isinstance(task.get('history'), list) or not isinstance(task.get('checked'), dict)
                    or any(key not in affected or not isinstance(value, dict) or not isinstance(value.get('binding'), list)
                           for key, value in task.get('checked', {}).items())):
                raise ValueError('invalid supplement task binding')
        for document in documents:
            if not is_id(document["id"]) or not isinstance(document.get("items"), list):
                raise ValueError("invalid document")
            context = document.get("reviewContext")
            if isinstance(context, dict) and "claimConfirmationPending" in context:
                if (type(context["claimConfirmationPending"]) is not bool
                        or context["claimConfirmationPending"] and context.get("confirmed") is not True):
                    raise ValueError("invalid claim confirmation state")
                ledger = document.get("claimEdits") or {}
                if "claimEditApprovalRevision" in context and (type(context["claimEditApprovalRevision"]) is not int
                        or not isinstance(ledger, dict) or type(ledger.get("revision",0)) is not int
                        or not 0 <= context["claimEditApprovalRevision"] <= ledger.get("revision", 0)):
                    raise ValueError("invalid claim edit approval revision")
                if "claimApproval" in context and (not isinstance(context["claimApproval"], dict) or any(
                        not is_id(cid) or not isinstance(value, dict) or not is_digest(value.get("binding"))
                        or value.get("decision") not in {"approved", "deferred", "confirmed"}
                        for cid, value in context["claimApproval"].items())):
                    raise ValueError("invalid claim approval binding")
                if "originalApproval" in context and (not isinstance(context["originalApproval"], dict) or any(
                        not isinstance(cid, str) or not 0 < len(cid) <= 160 or not isinstance(value, dict) or not isinstance(value.get("binding"), str)
                        or value.get("decision") not in {"approved", "deferred"}
                        for cid, value in context["originalApproval"].items())):
                    raise ValueError("invalid original approval binding")
            titles = document.get("claimTitles")
            if titles is not None and (not isinstance(titles, dict) or any(not is_id(cid) or not isinstance(value, dict)
                    or not is_digest(value.get("binding")) or not isinstance(value.get("title"), str)
                    or not 0 < len(value["title"].strip()) <= 160 for cid, value in titles.items())):
                raise ValueError("invalid claim title binding")
            limit = document.get("nextReviewNumber")
            if limit is None:
                continue
            used = set()
            for item in document["items"]:
                number = item.get("reviewNumber", 0)
                if number == 0 and not item.get("inserted") and item.get("kind") in ("omission", "coverage"):
                    continue
                if type(number) is not int or not 1 <= number < limit or number in used:
                    raise ValueError("invalid review number")
                used.add(number)

    def save(self, case_id, revision, snapshot, current, *, claim_edit=False):
        self.require_live(case_id)
        digest = sha256(encode(snapshot)).hexdigest()
        expected = current["revision"] if current else 0
        if current and revision == expected - 1 and (current.get("digest") == digest or current["snapshot"] == snapshot):
            return expected
        if revision != expected:
            raise RequestError("VERSION_CONFLICT")
        existing = set(references(current["snapshot"])) if current else set()
        self.validate_snapshot(case_id, snapshot, existing=existing)
        cap = snapshot.get("maxPoints")
        prior_cap = current["snapshot"].get("maxPoints") if current else None
        if cap is not None and (type(cap) is not int or not 0 <= cap <= 2**31):
            raise RequestError("案卷积分上限无效。")
        if prior_cap is not None and prior_cap != cap:
            raise RequestError("案卷积分上限已设定，不能修改或删除。")
        if cap is not None and prior_cap is None:
            # 仅在首次设置时检查历史。调用方已持有工作区锁，非阻塞获取同案锁。
            from .task_audit import TaskAudit, _DB
            from .task_cost import account_identity, validate_budget
            with self.task_lock(case_id):
                path = self.root / "cases" / case_id / _DB
                if path.is_file():
                    audit = TaskAudit(path, "budget-check", "candidate")
                    with audit.connect() as db:
                        validate_budget(db, cap, account_identity())
        previous_docs = {row["id"]: row for row in (current or {}).get("snapshot", {}).get("documents", [])}
        if not claim_edit and any(row.get("claimEdits") and key not in {doc["id"] for doc in snapshot["documents"]}
                                  for key, row in previous_docs.items()):
            raise RequestError("含人工编辑审计的文书不能通过普通快照移除。")
        for document in snapshot["documents"]:
            prior = previous_docs.get(document["id"], {}).get("claimEdits")
            ledger = document.get("claimEdits")
            if prior != ledger and not claim_edit:
                raise RequestError("主张编辑记录只能通过已校验的编辑提交保存。")
            if ledger:
                from document_review.claim_edits import validate_ledger
                validate_ledger(ledger)
        name = snapshot["name"].strip()
        if not snapshot.get("sample"):
            if not name:
                raise ValueError("empty case name")
            previous = current["snapshot"] if current else {}
            if previous.get("sample") or name != previous.get("name", "").strip():
                for other_id in self.cases():
                    other = self.latest(other_id) if other_id != case_id else None
                    if other and not other["snapshot"].get("sample") and other["snapshot"]["name"].strip() == name:
                        raise RequestError("DUPLICATE_CASE_NAME")
        data = encode({"revision": expected + 1, "digest": digest, "snapshot": snapshot})
        if len(data) >= MAX_MESSAGE - 256:
            raise ValueError("oversized workspace snapshot")
        try:
            publish(directory(self.root / "cases" / case_id, create=True) / f"{expected + 1}.json", data)
        except FileExistsError:
            raise RequestError("VERSION_CONFLICT") from None
        return expected + 1

    def owned_blobs(self, folder):
        values = set()
        try:
            for entry in directory(folder / "files").iterdir():
                if is_digest(entry.name) and stat.S_ISREG(entry.lstat().st_mode):
                    values.add(entry.name)
        except FileNotFoundError:
            pass
        for revision in self.versions(folder):
            values.update(digest for digest in references(self.read_version(folder, revision)["snapshot"]) if is_digest(digest))
        return values

    def removable_blobs(self, folder, excluded=None):
        unused = self.owned_blobs(folder)
        for other in self.cases():
            if not unused:
                break
            if other != excluded:
                unused.difference_update(self.owned_blobs(self.root / "cases" / other))
        return unused

    def remove_ocr_cache(self, unused):
        """只清理当前工作区已无引用的原件，包括中断时仅写入的请求回执。"""
        # macOS 的临时目录可经 /var 指向 /private/var。先验证工作区自身，
        # 仅规范化这一级，缓存目录及其子目录仍须逐层拒绝链接和联接点。
        root = directory(self.root).resolve(strict=True) / "ocr-v3-cache"
        if not unused or not os.path.lexists(root):
            return
        for prefix in directory(root).iterdir():
            if len(prefix.name) != 2 or not is_digest(prefix.name + "0" * 62):
                continue
            for folder in directory(prefix).iterdir():
                if not is_digest(folder.name) or not folder.name.startswith(prefix.name):
                    continue
                folder = directory(folder)
                entry = folder / "entry.json"
                requests = folder / "requests"
                sources = set()
                if os.path.lexists(entry):
                    profile = json.loads(read_file(entry, 256 * 1024**2))["payload"]["profile"]
                    canonical = json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    if sha256(canonical.encode()).hexdigest() != folder.name:
                        raise ValueError("OCR 缓存身份不符。")
                    sources.add(profile["source_sha256"])
                if os.path.lexists(requests):
                    for receipt in directory(requests).glob("*.json"):
                        sources.add(json.loads(read_file(receipt, MAX_MESSAGE))["source_sha256"])
                if sources and sources <= unused:
                    if (folder.resolve() != folder or not folder.is_relative_to(root)
                            or any(path.is_symlink() or path.is_junction() for path in folder.rglob("*"))):
                        raise ValueError("OCR 缓存路径无效。")
                    shutil.rmtree(folder)
            if not any(prefix.iterdir()):
                prefix.rmdir()

    def purge(self, case_id, unused=None):
        trash = self.root / "trash" / case_id
        if not os.path.lexists(trash):
            return
        directory(trash)
        marker = self.root / "deleted" / case_id
        if not os.path.lexists(marker):
            if unused is None:
                unused = self.removable_blobs(trash)
            self.remove_ocr_cache(unused)
            for digest in unused:
                (directory(self.root / "blobs") / digest).unlink(missing_ok=True)
            sync_directory(self.root / "blobs")
            publish(marker, b"")
        shutil.rmtree(trash)
        sync_directory(trash.parent)

    def delete(self, case_id, revision, current):
        unused = None
        if current:
            if revision != current["revision"]:
                raise RequestError("VERSION_CONFLICT")
            if current["snapshot"].get("sample"):
                raise ValueError("sample case")
            old = directory(self.root / "cases" / case_id)
            unused = self.removable_blobs(old, excluded=case_id)
            old.rename(directory(self.root / "trash") / case_id)
            sync_directory(old.parent)
            sync_directory(self.root / "trash")
        self.purge(case_id, unused)
        return True

    def approval_draft(self, case_id, current, request):
        document_id = request.get("documentId")
        if not is_id(document_id) or not current:
            raise RequestError("当前主张批准文书不存在。")
        document = next((row for row in current["snapshot"]["documents"] if row["id"] == document_id), None)
        context = (document or {}).get("reviewContext") or {}
        if context.get("confirmed") is not True or context.get("claimConfirmationPending") is not True:
            raise RequestError("当前文书没有待保存的主张批准。")
        working_file = document.get("workingFile") or document.get("file") or {}
        expected = [case_id, document_id, working_file.get("hash"), context.get("sourceKey"), context.get("confirmedAt") or context]

        def matches(draft):
            try:
                identity = json.loads(draft["identity"])
                return isinstance(identity, list) and len(identity) == 6 and identity[:5] == expected
            except (KeyError, ValueError, TypeError):
                return False

        case = directory(self.root / "cases" / case_id)
        path = directory(case / "approval-drafts", create=True) / f"{document_id}.json"
        if request["op"] == "loadClaimApprovalDraft":
            try:
                draft = json.loads(read_file(path, MAX_MESSAGE))
            except FileNotFoundError:
                return None
            return draft if matches(draft) else None
        draft = request.get("draft")
        if not matches(draft) or not isinstance(draft.get("entries"), dict) or any(
                not isinstance(key, str) or not 0 < len(key) <= 160 or not isinstance(entry, dict) or not isinstance(entry.get("binding"), str)
                or entry.get("decision") not in {"approved", "deferred", "editing"} or not isinstance(entry.get("choice"), dict)
                for key, entry in draft["entries"].items()):
            raise RequestError("主张批准记录与当前方案不一致。")
        from document_review.review import publish_receipt

        publish_receipt(path, draft, replace_existing=True)
        return True

    def handle(self, request):
        op, case_id = request["op"], request.get("caseId", "")
        if op in {"getCaseBudget", "extendCaseBudget"}:
            from .task_audit import TaskAudit, _DB
            from .task_cost import case_budget

            with self.task_lock(case_id), self.lock():
                current = self.latest(case_id)
                if not current or type(request.get("revision")) is not int or current["revision"] != request["revision"]:
                    raise RequestError("VERSION_CONFLICT")
                path = self.root / "cases" / case_id / _DB
                if not path.is_file():
                    raise RequestError("案卷尚无积分审计记录。")
                audit = TaskAudit(path, "budget", "candidate")
                with audit.connect() as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    audit.initialize(db)
                    return case_budget(db, current["snapshot"].get("maxPoints"), current["revision"], request)
        if op == "loadWorkspaceCase":
            return self.latest(case_id)
        if op in ("storeWorkspaceBlob", "stageWorkspaceBlob"):
            name = request["file"]
            if not STAGED.fullmatch(name) or not name.endswith(".bin"):
                raise ValueError("invalid staging file")
            if op == "stageWorkspaceBlob":
                publish(self.staging / name, self.blob(request["hash"]))
                return True
            with self.lock():
                return self.store_blob(name, case_id)
        if op == "deleteWorkspaceCase":
            with self.task_lock(case_id), self.lock():
                revision = request.get("revision")
                if type(revision) is not int or revision < 1:
                    raise RequestError("VERSION_CONFLICT")
                return self.delete(case_id, revision, self.latest(case_id))
        with self.lock():
            if op == "listWorkspaceCases":
                for pending in self.cases("trash"):
                    try:
                        self.purge(pending)
                    except (OSError, ValueError):
                        continue
                return self.cases()
            revision, current = request.get("revision", 0), self.latest(case_id)
            if type(revision) is not int or revision < 0:
                raise ValueError("invalid revision")
            if op == "saveDocumentProjection":
                return self.save(case_id, revision, request["snapshot"], current)
            if op in {"loadClaimApprovalDraft", "saveClaimApprovalDraft"}:
                return self.approval_draft(case_id, current, request)
        raise ValueError("invalid workspace operation")
