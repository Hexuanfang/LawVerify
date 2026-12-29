import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec("docling"), "需要离线建库环境")
class ExtractionTests(unittest.TestCase):
    def test_includes_recovered_text_inside_picture(self):
        from docling_core.types.doc import DocItemLabel, DoclingDocument
        from retrieval.doclingrag.parsing.evidence import extract_evidence

        doc = DoclingDocument(name="截图")
        doc.add_text(
            label=DocItemLabel.TEXT, text="设备 ZX-052", parent=doc.add_picture()
        )
        result = list(extract_evidence(doc, "截图.pdf", ".pdf"))
        self.assertEqual([item.text for item in result], ["设备 ZX-052"])

    def test_pdf_subrows_follow_physical_lines_and_keep_shared_value(self):
        from docling_core.types.doc import BoundingBox, TableCell
        from retrieval.doclingrag.parsing.pdf_rows import PageLine, recover_pdf_row

        def box(col, top, bottom):
            return BoundingBox(l=col * 25, r=col * 25 + 20, t=top, b=bottom)

        def cell(col, text):
            return TableCell(
                bbox=box(col, 7, 24),
                text=text,
                start_row_offset_idx=0,
                end_row_offset_idx=1,
                start_col_offset_idx=col,
                end_col_offset_idx=col + 1,
            )

        cells = [
            cell(0, "4"),
            cell(1, "Alpha Beta"),
            cell(2, "1.25 8.25"),
            cell(3, "2.5 9.5"),
        ]
        lines = [PageLine("4", box(0, 14, 18))]
        for col, top, bottom in [
            (1, "Alpha", "Beta"),
            (2, "1.25", "8.25"),
            (3, "2.5", "9.5"),
        ]:
            lines.extend(
                [PageLine(top, box(col, 8, 12)), PageLine(bottom, box(col, 20, 24))]
            )
        self.assertEqual(
            recover_pdf_row(cells, lambda: lines),
            [["4", "Alpha", "1.25", "2.5"], ["4", "Beta", "8.25", "9.5"]],
        )
        misaligned = [*lines[:-1], PageLine("9.5", box(3, 14, 18))]
        self.assertEqual(
            recover_pdf_row(cells, lambda: misaligned), [[cell.text for cell in cells]]
        )
