import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "app"
SCRIPT = ROOT / "scripts/desktop/compile-python-release.py"
VENDOR = Path("parsing/adapter/_glm_sdk")


class PythonReleaseTests(unittest.TestCase):
    def test_release_contains_importable_bytecode_and_runtime_resources(self):
        work = ROOT / ".work/app"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            target = Path(temporary) / "local-evidence-cpu"
            command = [sys.executable, "-I", "-B", str(SCRIPT), str(APP), str(target),
                       "--harness-python", sys.executable]
            subprocess.run(command, check=True)

            source_files = [path.relative_to(target) for path in target.rglob("*.py")]
            self.assertTrue(source_files)
            self.assertTrue(all(path.is_relative_to(VENDOR) for path in source_files))
            self.assertFalse(list(target.rglob("__pycache__")))
            for relative in ("desktop_backend/__main__.pyc", "desktop_backend/platform_tls.pyc", "document_review/desktop.pyc",
                             "document_review/_search_worker.pyc", "retrieval/run.pyc",
                             "retrieval/doclingrag/__init__.pyc", "parsing/parse.pyc",
                             "parsing/adapter/cache.pyc", "harness/evidence_harness/__init__.pyc",
                             "harness/evidence_harness/skills/harness-verify-evidence/scripts/actions.pyc"):
                with self.subTest(relative=relative):
                    self.assertEqual((target / relative).read_bytes()[:4], importlib.util.MAGIC_NUMBER)
            self.assertTrue((target / "harness/evidence_harness/skills/harness-verify-evidence/SKILL.md").is_file())
            self.assertTrue((target / VENDOR / "requirements.lock").is_file())
            subprocess.run([sys.executable, "-I", "-B", "-c",
                            "import importlib.util, sys; sys.path.insert(0, sys.argv[1]); "
                            "assert importlib.util.find_spec('desktop_backend.__main__').origin.endswith('.pyc'); "
                            "from desktop_backend.platform_tls import configure_bundled_ca; assert callable(configure_bundled_ca); "
                            "assert importlib.util.find_spec('document_review.desktop').origin.endswith('.pyc')",
                            str(target)], check=True)

            # 重跑必须拒绝可能混有旧源码的发布目录。
            marker = target / "desktop_backend/__main__.py"
            marker.write_text("# stale source\n", encoding="utf-8")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(marker.is_file())


if __name__ == "__main__":
    unittest.main()
