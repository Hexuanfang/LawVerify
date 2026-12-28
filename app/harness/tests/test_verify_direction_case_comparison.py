import unittest
from threading import Barrier

from test_e04_statutes import detail
from test_verify_direction_case_search import NEGATIVE, POSITIVE, SearchSource, activate
from test_verify_direction_reasoning import ArgumentFixture


QUESTION = "同一返还请求的给付要件"
REASON = "本院认为，交付事实与合同标的关系足以核对。"
NUMBERS = [f"(2023)沪0101民初{index}号" for index in range(51, 57)]


def record(number, court, **changes):
    return detail("case-v1") | {"case_number": number, "court": court, "case_status": "生效裁判",
                                "effective_status": "已生效", "decision_year": 2024,
                                "locator": "裁判理由1", "reasoning": {"locator": "裁判理由1", "text": REASON}, **changes}


def annotation(direction, court, *, kind="PEER", region="本地区", state=None, quote=REASON, subject="合成设备",
               question=QUESTION):
    out = {"court": court, "version": "case-v1", "kind": kind, "legal_question": question,
           "direction": direction, "facts": {"f1": "2020-12-30", "f2": subject}, "decision_quote": quote,
           "region": region, "level": "一审", "limitations": ["根据授权的合成裁判全文比较"]}
    if state:
        out["guiding_status"] = state
    return out


class DetailedSource(SearchSource):
    def __init__(self, supporting, adverse, details):
        super().__init__()
        self.rows = {POSITIVE: supporting, NEGATIVE: adverse}
        self.details = details
        self.detail_calls = []

    def search_cases(self, query, *, timeout):
        self.queries.append(query)
        rows = [{"case_number": number, "provider": "pkulaw"} for number in self.rows.get(query, ())]
        return ([{"provider": "yuandian", "status": "NOT_FOUND"},
                 {"provider": "pkulaw", "status": "LOCATED" if rows else "NOT_FOUND"}], rows)

    def case(self, number, court, version, part, *, timeout):
        self.detail_calls.append((number, court, version, part))
        return [{"provider": "pkulaw", "status": "LOCATED"}], [self.details[number]]


class DirectionCaseComparisonTests(unittest.TestCase):
    def run_cases(self, supporting, adverse, details, annotations, comparative=(), source_type=DetailedSource):
        setup = ArgumentFixture()
        activate(setup.profile)
        plan = setup.profile["comparisons"]["issue"]
        plan.update(legal_question=QUESTION, facts=["f1", "f2"], court="本案法院", region="本地区", level="一审",
                    comparative_references=list(comparative))
        setup.profile["case_annotations"] = {number: {"issues": {"issue": annotation}}
                                              for number, annotation in annotations.items()}
        source = source_type(supporting, adverse, details)
        code, body = setup.result(source=source)
        self.assertEqual(code, 200)
        return body["review"]["issues"][0]["case_comparison"], source

    def test_opt_in_details_are_limited_to_first_public_lead_per_direction(self):
        a, b, c, d, *_ = NUMBERS
        setup = ArgumentFixture()
        activate(setup.profile)
        plan = setup.profile["comparisons"]["issue"]
        plan.update(legal_question=QUESTION, review_details=True)
        source = DetailedSource([a, b], [c, d], {a: record(a, "甲法院"), c: record(c, "丙法院")})
        status, body = setup.result(source=source)
        self.assertEqual(status, 200)
        result = body["review"]["issues"][0]["case_comparison"]
        self.assertCountEqual(source.detail_calls, [(a, None, None, "reasoning"), (c, None, None, "reasoning")])
        self.assertEqual(result["relations"], [])
        self.assertEqual(result["status"], "REVIEW_REQUIRED")
        self.assertEqual([item["status"] for item in result["detail_checks"]],
                         ["DETAIL_REVIEW_REQUIRED", "ISSUE_ANNOTATION_REQUIRED"] * 2)
        self.assertEqual(result["detail_checks"][0]["excerpt"], REASON)

    def test_directions_and_details_overlap_with_stable_result_order(self):
        a, b, *_ = NUMBERS
        annotations = {a: annotation("supporting", "甲法院"), b: annotation("adverse", "乙法院")}

        class ParallelSource(DetailedSource):
            searches_ready = Barrier(2)
            details_ready = Barrier(2)

            def search_cases(self, query, *, timeout):
                self.searches_ready.wait(3)
                return super().search_cases(query, timeout=timeout)

            def case(self, number, court, version, part, *, timeout):
                self.details_ready.wait(3)
                return super().case(number, court, version, part, timeout=timeout)

        comparison, source = self.run_cases([a], [b], {a: record(a, "甲法院"), b: record(b, "乙法院")},
                                            annotations, source_type=ParallelSource)
        self.assertEqual(list(comparison["directions"]), ["supporting", "adverse"])
        self.assertEqual([row["case_number"] for row in comparison["detail_checks"]], [a, b])
        self.assertEqual([row["case_number"] for row in comparison["relations"]], [a, b])
        self.assertCountEqual([row[0] for row in source.detail_calls], [a, b])
        self.assertEqual(comparison["reasons"], ["ADVERSE_RELATED_CASE"])

    def test_d07_1_identity_authoritative_detail_effect_and_question_are_independent(self):
        a, b, c, d, e, _ = NUMBERS
        annotations = {
            a: annotation("supporting", "甲法院"), b: annotation("supporting", "乙法院"),
            c: annotation("adverse", "丙法院"), d: annotation("adverse", "丁法院", question="不同争点"),
            e: annotation("adverse", "戊法院"),
        }
        details = {a: record(e, "甲法院"), b: record(b, "乙法院", detail_kind="SUMMARY"),
                   c: record(c, "丙法院", effective_status="未确认"), e: record(e, "戊法院")}
        result, source = self.run_cases([a, b], [c, d, e], details, annotations)
        statuses = {item["case_number"]: item["status"] for item in result["detail_checks"]}
        self.assertEqual(statuses, {a: "CASE_IDENTITY_UNCONFIRMED", b: "AUTHORITATIVE_DETAIL_REQUIRED",
                                    c: "EFFECTIVE_STATUS_UNCONFIRMED", d: "DISTINGUISHABLE_ISSUE", e: "COMPARED"})
        self.assertEqual([row["case_number"] for row in result["relations"]], [e])
        self.assertEqual(result["relations"][0]["status"], "关联")
        self.assertNotIn(d, [call[0] for call in source.detail_calls])

    def test_d07_2_multiple_adverse_and_supporting_with_separate_geography(self):
        a, b, c, d, _, _ = NUMBERS
        courts = {a: "本案法院", b: "外地法院", c: "丙法院", d: "丁法院"}
        annotations = {
            a: annotation("supporting", courts[a], kind="PEER"),
            b: annotation("supporting", courts[b], kind="GUIDING_CASE", region="异地", state="CURRENT"),
            c: annotation("adverse", courts[c], kind="SUPERIOR_OR_OWN", subject="另一设备"),
            d: annotation("adverse", courts[d], kind="TYPICAL_CASE", subject="另一给付标的"),
        }
        details = {number: record(number, court) for number, court in courts.items()}
        details[b]["case_status"] = "指导性案例"
        related, source = self.run_cases([a, b], [c, d], details, annotations,
                                         comparative=[{"name": "境外比较材料", "note": "比较法观察",
                                                       "url": "https://example.invalid/comparative"}])
        self.assertEqual(len(source.detail_calls), 4)
        rows = related["relations"]
        self.assertEqual([row["case_number"] for row in rows], [b, d, c, a])
        self.assertEqual((rows[0]["authority_strength"], rows[0]["geographic_comparability"]), (1, "SAME_LEVEL_OTHER"))
        self.assertEqual((rows[-1]["authority_strength"], rows[-1]["geographic_comparability"]), (4, "SAME_COURT"))
        self.assertTrue(all(row["differences"] for row in rows if row["direction"] == "adverse"))
        self.assertEqual(related["directions"]["adverse"]["reviewed_relations"], 2)
        self.assertEqual(related["comparative_references"][0]["reference_use"], "COMPARATIVE_REFERENCE")
        self.assertIn("ADVERSE_RELATED_CASE", related["reasons"])

    def test_d07_3_guide_status_and_case_reasoning_are_rechecked(self):
        a, b, c, _, _, _ = NUMBERS
        annotations = {
            a: annotation("supporting", "甲法院", kind="GUIDING_CASE", state="CURRENT"),
            b: annotation("supporting", "乙法院", kind="GUIDING_CASE", state="REPLACED"),
            c: annotation("adverse", "丙法院", quote="检索摘要所称但原文未记载的理由"),
        }
        details = {a: record(a, "甲法院", case_status="指导性案例"), c: record(c, "丙法院")}
        report, source = self.run_cases([a, b], [c], details, annotations)
        self.assertEqual(report["relations"][0]["reference_use"], "GUIDING_REFERENCE")
        self.assertEqual([entry["status"] for entry in report["detail_checks"]],
                         ["COMPARED", "GUIDING_CASE_STATUS_UNCONFIRMED", "CASE_REASONING_QUOTE_UNVERIFIED"])
        self.assertNotIn(b, [call[0] for call in source.detail_calls])

    def test_pkulaw_fast_path_requires_trusted_link_and_reviewed_revision(self):
        a, b, c, d, *_ = NUMBERS
        revision, other = "ab" * 26, "cd" * 26
        details = {number: record(number, "甲法院", version=revision) for number in (a, b, c, d)}
        annotations = {number: annotation(direction, "甲法院") | {"version": revision}
                       for number, direction in ((a, "supporting"), (b, "supporting"),
                                                 (c, "adverse"), (d, "adverse"))}
        details[d]["version"] = annotations[d]["version"] = "case-v1"

        class LinkedSource(DetailedSource):
            def search_cases(self, query, *, timeout):
                attempts, rows = super().search_cases(query, timeout=timeout)
                links = {a: f"https://www.pkulaw.com/pfnl/{revision}.html",
                         b: f"https://www.pkulaw.com/pfnl/{other}.html",
                         c: f"https://example.invalid/pfnl/{revision}.html",
                         d: f"https://www.pkulaw.com/pfnl/{revision}.html"}
                rows = [row | {"url": links[row["case_number"]]} for row in rows]
                if query == NEGATIVE:
                    rows.append(rows[-1] | {"url": f"https://www.pkulaw.com/pfnl/{other}.html"})
                return attempts, rows

            def case_from_pkulaw_revision(self, number, court, version, part, *, timeout):
                self.detail_calls.append(("pinned", number))
                return [{"provider": "pkulaw", "status": "LOCATED"}], [self.details[number]]

            def case_from_pkulaw_candidate(self, number, court, version, part, *, timeout):
                self.detail_calls.append(("candidate", number))
                return [{"provider": "pkulaw", "status": "LOCATED"}], [self.details[number]]

            def case(self, number, court, version, part, *, timeout):
                self.detail_calls.append(("ordinary", number))
                return [{"provider": "pkulaw", "status": "LOCATED"}], [self.details[number]]

        comparison, source = self.run_cases([a, b], [c, d], details, annotations, source_type=LinkedSource)
        self.assertCountEqual(source.detail_calls, [("pinned", a), ("pinned", b),
                                                    ("ordinary", c), ("candidate", d)])
        self.assertEqual([row["case_number"] for row in comparison["relations"]], [a, b, c, d])
        self.assertEqual([row["source"]["version"] for row in comparison["relations"]], [revision] * 3 + ["case-v1"])

    def test_explicit_final_disposition_fills_missing_status_but_never_overrides_it(self):
        a, b, _, _, _, _ = NUMBERS
        annotations = {a: annotation("supporting", "甲法院"), b: annotation("adverse", "乙法院")}
        terminal = {"locator": "裁判主文", "text": "驳回上诉，维持原判。\r\n\t本判决为终审判决。"}
        full = {a: record(a, "甲法院", effective_status=None, disposition=terminal),
                b: record(b, "乙法院", effective_status="未生效", disposition=terminal)}
        result, _ = self.run_cases([a], [b], full, annotations)
        self.assertEqual([item["status"] for item in result["detail_checks"]],
                         ["COMPARED", "EFFECTIVE_STATUS_UNCONFIRMED"])
        self.assertEqual(result["relations"][0]["effective_status"], "FINAL")

    def test_only_an_authenticated_yuandian_case_link_selects_the_direct_detail(self):
        a, b, _, _, _, _ = NUMBERS
        native_id = "ab" * 16
        setup = ArgumentFixture()
        activate(setup.profile)
        setup.profile["comparisons"]["issue"].update(legal_question=QUESTION, facts=["f1", "f2"])
        setup.profile["case_annotations"] = {
            a: {"issues": {"issue": annotation("supporting", "甲法院")}},
            b: {"issues": {"issue": annotation("supporting", "乙法院")}},
        }

        class LinkedSource(DetailedSource):
            direct_calls = []

            def search_cases(self, query, *, timeout):
                if query == POSITIVE:
                    return [{"provider": "yuandian", "status": "LOCATED"}], [
                        {"case_number": a, "provider": "yuandian",
                         "url": f"https://ydzk.chineselaw.com/ydzk/caseDetail/case/{native_id}"},
                        {"case_number": b, "provider": "yuandian",
                         "url": f"https://example.invalid/ydzk/caseDetail/case/{native_id}"},
                    ]
                return super().search_cases(query, timeout=timeout)

            def case_from_yuandian_hit(self, number, court, version, part, hit, *, timeout):
                self.direct_calls.append((number, hit))
                return self.case(number, court, version, part, timeout=timeout)

        source = LinkedSource([], [], {a: record(a, "甲法院"), b: record(b, "乙法院")})
        code, result = setup.result(source=source)
        self.assertEqual(code, 200)
        self.assertEqual(source.direct_calls, [(a, native_id)])
        self.assertEqual({row["case_number"] for row in result["review"]["issues"][0]["case_comparison"]["relations"]},
                         {a, b})
