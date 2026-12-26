"""直接调用基础动作，检查专业模块加载边界和原文映射。"""
from pathlib import Path
import subprocess
import sys
import unittest

from harness.evidence_harness.runtime.skill_runtime import foundation, invoke_skill, skill_handler


class FoundationSkillsTests(unittest.TestCase):
    def test_standalone_actions_without_professional_skills(self):
        app = Path(__file__).resolve().parents[2]
        script = """
from types import SimpleNamespace as NS
import sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/harness"]
from evidence_harness.runtime.skill_runtime import invoke_skill, preload_foundations
assert len(preload_foundations()) == 9
text = "甲公司支付100元。"
block = dict(id="a", text=text, limitations=[], kind="fact", segments=[{"body_index": 1}])
report = dict(blocks=[block], limitations=[])
assert invoke_skill("F1", "project", text)["fields"][0]["value"] == "100元"
assert invoke_skill("F2", "coverage", report, [block], {})["units"][0]["status"] == "UNPROCESSED"
assert invoke_skill("F3", "field", "amount", "100元")["value"] == "100"
assert invoke_skill("F4", "events", NS(profile_section=lambda _: None), {}, {}, {}, {}) == ([], [], [])
run = NS(call=lambda fn, timeout: fn(timeout), retrieval=NS(search=lambda query, timeout: []),
         settings=NS(retrieval=NS(timeout=1)), authority=NS(materials={}))
assert invoke_skill("F5", "supplement", run, text) == ([], None)
check = dict(anchors=[{"utf16": {"quote": text}}], sources=[{"verdict": "CONFLICT"}], all_necessary_supported=True)
assert invoke_skill("F6", "verified_fact", {}, check, text, "100元")["status"] == "CONFLICT"
run.settings = NS(model=NS(timeout=2), allow_model_transfer=True)
run.call = lambda fn, timeout, **kw: fn(timeout)
run.model = NS(call=lambda stage, payload, timeout: {"stage": stage})
run.progress = run.procedure = run.case_context = None
assert invoke_skill("F7", "evaluate", run, "assess", {}, None, None, False) == {"stage": "assess"}
provider = NS(statute=lambda name, timeout: (name, timeout))
assert invoke_skill("F8", "resolve", NS(legal_sources=provider), "statute", ("fixture",), 2) == ("fixture", 2)
assert invoke_skill("F9", "verify", None, {}, {"evidence_id": "missing"}) is None
assert not [key for key in sys.modules if ".skills.harness-verify-" in key or ".skills.harness-recalculate-" in key]
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", script, str(app)],
                                cwd=app, capture_output=True, encoding="utf8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ocr_offsets_and_original_anchors(self):
        text = "𠮷１，０００．５０元\t１ ２ ３元\n２４\t元"
        result = invoke_skill("F1", "project", text, revision="v1")
        amount, spaced = result["fields"]
        self.assertEqual(amount["value"], "1000.50元")
        self.assertEqual(amount["utf16"], [2, 11])
        self.assertEqual(amount["source_offsets"], [1, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual(spaced["value"], "123元")
        self.assertEqual(spaced["source_offsets"], [11, 13, 15, 16])
        fields = invoke_skill("F3", "fields", {"anchors": [{"quote": text, "start": 10}]})
        amounts = [field for field in fields if field["name"] == "amount"]
        self.assertEqual([item["value"] for item in amounts], ["1000.50", "123"])
        self.assertEqual(amounts[0]["anchor"], {"start": 12, "end": 21, "quote": "１，０００．５０元"})
        self.assertFalse(invoke_skill("F1", "project", text, limitations=["OCR"])["complete"])
        self.assertFalse(invoke_skill("F1", "project", "１２元", segments=[{"start": 0, "end": 1}])["complete"])

    def test_old_and_new_entry_points_match(self):
        expected = invoke_skill("F3", "field", "amount", "人民币120元")
        self.assertEqual(foundation("F3", "amount", "人民币120元"), expected)
        self.assertEqual(skill_handler("harness-claim-normalization", "field")("amount", "人民币120元"), expected)
        old = skill_handler("harness-verify-evidence", "batch")
        self.assertEqual(old.__name__, "verify_batch_evidence")
