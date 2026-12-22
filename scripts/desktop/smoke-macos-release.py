"""Verify the thin Mac package after mounting and copying its DMG."""
import hashlib
import importlib.util
import json
import math
import os
import platform
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

app, machine, work = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
verification = work / "verification"
bundle = app / "Contents/Resources/local-evidence-cpu"
assert platform.machine() == machine, platform.machine()
assert Path(sys.prefix).resolve() == (bundle / "parsing/docling-cpu/runtime").resolve(), sys.prefix
sys.path[:0] = [str(bundle), str(bundle / "parsing/docling-cpu")]
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                  LAWVERIFY_MODEL_CACHE_DIR=str(work / "model-cache"),
                  LOCAL_EVIDENCE_OCR_CACHE_DIR=str(work / "ocr-cache"))
for name in ("LAWVERIFY_CLOUD_TOKEN", "LAWVERIFY_CLOUD_URL", "LAWVERIFY_EVIDENCE_POLICY_DIR"):
    os.environ.pop(name, None)
for name in ("torch", "torchvision", "transformers", "rapidocr", "docling_ibm_models", "scipy"):
    assert importlib.util.find_spec(name) is None, name

from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from PIL import Image, ImageDraw, ImageFont
import numpy as np
from retrieval.doclingrag.neural import bundled_models
from document_review.desktop_parse import parse_material

entry = "import os,runpy,sys; sys.path.insert(0,os.getcwd()); runpy.run_module('desktop_backend',run_name='__main__')"
command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", "-c", entry]
raw = (bundle / "desktop_backend/model-assets.json").read_bytes()
manifest = json.loads(raw)
identity = hashlib.sha256(raw).hexdigest()
cache = work / "model-cache"
model_root = cache / "sets" / identity
assets = work / "model-assets"
lookup = {}
for model in manifest["files"]:
    path = assets / model["path"]
    with path.open("rb") as stream:
        assert path.stat().st_size == model["size"] and hashlib.file_digest(stream, "sha256").hexdigest() == model["sha256"]
    lookup[f"/api/web/models/{model['sha256']}/{path.name}"] = (model, path)


class Gateway(BaseHTTPRequestHandler):
    model_requests = 0
    ocr_requests = 0

    def do_GET(self):
        item = lookup.get(self.path)
        if item is None:
            self.send_error(404)
            return
        Gateway.model_requests += 1
        if Gateway.model_requests == 1:
            self.send_error(503)
            return
        model, path = item
        match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        assert match and self.headers.get("If-Range") == f'"{model["sha256"]}"'
        start, end = map(int, match.groups())
        assert 0 <= start <= end < model["size"]
        self.send_response(206)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Content-Range", f"bytes {start}-{end}/{model['size']}")
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                block = stream.read(min(remaining, 1024 * 1024))
                self.wfile.write(block)
                remaining -= len(block)

    def do_POST(self):
        assert self.path == "/api/ai/ocr/document-parsing"
        assert self.headers["Authorization"] == "Bearer local-smoke-token"
        assert self.headers["X-Ai-Request-Id"]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["expectedPages"] == 1 and body["file"].startswith("data:")
        Gateway.ocr_requests += 1
        response = {"data_info": {"num_pages": 1, "pages": [{"width": 1000, "height": 400}]},
                    "layout_details": [[{"index": 0, "label": "text", "bbox_2d": [55, 60, 850, 200],
                                         "width": 1000, "height": 400, "content": "PAYMENT RECEIPT 12345.00"}]]}
        payload = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
Thread(target=server.serve_forever, daemon=True).start()
origin = f"http://127.0.0.1:{server.server_port}"
os.environ["LAWVERIFY_ACCOUNT_URL"] = origin
os.environ["LAWVERIFY_EVIDENCE_HARNESS_PYTHON"] = str(bundle / "harness/runtime/bin/python3")
os.environ["LOCAL_EVIDENCE_RETRIEVAL_PYTHON"] = sys.executable


def prepare():
    completed = subprocess.run([*command, "prepare-models"], cwd=bundle, capture_output=True,
                               text=True, timeout=180, check=True)
    return [json.loads(line) for line in completed.stdout.splitlines()]


try:
    assert prepare()[-1][0] == "error"
    ready = prepare()[-1]
    assert ready[0] == "ready" and ready[1] == ready[2]
    count = Gateway.model_requests
    assert prepare()[-1][0] == "ready" and Gateway.model_requests == count
    assert (model_root / ".ready").read_text() == identity
    for model in manifest["files"]:
        with (model_root / model["path"]).open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == model["sha256"]
    os.environ["LAWVERIFY_MODEL_ROOT"] = str(model_root)
    print("PASS model preparation failure/retry, full hashes and reuse", flush=True)

    sample = work / "materials"
    sample.mkdir()
    doc = Document()
    doc.add_paragraph("LawVerify verification receipt 12345.")
    doc.save(sample / "receipt.docx")
    book = Workbook()
    book.active.append(["Receipt", "12345"])
    book.save(sample / "receipt.xlsx")
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Receipt 12345"
    deck.save(sample / "receipt.pptx")
    (sample / "receipt.csv").write_text("Receipt,Amount\nPayment,12345\n", encoding="utf-8")
    formats = []
    for path in sorted(sample.iterdir()):
        result = parse_material(path, hashlib.sha256(path.read_bytes()).hexdigest(), cloud=False)
        assert result["status"] == "ready" and any("12345" in item["text"] for item in result["segments"]), path.name
        formats.append(path.suffix)

    image = Image.new("RGB", (1000, 400), "white")
    ImageDraw.Draw(image).text((55, 60), "PAYMENT RECEIPT 12345.00",
                               font=ImageFont.load_default(size=40), fill="black")
    image_path = sample / "receipt.png"
    image.save(image_path)
    os.environ.update(LAWVERIFY_DESKTOP_GATEWAY="1", LAWVERIFY_CLOUD_URL=origin,
                      LAWVERIFY_CLOUD_TOKEN="local-smoke-token")
    source_digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
    parsed = parse_material(image_path, source_digest)
    assert parsed["status"] == "ready" and any("12345" in item["text"] for item in parsed["segments"])
    assert parse_material(image_path, source_digest)["segments"] == parsed["segments"]
    assert Gateway.ocr_requests == 1
    print("PASS native Office and synthetic gateway GLM-OCR", flush=True)
finally:
    server.shutdown()
    server.server_close()
    os.environ.pop("LAWVERIFY_CLOUD_TOKEN", None)
    os.environ.pop("LAWVERIFY_CLOUD_URL", None)

models = bundled_models(threads=2)
texts = ["合同约定支付费用人民币100元。", "明天是晴天。"]
vectors = models["encoder"].encode(texts)
assert vectors.shape == (2, 384) and np.isfinite(vectors).all()
assert np.allclose(np.linalg.norm(vectors, axis=1), 1)
scores = models["reranker"].score("合同约定支付了多少费用？", texts)
assert len(scores) == 2 and all(map(math.isfinite, scores)) and scores[0] > scores[1]
print("PASS E5 and MiniLM installed runtime", flush=True)

harness = bundle / "harness/runtime/bin/python3"
code = """import platform, sys, fastapi, uvicorn
from pathlib import Path
assert platform.machine() == sys.argv[1]
assert Path(sys.prefix).resolve() == Path(sys.argv[2]).resolve()
sys.path.insert(0, sys.argv[3])
from evidence_harness.runtime.skill_runtime import preload_skills
assert len(preload_skills()) == 8
"""
subprocess.run([str(harness), "-I", "-B", "-c", code, machine,
                str(harness.parent.parent), str(bundle / "harness")], check=True, timeout=180)
print("PASS all eight packaged Harness skills", flush=True)

staging = work / "ipc-staging"
workspace = work / "ipc-workspace"
staging.mkdir()
for index, text in ((1, "原告请求支付合成验收款项人民币100元。"), (2, "合成验收回单：2026年1月1日支付人民币100元。")):
    document = Document()
    document.add_paragraph("民事起诉状" if index == 1 else "银行回单")
    document.add_paragraph(text)
    document.save(staging / f"input-{index}.bin")
with (verification / "ipc-stderr.log").open("w", encoding="utf-8") as errors, subprocess.Popen(
        [*command, "workspace", str(workspace), str(staging)], cwd=bundle, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=errors, encoding="utf-8") as child:
    def call(op, **other):
        child.stdin.write(json.dumps({"protocolVersion": 1, "op": op, **other}, ensure_ascii=False) + "\n")
        child.stdin.flush()
        reply = json.loads(child.stdout.readline())
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    try:
        case = "release-041-smoke"
        assert call("listWorkspaceCases") == []
        draft_hash = call("storeWorkspaceBlob", caseId=case, file="input-1.bin")
        evidence_hash = call("storeWorkspaceBlob", caseId=case, file="input-2.bin")
        snapshot = {"schemaVersion": 1, "id": case, "name": "0.4.1 合成验收", "type": "买卖合同纠纷", "side": "原告",
                    "documents": [{"id": "draft", "documentType": "民事起诉状", "file": {"hash": draft_hash, "name": "draft.docx"}, "items": []}],
                    "materials": [{"id": "receipt", "name": "银行回单.docx", "file": {"hash": evidence_hash, "name": "银行回单.docx"},
                                   "parseRevision": 1, "status": "ready", "regions": []}]}
        revision = call("saveDocumentProjection", caseId=case, revision=0, snapshot=snapshot)
        review = {"documentId": "draft", "hash": draft_hash, "stage": "first_instance", "allowOnline": False, "forceFull": True}
        start = call("startEvidencePreparation", caseId=case, revision=revision, review=review)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            job = call("readEvidenceReview", review={"jobId": start["jobId"]})
            if job["done"]:
                if job.get("error"):
                    raise RuntimeError(job["error"])
                break
            time.sleep(.5)
        else:
            raise TimeoutError("Installed package preparation did not finish")
        result = job["result"]
        assert result["ready"] and result["documentId"] == "draft"
        assert result["index"]["files"] == 1 and result["index"]["fragments"] > 0
        assert call("getEvidencePreparation", caseId=case, revision=revision, review=review)["ready"]
    finally:
        child.stdin.close()
        child.wait(timeout=30)
print("PASS packaged desktop backend workspace and evidence preparation", flush=True)

native = app / "Contents/MacOS/lawverify-desktop"
with (verification / "native-startup.log").open("w") as log:
    process = subprocess.Popen([str(native)], stdout=log, stderr=log)
    try:
        process.wait(timeout=12)
        raise RuntimeError(f"native app exited on startup: {process.returncode}")
    except subprocess.TimeoutExpired:
        print("PASS native application stayed running with validated model cache", flush=True)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=20)
report = {"pass": True, "version": "0.4.1", "architecture": machine, "native_formats": formats,
          "model_files": len(manifest["files"]), "model_requests": Gateway.model_requests,
          "mock_ocr_requests": Gateway.ocr_requests, "embedding_shape": list(vectors.shape),
          "rerank": True, "harness_skills": 8, "ipc_index": result["index"],
          "ipc_candidates": result["document"]["candidates"], "native_startup": True}
(verification / "installed-smoke.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
