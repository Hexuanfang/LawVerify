from dataclasses import replace
import unittest

import test_service as fixtures
import test_appeal_deadline as appeal
from test_harness import FIRST
from test_verify_direction_context import base, http, profile_for, unit


class FragmentAnchorTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()
        self.authority = replace(self.fixture.authority, text=f"📎\n{FIRST}\n{FIRST}")
        self.first = self.authority.text.index(FIRST)
        self.second = self.authority.text.rindex(FIRST)
        first = unit(self.authority, FIRST, subject="甲")
        second = unit(self.authority, FIRST, subject="甲")
        start = len(self.authority.text[:self.second].encode("utf-16-le")) // 2
        second["anchors"] = [{"start": start, "end": start + len(FIRST.encode("utf-16-le")) // 2, "quote": FIRST}]
        self.profile = profile_for(self.authority, {"first": first, "second": second})

    def item(self, key, start):
        return {"fragment_id": key, "fragment": FIRST, "initial_evidence": [{"evidence_id": "receipt-1"}],
                "review_check_ids": [key], "fragment_anchor": {"start": start, "end": start + len(FIRST)}}

    def test_p0_b01_repeated_structured_text_and_wrong_anchor_are_isolated(self):
        valid = [self.item("first", self.first), self.item("second", self.second)]
        wrong = self.item("second", self.first) | {"fragment_id": "wrong"}
        status, result = http(self.fixture, self.authority, base(self.fixture, items=[*valid, wrong]), self.profile)
        self.assertEqual(status, 200)
        first, second, rejected = result["items"]
        self.assertEqual(first["review"]["checks"][0]["anchors"][0]["codepoints"]["start"], self.first)
        self.assertEqual(second["review"]["checks"][0]["anchors"][0]["codepoints"]["start"], self.second)
        self.assertEqual(second["review"]["checks"][0]["anchors"][0]["fragment"]["start"], 0)
        self.assertEqual(rejected["error"], "REVIEW_ANCHOR_OUTSIDE_FRAGMENT")

    def test_p0_b01_legacy_and_invalid_explicit_anchor(self):
        item = self.item("first", self.first)
        payload = base(self.fixture, **{key: val for key, val in item.items() if key != "fragment_id"})
        old = {key: val for key, val in payload.items() if key != "fragment_anchor"}
        cases = [
            (old, "AMBIGUOUS_SNAPSHOT_FRAGMENT"),
            (payload | {"fragment_anchor": {"start": True, "end": len(FIRST)}}, "INVALID_FRAGMENT_ANCHOR"),
            (payload | {"fragment_anchor": None}, "INVALID_FRAGMENT_ANCHOR"),
            (payload | {"fragment_anchor": {"start": 0, "end": len(FIRST)}}, "FRAGMENT_ANCHOR_MISMATCH"),
            ({key: val for key, val in payload.items() if key != "snapshot"}, "FRAGMENT_ANCHOR_REQUIRES_SNAPSHOT"),
        ]
        for request, error in cases:
            with self.subTest(error=error):
                model = fixtures.Model()
                status, response = http(self.fixture, self.authority, request, self.profile, model=model)
                self.assertEqual((status, response["error"]), (400, error))
                self.assertEqual(model.calls, [])

    def test_p0_b01_deterministic_duplicate_line_checks_correct_position(self):
        case = appeal.AppealDeadlineTests()
        case.setUp()
        text = case.authority.text + "\n" + appeal.PENDING
        authority = replace(case.authority, text=text)
        start = text.rindex(appeal.PENDING)
        payload = base(case.fixture, stage="second_instance", fragment=appeal.PENDING,
                       initial_evidence=[{"evidence_id": key} for key in ("judgment-p1", "service-p1")],
                       fragment_anchor={"start": start, "end": start + len(appeal.PENDING)})
        model = fixtures.Model()
        status, result = http(case.fixture, authority, payload, case.profile, settings=case.settings, model=model)
        self.assertEqual(status, 200)
        self.assertEqual(result["evidence"]["claims"][0]["verdict"], "SUPPORTED")
        self.assertEqual(model.calls, [])
