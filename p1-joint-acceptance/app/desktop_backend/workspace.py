import json
import os
import shutil
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from .files import MAX_FILE, MAX_MESSAGE, STAGED, RequestError, directory, encode, is_digest, is_id, publish, read_file, sync_directory


@contextmanager
def exclusive_lock(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("invalid workspace lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "r+b", buffering=0) as stream:
        if os.name == "nt":
            from msvcrt import LK_LOCK, locking

            locking(stream.fileno(), LK_LOCK, 1)
        else:
            from fcntl import LOCK_EX, flock

            flock(stream.fileno(), LOCK_EX)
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
        for name in ("cases", "blobs", "trash", "deleted"):
            directory(root / name, create=True)

    def lock(self):
        return exclusive_lock(self.root / ".workspace-lock")

    def cases(self, folder="cases"):
        return sorted(path.name for path in directory(self.root / folder).iterdir()
                      if is_id(path.name) and stat.S_ISDIR(path.lstat().st_mode) and not path.is_junction())

    def versions(self, folder):
        return sorted(version_of(file.name) for file in directory(folder).iterdir()
                      if version_of(file.name) and stat.S_ISREG(file.lstat().st_mode))

    def read_version(self, folder, revision):
        value = json.loads(read_file(folder / f"{revision}.json", MAX_MESSAGE))
        if value.get("revision") != revision or not isinstance(value.get("snapshot"), dict):
            raise ValueError("invalid workspace snapshot")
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

    def validate_snapshot(self, case_id, snapshot):
        if snapshot.get("schemaVersion") != 1 or snapshot.get("id") != case_id or not snapshot.get("name"):
            raise ValueError("invalid snapshot")
        for digest in references(snapshot):
            if not is_digest(digest) or not stat.S_ISREG((directory(self.root / "blobs") / digest).lstat().st_mode):
                raise ValueError("missing workspace file")
        for material in snapshot["materials"]:
            if material.get("evidenceScope", "auto") not in ("auto", "include", "exclude"):
                raise ValueError("invalid evidence scope")
            if material.get("evidenceScopeMatch") is not None and not is_digest(material["evidenceScopeMatch"]):
                raise ValueError("invalid evidence scope match")
            pages = material.get("evidenceExcludedPages", [])
            if not isinstance(pages, list) or len(pages) > 500 or any(type(page) is not int or not 1 <= page <= 500 for page in pages):
                raise ValueError("invalid evidence excluded pages")
        documents = snapshot["documents"]
        if len({document["id"] for document in documents}) != len(documents):
            raise ValueError("duplicate document")
        tasks = snapshot.get('supplementTasks', [])
        document_ids = {row['id'] for row in documents}
        material_ids = {row.get('id') for row in snapshot['materials']}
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
        self.validate_snapshot(case_id, snapshot)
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

    def purge(self, case_id, unused=None):
        trash = self.root / "trash" / case_id
        if not os.path.lexists(trash):
            return
        directory(trash)
        marker = self.root / "deleted" / case_id
        if not os.path.lexists(marker):
            if unused is None:
                unused = self.removable_blobs(trash)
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

    def handle(self, request):
        op, case_id = request["op"], request.get("caseId", "")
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
            if op == "deleteWorkspaceCase":
                return self.delete(case_id, revision, current)
        raise ValueError("invalid workspace operation")
