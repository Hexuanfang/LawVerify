"""Verify a real macOS app after installation from its DMG."""

import hashlib
import json
import math
import os
import platform
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

app, machine, verification = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
bundle = app / "Contents/Resources/local-evidence-cpu"
assert platform.machine() == machine, platform.machine()
assert Path(sys.prefix).resolve() == (bundle / "parsing/docling-cpu/runtime").resolve(), sys.prefix
sys.path.insert(0, str(bundle))
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")

from retrieval.doclingrag.neural import bundled_models
from document_review.desktop_parse import parse_material

models = bundled_models()
vector = models["encoder"].encode(["合同约定支付费用"], query=True)
assert vector.shape == (1, 384) and np.isfinite(vector).all()
assert abs(float(np.linalg.norm(vector)) - 1) < 0.001
score = models["reranker"].score("合同费用", ["合同约定支付费用"])
assert len(score) == 1 and math.isfinite(score[0])
print("PASS offline E5 embedding and MiniLM reranking", flush=True)

folder = verification / "synthetic-case"
folder.mkdir()
source = folder / "sample.pdf"
image = Image.new("RGB", (1200, 800), "white")
draw = ImageDraw.Draw(image)
font = ImageFont.load_default(size=52)
draw.text((90, 150), "LawVerify contract payment", font=font, fill="black")
draw.text((90, 250), "Payment amount: 1000 USD", font=font, fill="black")
image.save(source, "PDF", resolution=150.0)
digest = hashlib.sha256(source.read_bytes()).hexdigest()
parsed = parse_material(source, digest)
assert parsed["status"] == "ready", parsed
assert parsed["coverage"]["pageCount"] == 1, parsed
assert any("payment" in item["text"].lower() for item in parsed["segments"]), parsed
print("PASS PDF/OCR offline parser", flush=True)

harness = bundle / "harness/runtime/bin/python3"
code = """import platform, sys, fastapi, uvicorn
from pathlib import Path
assert platform.machine() == sys.argv[1]
assert Path(sys.prefix).resolve() == Path(sys.argv[2]).resolve()
sys.path.insert(0, sys.argv[3])
from evidence_harness.runtime.skill_runtime import preload_skills
assert preload_skills()
print('PASS packaged Harness and built-in skills')
"""
subprocess.run([str(harness), "-I", "-B", "-c", code, machine,
                str(harness.parent.parent), str(bundle / "harness")], check=True, timeout=180)

staging = folder / "staging"
staging.mkdir()
command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", "-c",
           "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module('desktop_backend', run_name='__main__')",
           "workspace", str(folder / "workspace"), str(staging)]
response = subprocess.run(command, cwd=bundle, text=True, input=json.dumps({
    "protocolVersion": 1, "op": "listWorkspaceCases"
}) + "\n", capture_output=True, check=True, timeout=180)
assert json.loads(response.stdout)["result"] == [], response
print("PASS packaged desktop backend workspace IPC", flush=True)

native = app / "Contents/MacOS/lawverify-desktop"
with (verification / "native-startup.log").open("w") as log:
    process = subprocess.Popen([str(native)], stdout=log, stderr=log)
    try:
        process.wait(timeout=12)
        raise RuntimeError(f"native app exited on startup: {process.returncode}")
    except subprocess.TimeoutExpired:
        print("PASS native application stayed running", flush=True)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=20)
