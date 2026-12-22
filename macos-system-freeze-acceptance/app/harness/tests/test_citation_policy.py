import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import test_service as fixtures
from evidence_harness.adapters.qwen import Qwen
from evidence_harness.legal.citation_policy import CitationPolicy, SOURCE_KINDS
from evidence_harness.runtime.skill_runtime import skill_handler
from evidence_harness.core.contracts import HarnessError
from evidence_harness.legal.legal_references import references_in
from evidence_harness.service import VERIFY_PATH
from evidence_harness.verify import Verification
from test_batch import BatchModel, LAW
from test_e04_statutes import RAW, detail
from test_harness import FIRST, SECOND, span
from test_unified import CASE_NUMBER, FakeMCP, PUBLIC_LEGAL


URL = "https://example.invalid/approved-source"
PROCEDURE = {"track": "litigation", "stage": "second_instance"}
OLD_ANCHOR = "《测试条例》第十二条"
OLD_RECORD = detail("old", effective_from="2010-01-01", effective_until="2021-01-01")


def reviewed_timing(day, mode="TRANSITION"):
    timing = {"mode": mode, "basis": "合成案卷已核对旧规范过渡条款与事实条件", "url": URL}
    if mode != "REVIEW":
        timing["version"] = "old"
    return {"anchor": OLD_ANCHOR, **PROCEDURE, "event_date": day, "timing": timing}


def statute_result(day, version=None, record=OLD_RECORD, quote=None):
    value = {"law_id": "test", "name": "测试条例", "provision": "第十二条", "mode": "quote",
             "text": RAW if quote is None else quote}
    if day:
        value["event_date"] = day
    if version:
        value["version"] = version
    sources = SimpleNamespace(statute=lambda *args: ([], [record]))
    return skill_handler("harness-verify-statute-citation", "citation")(SimpleNamespace(legal_sources=sources), value, source_only=quote is None)


def legal_item(fragment, anchor, identity, verification, number=1, status="SOURCE_LINKED"):
    start = fragment.index(anchor)
    return {"citation_id": f"legal-{number}", "identity": identity, "status": status, "verification": verification,
            "anchor": {"start": start, "end": start + len(anchor), "quote": anchor}}


class CitationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ServiceTests()
        self.fixture.setUp()

    def policy(self, sources=None, fragment=None, **rules):
        authority = self.fixture.authority
        if fragment is not None:
            authority = replace(authority, text=fragment)
        return CitationPolicy(authority, {
            "approved": True, "snapshot_rule_version": authority.snapshot.rule_version,
            "sources": sources or {}, **rules,
        })

    def test_lp01_classifies_all_reviewed_source_kinds_exactly(self):
        sources = {"样例" + kind: {"kind": kind, "url": URL} for kind in SOURCE_KINDS}
        policy = self.policy(sources)
        for kind in SOURCE_KINDS:
            with self.subTest(kind=kind):
                ref, = references_in("参见《样例" + kind + "》。", policy)
                self.assertEqual(policy.category(ref.identity), kind)
        self.assertEqual(policy.category({"name": "样例办法"}), "UNKNOWN")
        self.assertEqual(policy.category({"public_case_label": "指导案例第123号"}), "UNCONFIRMED_GUIDING_CASE")
        self.assertEqual(policy.category({"name": "九民纪要"}), "MINUTES")

    def test_lp01_limits_invalid_title_to_actual_citation(self):
        fragment = "作者讨论民法分则与总则。依据《民法分则》第四百条。另见民法分则第四百条。"
        refs = references_in(fragment, self.policy())
        self.assertEqual([fragment[row.start:row.end] for row in refs], [
            "《民法分则》第四百条", "民法分则第四百条",
        ])
        self.assertEqual([self.policy().category(row.identity) for row in refs], ["INVALID_NAME"] * 2)
        self.assertEqual(references_in(fragment), [])
        self.assertEqual(references_in("本文讨论《民法分则》的学说概念。", self.policy()), [])
        ref, = references_in("以《民法分则》作为裁判依据。", self.policy())
        self.assertEqual(ref.identity["name"], "民法分则")

    def test_lp01_rejects_unapproved_or_malformed_profile(self):
        for record in ({"approved": False, "snapshot_rule_version": self.fixture.authority.snapshot.rule_version},
                       {"approved": True, "snapshot_rule_version": "old"}):
            with self.subTest(record=record), self.assertRaisesRegex(HarnessError, "INVALID_CITATION_POLICY"):
                CitationPolicy(self.fixture.authority, record | {"sources": {}})
        with self.assertRaisesRegex(HarnessError, "INVALID_CITATION_POLICY"):
            self.policy({"样例法": {"kind": "LAW", "url": "https://user@host.invalid/source"}})

    def test_lp02_old_law_uses_event_window_and_excludes_expiry_day(self):
        policy = self.policy()
        for day, version, expected in [
            ("2020-12-31", None, "WITHIN_DOCUMENTED_WINDOW"),
            ("2021-01-01", "old", "OUTSIDE_DOCUMENTED_WINDOW"),
            ("2021-01-02", None, "VERSION_OR_QUOTE_UNVERIFIED"),
            (None, None, "EVENT_DATE_UNKNOWN"),
        ]:
            with self.subTest(day=day):
                result = policy.temporal_result(statute_result(day, version), OLD_ANCHOR, PROCEDURE, day)
                self.assertEqual(result["status"], expected)
        day = "2020-01-01"
        unknown = statute_result(day, "old", OLD_RECORD | {"end_unknown": True})
        self.assertEqual(policy.temporal_result(unknown, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "HISTORICAL_WINDOW_UNKNOWN")
        wrong_quote = statute_result(day, quote="无法匹配的条文引文")
        self.assertEqual(policy.temporal_result(wrong_quote, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "VERSION_OR_QUOTE_UNVERIFIED")

    def test_lp02_only_exact_approved_transition_can_override_window(self):
        day = "2021-01-02"
        entry = reviewed_timing(day)
        policy = self.policy(fragment=OLD_ANCHOR, reviews=[entry])
        self.assertEqual(policy.pinned_version(OLD_ANCHOR, PROCEDURE, day), "old")
        result = statute_result(day, "old")
        self.assertEqual(policy.temporal_result(result, OLD_ANCHOR, PROCEDURE, day), {
            "status": "TRANSITION_APPLIED", "basis": entry["timing"]["basis"], "url": URL})
        self.assertEqual(policy.temporal_result(result, OLD_ANCHOR, PROCEDURE, "2021-01-03")["status"],
                         "TRANSITION_CONDITIONS_UNCONFIRMED")
        wrong_version = result | {"source": result["source"] | {"version": "other"}}
        self.assertEqual(policy.temporal_result(wrong_version, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "VERSION_OR_QUOTE_UNVERIFIED")
        pinned_only = self.policy(fragment=OLD_ANCHOR, reviews=[reviewed_timing(day, "PIN")])
        self.assertEqual(pinned_only.temporal_result(result, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "OUTSIDE_DOCUMENTED_WINDOW")
        duplicate = self.policy(fragment=OLD_ANCHOR, reviews=[entry, entry])
        self.assertIsNone(duplicate.pinned_version(OLD_ANCHOR, PROCEDURE, day))
        self.assertEqual(duplicate.temporal_result(result, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "AMBIGUOUS_TRANSITION_RULE")
        continuing = self.policy(fragment=OLD_ANCHOR, reviews=[reviewed_timing(day, "REVIEW")])
        self.assertEqual(continuing.temporal_result(result, OLD_ANCHOR, PROCEDURE, day)["status"],
                         "TRANSITION_REVIEW_REQUIRED")

    def test_lp02_partial_fragment_cannot_omit_a_reviewed_timing_anchor(self):
        full = f'{OLD_ANCHOR}规定：“{RAW}”'
        day = "2020-01-01"
        profile = self.policy({"测试条例": {"kind": "ADMIN_REGULATION", "url": URL}}, fragment=full,
                              reviews=[reviewed_timing(day, "REVIEW") | {"anchor": full}])
        result = legal_item(OLD_ANCHOR, OLD_ANCHOR, {"name": "测试条例"}, statute_result(day))
        policy = profile.evaluate_item(result, OLD_ANCHOR, PROCEDURE, day)
        self.assertEqual(policy["temporal"]["status"], "REVIEWED_CITATION_CONTEXT_MISSING")

    def test_lp03_distinguishes_explanation_comparison_and_explicit_misuse(self):
        registered = {
            "样例指引": {"kind": "PRACTICE_GUIDE", "url": URL},
            "样例学说": {"kind": "DOCTRINE", "url": URL},
            "境外样例": {"kind": "FOREIGN_CASE", "url": URL},
        }
        for title, phrase, expected, flag in [
            ("九民纪要", "参见", "REASONING_ONLY", False),
            ("九民纪要", "裁判依据为", "REASONING_ONLY", True),
            ("样例指引", "参见", "INTERNAL_REFERENCE", False),
            ("样例学说", "比较", "COMPARATIVE_REFERENCE", False),
            ("境外样例", "裁判依据：", "COMPARATIVE_REFERENCE", True),
        ]:
            with self.subTest(title=title, phrase=phrase):
                anchor = f"《{title}》"
                fragment = phrase + anchor
                row = legal_item(fragment, anchor, {"name": title}, {"source_status": "REVIEW_PROFILE_LOCATED"})
                result = self.policy(registered).evaluate_item(row, fragment, PROCEDURE, None)
                self.assertEqual(result["role"], expected)
                self.assertEqual("USE_OUTSIDE_PERMITTED_ROLE" in result["reasons"], flag)

    def test_lp03_requires_verified_guiding_identity_comparability_and_current_status(self):
        label = "指导案例第123号"
        expected = "(2024)京01民终123号"
        sources = {label: {"kind": "GUIDING_CASE", "url": URL, "case_number": expected}}
        fragment = "参见" + label
        info = {"source_status": "CANDIDATES_FOUND", "candidates": [{"case_number": expected}]}
        for value, result, reason in [
            ({}, info, "GUIDING_CASE_COMPARABILITY_UNCONFIRMED"),
            ({"guiding_status": "COMPARABLE_CURRENT"}, info, None),
            ({"guiding_status": "SUPERSEDED_OR_CONFLICTING"}, info, "GUIDING_CASE_SUPERSEDED_OR_CONFLICTING"),
            ({"guiding_status": "NOT_COMPARABLE"}, info, "GUIDING_CASE_NOT_COMPARABLE"),
            ({"guiding_status": "COMPARABLE_CURRENT"}, info | {"candidates": [{"case_number": "other"}]},
             "GUIDING_CASE_IDENTITY_UNCONFIRMED"),
        ]:
            with self.subTest(value=value, reason=reason):
                row = legal_item(fragment, label, {"public_case_label": label}, result)
                reviews = [{"anchor": label, **PROCEDURE,
                            "eligibility": {"basis": "合成案卷已核对事实、争点和案例发布状态", **value}}]
                policy = self.policy(sources, fragment=fragment, reviews=reviews)
                evaluated = policy.evaluate_item(row, fragment, PROCEDURE, None)
                self.assertEqual(evaluated["reasons"], [reason] if reason else [])
                self.assertEqual(evaluated["role"], "REVIEW_REQUIRED" if reason else "GUIDING_REFERENCE")

    def test_lp03_checks_local_scope_and_arbitration_applicability(self):
        day = "2020-01-01"
        result = statute_result(day)
        row = legal_item(OLD_ANCHOR, OLD_ANCHOR, {"name": "测试条例"}, result)
        for category, procedure, confirmed, role, reasons in [
            ("LOCAL_REGULATION", PROCEDURE, False, "REVIEW_REQUIRED", ["LOCAL_SCOPE_UNCONFIRMED"]),
            ("LOCAL_REGULATION", PROCEDURE, True, "BASIS_ELIGIBLE", []),
            ("LAW", {"track": "arbitration", "stage": "final_award"}, False, "REVIEW_REQUIRED",
             ["ARBITRATION_APPLICABILITY_UNCONFIRMED"]),
        ]:
            with self.subTest(category=category, procedure=procedure, confirmed=confirmed):
                reviews = [{"anchor": OLD_ANCHOR, **procedure,
                            "eligibility": {"basis": "合成案卷已核对地域", "scope_confirmed": confirmed}}]
                policy = self.policy({"测试条例": {"kind": category, "url": URL}}, fragment=OLD_ANCHOR, reviews=reviews)
                evaluated = policy.evaluate_item(row, OLD_ANCHOR, procedure, day)
                self.assertEqual(evaluated["role"], role)
                self.assertEqual(evaluated["reasons"], reasons)
        local = "《样例内部规则》"
        fragment = "裁判依据为" + local
        uses = [{"anchor": local, **PROCEDURE,
                 "eligibility": {"basis": "合成案卷已核对地域、合法性与说理范围", "scope_confirmed": True}}]
        policy = self.policy({"样例内部规则": {"kind": "LOCAL_NORMATIVE", "url": URL}}, fragment=fragment, reviews=uses)
        row = legal_item(fragment, local, {"name": "样例内部规则"}, {"source_status": "REVIEW_PROFILE_LOCATED"})
        evaluated = policy.evaluate_item(row, fragment, PROCEDURE, day)
        self.assertEqual(evaluated["role"], "REASONING_ONLY")
        self.assertEqual(evaluated["reasons"], ["USE_OUTSIDE_PERMITTED_ROLE"])

    def test_lp04_resolves_only_reviewed_conflicts_and_preserves_source_order(self):
        local = "《测试地方条例》第十二条"
        law = "《测试法律》第十二条"
        interpretation = "《测试司法解释》第十二条"
        bad = "《民法分则》第十二条"
        fragment = f"裁判依据为{local}。见{interpretation}、{bad}、{law}。"
        day = "2020-01-01"
        statute = statute_result(day)
        sources = {name: {"kind": kind, "url": URL} for name, kind in [
            ("测试地方条例", "LOCAL_REGULATION"), ("测试法律", "LAW"), ("测试司法解释", "JUDICIAL_INTERPRETATION")]}
        reviews = [{"anchor": local, **PROCEDURE,
                    "eligibility": {"basis": "合成案卷已核对地方规范适用范围", "scope_confirmed": True}}]
        conflict = {"left": law, "right": local, "rule": "HIGHER", **PROCEDURE, "event_date": day,
                    "issue": "合成争点", "basis": "经评审的上位规则在同一争点适用", "url": URL}
        items = [legal_item(fragment, anchor, {"name": name}, result, index) for index, (anchor, name, result)
                 in enumerate([(local, "测试地方条例", statute), (interpretation, "测试司法解释", statute),
                               (bad, "民法分则", {"source_status": "INVALID_SOURCE_NAME"}),
                               (law, "测试法律", statute)], 1)]
        policy = self.policy(sources, fragment=fragment, reviews=reviews, conflicts=[conflict])
        result = policy.evaluate(fragment, items, PROCEDURE, day)
        self.assertEqual([row["citation_id"] for row in result["items"]], ["legal-1", "legal-2", "legal-3", "legal-4"])
        self.assertEqual(result["display_order"], ["legal-4", "legal-2", "legal-3", "legal-1"])
        self.assertEqual(result["conflicts"][0]["preferred_citation_id"], "legal-4")
        self.assertIn("DISFAVORED_SOURCE_USED_AS_BASIS", result["items"][0]["reasons"])
        no_scope = self.policy(sources, fragment=fragment, conflicts=[conflict])
        self.assertEqual(no_scope.evaluate(fragment, items, PROCEDURE, day)["conflicts"][0]["reason"],
                         "CONFLICT_PREREQUISITES_UNCONFIRMED")
        unreviewed = self.policy(sources, fragment=fragment, reviews=reviews)
        self.assertEqual(unreviewed.evaluate(fragment, items, PROCEDURE, day)["conflicts"], [])

    def test_lp04_same_issuer_special_and_newer_and_unresolved_rules(self):
        first, second = "《第一样例法》第十二条", "《第二样例法》第十二条"
        fragment, day = f"{first}与{second}", "2020-01-01"
        older = statute_result(day)
        newer = statute_result(day, record=OLD_RECORD | {"effective_from": "2018-01-01"})
        conflict = {"left": first, "right": second, **PROCEDURE, "event_date": day,
                    "issue": "合成争点", "basis": "快照中已核对冲突及新旧或一般特别关系", "url": URL}
        for rule, issuer, left_detail, expected in [
            ("SPECIAL", "样例机关", older, None),
            ("NEWER", "样例机关", newer, None),
            ("NEWER", "样例机关", older, "VERSION_ORDER_UNCONFIRMED"),
            ("SPECIAL", "其他机关", older, "SAME_ISSUER_UNCONFIRMED"),
            ("NEW_GENERAL_OLD_SPECIAL", "样例机关", newer, "COMPETENT_REVIEW_REQUIRED"),
            ("COMPETENT_DECISION", "样例机关", newer, None),
        ]:
            with self.subTest(rule=rule, issuer=issuer, expected=expected):
                sources = {"第一样例法": {"kind": "LAW", "url": URL, "issuer": issuer},
                           "第二样例法": {"kind": "LAW", "url": URL, "issuer": "样例机关"}}
                items = [legal_item(fragment, first, {"name": "第一样例法"}, left_detail),
                         legal_item(fragment, second, {"name": "第二样例法"}, older, 2)]
                policy = self.policy(sources, fragment=fragment, conflicts=[conflict | {"rule": rule}])
                result, = policy.evaluate(fragment, items, PROCEDURE, day)["conflicts"]
                self.assertEqual(result.get("reason"), expected)
                self.assertEqual(result["status"], "REVIEW_REQUIRED" if expected else "PRIORITY_CONFIRMED")

    def test_lp05_checks_single_and_batch_with_qwen_adapter_supplement_and_mcp(self):
        day = "2021-01-02"
        bad_anchor, label = "《民法分则》第四百条", "指导案例第123号"
        first, second = FIRST + LAW, f"{SECOND}。又引{bad_anchor}，参见{label}。"
        authority = replace(self.fixture.authority, text=f"{first}\n{second}")
        transition = reviewed_timing(day)
        transition["anchor"] = LAW.removesuffix("。")
        transition["timing"]["version"] = "sample-old"
        profile = PUBLIC_LEGAL | {"citation_policy": {
            "approved": True, "snapshot_rule_version": authority.snapshot.rule_version,
            "sources": {"测试条例": {"kind": "ADMIN_REGULATION", "url": URL},
                        label: {"kind": "GUIDING_CASE", "url": URL, "case_number": CASE_NUMBER}},
            "reviews": [transition, {"anchor": label, **PROCEDURE,
                                     "eligibility": {"guiding_status": "COMPARABLE_CURRENT", "basis": "合成评审"}}],
        }}
        signed = {key: self.fixture.payload[key] for key in ("schema_version", "snapshot")}
        shared = signed | PROCEDURE | {"event_date": day}
        items = [{"fragment_id": "first", "fragment": first, "initial_evidence": [{"evidence_id": "receipt-1"}]},
                 {"fragment_id": "second", "fragment": second, "initial_evidence": []}]
        model, mcp, timeouts = BatchModel(), FakeMCP(), []
        lookup = fixtures.Retrieval([self.fixture.ledger])

        def transport(_endpoint, body, timeout):
            name = body["response_format"]["json_schema"]["name"].removeprefix("evidence_")
            payload = json.loads(body["messages"][-1]["content"])
            self.assertFalse(body["enable_thinking"])
            timeouts.append(timeout)
            response = model.call(name, payload, timeout)
            if name == "batch_initial":
                for row, value in zip(response["items"], payload["items"], strict=True):
                    if value["fragment"] == second:
                        row["excluded_spans"] = [span(second[len(SECOND):], second, reason="引证")]
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(response)}}]}

        settings = self.fixture.settings
        verifier = Verification(settings, Qwen(settings, transport=transport), lookup)
        with fixtures.listen(verifier, authority, self.fixture.token, legal_sources=mcp, review_profile=profile) as port:
            single = shared | {key: items[0][key] for key in ("fragment", "initial_evidence")}
            code, solo = fixtures.call(port, "POST", VERIFY_PATH, payload=single, token=self.fixture.token)
            self.assertEqual(code, 200)
            self.assertEqual(solo["conclusion"]["status"], "ALL_CHECKED_SUPPORTED")
            code, batch = fixtures.call(port, "POST", VERIFY_PATH, payload=shared | {"items": items}, token=self.fixture.token)
            self.assertEqual(code, 200)
        self.assertEqual(batch["summary"]["counts"], {"ALL_CHECKED_SUPPORTED": 1, "REVIEW_REQUIRED": 1},
                         [(item.get("evidence", {}).get("issues"), item.get("legal_references", {}).get("issues"))
                          for item in batch["items"]])
        first_result, second_result = batch["items"]
        self.assertEqual(solo["legal_references"], first_result["legal_references"])
        law = first_result["legal_references"]
        self.assertEqual(law["items"][0]["verification"]["source"]["version"], "sample-old")
        self.assertEqual(law["items"][0]["verification"]["source"]["effective_from"], "2010-01-01")
        self.assertEqual(law["items"][0]["verification"]["source"]["effective_until"], "2021-01-01")
        self.assertEqual(law["citation_policy"]["items"][0]["temporal"]["status"], "TRANSITION_APPLIED")
        second_policy = second_result["legal_references"]["citation_policy"]
        self.assertEqual([row["role"] for row in second_policy["items"]], ["DO_NOT_RELY", "GUIDING_REFERENCE"])
        self.assertEqual(second_policy["display_order"], ["legal-2", "legal-1"])
        self.assertEqual(second_result["evidence"]["claims"][0]["references"][0]["evidence_id"], "ledger-new")
        self.assertEqual(lookup.queries, [SECOND])
        self.assertEqual([call[0] for call in model.calls], ["batch_initial", "batch_initial", "batch_reassess"])
        self.assertEqual(timeouts, [30, 30, 30])
        self.assertEqual(sorted((call[0] for call in mcp.calls)), ["search_cases", "statute", "statute"])
        self.assertEqual([call[3] for call in mcp.calls if call[0] == "statute"], ["sample-old", "sample-old"])

    def test_lp05_omits_policy_without_configuration_and_respects_legal_egress(self):
        fragment = OLD_ANCHOR
        authority = replace(self.fixture.authority, text=fragment)
        settings = replace(self.fixture.settings, allow_model_transfer=False)
        verifier = Verification(settings, fixtures.Model(), fixtures.Retrieval())
        mcp = FakeMCP()
        payload = self.fixture.payload | {"fragment": fragment, "event_date": "2020-01-01"}
        for profile in (None, {"citation_policy": {"approved": True,
                                                   "snapshot_rule_version": authority.snapshot.rule_version,
                                                   "sources": {"测试条例": {"kind": "ADMIN_REGULATION", "url": URL}}}}):
            with self.subTest(enabled=bool(profile)):
                with fixtures.listen(verifier, authority, self.fixture.token, legal_sources=mcp, review_profile=profile) as port:
                    code, result = fixtures.call(port, "POST", VERIFY_PATH, payload=payload, token=self.fixture.token)
                self.assertEqual(code, 200)
                legal = result["legal_references"]
                self.assertEqual("citation_policy" in legal, bool(profile))
                self.assertEqual(legal["items"][0]["verification"]["source_status"], "MCP_EGRESS_NOT_AUTHORIZED")
                self.assertEqual(result["conclusion"]["status"], "INCOMPLETE")
        self.assertEqual(mcp.calls, [])

    def test_lp05_example_matches_snapshot_and_is_visible_in_swagger(self):
        source_root = Path(__file__).resolve().parents[1]
        example = json.loads((source_root / "examples" / "citation-policy-profile.example.json").read_text(encoding="utf-8"))
        authority = fixtures.load_authority(source_root / "examples" / "case.snapshot.example.json", self.fixture.settings.catalog)
        verifier = Verification(self.fixture.settings, fixtures.Model(), fixtures.Retrieval())
        with fixtures.listen(verifier, authority, self.fixture.token, review_profile=example) as port:
            status, data = fixtures.call(port, "GET", "/openapi.json")
        self.assertEqual(status, 200)
        content = data["paths"][VERIFY_PATH]["post"]["responses"]["200"]["content"]["application/json"]
        sample = content["examples"]["citation_policy"]["value"]
        legal = sample["legal_references"]
        self.assertEqual(legal["citation_policy"]["rule_version"], authority.snapshot.rule_version)
        self.assertEqual(legal["citation_policy"]["display_order"], [item["citation_id"] for item in legal["items"]])
if __name__ == "__main__":
    unittest.main()
