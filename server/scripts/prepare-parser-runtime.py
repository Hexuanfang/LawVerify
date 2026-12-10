"""从 uv 管理的独立 Python 构建项目内可搬移解析环境，不修改系统 Python。"""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

project = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser()
parser.add_argument("--output", default=project / ".work/textualization-runtime")
model_source = parser.add_mutually_exclusive_group(required=True)
model_source.add_argument("--models", help="已下载的模型目录")
model_source.add_argument("--download-models", action="store_true", help="准备离线运行所需的 ONNX 模型")
parser.add_argument("--offline", action="store_true")
parser.add_argument("--resume", action="store_true", help="继续本项目内尚未完成的运行环境准备")
args = parser.parse_args()
if args.download_models and args.offline:
    parser.error("离线准备请使用 --models 指定现有模型")
output = Path(args.output).resolve()
if not output.is_relative_to(project) or output == project:
    raise SystemExit("输出必须位于项目目录内")
if output.exists() and not args.resume:
    raise SystemExit("输出目录已存在，请使用新的目录以保留已有运行环境")
base = Path(sys.base_prefix)
if (base / "pyvenv.cfg").exists():
    raise SystemExit("需要 uv 管理的独立 Python 基础环境")
if not output.exists():
    shutil.copytree(base, output, ignore=shutil.ignore_patterns("__pycache__", "site-packages"))
python = output / ("python.exe" if os.name == "nt" else "bin/python3")
actual = subprocess.check_output([str(python), "-c", "import sys;print(sys.prefix)"], text=True).strip()
if Path(actual).resolve() != output:
    raise SystemExit("目标 Python 未正确搬移，停止安装以保护基础环境")
cache = project / ".work/parser-build-cache"
environment = dict(os.environ, UV_CACHE_DIR=os.environ.get("UV_CACHE_DIR", str(cache)))
if sys.platform == "darwin":
    environment.setdefault("MACOSX_DEPLOYMENT_TARGET", "14.0")
# 仅对上面已经核实的项目内副本解除 uv 管理标记限制。
requirements = project / "document-parser/textualization/requirements.txt"
command = ["uv", "pip", "install", "--python", str(python), "--break-system-packages",
           "-r", str(requirements), "--only-binary", ":all:"]
if args.offline:
    command.append("--offline")
subprocess.run(command, check=True, env=environment)
model_command = [str(python), str(Path(__file__).with_name("prepare-textualization-models.py")),
                 str(output.parent / "textualization-models")]
if args.models:
    model_command.extend(["--models", args.models])
subprocess.run(model_command, check=True, env=environment)
probe_code = "import onnxruntime,rapidocr,pypdfium2;print('textualization-0.4.0')"
probe = subprocess.run([str(python), "-c", probe_code],
                       check=True, capture_output=True, text=True)
(output / "lawverify-runtime.json").write_text(json.dumps({"platform": sys.platform, "architecture": platform.machine(),
    "python": sys.version, "engineVersion": probe.stdout.strip().splitlines()[-1]}, ensure_ascii=False, indent=2), encoding="utf-8")
print(probe.stdout)
