import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "app"
SCRIPT = ROOT / "scripts/desktop/compile-python-release.py"
RUNTIME_SCRIPT = ROOT / "scripts/desktop/stage-python-runtime.py"
VENDOR = Path("parsing/adapter/_glm_sdk")


class PythonReleaseTests(unittest.TestCase):
    def test_precompile_parsing_uses_staged_checked_hash_cache(self):
        work = ROOT / ".work/app"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            source = Path(temporary) / "source"
            target = Path(temporary) / "target"
            package = source / "Lib/site-packages/pandas"
            package.mkdir(parents=True)
            (source / "python.exe").touch()
            module = package / "__init__.py"
            module.write_text("value = 1\n", encoding="utf8")
            (package / "tests").mkdir()
            (package / "tests/example.py").write_text("value = 2\n", encoding="utf8")
            subprocess.run([sys.executable, "-I", "-B", str(RUNTIME_SCRIPT), str(source),
                            str(target), "--precompile-parsing"], check=True)
            staged = target / module.relative_to(source)
            cache = Path(importlib.util.cache_from_source(str(staged)))
            self.assertEqual(list(target.rglob("*.pyc")), [cache])
            self.assertEqual(cache.read_bytes()[4:16], b"\x03\0\0\0" + importlib.util.source_hash(module.read_bytes()))
            self.assertFalse(list(source.rglob("*.pyc")))
            staged.write_text("value = 3\n", encoding="utf8")
            subprocess.run([sys.executable, "-I", "-B", "-c",
                            "import sys; sys.path.insert(0, sys.argv[1]); import pandas; assert pandas.value == 3",
                            str(staged.parent.parent)], check=True)

    def test_runtime_stage_omits_retired_models_and_preserves_shared_packages(self):
        work = ROOT / ".work/app"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            source = Path(temporary) / "source"
            target = Path(temporary) / "target"
            site = source / "Lib/site-packages"
            site.mkdir(parents=True)
            (source / "python.exe").write_bytes(b"interpreter")
            installed_docling = site / "docling"
            installed_docling.mkdir()
            (installed_docling / "visual_pipeline.py").write_bytes(b"retired")
            for name, package, files in (
                ("torch", "torch", ("torch/__init__.py", "shared/retired.py")),
                ("onnxruntime", "onnxruntime", ("onnxruntime/__init__.py", "shared/active.py")),
                ("docling-slim", "docling", ("docling/visual_pipeline.py", "docling-slim-1.0.dist-info/entry_points.txt")),
            ):
                metadata = site / (name + "-1.0.dist-info")
                metadata.mkdir()
                (metadata / "METADATA").write_text(f"Name: {name}\nVersion: 1.0\n", encoding="utf-8")
                for relative in files:
                    file = site / relative
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(package, encoding="utf-8")
                records = (*files, f"{metadata.name}/METADATA", f"{metadata.name}/RECORD")
                (metadata / "RECORD").write_text("".join(f"{record},,\n" for record in records), encoding="utf-8")
            vendor = Path(temporary) / "vendor"
            for relative in ("document_converter.py", "__pycache__/removed.pyc", ".agents/AGENTS.md"):
                file = vendor / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"source")
            subprocess.run([sys.executable, "-I", "-B", str(RUNTIME_SCRIPT), str(source), str(target),
                            "--docling-source", str(vendor)], check=True)
            retained = target / "Lib/site-packages"
            self.assertFalse((retained / "torch").exists())
            self.assertFalse((retained / "torch-1.0.dist-info").exists())
            self.assertFalse((retained / "shared/retired.py").exists())
            self.assertTrue((retained / "shared/active.py").is_file())
            self.assertTrue((retained / "onnxruntime/__init__.py").is_file())
            self.assertFalse((retained / "docling").exists())
            self.assertFalse((retained / "docling-slim-1.0.dist-info/entry_points.txt").exists())
            self.assertTrue((retained / "docling-slim-1.0.dist-info/METADATA").is_file())
            self.assertTrue((site / "torch/__init__.py").is_file())
            self.assertTrue((target.parent / "docling/document_converter.py").is_file())
            self.assertFalse((target.parent / "docling/__pycache__").exists())
            self.assertFalse((target.parent / "docling/.agents").exists())

    def test_runtime_stage_excludes_only_development_assets_and_rebuildable_caches(self):
        work = ROOT / ".work/app"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as temporary:
            source = Path(temporary) / "source"
            target = Path(temporary) / "target"
            kept = ("python.exe", "Lib/site-packages/torch/__init__.py",
                    "Lib/site-packages/torch/lib/torch_cpu.dll",
                    "Lib/site-packages/module.py",
                    "Lib/site-packages/sourceless/__pycache__/module.cpython-313.pyc",
                    "Lib/site-packages/standalone.pyc")
            excluded = ("include/Python.h", "libs/python313.lib",
                        "Lib/site-packages/torch/include/torch/extension.h",
                        "Lib/site-packages/torch/lib/torch_cpu.lib",
                        "Lib/site-packages/__pycache__/module.cpython-313.pyc")
            for relative in kept + excluded:
                file = source / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(relative.encode())
            command = [sys.executable, "-I", "-B", str(RUNTIME_SCRIPT), str(source), str(target)]
            subprocess.run(command, check=True)
            for relative in kept:
                self.assertEqual((target / relative).read_bytes(), (source / relative).read_bytes())
            for relative in excluded:
                self.assertFalse((target / relative).exists())
                self.assertTrue((source / relative).is_file())
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)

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

            # 完整版和轻量版均使用此字节码结构；检索解释器隔离启动时须能加载 HTTPS 适配器。
            subprocess.run([sys.executable, "-I", "-B", "-c",
                            "import os, sys; from pathlib import Path; sys.path.insert(0, os.getcwd()); "
                            "os.environ.update(LAWVERIFY_DESKTOP_GATEWAY='1', "
                            "LAWVERIFY_CLOUD_URL='https://lawverify.zhijing.fun', "
                            "LAWVERIFY_CLOUD_TOKEN='packaging-regression-test'); "
                            "from document_review.paragraph_marker import QwenParagraphMarker; "
                            "marker = QwenParagraphMarker('', ''); "
                            "from evidence_harness.adapters import http; "
                            "assert marker.connection is http.PreSendHTTPSConnection; "
                            "assert Path(http.__file__).resolve().is_relative_to(Path.cwd() / 'harness'); "
                            "assert http.__file__.endswith('.pyc')"], cwd=target, check=True)

            # 重跑必须拒绝可能混有旧源码的发布目录。
            marker = target / "desktop_backend/__main__.py"
            marker.write_text("# stale source\n", encoding="utf-8")
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(marker.is_file())


if __name__ == "__main__":
    unittest.main()
