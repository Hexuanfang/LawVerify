from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from time import sleep
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image, ImageChops, ImageDraw, ImageStat
import numpy as np
import pypdfium2 as pdfium

from parsing.adapter.document_ocr import EDGE_PARALLEL_REQUESTS, EdgeRegion, _append_edges, parse_document, image_chunk, _render_for_check, _suppress_duplicate_margins
from parsing.adapter.hybrid_regions import FULL_PAGE, Block


def layout(index, label, content, width=100, height=200):
    return {"index": index, "label": label, "content": content, "bbox_2d": [10, 20, 90, 100],
            "width": width, "height": height}


class DocumentOCRTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_ocr_pending_reasons_keep_only_known_gateway_and_dispatch_details(self):
        import os
        from desktop_backend.task_cost import DispatchError
        from parsing.adapter.glm_ocr import GlmOcr
        source = self.root / "test.png"
        Image.new("RGB", (100, 200), "white").save(source)
        digest = sha256(source.read_bytes()).hexdigest()
        with patch.dict(os.environ, {"LAWVERIFY_DESKTOP_GATEWAY": "1"}):
            client = GlmOcr("test", self.root)

        def rejected(*args, before_send):
            before_send()
            payload = b'{"error":{"code":"POINTS_INSUFFICIENT","message":"private"}}'
            raise HTTPError("https://gateway.invalid", 403, "private", {}, BytesIO(payload))

        for failure, expected in [(rejected, "积分不足"), (DispatchError("CASE_ACCOUNT_MISMATCH"), "账号不一致"),
                                  (ValueError("private"), "识别请求未发出")]:
            with patch.object(client, "_gateway_request", side_effect=failure):
                _, pending, _, _ = parse_document(source, digest, client)
            self.assertIn(expected, pending[0]["reason"])
            self.assertNotIn("private", str(pending))

    def test_rendered_page_keeps_rgb_pixels_after_pdf_close(self):
        source = self.root / "colored.pdf"
        Image.new("RGB", (81, 120), (23, 89, 172)).save(source, "PDF", resolution=72)
        with pdfium.PdfDocument(source) as pdf:
            with closing(pdf[0]) as page:
                with closing(page.render(scale=3.0)) as bitmap:
                    expected = bitmap.to_pil().convert("RGB")
            rendered = _render_for_check(pdf, 1)
        self.assertEqual(rendered.mode, "RGB")
        self.assertEqual(rendered.size, expected.size)
        self.assertEqual(rendered.tobytes(), expected.tobytes())

    def scan_fixture(self, filename, count, *, native_last=False):
        source = self.root / filename
        with pdfium.PdfDocument.new() as pdf:
            for index in range(count):
                page = pdf.new_page(100 + index, 200)
                if not native_last or index != count - 1:
                    image = Image.new("RGB", (300, 600), "white")
                    ImageDraw.Draw(image).rectangle((90, 210, 180, 330), fill="blue")
                    buffer = BytesIO()
                    image.save(buffer, "JPEG", quality=100)
                    buffer.seek(0)
                    obj = pdfium.PdfImage.new(pdf)
                    obj.load_jpeg(buffer, inline=True)
                    obj.set_matrix(pdfium.PdfMatrix(100 + index, 0, 0, 200, 0, 0))
                else:
                    from ctypes import c_ushort
                    from pypdfium2 import raw

                    obj = pdfium.PdfTextObj(raw.FPDFPageObj_NewTextObj(pdf, b"Helvetica", 12))
                    self.assertTrue(raw.FPDFText_SetText(obj, (c_ushort * 5)(84, 101, 120, 116, 0)))
                    obj.set_matrix(pdfium.PdfMatrix(1, 0, 0, 1, 30, 100))
                page.insert_obj(obj)
                page.gen_content()
                if index == count - 1 and not native_last:
                    page.set_rotation(90)
                page.close()
            pdf.save(source)
        return source

    def test_scan_pdf_is_compressed_in_bounded_batches_with_original_geometry(self):
        source = self.scan_fixture("scanned.pdf", 11)
        original = source.read_bytes()
        calls = []

        class Client:
            def request_document(self, chunk, *, expected_pages, **_):
                calls.append((chunk.page, expected_pages, chunk.data))
                with pdfium.PdfDocument(chunk.data) as compressed:
                    sizes = [compressed.get_page_size(i) for i in range(expected_pages)]
                pages = [{"width": w, "height": h} for w, h in sizes]
                details = [[{**layout(0, "text", f"Page {chunk.page + i}", w, h),
                             "bbox_2d": [.1*w, .1*h, .9*w, .9*h]}] for i, (w, h) in enumerate(sizes)]
                return {"request_id": "scan", "status": "success", "response": {
                    "data_info": {"num_pages": expected_pages, "pages": pages}, "layout_details": details}}

        digest = sha256(original).hexdigest()
        result, pending, _, _ = parse_document(source, digest, Client())
        calls.sort(key=lambda row: row[0])
        self.assertEqual([(page, count) for page, count, _ in calls], [(1, 10), (11, 1)])
        self.assertEqual(pending, [])
        with pdfium.PdfDocument(original) as initial:
            for start, count, data in calls:
                self.assertLessEqual(len(data), 12 * 1024**2)
                with pdfium.PdfDocument(data) as compressed:
                    self.assertEqual(len(compressed), count)
                    for offset in range(count):
                        index = start - 1 + offset
                        self.assertEqual(compressed.get_page_size(offset), initial.get_page_size(index))
                        before, after = initial[index], compressed[offset]
                        before_bitmap, after_bitmap = before.render(), after.render()
                        try:
                            diff = ImageChops.difference(before_bitmap.to_pil().convert("RGB"),
                                                         after_bitmap.to_pil().convert("RGB"))
                            self.assertLess(max(ImageStat.Stat(diff).mean), 3)
                        finally:
                            before_bitmap.close()
                            after_bitmap.close()
                            before.close()
                            after.close()
                        item = result.document.texts[index]
                        self.assertEqual(item.prov[0].page_no, index + 1)
                        width, height = initial.get_page_size(index)
                        normalized = item.prov[0].bbox.normalized(result.document.pages[index + 1].size)
                        for actual, expected in zip(normalized.as_tuple(), (.1, .1, .9, .9), strict=True):
                            self.assertAlmostEqual(actual, expected)
                        self.assertEqual((result.document.pages[index + 1].size.width,
                                          result.document.pages[index + 1].size.height), (width, height))
        self.assertEqual(source.read_bytes(), original)
        first_calls = calls[:]
        calls.clear()
        parse_document(source, digest, Client())
        self.assertEqual(sorted(calls, key=lambda row: row[0]), first_calls)
        calls.clear()
        parse_document(source, digest, Client(), supplement=True)
        self.assertEqual([(page, count) for page, count, _ in calls], [(i, 1) for i in range(1, 12)])
        calls.clear()
        with patch("parsing.adapter.document_ocr.SCAN_CHUNK_BYTES", 1):
            parse_document(source, digest, Client())
        self.assertEqual(sorted((page, count) for page, count, _ in calls), [(i, 1) for i in range(1, 12)])

    def test_capacity_is_queried_only_when_the_scan_actually_splits(self):
        source = self.scan_fixture("short.pdf", 2)
        digest = sha256(source.read_bytes()).hexdigest()
        requests = []
        checks = []

        class Client:
            @property
            def scan_workers(self):
                checks.append(True)
                return 1

            def request_document(self, chunk, *, expected_pages, **_):
                requests.append((chunk.page, expected_pages))
                return {"request_id": "single", "status": "rejected"}

        parse_document(source, digest, Client())
        self.assertEqual(requests, [(1, 2)])
        self.assertEqual(checks, [])
        requests.clear()
        with patch("parsing.adapter.document_ocr.SCAN_CHUNK_BYTES", 1):
            parse_document(source, digest, Client())
        self.assertEqual(requests, [(1, 1), (2, 1)])
        self.assertEqual(checks, [True])

    def test_scan_batches_run_four_requests_and_replenish_before_first_finishes(self):
        source = self.scan_fixture("parallel.pdf", 5)
        digest = sha256(source.read_bytes()).hexdigest()
        lock, first_batches, last_started = Lock(), Barrier(4, timeout=5), Event()
        active, peak = 0, 0
        arrivals, events = [], []
        test = self

        class Client:
            def request_document(self, chunk, **_):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    if chunk.page <= 4:
                        first_batches.wait()
                    if chunk.page == 1:
                        test.assertTrue(last_started.wait(5), "completed requests should free a slot immediately")
                    elif chunk.page == 5:
                        with lock:
                            arrivals.append(chunk.page)
                        last_started.set()
                        return {"request_id": f"r{chunk.page}", "status": "rejected"}
                    with lock:
                        arrivals.append(chunk.page)
                    return {"request_id": f"r{chunk.page}", "status": "rejected"}
                finally:
                    with lock:
                        active -= 1

        with patch("parsing.adapter.document_ocr.SCAN_CHUNK_PAGES", 1):
            _, pending, regions, _ = parse_document(source, digest, Client(), progress=lambda *event: events.append(event))
        self.assertEqual(peak, 4)
        self.assertLess(arrivals.index(5), arrivals.index(1))
        self.assertEqual([row["page"] for row in regions["requests"]], list(range(1, 6)))
        self.assertEqual([row["page"] for row in pending], list(range(1, 6)))
        self.assertEqual(events, [(i, 5, "regions") for i in range(6)])

    def test_scan_pixel_checks_overlap_render_and_isolate_page_failure(self):
        source = self.scan_fixture("pixels.pdf", 3)
        with pdfium.PdfDocument(source) as pdf:
            sizes = [pdf.get_page_size(i) for i in range(3)]
        second_page = Event()
        checked = []

        class Client:
            def request_document(self, chunk, **_):
                return {"request_id": "scan", "status": "success", "response": {
                    "data_info": {"num_pages": 3, "pages": [{"width": w, "height": h} for w, h in sizes]},
                    "layout_details": [[layout(0, "text", f"Page {i}", w, h)]
                                       for i, (w, h) in enumerate(sizes, 1)]}}

        def render(pdf, number):
            image = _render_for_check(pdf, number)
            if number == 2:
                second_page.set()
            return image

        def edges(image, number, blocks):
            checked.append(number)
            if number == 1:
                self.assertTrue(second_page.wait(5))
            if number == 2:
                raise ValueError("invalid page")
            return []

        with patch("parsing.adapter.document_ocr._render_for_check", render), \
                patch("parsing.adapter.document_ocr._edge_regions", edges):
            _, pending, _, _ = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(checked, [1, 2, 3])
        self.assertEqual([row["page"] for row in pending], [2])

    def test_edge_batches_run_serially_and_merge_in_original_order(self):
        regions = [EdgeRegion(i, (.1, .2, .6, .4), Image.new("RGB", (100, 200), "white"), 0, 200)
                   for i in range(1, 5)]
        lock = Lock()
        active, peak = 0, 0

        class Client:
            def request_document(self, chunk, **_):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                try:
                    if chunk.page == 1:
                        sleep(.03)
                    return {"status": "success", "request_id": f"edge-{chunk.page}", "response": {
                        "data_info": {"num_pages": 1, "pages": [{"width": 100, "height": 200}]},
                        "layout_details": [[layout(0, "text", str(chunk.page))]]}}
                finally:
                    with lock:
                        active -= 1

        blocks, receipts, raw_blocks, pending = {i: [] for i in range(1, 5)}, [], [], []
        with patch("parsing.adapter.document_ocr.MAX_CHUNK_PAGES", 1):
            _append_edges(Client(), "digest", regions, blocks, receipts, raw_blocks,
                          lambda *args: pending.append(args), workers=EDGE_PARALLEL_REQUESTS)
        self.assertEqual(peak, 1)
        self.assertEqual([r["page"] for r in receipts], [1, 2, 3, 4])
        self.assertEqual([r["page"] for r in raw_blocks], [1, 2, 3, 4])
        self.assertEqual(pending, [])
        self.assertEqual([blocks[i][0].text for i in range(1, 5)], ["1", "2", "3", "4"])

    def test_mixed_pdf_keeps_original_document(self):
        source = self.scan_fixture("mixed.pdf", 2, native_last=True)
        original = source.read_bytes()
        calls = []

        class Client:
            def request_document(self, chunk, **_):
                calls.append(chunk.data)
                return {"request_id": "mixed", "status": "success", "response": {
                    "data_info": {"num_pages": 2, "pages": [{"width": 100, "height": 200}] * 2},
                    "layout_details": [[layout(0, "text", "scan")], [layout(0, "text", "Text")]]}}

        parse_document(source, sha256(original).hexdigest(), Client())
        self.assertEqual(calls[0], original)

    def test_scan_compression_preserves_native_image_resolution_and_matrix(self):
        from pypdfium2 import raw

        source = self.root / "high-resolution.pdf"
        pixels = np.random.default_rng(54).integers(0, 256, (1024, 1024, 3), dtype=np.uint8)
        with pdfium.PdfDocument.new() as pdf:
            page = pdf.new_page(200, 300)
            bitmap = pdfium.PdfBitmap.from_pil(Image.fromarray(pixels))
            try:
                image = pdfium.PdfImage.new(pdf)
                image.set_bitmap(bitmap)
                image.set_matrix(pdfium.PdfMatrix(120, 0, 0, 140, 27, 41))
                page.insert_obj(image)
                page.gen_content()
                page.set_rotation(90)
            finally:
                bitmap.close()
                page.close()
            pdf.save(source)
        original = source.read_bytes()
        calls = []

        class Client:
            def request_document(self, chunk, **_):
                calls.append(chunk.data)
                return {"request_id": "capture", "status": "rejected"}

        parse_document(source, sha256(original).hexdigest(), Client())
        self.assertEqual(len(calls), 1)
        self.assertLess(len(calls[0]), len(original))
        with pdfium.PdfDocument(original) as before, pdfium.PdfDocument(calls[0]) as after:
            page_before, page_after = before[0], after[0]
            try:
                image_before = next(page_before.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
                image_after = next(page_after.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
                self.assertEqual(image_after.get_px_size(), (1024, 1024))
                self.assertEqual(image_after.get_matrix(), image_before.get_matrix())
                self.assertEqual(image_after.get_bounds(), image_before.get_bounds())
                self.assertEqual(page_after.get_rotation(), page_before.get_rotation())
                self.assertEqual(after.get_page_size(0), before.get_page_size(0))
                self.assertIn("DCTDecode", image_after.get_filters())
            finally:
                page_before.close()
                page_after.close()

    def test_scan_compression_keeps_transparent_image_stream(self):
        from pypdfium2 import raw
        from parsing.adapter.document_ocr import _scan_page

        source = self.root / "transparent-scan.pdf"
        pixels = np.random.default_rng(55).integers(0, 256, (1024, 1024, 4), dtype=np.uint8)
        pixels[:, :, 3] = 100
        with pdfium.PdfDocument.new() as pdf:
            page = pdf.new_page(200, 200)
            bitmap = pdfium.PdfBitmap.from_pil(Image.fromarray(pixels))
            try:
                image = pdfium.PdfImage.new(pdf)
                image.set_bitmap(bitmap)
                image.set_matrix(pdfium.PdfMatrix(200, 0, 0, 200, 0, 0))
                page.insert_obj(image)
                page.gen_content()
            finally:
                bitmap.close()
                page.close()
            pdf.save(source)
        with pdfium.PdfDocument(source) as original:
            with pdfium.PdfDocument(_scan_page(original, 0)) as result:
                before, after = original[0], result[0]
                try:
                    first = next(before.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
                    second = next(after.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]))
                    self.assertEqual(bytes(first.get_data()), bytes(second.get_data()))
                finally:
                    before.close()
                    after.close()

    def test_two_pdf_pages_use_one_request_and_preserve_table_geometry(self):
        from retrieval.doclingrag.parsing.evidence import extract_conversion

        source = self.root / "sample.pdf"
        with pdfium.PdfDocument.new() as pdf:
            for _ in range(2):
                pdf.new_page(100, 200).close()
            pdf.save(source)
        calls = []
        table = ('<table><tr><td>日期</td><td>姓名</td><td>金额</td></tr>'
                 '<tr><td rowspan="2">2025-04-08</td><td>甲某</td><td>100</td></tr>'
                 '<tr><td>乙某</td><td>200</td></tr></table>')

        class Client:
            def request_document(self, crop, *, expected_pages, source_sha256, authorized):
                calls.append((crop.page, expected_pages, crop.mime, authorized))
                return {"request_id": "r1", "status": "success", "response": {
                    "data_info": {"num_pages": 2, "pages": [{"width": 100, "height": 200}] * 2},
                    "layout_details": [[layout(0, "text", "第一份材料")], [layout(0, "table", table)]]}}

        events = []
        result, pending, regions, _ = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client(),
                                                     progress=lambda *event: events.append(event))
        self.assertEqual(calls, [(1, 2, "application/pdf", True)])
        self.assertEqual(events, [(0, 2, "regions"), (2, 2, "regions")])
        self.assertEqual(pending, [])
        self.assertEqual(regions["requests"][0]["page_count"], 2)
        self.assertEqual(result.document.texts[0].prov[0].page_no, 1)
        table_doc = result.document.tables[0]
        self.assertEqual(table_doc.prov[0].page_no, 2)
        self.assertEqual(table_doc.prov[0].bbox.as_tuple(), (10., 20., 90., 100.))
        rows = list(extract_conversion(result, source, source.name, structured=True))
        evidence, record = next((e, r) for e, r in rows if "乙某" in e.text)
        self.assertIn("2025-04-08", evidence.text)
        self.assertTrue(any(c.label == "金额" and evidence.text[c.start:c.end] == "200" for c in record.cells))

    def test_mismatched_response_pages_are_retained_as_pending(self):
        source = self.root / "scan.pdf"
        with pdfium.PdfDocument.new() as pdf:
            pdf.new_page(100, 200).close()
            pdf.new_page(100, 200).close()
            pdf.save(source)

        class Client:
            def request_document(self, *_args, **_kwargs):
                return {"request_id": "r2", "status": "success", "response": {
                    "data_info": {"num_pages": 1, "pages": [{"width": 100, "height": 200}]},
                    "layout_details": [[layout(0, "text", "不应错配")]]}}

        conversion, pending, _, result = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(sorted(conversion.document.pages), [1, 2])
        self.assertEqual([row["page"] for row in pending], [1, 2])
        self.assertEqual(conversion.document.texts, [])
        self.assertEqual(result["status"], "needs_review")

    def test_exif_orientation_is_normalized(self):
        image = self.root / "rotated.jpg"
        raster = Image.new("RGB", (80, 40), "white")
        exif = raster.getexif()
        exif[274] = 6
        raster.save(image, exif=exif)
        with patch.object(Image, "open", wraps=Image.open) as opened:
            chunk = image_chunk(image)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual((chunk.width, chunk.height), (40, 80))
        self.assertEqual(chunk.bbox, FULL_PAGE)

    def test_large_image_uses_smaller_jpeg_without_resizing(self):
        source = self.root / "large.png"
        pixels = np.random.default_rng(42).integers(0, 256, (1024, 1024, 3), dtype=np.uint8)
        Image.fromarray(pixels).save(source)
        original = source.read_bytes()
        self.assertGreater(len(original), 2 * 1024**2)
        chunk = image_chunk(source)
        self.assertEqual(chunk.mime, "image/jpeg")
        self.assertLess(len(chunk.data), len(original))
        self.assertEqual((chunk.width, chunk.height), (1024, 1024))
        self.assertEqual(chunk.bbox, FULL_PAGE)
        with Image.open(BytesIO(chunk.data)) as compressed:
            self.assertEqual(compressed.size, (1024, 1024))
        self.assertEqual(source.read_bytes(), original)

    def test_large_transparent_png_and_small_jpeg_keep_original_encoding(self):
        source = self.root / "transparent.png"
        pixels = np.random.default_rng(43).integers(0, 256, (1024, 1024, 4), dtype=np.uint8)
        Image.fromarray(pixels).save(source)
        original = source.read_bytes()
        self.assertGreater(len(original), 2 * 1024**2)
        chunk = image_chunk(source)
        self.assertEqual((chunk.mime, chunk.data), ("image/png", original))
        small = self.root / "small.jpg"
        Image.new("RGB", (128, 128), "white").save(small, "JPEG")
        self.assertEqual(image_chunk(small).data, small.read_bytes())
        efficient = self.root / "efficient.jpg"
        pixels = np.random.default_rng(56).integers(0, 256, (2048, 2048, 3), dtype=np.uint8)
        Image.fromarray(pixels).save(efficient, "JPEG", quality=70)
        original = efficient.read_bytes()
        self.assertGreater(len(original), 2 * 1024**2)
        self.assertEqual(image_chunk(efficient).data, original)

    def test_missing_header_is_recovered_with_one_batched_request(self):
        from PIL import ImageDraw
        source = self.root / "edge.png"
        image = Image.new("RGB", (400, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((50, 35, 250, 50), fill="black")
        draw.rectangle((50, 225, 250, 250), fill="black")
        draw.rectangle((50, 740, 250, 755), fill="black")
        image.save(source)
        calls = []

        class Client:
            def request_document(self, chunk, *, expected_pages, **_):
                calls.append(expected_pages)
                if len(calls) == 1:
                    return {"request_id": "first", "status": "success", "response": {
                        "data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 800}]},
                        "layout_details": [[{"index": 0, "label": "text", "bbox_2d": [45, 220, 255, 255],
                                             "width": 400, "height": 800, "content": "正文"}]]}}
                # 从补识批次原件获取实际裁剪页尺寸，模拟服务的像素框，覆盖两处缺失。
                with pdfium.PdfDocument(chunk.data) as pdf:
                    sizes = [pdf.get_page_size(i) for i in range(len(pdf))]
                pages, details = [], []
                for (w, h), value in zip(sizes, ("标题", "落款日期"), strict=True):
                    w, h = round(w), round(h)
                    pages.append({"width": w, "height": h})
                    details.append([{"index": 0, "label": "text", "bbox_2d": [10, h*.4, w-10, h*.6],
                                     "width": w, "height": h, "content": value}])
                return {"request_id": "edge", "status": "success", "response": {
                    "data_info": {"num_pages": 2, "pages": pages}, "layout_details": details}}

        result, pending, _, _ = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(calls, [1, 2])
        self.assertEqual(pending, [])
        self.assertEqual([item.text for item in result.document.texts], ["标题", "正文", "落款日期"])

    def test_repeat_headers_removed_but_unique_margin_fields_retained(self):
        pages = {
            1: [Block(1, (.1, .02, .9, .07), "1", "text", "合同  第1页", 0),
                Block(1, (.1, .2, .9, .8), "2", "text", "正文甲", 1)],
            2: [Block(2, (.1, .02, .9, .07), "3", "text", "合同  第2页", 0),
                Block(2, (.1, .2, .9, .8), "4", "text", "正文乙", 1),
                Block(2, (.1, .9, .9, .95), "5", "text", "签章日期：2025-04-08", 2)],
        }
        removed = _suppress_duplicate_margins(pages)
        self.assertEqual([row["text"] for row in removed], ["合同  第2页"])
        self.assertEqual([block.text for block in pages[2]], ["正文乙", "签章日期：2025-04-08"])

    def test_chat_avatar_placeholder_keeps_message_and_quote_relationships(self):
        from PIL import ImageDraw
        from retrieval.doclingrag.parsing.evidence import extract_conversion

        source = self.root / "chat.png"
        image = Image.new("RGB", (400, 800), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((12, 160, 45, 199), fill="red")
        draw.rectangle((355, 320, 388, 359), fill="blue")
        image.save(source)
        rows = [([155, 50, 245, 65], "09:10"), ([55, 145, 90, 160], "甲某"),
                ([18, 168, 39, 190], "甲"), ([58, 170, 250, 195], "请付款100元"),
                ([360, 330, 382, 349], "X"), ([156, 328, 345, 350], "已支付100元"),
                ([158, 365, 340, 385], "引用：请付款100元"),
                ([158, 400, 340, 420], "转账100元")]
        calls = []

        class Client:
            def request_document(self, _chunk, *, expected_pages, **_kwargs):
                calls.append(expected_pages)
                return {"request_id": "chat", "status": "success", "response": {
                    "data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 800}]},
                    "layout_details": [[{"index": i, "label": "text", "bbox_2d": bbox, "content": text,
                                         "width": 400, "height": 800} for i, (bbox, text) in enumerate(rows)]]}}

        conversion, pending, _regions, audit = parse_document(source, sha256(source.read_bytes()).hexdigest(), Client())
        self.assertEqual(calls, [1])
        self.assertEqual(pending, [])
        self.assertEqual(len(audit["avatar_replacements"]), 2)
        self.assertEqual(audit["markdown"].count("[头像]"), 2)
        self.assertIn("X", [block["text"] for block in audit["raw_blocks"]])
        self.assertNotIn("X", [block["text"] for block in audit["blocks"]])
        evidence = list(extract_conversion(conversion, source, source.name, structured=True))
        self.assertEqual([item.text for item, _ in evidence].count("[头像]"), 2)
        records = {item.text: record.key for item, record in evidence}
        self.assertEqual(records["甲某"], records["请付款100元"])
        self.assertEqual(records["已支付100元"], records["引用：请付款100元"])
        self.assertEqual(records["已支付100元"], records["转账100元"])
        self.assertNotEqual(records["请付款100元"], records["已支付100元"])
