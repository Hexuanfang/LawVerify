"""比较同一 SDK 旧默认与精度优先默认。仅输出计时、统计与摘要。"""

import argparse
import ctypes
import json
import logging
import sys
import time
from pathlib import Path

import docling
from benchmarks._records import hashed, inputs, record
from docling._cpu20.layout import _Projection
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import ThreadedPdfPipelineOptions
from docling.datamodel.settings import settings
from docling.document_converter import (
    DocumentConverter,
    ImageFormatOption,
    PdfFormatOption,
)
from docling.models.stages.ocr.auto_ocr_model import OcrAutoModel

ROOT = Path(sys.executable).resolve().parents[1]


def build(legacy):
    if not legacy:
        return DocumentConverter()
    # 只在复测对照中显式还原合并初版的流水线。新默认保留了显式选项。
    old = ThreadedPdfPipelineOptions()
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=old),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=old),
        }
    )


def details(result):
    doc = result.document
    items = list(doc.iterate_items())
    coords = [
        (
            i.label.value,
            [
                (v.page_no, v.bbox.l, v.bbox.t, v.bbox.r, v.bbox.b, v.charspan)
                for v in i.prov
            ],
        )
        for i, _ in items
    ]
    data = doc.model_dump(mode="json")
    images = 0
    for page in data.get("pages", {}).values():
        if page.get("image"):
            images += 1
            page["image"] = None
    pictures = 0
    for pic in data.get("pictures", []):
        if pic.get("image"):
            pictures += 1
            pic["image"] = None
    scores = result.confidence.model_dump(mode="json")["pages"]
    return dict(
        common=hashed(data),
        pages=len(result.pages),
        parsed=sum(p.parsed_page is not None for p in result.pages),
        cells=sum(len(p.cells) for p in result.pages),
        pictures=pictures,
        images=images,
        items=len(items),
        texts=hashed([(x.label.value, x.text, x.orig) for x in doc.texts]),
        structure=hashed([(k, [(v[0], v[-1]) for v in boxes]) for k, boxes in coords]),
        tables=hashed(
            [
                [
                    [
                        c.text,
                        c.start_row_offset_idx,
                        c.end_row_offset_idx,
                        c.start_col_offset_idx,
                        c.end_col_offset_idx,
                    ]
                    for c in t.data.table_cells
                ]
                for t in doc.tables
            ]
        ),
        n_tables=len(doc.tables),
        ocr_score=hashed({k: v.get("ocr_score") for k, v in scores.items()}),
        coords=coords,
        page_scores=scores,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--previous", action="store_true")
    args = cli.parse_args()
    if not __debug__ or args.output.exists():
        raise ValueError("需要新输出文件且开启断言")
    assert Path(docling.__file__).resolve() == ROOT / "docling/__init__.py"
    assert settings.artifacts_path is None
    logging.disable(logging.CRITICAL)
    ref = json.loads((ROOT / "benchmarks/inputs.json").read_text("utf8"))
    batch = inputs(args.folder.resolve(), ref)
    converter = build(args.previous)
    converter.initialize_pipeline(InputFormat.PDF)
    pipe = next(iter(converter.initialized_pipelines.values()))
    for sample in (
        "ocr/sources/ocr_test.pdf",
        "docx/sources/word_sample.docx",
        "md/sources/line_breaks.md",
    ):
        assert converter.convert(ROOT / "tests/data" / sample).status.value == "success"
    ocr = pipe.ocr_model
    reader = (ocr._engine if isinstance(ocr, OcrAutoModel) else ocr).reader
    assert reader._native_det and reader._native_rec and reader._region_workers == 1
    assert (
        sum(
            isinstance(m, _Projection)
            for m in pipe.layout_model.engine._model.modules()
        )
        == 36
    )
    assert reader.cfg.EngineConfig.onnxruntime.intra_op_num_threads == 4
    opt = pipe.pipeline_options
    assert opt.accelerator_options.num_threads == 4
    assert (
        opt.do_ocr
        and opt.do_table_structure
        and opt.table_structure_options.mode.value == "accurate"
    )
    aff = ctypes.c_size_t()
    available = ctypes.c_size_t()
    assert ctypes.windll.kernel32.GetProcessAffinityMask(
        ctypes.c_void_p(-1), ctypes.byref(aff), ctypes.byref(available)
    )
    assert aff.value == 0xFFFFFFFF
    meta = dict(
        layout=opt.layout_batch_size,
        device=opt.accelerator_options.device,
        ocr=type(ocr).__name__,
        flags=[
            opt.generate_page_images,
            opt.generate_picture_images,
            opt.generate_parsed_pages,
        ],
        recipe=hashed(opt.model_dump(mode="json", serialize_as_any=True)),
        threads=4,
        worker=1,
        aff=aff.value,
        inputs=hashed(ref),
        explicit_previous=args.previous,
    )
    print(meta, flush=True)
    with args.output.open("x", encoding="utf8") as out:
        print(json.dumps(meta), file=out, flush=True)
        for key in sorted(batch, key=lambda k: k not in ("P06", "P07")):
            start = time.perf_counter()
            begin = time.process_time()
            result = converter.convert(batch[key])
            elapsed = time.perf_counter() - start
            cpu = time.process_time() - begin
            mem = (ctypes.c_size_t * 9)()
            assert ctypes.windll.psapi.GetProcessMemoryInfo(
                ctypes.c_void_p(-1), ctypes.byref(mem), ctypes.sizeof(mem)
            )
            row = dict(
                k=key,
                sec=elapsed,
                cpu=cpu,
                peak=round(mem[1] / 2**20, 2),
                rss=round(mem[2] / 2**20, 2),
                **record(result),
                **details(result),
            )
            print(json.dumps(row), file=out, flush=True)
            print(key, round(elapsed, 3), flush=True)
            del result, row


if __name__ == "__main__":
    main()
