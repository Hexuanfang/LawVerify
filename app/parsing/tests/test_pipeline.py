from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

from PIL import Image, ImageDraw

from parsing.adapter.hybrid import ResolvedDocument
from parsing.adapter.hybrid_regions import Block, Grid, GridCell
from parsing.adapter.merge import Decision
from parsing.adapter.pipeline import digest_file, pending_regions, project_conversion, run_regions


class PipelineTests(TestCase):
    def test_cloud_default_records_region_and_local_only_never_sends(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "scan.png"
            image = Image.new("RGB", (256, 256), "white")
            ImageDraw.Draw(image).rectangle((30, 30, 220, 60), fill="black")
            image.save(source)
            digest = digest_file(source)
            local = {"sha256": digest, "status": "success", "document": {"pages": {"1": {"size": {"width": 256, "height": 256}}}}}
            calls = []

            class Client:
                def request(self, crop, *, source_sha256, authorized):
                    calls.append((crop.page, source_sha256, authorized))
                    return {"request_id": "test-request", "status": "unknown", "cost_usd": None, "seconds": 1}

            result = run_regions(source, local, client=Client())
            self.assertEqual(calls, [(1, digest, True)])
            self.assertEqual(result["requests"][0]["status"], "unknown")
            result = run_regions(source, local, client=Client(), cloud=False)
            self.assertEqual(result["requests"][0]["status"], "cloud_disabled")
            self.assertEqual(len(calls), 1)

    def test_table_projection_preserves_columns_and_pending_text(self):
        from docling_core.types.doc import DoclingDocument, Size

        document = DoclingDocument(name="test")
        document.add_page(1, Size(width=100, height=100))
        conversion = SimpleNamespace(document=document)
        conversion.model_copy = lambda *, update: SimpleNamespace(**update)
        grid = Grid(2, 2, (GridCell(0, 0, 1, 1, "交易", True), GridCell(0, 1, 1, 1, "金额", True),
                           GridCell(1, 0, 1, 1, "A001"), GridCell(1, 1, 1, 1, "123.45")))
        table = Block(1, (.1, .1, .9, .4), "glm/table", "table", grid.text(), 0, grid, "hybrid")
        disputed = Block(1, (.1, .6, .9, .9), "glm/disputed", "text", "待核金额999", 1, source="glm")
        decisions = [Decision(1, table.bbox, (), (table.ref,), "rebuild_table", "checked", {}),
                     Decision(1, disputed.bbox, (), (disputed.ref,), "needs_review", "金额冲突", {})]
        resolved = ResolvedDocument("", [table, disputed], decisions, [], 0, 0, 0, "needs_review", [])
        regions = {"pages": [{"number": 1, "blank": False}]}
        pending = pending_regions(resolved, regions)
        projected = project_conversion(conversion, resolved, regions, pending).document
        self.assertEqual([item.text for item in projected.texts], ["待核金额999"])
        self.assertEqual(pending[0]["reason"], "金额冲突")
        self.assertEqual(len(projected.tables), 1)
        self.assertEqual([(c.start_col_offset_idx, c.text) for c in projected.tables[0].data.table_cells],
                         [(0, "交易"), (1, "金额"), (0, "A001"), (1, "123.45")])
        self.assertEqual(projected.tables[0].prov[0].page_no, 1)

    def test_pending_without_merge_preserves_native_document(self):
        from docling_core.types.doc import DocItemLabel, DoclingDocument, Size

        document = DoclingDocument(name="local")
        document.add_page(1, Size(width=100, height=100))
        document.add_text(DocItemLabel.TEXT, "本地已识别内容")
        conversion = SimpleNamespace(document=document)
        regions = {"pages": [{"number": 1, "blank": False}]}
        resolved = ResolvedDocument("", [], [], [], 0, 0, 0, "needs_review", [])
        pending = pending_regions(resolved, regions)
        self.assertTrue(pending)
        self.assertIs(project_conversion(conversion, resolved, regions, pending), conversion)
        self.assertEqual(document.texts[0].text, "本地已识别内容")

    def test_single_file_pending_is_successful_execution_with_status(self):
        import json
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
