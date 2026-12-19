import sys
from pathlib import Path

import docling
from docling._cpu20.layout import _Projection
from docling.datamodel.base_models import InputFormat
from docling.document_converter import DocumentConverter
from docling.models.stages.ocr.auto_ocr_model import OcrAutoModel

root = Path(__file__).resolve().parents[1]
assert Path(docling.__file__).resolve().is_relative_to(root)
assert all(Path(p).is_relative_to(root) for p in sys.path)
print(sys.executable, docling.__file__, flush=True)
c = DocumentConverter()
c.initialize_pipeline(InputFormat.PDF)
p = next(iter(c.initialized_pipelines.values()))
m = p.ocr_model
if isinstance(m, OcrAutoModel):
    m = m._engine
print(type(m), p.pipeline_options.layout_batch_size, flush=True)
model = p.layout_model.engine._model
layers = [x for x in model.modules() if isinstance(x, _Projection)]
print("projections", len(layers), flush=True)
for rel in (
    "tests/data/ocr/sources/ocr_test.pdf",
    "tests/data/pdf/sources/normal_4pages.pdf",
):
    result = c.convert(root / rel)
    print(
        result.status,
        len(result.pages),
        len(result.document.export_to_markdown(traverse_pictures=True)),
        flush=True,
    )
    assert result.status.value == "success" and not result.errors
print(m.reader._native_det, m.reader._native_rec, m.reader._region_workers, flush=True)
assert len(layers) == 36 and m.reader._native_det and m.reader._native_rec
