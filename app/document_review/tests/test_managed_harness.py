import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from document_review.association import get_json, put_json, source_catalog
from document_review.run_local import HARNESS, prepare
from evidence_harness.core.contracts import HarnessError
from retrieval.doclingrag.index import Evidence, add_evidence, initialize
from retrieval.doclingrag.provenance import store_provenance


class ManagedHarnessTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory())).resolve()
        associated = self.work / "associated"
        associated.mkdir()
        sample = HARNESS / "examples/synthetic-e2e"
        for name in ("case.catalog.json", "case.snapshot.json"):
            shutil.copyfile(sample / name, associated / name)
        snapshot = get_json(associated / "case.snapshot.json")["snapshot"]
        manifest = get_json(sample / "index-manifest.json")
        documents = {entry["path"]: (entry["document_id"], entry["document_version"], entry["sha256"])
                     for entry in manifest["documents"]}
        index = self.work / "index.sqlite"
        with closing(sqlite3.connect(index)) as db, db:
            initialize(db)
            add_evidence(db, [Evidence(path, "#/texts/0", (), "合成银行回单") for path in documents])
            store_provenance(db, {key: snapshot[key] for key in ("case_id", "snapshot_id")}, documents)
        self.scope, _ = source_catalog(index)
        self.connections = associated / "connections.json"
        put_json(self.connections, {"scope": self.scope, "snapshot": snapshot})

    def config(self, *, catalog="associated/case.catalog.json", generation=None):
        template = (HARNESS / "config.example.toml").read_text(encoding="utf-8")
        config = self.work / "review.toml"
        config.write_text(template.replace('catalog = "case.catalog.json"', f'catalog = "{catalog}"')
                          .replace('snapshot = "examples/case.snapshot.example.json"',
                                   'snapshot = "associated/case.snapshot.json"')
                          .replace("timeout_seconds = 30", "timeout_seconds = 60")
                          .replace('# index_generation = "case-index-generation-1"',
                                   f'index_generation = "{generation or self.scope["index_generation"]}"'),
                          encoding="utf-8")
        return config

    def test_default_is_bound_to_current_index_and_model_transfer_is_off(self):
        settings, _, binding, profile, _, _ = prepare(self.work, None)
        self.assertFalse(settings.allow_model_transfer)
        self.assertIsNone(profile)
        self.assertEqual(binding.index_generation, self.scope["index_generation"])
        self.assertEqual(settings.model.timeout, 30)

    def test_explicit_config_is_bound_and_timeout_is_capped(self):
        settings, _, _, _, _, _ = prepare(self.work, self.config())
        self.assertEqual(settings.model.timeout, 30)
        with self.assertRaisesRegex(HarnessError, "HARNESS_CONFIG_WORK_MISMATCH"):
            prepare(self.work, self.config(catalog="other/case.catalog.json"))
        with self.assertRaisesRegex(HarnessError, "INDEX_PROVENANCE_MISMATCH"):
            prepare(self.work, self.config(generation="stale"))

    def test_stale_association_is_rejected(self):
        old = get_json(self.connections)
        old["scope"]["index_generation"] = "stale"
        self.connections.unlink()
        put_json(self.connections, old)
        with self.assertRaisesRegex(HarnessError, "INDEX_PROVENANCE_MISMATCH"):
            prepare(self.work, None)
