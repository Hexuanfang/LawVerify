import ctypes
import gc
import hashlib
import json
import logging
import sys
import time
from pathlib import Path

import numpy as np
from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

import docling
from benchmarks._records import hashed, inputs as load_inputs, record
from docling._cpu20.layout import _Projection
from docling.datamodel.accelerator_options import AcceleratorOptions
from docling.datamodel.backend_options import ThreadedDoclingParseBackendOptions
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import (
    RapidOcrOptions,
    ThreadedPdfPipelineOptions,
)
from docling.datamodel.settings import settings
from docling.document_converter import (
    DocumentConverter,
    ImageFormatOption,
    PdfFormatOption,
)
from docling.models.stages.ocr.rapid_ocr_model import RapidOcrModel
from docling.utils._inference_cache import _PredictionCache

if len(sys.argv) != 3 or not __debug__:
    raise SystemExit("measure.py INPUT_DIR NEW_JSONL")
repo = Path(__file__).resolve().parents[1]
root = Path(sys.argv[1]).resolve()
target = Path(sys.argv[2]).resolve()
assert root.is_dir() and not target.exists()
logging.disable(logging.CRITICAL)
assert Path(docling.__file__).resolve().is_relative_to(repo)
assert all(Path(v).resolve().is_relative_to(repo) for v in sys.path)
assert Path(sys.executable).resolve().is_relative_to(repo)


def create():
    settings.debug.profile_pipeline_timings = True
    opt = ThreadedPdfPipelineOptions(
        accelerator_options=AcceleratorOptions(device="cpu", num_threads=4),
        artifacts_path=repo / "models",
        ocr_options=RapidOcrOptions(backend="onnxruntime", lang=[]),
        generate_page_images=True,
        generate_picture_images=True,
        do_table_structure=True,
        layout_batch_size=1,
        generate_parsed_pages=True,
    )
    c = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_options=opt,
                backend_options=ThreadedDoclingParseBackendOptions(parser_threads=4),
            ),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=opt),
        }
    )
    c.initialize_pipeline(InputFormat.PDF)
    return c, next(iter(c.initialized_pipelines.values()))


def rss():
    arr = (ctypes.c_size_t * 9)()
    assert ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(-1), ctypes.byref(arr), ctypes.sizeof(arr)
    )
    return round(arr[1] / 2**20)


def emit(**row):
    print(json.dumps(row), file=out, flush=True)
    print(row.get("k", "start"), round(row.get("sec", 0), 3), flush=True)


def clear_cache(pipe):
    m = pipe.ocr_model
    for obj, name in [
        (m, "_line_cache"),
        (m.reader, "_covered_boxes"),
        (m.reader, "_empty_detections"),
        (pipe.layout_model.engine, "_batch_cache"),
        (pipe.table_model, "_grid_cache"),
    ]:
        value = getattr(obj, name, None)
        if value is not None:
            setattr(
                obj,
                name,
                _PredictionCache(max_entries=value._max_entries, budget=value._budget),
            )


det = []
layout = []
rec = []


def collect_layout(module, args, output):
    layout.append(
        hashlib.sha256(
            output.logits.numpy().tobytes() + output.pred_boxes.numpy().tobytes()
        ).hexdigest()
    )


orig = OrtInferSession.__call__


def measured(self, x):
    global hash_time
    y = orig(self, x)
    begin = time.perf_counter()
    if y.ndim == 4 and y.shape[1] == 1:
        assert y.dtype == np.float32
        det.append((tuple(y.shape), hashlib.sha256(y).hexdigest()))
    elif y.ndim == 3 and y.shape[-1] == 18710:
        assert y.dtype == np.float32
        rec.append((tuple(y.shape), hashlib.sha256(y).hexdigest()))
    hash_time += time.perf_counter() - begin
    return y


hash_time = 0


def run(key):
    global hash_time
    for pipe in c.initialized_pipelines.values():
        if isinstance(pipe, type(p)) and isinstance(pipe.ocr_model, RapidOcrModel):
            clear_cache(pipe)
    gc.collect()
    layout.clear()
    det.clear()
    rec.clear()
    hash_time = 0
    start = time.perf_counter()
    begin = time.process_time()
    result = c.convert(inputs[key], raises_on_error=False)
    elapsed = time.perf_counter() - start
    cpu = time.process_time() - begin
    mem = rss()
    emit(
        k=key,
        sec=elapsed,
        cpu=cpu,
        peak=mem,
        hash_s=hash_time,
        layout_raw=hashed(sorted(layout)),
        layout_calls=len(layout),
        raw=hashed(sorted(det)),
        unordered_set=hashed(sorted(set(det))),
        distinct=len(set(det)),
        n_det=len(det),
        rec_raw=hashed(sorted(rec)),
        rec_calls=len(rec),
        values=sum(int(np.prod(shape)) for shape, h in rec),
        lines=sum(shape[0] for shape, h in rec),
        **record(result),
    )


ref = json.loads((repo / "benchmarks/inputs.json").read_text("utf8"))
inputs = load_inputs(root, ref)
aff = ctypes.c_size_t()
available = ctypes.c_size_t()
assert ctypes.windll.kernel32.GetProcessAffinityMask(
    ctypes.c_void_p(-1), ctypes.byref(aff), ctypes.byref(available)
)
assert aff.value == 0xFFFFFFFF
c, p = create()
model = p.layout_model.engine._model
model.register_forward_hook(collect_layout)
OrtInferSession.__call__ = measured
for source in (
    "ocr/sources/ocr_test.pdf",
    "docx/sources/word_sample.docx",
    "md/sources/line_breaks.md",
):
    c.convert(repo / "tests/data" / source)
reader = p.ocr_model.reader
assert reader is p.ocr_model._cpu_reader
threads = reader.cfg.EngineConfig.onnxruntime.intra_op_num_threads
assert (
    threads == 4
    and not p.ocr_model.options.detect_orientation
    and det
    and layout
    and rec
)
workers = reader._region_workers
assert workers == 1
assert sum(isinstance(x, _Projection) for x in model.modules()) == 36
assert reader._native_det and reader._native_rec
with target.open("x", encoding="utf8") as out:
    emit(
        threads=threads,
        workers=workers,
        aff=aff.value,
        baseline=False,
        input_hashes=ref,
    )
    for key in sorted(inputs, key=lambda k: k not in ("P06", "P07")):
        run(key)
    foreign = [
        name
        for name, m in list(sys.modules.items())
        if (f := getattr(m, "__file__", None))
        and Path(f).is_absolute()
        and not Path(f).resolve().is_relative_to(repo)
    ]
    assert not foreign, foreign
