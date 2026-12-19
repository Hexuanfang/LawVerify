import io
import json
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cjrc_acceptance
import cjrc_rebuild_acceptance
import run_regression

from doclingrag.evaluate import evaluate
from doclingrag.index import Evidence, add_evidence, initialize, search
from doclingrag.neural import fuse, semantic_ids


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.db.row_factory = sqlite3.Row
        initialize(self.db)
        add_evidence(
            self.db,
            [
                Evidence(
                    "报价.pdf",
                    "第 1 页",
                    (1,),
                    "The exchange rate from euros to US dollars is 1.086.",
                ),
                Evidence(
                    "说明.pdf",
                    "第 2 页",
                    (2,),
                    "The spare stylus is supplied without a protective case.",
                ),
            ],
        )

    def test_direction_and_missing_attribute(self):
        self.assertTrue(
            search(
                self.db, "What is the exchange rate from euros to US dollars?"
            ).matches
        )
        self.assertFalse(
            search(
                self.db, "What is the exchange rate from US dollars to euros?"
            ).matches
        )
        self.assertFalse(
            search(
                self.db, "What is the maker of the spare stylus protective case?"
            ).matches
        )

    def test_top_k_recall_counts_every_label(self):
        folder = self.enterContext(TemporaryDirectory())
        dataset = Path(folder) / "queries.jsonl"
        gold = [
            {
                "query": "euros",
                "relevant": [
                    {"source": "报价.pdf", "page": 1, "quote": "1.086"},
                    {"source": "说明.pdf", "page": 2, "quote": "stylus"},
                ],
            },
            {"query": "ZZ-999", "relevant": []},
        ]
        dataset.write_text("\n".join(map(json.dumps, gold)), encoding="utf8")
        report = evaluate(self.db, dataset)
        self.assertEqual(report["positive_hit_rate"], 1)
        self.assertEqual(report["final_recall_at_k"], 0.5)
        self.assertFalse(report["passed"])

    def test_rrf_accepts_dense_only_candidate(self):
        self.assertEqual(fuse([3, 1], [2, 1], 3), [1, 2, 3])

    def test_model_index_required(self):
        with self.assertRaisesRegex(ValueError, "E5"):
            semantic_ids(self.db, None, "合同", None, [], 40)


class CJRCAcceptanceTests(unittest.TestCase):
    def test_each_label_version_can_fail_the_command(self):
        for original, court, expected in ((True, True, 0), (False, True, 1), (True, False, 1)):
            report = {"original": {"passed": original}, "court": {"passed": court}}
            output = io.StringIO()
            with self.subTest(report=report):
                with patch.object(cjrc_acceptance, "run_acceptance", return_value=report):
                    with redirect_stdout(output):
                        self.assertEqual(cjrc_acceptance.main(), expected)
                self.assertEqual(json.loads(output.getvalue()), report)

    def test_group_p95_can_fail_even_when_pooled_p95_passes(self):
        group = {
            "positive_queries": 1,
            "negative_queries": 1,
            "false_return_queries": 0,
            "correct_fragments": 1,
            "returned_fragments": 1,
            "precision": 1.0,
            "final_recall_at_k": 1.0,
        }
        self.assertTrue(cjrc_acceptance.summarize({"v17": group}, 10, {"v17": 20})["passed"])
        report = cjrc_acceptance.summarize({"v17": group}, 10, {"v17": 20.01})
        self.assertFalse(report["passed"])
        self.assertEqual(report["groups"]["v17"]["p95_ms"], 20.01)
        self.assertEqual(report["violations"], [
            {"group": "v17", "metric": "p95_ms", "actual": 20.01, "operator": "<=", "threshold": 20},
        ])


class RegressionFlowTests(unittest.TestCase):
    def run_flow(self, root, cjrc, *, test_exit=0):
        outcomes = [CompletedProcess([], test_exit), CompletedProcess([], 0), cjrc]
        with patch.object(run_regression, "REPORT_ROOT", root):
            with patch.object(run_regression, "run_python", side_effect=outcomes) as steps:
                with redirect_stdout(io.StringIO()):
                    code = run_regression.main()
        self.assertEqual(steps.call_count, 3)
        return code

    def test_each_failing_label_version_keeps_its_regression_report(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for failed in ("original", "court"):
            with self.subTest(failed=failed):
                expected = {
                    name: {"passed": name != failed, "groups": {"v17": {"p95_ms": 24.0}}}
                    for name in ("original", "court")
                }
                cjrc = CompletedProcess([], 1, json.dumps(expected), "")
                output = root / failed
                self.assertEqual(self.run_flow(output, cjrc), 1)
                path, = output.glob("run-*/cjrc-acceptance.json")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), dict(expected, exit_code=1))

    def test_prior_failure_still_runs_gate_and_gate_errors_keep_reports(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        successful = {"original": {"passed": True}, "court": {"passed": True}}
        self.assertEqual(self.run_flow(root, CompletedProcess([], 0, json.dumps(successful), ""), test_exit=1), 1)
        self.assertEqual(self.run_flow(root, CompletedProcess([], 2, "", "题标 SHA-256 不符")), 2)
        reports = [json.loads(path.read_text(encoding="utf-8")) for path in root.glob("run-*/cjrc-acceptance.json")]
        self.assertEqual(len(reports), 2)
        self.assertIn(dict(successful, exit_code=0), reports)
        self.assertIn({"exit_code": 2, "gate_exit_code": 2, "error": "题标 SHA-256 不符"}, reports)


class CJRCRebuildAcceptanceTests(unittest.TestCase):
    def test_either_index_and_either_label_version_can_fail_the_command(self):
        root = Path(self.enterContext(TemporaryDirectory()))

        def rebuild(run_dir, report):
            report["groups"]["v17"] = {"baseline_fragments": 97, "rebuilt_fragments": 98}
            return run_dir / "indexes"

        for index_name in ("baseline", "rebuilt"):
            for mode in ("original", "court"):
                with self.subTest(index=index_name, mode=mode):
                    expected = {
                        name: {
                            label: {"passed": (name, label) != (index_name, mode)}
                            for label in ("original", "court")
                        }
                        for name in ("baseline", "rebuilt")
                    }
                    directory = root / f"{index_name}-{mode}"
                    with (
                        patch.object(cjrc_rebuild_acceptance, "REPORT_ROOT", directory),
                        patch.object(cjrc_rebuild_acceptance, "rebuild_indexes", side_effect=rebuild),
                        patch.object(cjrc_rebuild_acceptance, "run_acceptance", side_effect=list(expected.values())),
                        redirect_stdout(io.StringIO()),
                        redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(cjrc_rebuild_acceptance.main(), 1)
                    path, = directory.glob("*/cjrc-rebuild-acceptance.json")
                    report = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(report["exit_code"], 1)
                    self.assertFalse(report["passed"])
                    self.assertEqual({name: report[name] for name in expected}, expected)
                    self.assertEqual(report["fragment_counts"], {"baseline": 97, "rebuilt": 98})

    def test_build_error_keeps_report_and_skips_scoring(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with (
            patch.object(cjrc_rebuild_acceptance, "REPORT_ROOT", root),
            patch.object(cjrc_rebuild_acceptance, "rebuild_indexes", side_effect=RuntimeError("默认建库失败")),
            patch.object(cjrc_rebuild_acceptance, "run_acceptance") as score,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cjrc_rebuild_acceptance.main(), 2)
        score.assert_not_called()
        path, = root.glob("*/cjrc-rebuild-acceptance.json")
        report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(report["exit_code"], 2)
        self.assertIn("默认建库失败", report["error"])
