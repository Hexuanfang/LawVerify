from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from parsing.adapter.glm_ocr import Crop, VisualSource, crop_image, response_blocks
from parsing.adapter.hybrid_regions import Region, parse_table


class LayoutTests(TestCase):
    def test_crop_coordinates_round_trip_and_wrong_dialect(self):
        image = Image.new("RGB", (1000, 800), "white")
        crop = crop_image(image, Region(2, (.2, .25, .6, .75), ("table",)))
        response = {"data_info": {"num_pages": 1, "pages": [{"width": 400, "height": 400}]},
                    "layout_details": [[{"index": 0, "label": "text", "bbox_2d": [100, 100, 200, 300],
                                         "width": 400, "height": 400, "content": "example"}]]}
        block = response_blocks(response, crop, "test")[0]
        self.assertEqual(block.page, 2)
        for a, b in zip(block.bbox, (.3, .375, .4, .625), strict=True):
            self.assertAlmostEqual(a, b)
        response["layout_details"][0][0]["bbox_2d"] = [.1, .1, .9, .9]
        with self.assertRaises(ValueError):
            response_blocks(response, crop, "test")

    def test_small_crop_resamples_without_expanding_authorized_bounds(self):
        image = Image.new("RGB", (1000, 1000), "white")
        region = Region(1, (.2, .2, .25, .25), ("small_text",))
        crop = crop_image(image, region)
        self.assertEqual(crop.bbox, region.bbox)
        self.assertEqual((crop.width, crop.height), (256, 256))

    def test_table_spans_and_unsafe_html(self):
        grid = parse_table('<table><tr><th rowspan="2">A</th><th>B</th></tr><tr><td>10</td></tr></table>')
        self.assertEqual((grid.rows, grid.cols), (2, 2))
        self.assertEqual(grid.cells[-1].col, 1)
        self.assertEqual(parse_table(grid.html()), grid)
        for invalid in ('<table><tr><td rowspan="9999">A</td></tr></table>',
                        '<table><tr><td><script>x</script></td></tr></table>'):
            with self.assertRaises(ValueError):
                parse_table(invalid)

    def test_pdf_render_without_context_manager_assumption(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "one.pdf"
            Image.new("RGB", (120, 80), "white").save(path, "PDF")
            with VisualSource(path, sha256(path.read_bytes()).hexdigest()) as source:
                self.assertEqual(source.page_count, 1)
                self.assertEqual(source.media(1, []), "scan")
                image = source.render(1)
                self.assertEqual(image.size[0] / image.size[1], 1.5)

    def test_invalid_table_does_not_discard_valid_neighboring_text(self):
        crop = Crop(1, (0, 0, 1, 1), b"", "image/png", 100, 100)
        response = {"data_info": {"num_pages": 1, "pages": [{"width": 100, "height": 100}]}, "layout_details": [[
            {"index": 0, "label": "table", "bbox_2d": [10, 10, 90, 60], "width": 100, "height": 100,
             "content": "<table><tr><td rowspan='99'>X</td></tr></table>"},
            {"index": 1, "label": "text", "bbox_2d": [10, 70, 90, 90], "width": 100, "height": 100, "content": "Title"}]]}
        invalid = []
        blocks = response_blocks(response, crop, "test", invalid_blocks=invalid)
        self.assertEqual([b.text for b in blocks], ["Title"])
        self.assertEqual(invalid[0]["bbox"], (.1, .1, .9, .6))
        with self.assertRaises(ValueError):
            response_blocks(response, crop, "test")

    def test_noisy_png_uses_high_quality_jpeg_without_geometry_change(self):
        import numpy as np
        image = Image.fromarray(np.random.default_rng(7).integers(0,256,(550,650,3),dtype=np.uint8),"RGB")
        crop = crop_image(image, Region(1, (0, 0, 1, 1), ("scan",)))
        self.assertEqual(crop.mime, "image/jpeg")
        self.assertEqual((crop.width, crop.height), (650, 550))
        self.assertEqual(crop.bbox, (0, 0, 1, 1))

    def test_single_file_pending_is_successful_execution_with_status(self):
        from parsing.parse import main

        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.pdf"
            source.write_bytes(b"test pdf")
            result = SimpleNamespace(status="needs_review", regions={"policy_version": "test"})
            output = StringIO()
            with patch("parsing.adapter.cache.parse_cached_visual", return_value=result), \
                    patch("sys.argv", ["parse", str(source), "--local-only"]), redirect_stdout(output):
                self.assertEqual(main(), 0)
            self.assertEqual(json.loads(output.getvalue())["status"], "needs_review")
