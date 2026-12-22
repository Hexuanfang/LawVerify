import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from desktop_backend import preparation
from desktop_backend.files import RequestError
from desktop_backend.review import ReviewProgress, Reviews
from desktop_backend.workspace import Workspace


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        staging = self.root / "staging"
        staging.mkdir()
        self.workspace = Workspace(self.root / "workspace", staging)
        self.case_id = "case-1"
        self.draft = self.blob("draft.docx", b"draft", 1)
        self.material = self.blob("source.docx", b"material", 2)
        self.snapshot = {"id": self.case_id, "name": "case", "schemaVersion": 1,
                         "documents": [{"id": "draft", "file": self.draft, "items": []}],
                         "materials": [{"id": "material", "file": self.material, "parseRevision": 1}]}
        self.revision = self.save(0)
        self.reviews = Reviews(self.workspace)
        self.addCleanup(self.reviews.close)
        self.enterContext(patch("desktop_backend.preparation.recipe", return_value="recipe"))
        self.enterContext(patch.dict(os.environ, {"LAWVERIFY_EVIDENCE_POLICY_DIR": ""}))
        self.commands = []
        self.reused = []
        self.enterContext(patch("desktop_backend.preparation.python_module", side_effect=self.process))

    def blob(self, name, content, number):
        file = f"input-{number}.bin"
        (self.workspace.staging / file).write_bytes(content)
        return {"name": name, "hash": self.workspace.handle({"op": "storeWorkspaceBlob", "file": file, "caseId": self.case_id})}

    def save(self, revision):
        return self.workspace.handle({"op": "saveDocumentProjection", "caseId": self.case_id,
                                      "revision": revision, "snapshot": self.snapshot})

    def request(self, document=True):
        doc = self.snapshot["documents"][0]
        return {"caseId": self.case_id, "revision": self.revision,
                "review": {"documentId": doc["id"] if document else None,
                           "hash": (doc.get("workingFile") or doc["file"])["hash"] if document else None,
                           "stage": "first_instance", "allowOnline": False}}

    def job(self):
        return {"cancelled": Event(), "step": 0, "progress": ReviewProgress()}

    def process(self, python, cwd, module, command, folder, *args, **kwargs):
        self.commands.append(command)
        work = folder / "review"
        if command == "index":
            from retrieval.doclingrag.provenance import store_provenance, index_scope
            manifest = json.loads((folder / "manifest.json").read_bytes())
            work.mkdir()
            with closing(sqlite3.connect(work / "index.sqlite")) as db, db:
                db.row_factory = sqlite3.Row
                documents = {row["path"]: (row["document_id"], row["document_version"], row["sha256"])
                             for row in manifest["documents"]}
                store_provenance(db, manifest, documents)
                scope = index_scope(db)
            preparation.write_json(work / "build.json", {"files": len(documents), "fragments": 1, "scope": scope})
        elif command == "associate":
            self.reused.append((folder / "reusable-association.json").is_file())
            from hashlib import sha256
            scope = preparation.read_json(work / "build.json")["scope"]
            hash_value = sha256((folder / "document.docx").read_bytes()).hexdigest()
            identity = {"case_id": scope["case_id"], "snapshot_id": scope["snapshot_id"], "document_version": hash_value}
            associated = work / "associated"
            associated.mkdir()
            preparation.write_json(associated / "connections.json", {"scope": scope, "snapshot": identity, "sha256": hash_value, "blocks": []})
            preparation.write_json(associated / "coverage-inventory.json", {"snapshot": identity, "units": []})
            preparation.write_json(associated / "case.snapshot.json", {"snapshot": identity})
            preparation.write_json(associated / "case.catalog.json", {"documents": []})
            preparation.write_json(associated / "review-plan.json", {"snapshot": identity})
            preparation.write_json(associated / "ordinary-selection.json", {"sha256": hash_value, "ids": [], "paragraph_selection": {}})
        else:
            self.fail(command)
        return b""

    def test_index_only_then_document_and_metadata_only_revision_reuses_preparation(self):
        index = self.reviews.prepare(self.request(False), self.job())
        self.assertTrue(index["ready"])
        self.assertEqual(self.commands, ["index"])
        with self.assertRaisesRegex(RequestError, "尚未完成准备"):
            self.reviews.run(self.request(), self.job())
        source_key = preparation.inputs(self.workspace, self.request(), Event())[-1]["sourceKey"]
        self.snapshot["documents"][0]["reviewContext"] = {"sourceKey": source_key, "confirmed": True}
        self.revision = self.save(self.revision)
        result = self.reviews.prepare(self.request(), self.job())
        self.assertTrue(result["ready"])
        self.assertEqual(self.commands, ["index", "associate"])
        self.snapshot["name"] = "renamed"
        self.revision = self.save(self.revision)
        self.assertTrue(preparation.status(self.workspace, self.request(), Event())["ready"])
        self.reviews.close()
        self.reviews = Reviews(self.workspace)
        self.addCleanup(self.reviews.close)
        with TemporaryDirectory(dir=self.workspace.staging) as temp:
            folder = Path(temp)
            manifest, omitted, options = preparation.restore(self.workspace, self.request(), folder, Event())
            self.assertEqual(omitted, [])
            self.assertEqual(options, [])
            self.assertEqual(manifest["snapshot_id"], f"app-{self.revision}")
            for name in ("connections.json", "case.snapshot.json", "review-plan.json", "coverage-inventory.json"):
                row = preparation.read_json(folder / "review" / "associated" / name)
                self.assertEqual(row["snapshot"]["snapshot_id"], f"app-{self.revision}")
        self.assertEqual(self.commands, ["index", "associate"])

    def test_abnormal_association_automatically_restarts_with_same_checkpoint(self):
        from desktop_backend.runtime import AssociationInterrupted

        attempts = []

        def interrupt_once(python, cwd, module, command, folder, *args, **kwargs):
            if command == "associate":
                attempts.append((folder, preparation.read_json(folder / "rerank-cache.json")["path"]))
                if len(attempts) == 1:
                    raise AssociationInterrupted("退出码 1")
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        with patch("desktop_backend.preparation.python_module", side_effect=interrupt_once):
            result = self.reviews.prepare(self.request(), self.job())
        self.assertTrue(result["ready"])
        self.assertEqual(self.commands, ["index", "associate"])
        self.assertEqual(len(attempts), 2)
        self.assertNotEqual(attempts[0][0], attempts[1][0])
        self.assertEqual(attempts[0][1], attempts[1][1])

    def test_abnormal_association_has_bounded_automatic_retries(self):
        from desktop_backend.runtime import AssociationInterrupted

        attempts = []

        def interrupt(python, cwd, module, command, folder, *args, **kwargs):
            if command == "associate":
                attempts.append(command)
                raise AssociationInterrupted("退出码 1")
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        with patch("desktop_backend.preparation.python_module", side_effect=interrupt):
            with self.assertRaisesRegex(RequestError, "自动恢复.*2"):
                self.reviews.prepare(self.request(), self.job())
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.commands, ["index"])
        self.assertFalse(preparation.status(self.workspace, self.request(), Event())["ready"])

    def test_cancelled_association_is_not_restarted(self):
        from desktop_backend.runtime import AssociationInterrupted

        job = self.job()
        attempts = []

        def interrupt_and_cancel(python, cwd, module, command, folder, *args, **kwargs):
            if command == "associate":
                attempts.append(command)
                job["cancelled"].set()
                raise AssociationInterrupted("退出码 1")
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        with patch("desktop_backend.preparation.python_module", side_effect=interrupt_and_cancel):
            with self.assertRaisesRegex(RequestError, "已取消"):
                self.reviews.prepare(self.request(), job)
        self.assertEqual(attempts, ["associate"])

    def test_known_association_error_is_not_restarted(self):
        attempts = []

        def reject(python, cwd, module, command, folder, *args, **kwargs):
            if command == "associate":
                attempts.append(command)
                raise RequestError("明确业务错误")
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        with patch("desktop_backend.preparation.python_module", side_effect=reject):
            with self.assertRaisesRegex(RequestError, "明确业务错误"):
                self.reviews.prepare(self.request(), self.job())
        self.assertEqual(attempts, ["associate"])

    def test_changed_revision_is_not_restarted_after_abnormal_exit(self):
        from desktop_backend.runtime import AssociationInterrupted

        attempts = []

        def interrupt_with_new_revision(python, cwd, module, command, folder, *args, **kwargs):
            if command == "associate":
                attempts.append(command)
                self.snapshot["name"] = "changed during preparation"
                self.revision = self.save(self.revision)
                raise AssociationInterrupted("退出码 1")
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        with patch("desktop_backend.preparation.python_module", side_effect=interrupt_with_new_revision):
            with self.assertRaisesRegex(RequestError, "案卷已更新"):
                self.reviews.prepare(self.request(), self.job())
        self.assertEqual(attempts, ["associate"])

    def test_settings_and_claim_approval_pending_block_restore(self):
        self.reviews.prepare(self.request(), self.job())
        with TemporaryDirectory(dir=self.workspace.staging) as temp:
            with self.assertRaisesRegex(RequestError, "尚待核验设置"):
                preparation.restore(self.workspace, self.request(), Path(temp), Event())
        source_key = preparation.inputs(self.workspace, self.request(), Event())[-1]["sourceKey"]
        self.snapshot["documents"][0]["reviewContext"] = {"sourceKey": source_key, "confirmed": True, "claimConfirmationPending": True}
        self.revision = self.save(self.revision)
        self.reviews.prepare(self.request(), self.job())
        with TemporaryDirectory(dir=self.workspace.staging) as temp:
            with self.assertRaisesRegex(RequestError, "尚待主张确认"):
                preparation.restore(self.workspace, self.request(), Path(temp), Event())
        self.snapshot["documents"][0]["reviewContext"]["claimConfirmationPending"] = False
        self.revision = self.save(self.revision)
        self.reviews.prepare(self.request(), self.job())
        with TemporaryDirectory(dir=self.workspace.staging) as temp:
            preparation.restore(self.workspace, self.request(), Path(temp), Event())

    def test_review_context_affects_document_preparation_and_source_confirmation_expires(self):
        self.reviews.prepare(self.request(), self.job())
        first = preparation.inputs(self.workspace, self.request(), Event())
        document = self.snapshot["documents"][0]
        document["reviewContext"] = {"sourceKey": first[-1]["sourceKey"], "confirmed": True,
                                     "documentType": "答辩状", "eventDate": "2026-01-02"}
        self.revision = self.save(self.revision)
        second = preparation.inputs(self.workspace, self.request(), Event())
        self.assertEqual(first[3], second[3])
        self.assertNotEqual(first[4], second[4])
        self.assertEqual(second[-1]["confirmed"]["eventDate"], "2026-01-02")
        self.assertFalse(preparation.status(self.workspace, self.request(), Event())["ready"])
        self.reviews.prepare(self.request(), self.job())
        self.assertEqual(self.commands, ["index", "associate", "associate"])
        self.assertEqual(self.reused, [False, True])
        self.snapshot["materials"][0]["parseRevision"] = 2
        self.revision = self.save(self.revision)
        changed = preparation.inputs(self.workspace, self.request(), Event())
        self.assertNotEqual(first[3], changed[3])
        self.assertEqual(changed[-1]["confirmed"], {})

    def test_material_and_draft_changes_invalidate_only_dependent_artifacts(self):
        self.reviews.prepare(self.request(), self.job())
        replacement = self.blob("updated.docx", b"updated draft", 3)
        self.snapshot["documents"][0]["workingFile"] = replacement
        self.revision = self.save(self.revision)
        status = preparation.status(self.workspace, self.request(), Event())
        self.assertFalse(status["ready"])
        self.assertTrue(status["indexReady"])
        self.reviews.prepare(self.request(), self.job())
        self.assertEqual(self.commands, ["index", "associate", "associate"])
        self.snapshot["materials"][0]["parseRevision"] = 2
        self.revision = self.save(self.revision)
        self.assertFalse(preparation.status(self.workspace, self.request(), Event())["indexReady"])
        self.reviews.prepare(self.request(), self.job())
        self.assertEqual(self.commands, ["index", "associate", "associate", "index", "associate"])
        self.assertEqual(self.reused, [False, False, False])

    def test_ordinary_association_scope_and_marker_are_cache_dependencies(self):
        _, _, _, index_key, _, policy, _, upstream = preparation.inputs(self.workspace, self.request(), Event())
        review = self.request()["review"]
        original = preparation.ordinary_key(index_key, review, policy, upstream)
        confirmed = {**upstream, "confirmed": {"scope": "full", "modelTransfer": True, "eventDate": "2026-01-02"}}
        self.assertEqual(preparation.ordinary_key(index_key, review, policy, confirmed), original)
        subset = {**confirmed, "confirmed": {**confirmed["confirmed"], "scope": "facts"}}
        self.assertNotEqual(preparation.ordinary_key(index_key, review, policy, subset), original)
        online = {"mode": "online", "model": "qwen3.8-flash", "gateway": "https://example.invalid"}
        self.assertNotEqual(preparation.ordinary_key(index_key, review, online, confirmed), original)
        refused = {**confirmed, "confirmed": {**confirmed["confirmed"], "modelTransfer": False}}
        self.assertEqual(preparation.ordinary_key(index_key, review, online, refused), original)

    def test_claim_reuse_scope_requires_current_index_and_authorization(self):
        review = self.request()["review"]
        upstream = {"confirmed": {"modelTransfer": True}}
        policy = {"mode": "online", "model": "qwen3.8-flash", "gateway": "https://example.invalid"}
        with patch.dict(os.environ, {"LAWVERIFY_CLOUD_TOKEN": "account-one"}):
            original = preparation.claim_reuse_key(self.case_id, review, policy, upstream, "index-one")
            self.assertEqual(original, preparation.claim_reuse_key(self.case_id, review, policy, {"confirmed": {"modelTransfer": True, "checks": {"a": True}}}, "index-one"))
            self.assertNotEqual(original, preparation.claim_reuse_key(self.case_id, review, policy, upstream, "index-two"))
            self.assertNotEqual(original, preparation.claim_reuse_key(self.case_id, review, policy, {"confirmed": {"modelTransfer": False}}, "index-one"))
        with patch.dict(os.environ, {"LAWVERIFY_CLOUD_TOKEN": "account-two"}):
            self.assertNotEqual(original, preparation.claim_reuse_key(self.case_id, review, policy, upstream, "index-one"))

    def test_stale_preparation_cannot_publish_and_case_removal_removes_cache(self):
        def stale(*args, **kwargs):
            result = self.process(*args, **kwargs)
            self.snapshot["name"] = "changed during preparation"
            self.revision = self.save(self.revision)
            return result
        with patch("desktop_backend.preparation.python_module", side_effect=stale):
            with self.assertRaisesRegex(RequestError, "案卷已更新"):
                self.reviews.prepare(self.request(), self.job())
        self.assertFalse(preparation.status(self.workspace, self.request(), Event())["indexReady"])
        self.reviews.prepare(self.request(), self.job())
        self.workspace.handle({"op": "deleteWorkspaceCase", "caseId": self.case_id, "revision": self.revision})
        self.assertFalse((self.workspace.root / "cases" / self.case_id / "prepared").exists())
