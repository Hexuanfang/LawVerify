"""LawVerify 的扫描件预处理。只检查和渲染 PDF，不调用 Docling。"""

from contextlib import closing
from hashlib import file_digest
from math import isfinite, sqrt
from os import fstat
from pathlib import Path
import sys

from pypdfium2 import PdfDocument
from pypdfium2.raw import FPDF_GetSecurityHandlerRevision, FPDF_PAGEOBJ_IMAGE, FPDF_PAGEOBJ_PATH


MAX_BYTES = 100 * 1024 * 1024
MAX_TEMP_BYTES = 256 * 1024 * 1024


def scan_page(page):
    width, height = page.get_size()
    if not all(isfinite(value) and 1 <= value <= 20_000 for value in (width, height)):
        return False
    with closing(page.get_textpage()) as text:
        if text.count_chars():
            return False
    left, bottom, right, top = page.get_bbox()
    images = []
    for obj in page.get_objects():
        if obj.type == FPDF_PAGEOBJ_IMAGE:
            images.append(obj.get_bounds())
        elif obj.type != FPDF_PAGEOBJ_PATH:
            return False
    if len(images) != 1:
        return False
    x0, y0, x1, y1 = images[0]
    area = max(0, min(right, x1) - max(left, x0)) * max(0, min(top, y1) - max(bottom, y0))
    return area >= 0.50 * (right - left) * (top - bottom) > 0


def render_pages(pdf, target):
    count = len(pdf)
    if not 2 <= count <= 500 or FPDF_GetSecurityHandlerRevision(pdf.raw) != -1:
        return
    for page in pdf:
        with closing(page):
            if not scan_page(page):
                return
    size = 0
    for index, page in enumerate(pdf, 1):
        with closing(page):
            width, height = page.get_size()
            scale = min(2.25, 3000 / max(width, height), sqrt(6_000_000 / (width * height)))
            with closing(page.render(scale=scale)) as bitmap, bitmap.to_pil().convert('RGB') as image:
                if max(image.size) > 3000 or image.width * image.height > 6_000_000:
                    return
                dest = target / f'page-{index}.png'
                image.save(dest, compress_level=1)
                size += dest.stat().st_size
                if size > MAX_TEMP_BYTES:
                    return
    print(count, flush=True)


def render(source, target, expected):
    with source.open('rb') as file:
        if fstat(file.fileno()).st_size > MAX_BYTES or file.read(5) != b'%PDF-':
            return
        file.seek(0)
        if file_digest(file, 'sha256').hexdigest() != expected:
            return
        file.seek(0)
        with PdfDocument(file) as pdf:
            render_pages(pdf, target)


render(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
