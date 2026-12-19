"""重放 P06 的两种版面输入分组。每次执行都重新渲染页面并重新推理。"""

import hashlib
import json
import sys
from pathlib import Path

here = Path(__file__).resolve().parent


def load_source(folder, expected):
    for file in folder.rglob("*"):
        if file.suffix.lower() != ".pdf" or not file.is_file():
            continue
        if not file.resolve().is_relative_to(folder):
            raise ValueError("输入不在数据目录内")
        with file.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == expected:
                return file
    raise FileNotFoundError("P06")


def main():
    import docling
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    if not __debug__:
        raise RuntimeError("需要断言")
    if len(sys.argv) != 2:
        raise SystemExit("replay.py INPUT_DIR")
    assert Path(docling.__file__).resolve() == here.parent / "docling/__init__.py"
    root = Path(sys.argv[1]).resolve()
    expected = json.loads((here / "inputs.json").read_text("utf8"))["P06"]
    src = load_source(root, expected)
    # 仅采集版面输入。跳过与本次单独核对无关的后续 OCR 和表格阶段。
    options = PdfPipelineOptions(
        artifacts_path=here.parent / "models", do_ocr=False, do_table_structure=False
    )
    c = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)}
    )
    c.initialize_pipeline(InputFormat.PDF)
    pipeline = next(iter(c.initialized_pipelines.values()))
    model = pipeline.layout_model.engine
    predict = model.predict_batch
    pages = {}

    def capture(items):
        for v in items:
            page = v.model_copy(update={"image": v.image.copy()})
            digest = hashlib.sha256(page.image.tobytes()).hexdigest()[:12]
            assert digest not in pages
            pages[digest] = page
        return predict(items)

    model.predict_batch = capture
    try:
        result = c.convert(src)
    finally:
        model.predict_batch = predict
    assert result.status.value == "success" and len(pages) == len(result.pages) == 20
    model._batch_cache = None
    reference = json.loads((here / "p06.json").read_text("utf8"))
    for tag, record in reference.items():
        assert sorted(k for group in record["groups"] for k, h in group) == sorted(
            pages
        )
        order = []
        for group in record["groups"]:
            batch = [pages[k] for k, h in group]
            order.append([item.metadata["page_no"] for item in batch])
            outputs = predict(batch)
            assert len(outputs) == len(group)
            for (k, digest), out in zip(group, outputs):
                data = out.model_dump(mode="json", exclude={"metadata"})
                text = json.dumps(
                    data, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
                assert hashlib.sha256(text.encode()).hexdigest() == digest, (tag, k)
        print("schedule", tag, "20/20", order)


if __name__ == "__main__":
    main()
