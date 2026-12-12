import unittest
from io import BytesIO
from unittest.mock import patch

import numpy as np
from docx import Document

from worker.material import parse_material
from worker.ocr import OcrLine, merge_ocr_lines
from worker.provenance import MatchRequest, rank_candidates
from worker.semantic import analyze, merge_sentences, read_word


class DoclingWorkerTests(unittest.TestCase):
    def test_docx_structure_and_chunk_boundaries(self):
        doc = Document()
        doc.add_heading("付款", 1)
        doc.add_paragraph("已经付款。收据已出具。")
        doc.add_heading("交货", 1)
        doc.add_paragraph("下周交货。")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "交付清单"
        table.cell(0, 1).text = "状态"
        table.cell(1, 0).text = "附件"
        table.cell(1, 1).text = "已收到"
        stream = BytesIO()
        doc.save(stream)
        data = stream.getvalue()
        artifact = parse_material(data, ".docx")
        self.assertEqual(artifact["status"], "ready")
        self.assertEqual(artifact["segments"][-1]["kind"], "table")
        self.assertIn("交付清单", artifact["segments"][-1]["text"])
        sentences = analyze(read_word(data, suffix=".docx", allow_legacy=False))
        chunks = merge_sentences(sentences, [[1, 0]] * len(sentences), threshold=0.84, max_chars=600)
        self.assertEqual([chunk.headings for chunk in chunks], [("付款",), ("交货",), ("交货",)])
        self.assertEqual((chunks[0].start, chunks[0].end), (1, 2))

    def test_matching_uses_original_indexes_and_at_most_three(self):
        request = MatchRequest(
            queries=["转账50000元", "没有对应的保修期限"],
            segments=["好了", "转账人民币伍万元整", "收到付款五万元", "付款50000元", "转账50000元", "转账60000元"],
        )
        matches = rank_candidates(request, np.array([[1., 0.], [0., 1.]]),
                                  np.array([[1., 0.]] * len(request.segments)))
        self.assertEqual([item.segment for item in matches[0]], [1, 2, 3])
        self.assertEqual({item.basis for item in matches[0]}, {"amount"})
        self.assertEqual(matches[1], [])

    def test_refund_condition_filters_similar_wrong_terms(self):
        request = MatchRequest(
            queries=["如果没过第一轮考试, 出示分数单即可拿回所有学费。"],
            segments=["通过初试, 凭成绩单全额退费。", "未通过初试, 凭成绩单全额退费。"],
        )
        (matches,) = rank_candidates(request, np.array([[1.]]), np.array([[0.99], [0.91]]))
        self.assertEqual([(item.segment, item.basis) for item in matches], [(1, "refund_terms")])

    def test_text_match_reports_numeric_and_negation_differences(self):
        request = MatchRequest(
            queries=["乙方不得在设备验收后30天内交付上述技术服务资料。"],
            segments=["乙方应在设备验收后60天内交付上述技术服务资料。"],
        )
        ((candidate,),) = rank_candidates(request, np.array([[1.]]), np.array([[0.94]]))
        self.assertEqual(candidate.basis, "text")
        self.assertCountEqual(candidate.differences, ["数字不一致", "否定或限制措辞不同"])

    def test_ocr_segments_keep_source_line_indexes(self):
        lines = [
            OcrLine("我现在需要用钱。你尽快给我", 0.95, 0.12, 0.10, 0.78, 0.13),
            OcrLine("一下。", 0.99, 0.12, 0.14, 0.31, 0.17),
        ]
        self.assertEqual(merge_ocr_lines(lines)[0].line_indexes, (0, 1))

    def test_empty_and_unsupported_formats(self):
        self.assertEqual(parse_material(b" ", ".txt")["status"], "needs_input")
        invalid = parse_material(b"image", ".png")
        self.assertEqual(invalid["coverage"]["gaps"], [{"page": 1, "reason": "unreadable"}])
        self.assertTrue(invalid["warnings"])
        with self.assertRaisesRegex(ValueError, "不支持"):
            parse_material(b"anything", ".exe")

    @patch("worker.material.recognize")
    def test_image_import_runs_ocr_and_keeps_the_original_coordinates(self, recognize):
        locator = {"page": 1, "box": [0.1, 0.2, 0.6, 0.3], "boxes": [[0.1, 0.2, 0.6, 0.3]]}
        recognize.return_value = ([('ocr', '付款五万元', locator)], None)
        data = b"image"
        artifact = parse_material(data, ".png")
        recognize.assert_called_once_with(data, 1)
        self.assertEqual(artifact["status"], "ready")
        self.assertEqual(artifact["segments"][0]["locator"], locator)
        self.assertEqual(artifact["coverage"]["readablePages"], [1])


if __name__ == "__main__":
    unittest.main()
