"""Smoke-test the relocated macOS installer using synthetic documents."""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from docx import Document
from PIL import Image, ImageDraw, ImageFont


def text_pdf(path):
    body = b"BT /F1 18 Tf 72 680 Td (Equipment receipt: paid 50000 yuan.) Tj ET"
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream",
    )
    parts = [b"%PDF-1.4\n"]
    positions = [0]
    for number, obj in enumerate(objects, 1):
        positions.append(sum(map(len, parts)))
        parts.append(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = sum(map(len, parts))
    parts.append(b"xref\n0 6\n0000000000 65535 f \n")
    parts.extend(f"{offset:010d} 00000 n \n".encode() for offset in positions[1:])
    parts.append(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(b"".join(parts))


def prepare(stage):
    claim = "乙方于2026年12月9日向甲方支付设备货款人民币五万元。"
    for number in (1, 6, 7):
        doc = Document()
        doc.add_heading("设备货款", 1)
        doc.add_paragraph(claim)
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "款项"
        table.cell(0, 1).text = "状态"
        table.cell(1, 0).text = "设备货款"
        table.cell(1, 1).text = "已到账"
        doc.save(stage / f"input-{number}.docx")

    image = Image.new("RGB", (1250, 650), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 52)
    for number, line in enumerate(("Equipment receipt", "Payment received: 50000 yuan", "Date: 9 December 2026")):
        draw.text((80, 105 + 105 * number), line, fill="black", font=font)
    image.save(stage / "input-2.png")
    image.save(stage / "input-4.pdf", "PDF", resolution=150)
    text_pdf(stage / "input-3.pdf")
    (stage / "input-5.pdf").write_bytes(b"%PDF-1.7\ninvalid PDF")

    return claim


def exercise(package, evidence, stage):
    resources = package / "Contents" / "Resources"
    models = resources / "runtime" / "models"
    claim = prepare(stage)
    environment = {name: value for name, value in os.environ.items() if not name.startswith("LAWVERIFY_")}
    environment.update(
        LAWVERIFY_PARSER_PYTHON=sys.executable,
        LAWVERIFY_DOCLING_MODEL_DIR=str(models / "docling"),
        LAWVERIFY_OCR_MODEL_DIR=str(models / "ocr"),
        LAWVERIFY_E5_MODEL_DIR=str(models / "e5"),
        LAWVERIFY_INTERNAL_VERIFICATION_DIR=str(resources / "runtime" / "verification"),
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )

    with (evidence / "offline-sidecar.log").open("wb") as log:
        process = subprocess.Popen(
            [resources / "lawverify-server", stage, resources / "parser"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, encoding="utf-8", env=environment,
        )
        replies = queue.Queue()

        def receive():
            for line in process.stdout:
                replies.put(line)
            replies.put(None)

        threading.Thread(target=receive, daemon=True).start()

        def send(op, **fields):
            process.stdin.write(json.dumps(dict(protocolVersion=1, op=op, **fields), ensure_ascii=False) + "\n")
            process.stdin.flush()

        def answer(error=False):
            raw = replies.get(timeout=180)
            assert raw, "The sidecar exited while serving a request"
            message = json.loads(raw)
            if error:
                assert message.get("error"), message
                return message["error"]
            assert not message.get("error") and "result" in message, message
            return message["result"]

        def parse(number, suffix, material):
            send("parse", file=f"input-{number}.{suffix}", materialId=material, parseRevision=1)
            data = answer()
            if "responseFile" in data:
                data = json.loads((stage / data["responseFile"]).read_text(encoding="utf-8"))
            assert data["status"] == "ready" and data["segments"], data
            return data["segments"]

        try:
            word = parse(1, "docx", "word")
            assert any(claim in row["text"] for row in word), word
            assert any(row["kind"] == "table" for row in word), word

            image = parse(2, "png", "image")
            assert any(row.get("locator", {}).get("box") for row in image), image
            pdf = parse(3, "pdf", "pdf")
            assert any("50000" in row["text"] and row.get("locator", {}).get("page") == 1 for row in pdf), pdf
            scan = parse(4, "pdf", "scan")
            assert any(row.get("locator", {}).get("page") == 1 and row["locator"].get("box") for row in scan), scan
            send("parse", file="input-5.pdf", materialId="bad", parseRevision=1)
            answer(error=True)
            print("Offline DOCX paragraphs/tables, PDF page numbers, image and scanned-PDF OCR, and corrupt PDFs verified.", flush=True)

            for number in (1, 6, 7):
                send("segment", file=f"input-{number}.docx")
            batches = [answer() for _ in range(3)]
            case = "macos-smoke"
            for chunks in batches:
                assert any(claim in chunk["text"] for chunk in chunks), chunks
                send("match", caseId=case, chunks=chunks, evidence=[
                    dict(caseId=case, materialId="word", regionId="payment", parseRevision=1, text=claim),
                ])
            for _ in range(3):
                hits = answer()
                assert any(row["matches"] and row["matches"][0]["source"]["regionId"] == "payment" for row in hits), hits
            print("Three queued Word segmentation and E5 matching requests passed.", flush=True)
        finally:
            process.stdin.close()
            try:
                assert process.wait(timeout=15) == 0
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise


if __name__ == "__main__":
    app = Path(sys.argv[1]).resolve(strict=True)
    reports = Path(sys.argv[2]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=reports, prefix="fixtures-") as directory:
        exercise(app, reports, Path(directory))
