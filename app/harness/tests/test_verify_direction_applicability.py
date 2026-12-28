from dataclasses import replace
import unittest

import test_service as fixtures
from evidence_harness.core.contracts import Evidence
from test_e04_statutes import RAW, detail
from test_verify_direction_context import base, http, profile_for, unit


OLD_LAW = "合成法律"
LOCAL = "合成地方条例"
TITLE = "合成过渡规定"
URL = "https://example.invalid/official"
ART = "第十二条"


class HistoricalSource:
    def __init__(self, undocumented=False):
        self.calls = []
        self.undocumented = undocumented

    def statute(self, name, provision, version, event, *, timeout):
        self.calls.append((name, provision, version, event.isoformat() if event else None))
        if version is None:
            version = "old" if event and event.year < 2021 else "new"
        options = {"effective_from": "2010-01-01", "effective_until": "2021-01-01"} if version == "old" else {
            "effective_from": "2021-01-01", "current": True}
        if self.undocumented and name != TITLE:
            options["end_unknown"] = True
        return [{"provider": "pkulaw", "status": "LOCATED"}], [detail(version, locator=ART, **options)]


def citation(name, version):
    return {"law_id": name, "name": name, "provision": ART, "version": version, "mode": "quote", "text": RAW}


def law_rule(authority, fact, version="old", name=OLD_LAW, *, start="2010-01-01", end="2021-01-01", transition=False):
    window = {"from": start, "until": end, "citation": citation(name, version)}
    if transition:
        window["transition_authority"] = citation(TITLE, "transition") | {"event_date": "2021-01-01"}
    return {"approved": True, "version": "reviewed", "snapshot_rule_version": authority.snapshot.rule_version,
            "start_fact": fact, "conditions": [], "exceptions": [], "windows": [window]}


class DirectionApplicabilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()

    def scenario(self, quotes, rules, *, issue_ids=None, factual_text=None, conflicts=None, legal=None, configure=None):
        fixture = self.fixture
        authority = replace(fixture.authority, text="\n".join(quotes))
        fact_dates = [quote.rsplit("：", 1)[1] for quote in quotes]
        checks, issue_map, facts, definitions = {}, {}, {}, {}
        for i, (quote, factory) in enumerate(zip(quotes, rules, strict=True), 1):
            issue = issue_ids[i - 1] if issue_ids else f"issue-{i}"
            rule_id, check_id, fact_id = f"rule-{i}", f"check-{i}", f"fact-{i}"
            check = unit(authority, quote, issue=issue, evidence_id=f"e{i}")
            checks[check_id] = check | {"rule_ids": [rule_id]}
            issue_map.setdefault(issue, {"title": issue, "rule_ids": []})["rule_ids"].append(rule_id)
            facts[fact_id] = {"value": fact_dates[i - 1], "anchor_quote": quote, "check_id": check_id}
            definitions[rule_id] = factory(authority, fact_id)
        profile = profile_for(authority, checks, issue_map) | {
            "facts": facts, "applicability": definitions, "legal_egress": {"statutes": True},
            "citation_policy": {"approved": True, "snapshot_rule_version": authority.snapshot.rule_version,
                                "sources": {OLD_LAW: {"kind": "LAW", "url": URL},
                                            LOCAL: {"kind": "LOCAL_REGULATION", "url": URL}}}}
        if conflicts is not None:
            profile["direction_review"]["conflicts"] = conflicts
        if configure is not None:
            configure(profile)
        bank = fixture.settings.catalog.by_path["银行回单.txt"]
        records = {f"e{i}": Evidence(f"e{i}", bank, {"page": i}, text)
                   for i, text in enumerate(factual_text or quotes, 1)}
        settings = replace(fixture.settings, catalog=replace(fixture.settings.catalog, initial=records))
        items = [{"fragment_id": f"i{i}", "fragment": quote, "review_check_ids": [f"check-{i}"],
                  "initial_evidence": [{"evidence_id": f"e{i}"}]} for i, quote in enumerate(quotes, 1)]
        source = legal or HistoricalSource()
        code, value = http(fixture, authority, base(fixture, items=items, event_date="1995-01-01"),
                           profile, settings=settings, legal_sources=source)
        self.assertEqual(code, 200)
        return value, source

    def test_d04_1_fact_dates_stay_individual_and_do_not_override_legacy_date(self):
        result, source = self.scenario(["交付时点：2020-12-31", "另件日期：2021-01-01"],
                                       [law_rule, lambda authority, key: law_rule(
                                           authority, key, "new", start="2021-01-01", end="2022-01-01")])
        self.assertEqual(result["event_date"], "1995-01-01")
        for i, (date, expected) in enumerate([("2020-12-31", "old"), ("2021-01-01", "new")], 1):
            ruling, = result["items"][i - 1]["review"]["issues"][0]["applicability"]
            self.assertEqual(ruling["status"], "REVIEWED_RULE_MATCH")
            self.assertEqual(ruling["period"]["first"], date)
            self.assertEqual(ruling["citation"]["source"]["version"], expected)
            self.assertEqual(ruling["facts"][f"fact-{i}"]["status"], "VERIFIED")
        self.assertEqual([call[3] for call in source.calls], ["2020-12-31", "2021-01-01"])

    def test_effective_date_selector_requires_exact_authoritative_version(self):
        for date, expected in [("2021-01-01", "REVIEWED_RULE_MATCH"), ("2020-01-01", "EFFECTIVE_DATE_MISMATCH")]:
            def configured(authority, key):
                rule = law_rule(authority, key, date, start="2021-01-01", end="2022-01-01")
                rule["windows"][0]["version_by_date"] = True
                return rule
            result, source = self.scenario(["事实时点：2021-01-01"], [configured])
            ruling, = result["items"][0]["review"]["issues"][0]["applicability"]
            self.assertEqual(ruling["status"], expected)
            self.assertEqual(ruling["citation"]["source"]["version"], "new")
            self.assertIsNone(source.calls[0][2])

    def test_publication_period_is_independent_of_provider_dates_and_requires_version_and_origin(self):
        class Undated(HistoricalSource):
            def statute(self, name, provision, version, event, *, timeout):
                return [{"provider": "pkulaw", "status": "LOCATED"}], [
                    detail(self.version, locator=ART, end_unknown=True)]

        official = "https://www.court.gov.cn/zixun/xiangqing/233181.html"
        published = "中华人民共和国主席令第45号"
        for version, origin, event, expected in [
                (published, official, "2025-03-01", "REVIEWED_RULE_MATCH"),
                ("another", official, "2025-03-01", "HISTORICAL_WINDOW_REQUIRED"),
                (published, URL, "2025-03-01", "HISTORICAL_WINDOW_REQUIRED"),
                (published, official, "2026-03-13", "HISTORICAL_WINDOW_REQUIRED")]:
            with self.subTest(version=version, origin=origin, event=event):
                def configured(authority, key):
                    rule = law_rule(authority, key, "2021-01-01", name="中华人民共和国民法典",
                                    start="2021-01-01", end="2027-01-01")
                    rule["windows"][0].update(version_by_date=True, source_url=origin)
                    return rule
                legal = Undated()
                legal.version = version
                result, _ = self.scenario(["事实时点：" + event], [configured], legal=legal)
                ruling, = result["items"][0]["review"]["issues"][0]["applicability"]
                self.assertEqual(ruling["status"], expected)
                self.assertIsNone(ruling["citation"]["source"]["effective_from"])
                self.assertEqual("publication_window" in ruling, expected == "REVIEWED_RULE_MATCH")

    def test_d04_2_expiry_transition_and_unverified_window(self):
        quote = "事实时点：2021-01-01"
        old_selected = lambda authority, key: law_rule(authority, key, start="2021-01-01", end="2022-01-01")
        transition = lambda authority, key: law_rule(authority, key, start="2021-01-01", end="2022-01-01", transition=True)
        cases = [(old_selected, None, None, "TRANSITION_AUTHORITY_REQUIRED"),
                 (transition, None, None, "REVIEWED_RULE_MATCH"),
                 (transition, ["材料没有确切日期"], None, "PREREQUISITES_REQUIRED"),
                 (transition, ["2021-01-01 冲正"], None, "PREREQUISITES_REQUIRED"),
                 (transition, None, HistoricalSource(undocumented=True), "HISTORICAL_WINDOW_REQUIRED")]
        for factory, evidence, legal, expected in cases:
            with self.subTest(expected=expected):
                result, source = self.scenario([quote], [factory], factual_text=evidence, legal=legal)
                rulings = result["items"][0]["review"]["issues"][0]["applicability"]
                self.assertEqual(rulings[0]["status"], expected)
                if expected == "PREREQUISITES_REQUIRED":
                    self.assertEqual(source.calls, [])
                if expected == "REVIEWED_RULE_MATCH":
                    self.assertEqual(rulings[0]["transition_authority"]["source"]["version"], "transition")

    def test_verified_chinese_calendar_date_drives_the_rule_without_rewriting_the_fact(self):
        rule = lambda authority, key: law_rule(authority, key, "new", start="2021-01-01", end="2022-01-01")
        fact = "2021年1月2日"
        quote = f"银行付款：{fact}"
        result, source = self.scenario([quote], [rule])
        ruling, = result["items"][0]["review"]["issues"][0]["applicability"]
        self.assertEqual(ruling["status"], "REVIEWED_RULE_MATCH")
        self.assertEqual(ruling["facts"]["fact-1"]["value"], fact)
        self.assertEqual(ruling["period"], {"first": "2021-01-02", "last": "2021-01-02"})
        self.assertEqual(source.calls[0][3], "2021-01-02")

        for stated, evidence, expected in [
            (fact, "银行付款：2021年1月3日", "PREREQUISITES_REQUIRED"),
            ("2021年2月30日", "银行付款：2021年2月30日", "FACT_DATE_NOT_VERIFIED"),
        ]:
            with self.subTest(stated=stated, evidence=evidence):
                result, source = self.scenario([f"银行付款：{stated}"], [rule], factual_text=[evidence])
                ruling, = result["items"][0]["review"]["issues"][0]["applicability"]
                self.assertEqual(ruling["status"], expected)
                self.assertEqual(source.calls, [])

    def test_d04_3_cross_fragment_priority_only_compares_the_reviewed_issue(self):
        quotes = ["给付日期：2020-01-03", "地方争点日期：2020-01-03"]
        rules = [law_rule, lambda authority, key: law_rule(authority, key, name=LOCAL)]
        conflict = {"issue_id": "common", "left_rule": "rule-1", "right_rule": "rule-2",
                    "rule": "HIGHER", "basis": "合成评审已核定相同争点和适用范围", "url": URL}
        result, _ = self.scenario(quotes, rules, issue_ids=["common", "common"], conflicts=[conflict])
        for item in result["items"]:
            checked, = item["review"]["issues"][0]["conflicts"]
            self.assertEqual((checked["status"], checked["preferred_rule_id"]), ("PRIORITY_CONFIRMED", "rule-1"))
        result, _ = self.scenario(quotes, rules, issue_ids=["common", "common"],
                                  conflicts=[conflict | {"rule": "NEW_GENERAL_OLD_SPECIAL"}])
        for item in result["items"]:
            self.assertEqual(item["review"]["issues"][0]["conflicts"][0]["status"], "REVIEW_REQUIRED")
        result, _ = self.scenario(quotes, rules, issue_ids=["first", "second"])
        self.assertTrue(all("conflicts" not in item["review"]["issues"][0] for item in result["items"]))
