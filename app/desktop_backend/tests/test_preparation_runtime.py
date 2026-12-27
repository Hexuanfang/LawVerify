import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from desktop_backend.files import RequestError
from desktop_backend.review import ReviewProgress
from desktop_backend.runtime import python_module


WORKER = """
import json, sys, time
with open(sys.argv[2], 'a', encoding='utf-8') as stream:
    for done in range(1, 13):
        stream.write(json.dumps({'kind': 'phase', 'stage': 'rerank_pairs', 'done': done, 'total': 12}) + '\\n')
        stream.flush()
        time.sleep(float(sys.argv[3]))
"""


class PreparationRuntimeTests(unittest.TestCase):
    def test_child_model_sessions_are_reused_and_credentials_expire(self):
        from desktop_backend.runtime import ROOT
        from retrieval.doclingrag.model_channel import ModelHost, CHANNEL, fingerprint, invoke
        import os

        host = ModelHost()
        self.addCleanup(host.close)
        worker = """
import os, sys
sys.path.insert(0, os.getcwd())
from retrieval.doclingrag.neural import bundled_models
models = bundled_models(threads=2)
text = sys.argv[2]
for model in models.values():
    sys.stdout.buffer.write(model.fingerprint.encode("ascii"))
scores = models["reranker"].score(text, [text])
sys.stdout.buffer.write(models["encoder"].encode([text]).tobytes())
"""
        with patch("desktop_backend.runtime.ENTRY", worker):
            def child(text):
                return python_module(sys.executable, ROOT, "document_review.desktop", text, timeout=30,
                                     cancelled=Event(), model_host=host)

            first = child("交易记录甲")
            sessions = tuple(model.session for model in host.models.values())
            second = child("交易记录乙")
            self.assertNotEqual(first, second)
            expected = b"".join(model.fingerprint.encode("ascii") for model in host.models.values())
            self.assertEqual(first[:128], expected)
            self.assertEqual(second[:128], expected)
            self.assertEqual(first[128:], host.models["encoder"].encode(["交易记录甲"]).tobytes())
            self.assertEqual(sessions, tuple(model.session for model in host.models.values()))
            self.assertFalse(host.tokens)
        with host.channel() as channel:
            with patch.dict(os.environ, {CHANNEL: channel}):
                self.assertEqual(invoke("/passage", ["交易记录乙"]).tobytes(), second[128:])
                self.assertEqual(fingerprint("encoder"), host.models["encoder"].fingerprint)
        with patch.dict(os.environ, {CHANNEL: channel}):
            with self.assertRaises(ValueError):
                fingerprint("encoder")
            with self.assertRaises(ValueError):
                invoke("/passage", ["交易记录乙"])

    def test_d7_distinct_interpreter_reuses_retrieval_dependency_path(self):
        from desktop_backend.runtime import D7_ENTRY

        folder = Path(self.enterContext(TemporaryDirectory()))
        site = folder / "retrieval" / "site-packages"
        process = MagicMock(returncode=0)
        process.poll.return_value = 0
        with patch("desktop_backend.runtime.find_spec", return_value=SimpleNamespace(origin=str(site / "numpy" / "__init__.py"))), \
                patch("desktop_backend.runtime.subprocess.Popen") as popen:
            popen.return_value.__enter__.return_value = process
            python_module(folder / "harness-python", folder, "document_review.desktop", "finish", folder,
                          timeout=2, cancelled=Event())
        command = popen.call_args.args[0]
        self.assertEqual(command[1:7], ["-I", "-B", "-X", "utf8", "-u", "-c"])
        self.assertEqual(command[7:11], [D7_ENTRY, str(site.resolve()), "document_review.desktop", "finish"])

    def run_worker(self, delay, cancelled, *, on_event=None, renew_on_progress=True):
        folder = Path(self.enterContext(TemporaryDirectory()))
        progress = folder / "progress.jsonl"
        progress.touch()
        tracker = ReviewProgress()

        def collect():
            count = tracker.collect(stream)
            if on_event is not None and count:
                on_event()
            return count

        with progress.open("rb") as stream, patch("desktop_backend.runtime.ENTRY", WORKER):
            python_module(sys.executable, folder, "document_review.desktop", progress, delay,
                          timeout=1.5, cancelled=cancelled, on_progress=collect,
                          renew_on_progress=renew_on_progress)
        return tracker.read(0)["phase"]["done"]

    def test_progress_can_continue_beyond_total_timeout(self):
        self.assertEqual(self.run_worker(.2, Event()), 12)

    def test_inactive_worker_times_out(self):
        with self.assertRaisesRegex(RequestError, "没有新进度"):
            self.run_worker(3, Event())

    def test_active_worker_can_still_be_cancelled(self):
        cancelled = Event()
        with self.assertRaisesRegex(RequestError, "已取消"):
            self.run_worker(.2, cancelled, on_event=cancelled.set)

    def test_other_worker_keeps_total_timeout(self):
        with self.assertRaisesRegex(RequestError, "超时"):
            self.run_worker(.2, Event(), renew_on_progress=False)

    def test_association_exit_distinguishes_recoverable_process_failure(self):
        from desktop_backend.runtime import AssociationInterrupted

        folder = Path(self.enterContext(TemporaryDirectory()))
        worker = "import sys; raise SystemExit(int(sys.argv[3]))"
        with patch("desktop_backend.runtime.ENTRY", worker):
            with self.assertRaisesRegex(AssociationInterrupted, "退出码 1"):
                python_module(sys.executable, folder, "document_review.desktop", "associate", 1,
                              timeout=2, cancelled=Event(), renew_on_progress=True)
            with self.assertRaisesRegex(RequestError, "退出码 2") as failure:
                python_module(sys.executable, folder, "document_review.desktop", "associate", 2,
                              timeout=2, cancelled=Event(), renew_on_progress=True)
            self.assertNotIsInstance(failure.exception, AssociationInterrupted)

    def test_association_exit_reports_only_whitelisted_error_categories(self):
        from desktop_backend.association_errors import association_error_record, reported_association_error
        import ssl

        for cause, code, message in (
                (TimeoutError("private-network-detail"), "MODEL_TIMEOUT", "请求超时"),
                (ConnectionResetError("private-network-detail"), "MODEL_CONNECTION_ERROR", "连接中断"),
                (ssl.SSLCertVerificationError("private-certificate-detail"), "MODEL_TLS_ERROR", "证书校验失败")):
            try:
                raise ValueError("无法从本机 Qwen 模型网关读取响应") from cause
            except ValueError as error:
                record = association_error_record(error)
            self.assertTrue(record.endswith(code))
            self.assertIn(message, reported_association_error(record.encode("ascii")))
            self.assertNotIn("private", record)
        self.assertIsNone(reported_association_error(b"LAWVERIFY_ASSOCIATION_ERROR NOT_ALLOWED"))

        folder = Path(self.enterContext(TemporaryDirectory()))
        worker = ("import sys; sys.stderr.write('private-response-content\\n"
                  "LAWVERIFY_ASSOCIATION_ERROR MODEL_RESPONSE_INVALID\\n'); raise SystemExit(2)")
        with patch("desktop_backend.runtime.ENTRY", worker):
            with self.assertRaisesRegex(RequestError, "未完整标记本批待核段落") as failure:
                python_module(sys.executable, folder, "document_review.desktop", "associate",
                              timeout=2, cancelled=Event())
        self.assertNotIn("private-response-content", str(failure.exception))

    def test_index_reports_missing_visual_cache_without_exposing_other_errors(self):
        from desktop_backend.association_errors import VISUAL_CACHE_MISS

        folder = Path(self.enterContext(TemporaryDirectory()))
        worker = """
import os
import sys
from unittest.mock import patch
sys.path.insert(0, os.getcwd())
from document_review import desktop
sys.argv = sys.argv[1:]
with patch.object(desktop, "prepare_index", side_effect=ValueError(sys.argv.pop())):
    desktop.run_command()
"""
        with patch("desktop_backend.runtime.ENTRY", worker):
            for detail, expected in (
                    ("没有可复用的解析结果，请授权整份材料进行在线解析。", VISUAL_CACHE_MISS),
                    ("private-source-detail", "本机建库失败（ValueError），请核对运行环境或原件。")):
                with self.subTest(detail=detail), self.assertRaises(RequestError) as failure:
                    python_module(sys.executable, Path(__file__).resolve().parents[2], "document_review.desktop",
                                  "index", folder, detail, timeout=10, cancelled=Event())
                self.assertEqual(str(failure.exception), expected)

    def test_finish_reports_unconfirmed_batch_without_exposing_details(self):
        from desktop_backend.association_errors import UNCONFIRMED_REQUEST

        folder = Path(self.enterContext(TemporaryDirectory()))
        worker = """
import os
import sys
from unittest.mock import patch
sys.path.insert(0, os.getcwd())
from document_review import desktop
from document_review.claim_batches import PriorBatchUnresolved
sys.argv = sys.argv[1:]
with patch.object(desktop, "finish", side_effect=PriorBatchUnresolved("MODEL_REQUEST_UNCONFIRMED")):
    desktop.run_command()
"""
        with patch("desktop_backend.runtime.ENTRY", worker):
            with self.assertRaises(RequestError) as failure:
                python_module(sys.executable, Path(__file__).resolve().parents[2], "document_review.desktop", "finish", folder,
                              timeout=10, cancelled=Event())
        self.assertEqual(str(failure.exception), UNCONFIRMED_REQUEST)

    def test_inactive_association_is_recoverable(self):
        from desktop_backend.runtime import AssociationInterrupted

        folder = Path(self.enterContext(TemporaryDirectory()))
        with patch("desktop_backend.runtime.ENTRY", "import time; time.sleep(10)"), \
                self.assertRaisesRegex(AssociationInterrupted, "没有新进度"):
            python_module(sys.executable, folder, "document_review.desktop", "associate",
                          timeout=.2, cancelled=Event(), renew_on_progress=True)
