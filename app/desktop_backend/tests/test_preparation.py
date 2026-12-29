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


class RecipeLocationTests(unittest.TestCase):
    def test_retry_restores_discoveries_only_from_matching_association(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as temp:
            workspace = SimpleNamespace(root=Path(temp))
            folder = workspace.root / "cases" / "case" / "prepared" / "documents" / ("a" * 64)
            (folder / "associated").mkdir(parents=True)
            discoveries = [{"block_id": "b31"}]
            identity = {"document_id": "doc", "document_version": "v", "harness_discoveries": discoveries}
            plan = {"input_identity": identity, "snapshot": {}, "association": {"run_key": "b" * 64}}
            review = {"documentId": "doc", "hash": "v", "retryIncomplete": "run"}
            binding = {"association_run_key": "b" * 64, "document_version": "v", "index_generation": "generation"}
            receipt = {"historyRunId": "run", "claimReview": {"binding": binding}, "snapshot": {}, "scope": {}}
            with patch.object(preparation, "cached", return_value=(folder, {"generation": "generation"})), \
                    patch.object(preparation, "read_json", return_value=plan), \
                    patch("document_review.decomposition.rebind_decomposition", return_value=plan):
                self.assertEqual(preparation.retry_discoveries(workspace, "case", review, receipt), discoveries)
                self.assertIsNone(preparation.retry_discoveries(workspace, "case", {**review, "retryIncomplete": "other"}, receipt))
                self.assertIsNone(preparation.retry_discoveries(workspace, "case", {**review, "documentId": "other"}, receipt))
                binding["association_run_key"] = "c" * 64
                self.assertIsNone(preparation.retry_discoveries(workspace, "case", review, receipt))

    def test_execution_mode_is_bound_for_the_lifetime_of_the_desktop_session(self):
        with patch.dict(os.environ, {"LAWVERIFY_REVIEW_EXECUTION": "compatibility"}):
            compatibility = Reviews(None)
            self.addCleanup(compatibility.close)
            self.assertIsNone(compatibility.model_host)
        with patch.dict(os.environ, {"LAWVERIFY_REVIEW_EXECUTION": "candidate"}):
            current = Reviews(None)
            self.addCleanup(current.close)
            self.assertIsNotNone(current.model_host)
            self.assertIsNone(compatibility.model_host)
        with patch.dict(os.environ, {"LAWVERIFY_REVIEW_EXECUTION": "unknown"}):
            with self.assertRaises(RequestError):
                Reviews(None)

    def test_network_interruption_retains_preparation_checkpoint_for_resume(self):
        errors = [{"reason": "MODEL_CONNECTION_ERROR"}, {"reason": "MODEL_CIRCUIT_OPEN"}]
        plan = {"review": {"repair_history": [{"calls": errors}]}}
        self.assertTrue(preparation.preparation_network_interrupted(plan))
        self.assertFalse(preparation.preparation_network_interrupted({"extraction": {"model_batches": errors[:1]}}))
        errors[0]["reused_unresolved"] = True
        self.assertFalse(preparation.preparation_network_interrupted(plan))

    def test_acceptance_path_does_not_exclude_packaged_source_files(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary) / "tests" / "LawVerify-Windows-portable" / "local-evidence-cpu"
            source = root / "document_review" / "claims.py"
            source.parent.mkdir(parents=True)
            source.write_text("version = 1", encoding="utf-8")
            with patch("desktop_backend.preparation.ROOT", root), patch.dict(os.environ, {"LAWVERIFY_MODEL_ROOT": str(root)}):
                preparation.recipe.cache_clear()
                self.addCleanup(preparation.recipe.cache_clear)
                before = preparation.recipe("association")
                source.write_text("version = 2", encoding="utf-8")
                preparation.recipe.cache_clear()
                self.assertNotEqual(before, preparation.recipe("association"))

    def test_skill_rule_upgrade_invalidates_prepared_documents_not_raw_materials(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            skills = root / "harness" / "evidence_harness" / "skills"
            with patch("desktop_backend.preparation.ROOT", root), patch.dict(os.environ, {"LAWVERIFY_MODEL_ROOT": str(root)}):
                self.addCleanup(preparation.recipe.cache_clear)
                for skill, suffix in (("harness-document-coverage", ".py"), ("harness-claim-normalization", ".pyc")):
                    rule = skills / skill / "scripts" / ("rules" + suffix)
                    rule.parent.mkdir(parents=True)
                    rule.write_bytes(b"v1")
                    preparation.recipe.cache_clear()
                    before = preparation.recipe("document")
                    raw = preparation.recipe("raw")
                    rule.write_bytes(b"v2")
                    preparation.recipe.cache_clear()
                    self.assertNotEqual(before, preparation.recipe("document"))
                    self.assertEqual(raw, preparation.recipe("raw"))

    def test_ocr_upgrade_only_invalidates_indexes_that_may_use_it(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            adapter = root / "parsing" / "adapter"
            adapter.mkdir(parents=True)
            ocr = adapter / "document_ocr.pyc"
            word = adapter / "engine.pyc"
            ocr.write_bytes(b"ocr-v1")
            word.write_bytes(b"word-v1")
            backend = root / "desktop_backend"
            backend.mkdir()
            (root / "document_review").mkdir()
            for name in ("desktop", "association", "indexing", "docx"):
                (root / "document_review" / f"{name}.py").touch()
            for name in ("material_scope", "review", "preparation"):
                (backend / f"{name}.py").touch()
            documents = [{"path": "1/statement.DOCX"}, {"path": "2/bank.docx"}]
            only_word = {"documents": documents}
            mixed = {"documents": [*documents, {"path": "3/scan.pdf"}]}
            projected = {"documents": [{"path": "1/page.pdf.original"}]}
            with (patch("desktop_backend.preparation.ROOT", root),
                  patch("desktop_backend.preparation.__file__", str(backend / "preparation.py")),
                  patch.dict(os.environ, {"LAWVERIFY_MODEL_ROOT": str(root)})):
                preparation.recipe.cache_clear()
                self.addCleanup(preparation.recipe.cache_clear)

                def recipes(manifest):
                    include_ocr = preparation.needs_ocr_recipe(manifest)
                    return tuple(preparation.recipe(kind, include_ocr) for kind in ("index", "raw"))

                original = recipes(only_word)
                visual = recipes(mixed)
                self.assertEqual(visual, recipes(projected))
                self.assertNotEqual(original, visual)
                ocr.write_bytes(b"ocr-v2")
                preparation.recipe.cache_clear()
                self.assertEqual(original, recipes(only_word))
                self.assertNotEqual(visual, recipes(mixed))
                visual = recipes(mixed)
                word.write_bytes(b"word-v2")
                preparation.recipe.cache_clear()
                self.assertNotEqual(original, recipes(only_word))
                self.assertNotEqual(visual, recipes(mixed))

    def test_word_projection_upgrade_keeps_prior_visual_recipe_only(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            adapter = root / "parsing" / "adapter"
            adapter.mkdir(parents=True)
            (adapter / "document_ocr.pyc").write_bytes(b"ocr")
            desktop = root / "document_review" / "desktop.pyc"
            desktop.parent.mkdir()
            self.addCleanup(preparation.recipe.cache_clear)
            with patch("desktop_backend.preparation.ROOT", root):
                preparation.recipe.cache_clear()
                previous = preparation.recipe("raw")
                desktop.write_bytes(b"new-word-projection")
                preparation.recipe.cache_clear()
                self.assertNotEqual(preparation.recipe("raw"), previous)
                self.assertEqual(preparation.recipe("visual_raw"), previous)
                (adapter / "document_ocr.pyc").write_bytes(b"new-ocr")
                preparation.recipe.cache_clear()
                self.assertNotEqual(preparation.recipe("visual_raw"), previous)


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

    def test_unresolved_range_count_merges_repeated_diagnostics_without_losing_sources(self):
        from desktop_backend.claim_operations import unresolved_range_count
        ranges = [{"origin": "WORKING_DOCUMENT", "block_id": "b1", "start": left, "end": right, "reason": reason}
                  for left, right, reason in ((0, 10, "A"), (0, 10, "B"), (5, 12, "C"), (12, 15, "D"), (20, 25, "E"))]
        ranges.extend(({"origin": "WORKING_DOCUMENT", "block_id": "b2", "start": 20, "end": 25, "reason": "F"},
                       {"origin": "ATTACHMENT", "attachment_id": "attachment-1", "block_id": "b1", "start": 0, "end": 10, "reason": "G"},
                       {"origin": "ATTACHMENT", "attachment_id": "attachment-2", "block_id": "b1", "start": 0, "end": 10, "reason": "H"}))
        self.assertEqual(unresolved_range_count(ranges), 5)
        self.assertEqual(len(ranges), 8)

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

    def test_local_preparation_overlaps_distinct_cases_and_serializes_same_case(self):
        from threading import Lock

        entered, release = Event(), Event()
        active, overlap = set(), []
        guard = Lock()

        def prepare(workspace, request, job, *, model_host, online_slots):
            self.assertIs(model_host, self.reviews.model_host)
            self.assertIs(online_slots, self.reviews.prepare_slots)
            case_id = request["caseId"]
            with guard:
                self.assertNotIn(case_id, active)
                active.add(case_id)
                overlap.append(len(active))
                if len(active) == 3:
                    entered.set()
            try:
                self.assertTrue(release.wait(5))
            finally:
                with guard:
                    active.remove(case_id)

        with patch("desktop_backend.preparation.prepare", side_effect=prepare):
            tasks = [self.reviews.pool.submit(self.reviews.prepare, {"caseId": case_id}, self.job())
                     for case_id in ("one", "one", "two", "three")]
            try:
                self.assertTrue(entered.wait(5))
                with guard:
                    self.assertEqual(len(active), 3)
            finally:
                release.set()
            for task in tasks:
                task.result(timeout=5)
        self.assertEqual(max(overlap), 3)
        self.assertEqual(len(overlap), 4)

    def test_online_slots_limit_dispatch_and_cancel_waiting_case(self):
        slots = self.reviews.prepare_slots
        cancelled = Event()
        entered = Event()

        def wait_for_slot():
            entered.set()
            with preparation.online_slot(slots, cancelled):
                self.fail("取消的准备不能进入在线阶段")

        with preparation.online_slot(slots, Event()), preparation.online_slot(slots, Event()):
            future = self.reviews.pool.submit(wait_for_slot)
            self.assertTrue(entered.wait(5))
            cancelled.set()
            with self.assertRaisesRegex(RequestError, "已取消"):
                future.result(timeout=5)
            self.assertFalse(slots.acquire(blocking=False))
        with self.assertRaisesRegex(ValueError, "failure"):
            with preparation.online_slot(slots, Event()):
                raise ValueError("failure")
        with preparation.online_slot(slots, Event()), preparation.online_slot(slots, Event()):
            self.assertFalse(slots.acquire(blocking=False))

    def test_online_preparation_reserves_only_potential_external_work(self):
        request = self.request()
        request["review"]["allowOnline"] = True
        slots = self.reviews.prepare_slots
        observed = []

        def process(python, cwd, module, command, folder, *args, **kwargs):
            free = 0
            while slots.acquire(blocking=False):
                free += 1
            for _ in range(free):
                slots.release()
            observed.append((command, free))
            return self.process(python, cwd, module, command, folder, *args, **kwargs)

        policy = {"mode": "online", "model": "qwen3.8-flash", "gateway": "https://example.invalid"}
        with patch("desktop_backend.preparation.policy_identity", return_value=policy), \
                patch("desktop_backend.gateway.gateway_token", return_value="local-fixture"), \
                patch("desktop_backend.preparation.python_module", side_effect=process):
            self.reviews.prepare(request, self.job())
            self.assertEqual(observed, [("index", 2), ("associate", 1)])
            observed.clear()
            self.snapshot["materials"][0]["file"] = self.blob("scan.pdf", b"fixture", 3)
            self.revision = self.save(self.revision)
            index_request = self.request(False)
            index_request["review"]["allowOnline"] = True
            self.reviews.prepare(index_request, self.job())
            self.assertEqual(observed, [("index", 1)])

    def test_material_only_case_has_bound_inventory_and_restores_without_new_build(self):
        from retrieval.doclingrag.index import Evidence, add_evidence, initialize
        request = self.request(False)
        self.snapshot["documents"] = []
        self.snapshot["materials"].append({"id": "excluded", "file": self.draft, "evidenceScope": "exclude"})
        self.revision = self.save(self.revision)
        request["revision"] = self.revision

        def build(*args, **options):
            output = self.process(*args, **options)
            folder = args[4]
            manifest = json.loads((folder / "manifest.json").read_bytes())
            source = manifest["documents"][0]["path"]
            with closing(sqlite3.connect(folder / "review/index.sqlite")) as db, db:
                initialize(db)
                add_evidence(db, [Evidence(source, "第 1 页", (1,), "合成付款凭证"),
                                  Evidence(source, "第 2 页", (2,), "甲公司于2026年1月1日支付交易编号TX-12的货款人民币123元。")])
            return output

        with patch("desktop_backend.preparation.python_module", side_effect=build):
            result = self.reviews.prepare(request, self.job())
        self.assertTrue(result["ready"])
        items = result["materialInventory"]
        self.assertEqual([row["quality"] for row in items], ["indexed", "excluded"])
        self.assertEqual(items[0]["lead"]["text"], "合成付款凭证")
        self.assertEqual(items[0]["paymentFacts"]["count"], 1)
        self.assertEqual(items[0]["paymentFacts"]["examples"][0]["position"], "第 2 页")
        self.assertNotIn("lead", items[1])
        restarted = Workspace(self.workspace.root, self.workspace.staging)
        self.assertEqual(preparation.status(restarted, request, Event())["materialInventory"], items)
        self.assertEqual(self.commands, ["index"])
        index = next(self.workspace.root.rglob("index.sqlite"))
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("UPDATE index_documents SET sha256=?", ("a" * 64,))
        with self.assertRaises(RequestError):
            preparation.status(restarted, request, Event())

    def test_index_only_then_document_and_metadata_only_revision_reuses_preparation(self):
        from desktop_backend.review import review_inputs, stage_review

        def check_stage(*args, **kwargs):
            before = validate.call_count
            result = stage_review(*args, **kwargs)
            self.assertEqual(validate.call_count, before)
            return result

        with (patch("desktop_backend.review.review_inputs", wraps=review_inputs) as validate,
              patch("desktop_backend.review.stage_review", side_effect=check_stage) as stage):
            index = self.reviews.prepare(self.request(False), self.job())
        stage.assert_called_once()
        # 首次输入与发布后的状态校验各执行一次。
        self.assertEqual(validate.call_count, 2)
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
        self.assertEqual(preparation.ordinary_key(index_key, review, online, upstream), original)
        self.assertNotEqual(preparation.ordinary_key(index_key, review, online, confirmed), original)
        refused = {**confirmed, "confirmed": {**confirmed["confirmed"], "modelTransfer": False}}
        self.assertEqual(preparation.ordinary_key(index_key, review, online, refused), original)

    def test_runtime_rebuild_preserves_confirmed_plan_for_unchanged_case_inputs(self):
        from document_review.upstream import CASE_FIELDS

        original = preparation.inputs(self.workspace, self.request(), Event())
        legacy = preparation.digest({"document": self.draft["hash"], "index": original[3],
                                     "procedureSources": original[-1]["procedureSources"],
                                     "case": {key: self.snapshot.get(key) for key in CASE_FIELDS}, "document_type": None})
        self.snapshot["documents"][0]["reviewContext"] = {"sourceKey": legacy, "confirmed": True, "claimConfirmationPending": True}
        self.revision = self.save(self.revision)
        with patch("desktop_backend.preparation.recipe", return_value="rebuilt"):
            rebuilt = preparation.inputs(self.workspace, self.request(), Event())
            self.assertNotEqual(rebuilt[3], original[3])
            self.assertEqual(rebuilt[-1]["sourceKey"], legacy)
            self.assertTrue(rebuilt[-1]["confirmed"]["claimConfirmationPending"])
            self.snapshot["materials"][0]["parseRevision"] = 2
            self.revision = self.save(self.revision)
            changed = preparation.inputs(self.workspace, self.request(), Event())
            self.assertNotEqual(changed[-1]["sourceKey"], legacy)
            self.assertFalse(changed[-1]["confirmed"])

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

    def test_interrupted_cache_swap_restores_previous_ready_index(self):
        request, cancelled = self.request(), Event()
        source = Path(self.enterContext(TemporaryDirectory()))
        (source / "build.json").write_text("{}", encoding="utf8")
        (source / "index.sqlite").write_bytes(b"prior")
        args = (self.workspace, request, cancelled, "indexes", "a" * 64, source, ["build.json", "index.sqlite"])
        target, _ = preparation.publish_cache(*args, {"generation": "prior"})
        (source / "index.sqlite").write_bytes(b"new")
        rename = Path.rename

        def interrupt(path, destination):
            if path.name == "ready":
                raise OSError("interrupted")
            return rename(path, destination)

        with patch.object(Path, "rename", interrupt):
            with self.assertRaises(OSError):
                preparation.publish_cache(*args, {"generation": "new"}, replace=True)
        self.assertEqual((target / "index.sqlite").read_bytes(), b"prior")
        self.assertEqual(json.loads((target / "ready.json").read_text("utf8"))["generation"], "prior")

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
