"""D7 逐主张核验回执，只引用当前任务的真实、可回查结果。"""

from collections import defaultdict
from decimal import Decimal
import re
import sqlite3

from document_review.claim_handoff import claim_binding
from document_review.decomposition import utf16_size
from document_review.decomposition_queries import compact
from document_review.decomposition_normalization import date_value, stable_id
from document_review.decomposition_review_rules import check_signature


_PAYMENT_DATE = r"(\d{4}年\d{1,2}月\d{1,2}日)"
_NO_MORE_PAYMENTS = re.compile(r"(原告|被告)自" + _PAYMENT_DATE + r"(?:以)?后未再付(?:款)?")
_PAYMENT = re.compile(r"(原告|被告)于" + _PAYMENT_DATE +
                      r"支付(?:利息|本金|货款|借款|款项)?(?:人民币)?(\d+(?:,\d{3})*(?:\.\d{1,2})?)元")


def payment_period_conflicts(rows, blocks):
    """只核对同一文书区域内完整、无条件的陈述，保留两处原文而不推定哪一方属实。"""
    periods, payments = defaultdict(list), defaultdict(list)
    for row in rows:
        if (row["element_type"] != "E-FACT" or row["modality"] != "ASSERTED" or
                not row["speaker"] or len(row["anchors"]) != 1 or row.get("original_only")):
            continue
        anchor = row["anchors"][0]
        block = blocks.get(anchor["block_id"])
        if (not block or anchor["origin"] != "WORKING_DOCUMENT" or
                anchor["quote"] != row["statement"] or
                block["text"].strip().rstrip("。") != row["statement"] or
                not any(s["source_kind"] == "DOCUMENT" and s["status"] == "SUPPORTED" for s in row["source_results"])):
            continue
        text = compact(row["statement"])
        negated = row["polarity"] == "NEGATE"
        match = (_NO_MORE_PAYMENTS if negated else _PAYMENT).fullmatch(text)
        if not match or (not negated and row["polarity"] != "AFFIRM"):
            continue
        day = date_value(match[2])
        if not day or (not negated and not re.search("[1-9]", match[3])):
            continue
        key = (block["region_id"], row["speaker"], match[1])
        (periods if negated else payments)[key].append((day, row))
    for key, denials in periods.items():
        for cutoff, denial in denials:
            for day, payment in payments[key]:
                if day > cutoff:
                    yield denial, payment


def result_status(value):
    if value.get("assessment_complete") is False:
        return "INCOMPLETE"
    verdict = value.get("verdict", value.get("status"))
    if verdict in {"CONFLICT", "CONTRADICTED", "OPPOSED"}:
        return "CONTRADICTED"
    if verdict == "SUPPORTED":
        return "SUPPORTED"
    if value.get("missing") or value.get("source_state") in {"missing_input", "no_results"}:
        return "MISSING_EVIDENCE"
    return "NEEDS_REVIEW"


def valid_refs(rows, actual, procedural):
    ids = []
    for ref in rows:
        if not isinstance(ref, dict) or not isinstance(ref.get("evidence_id"), str):
            return None
        eid = ref.get("evidence_id")
        source = actual.get(eid, {}).get("evidence") or procedural.get(eid)
        if not source or any(ref.get(key) != source.get(key) for key in ("document_id", "document_version", "locator")):
            return None
        start, end, quote = ref.get("start"), ref.get("end"), ref.get("quote")
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(source["text"]) or
                source["text"][start:end] != quote):
            return None
        ids.append(eid)
    return list(dict.fromkeys(ids))


def fragment_anchor(anchor, fragment, text):
    start, end, quote = anchor.get("start"), anchor.get("end"), anchor.get("quote")
    if type(start) is int and type(end) is int and 0 <= start < end <= len(text) and text[start:end] == quote:
        return (fragment["start"] + utf16_size(text[:start]), fragment["start"] + utf16_size(text[:end]), quote)
    return None


def expected_anchors(mapping):
    return [(a["start"], a["end"], a["quote"]) for a in mapping.get("primary_anchor_refs", [])]


def content_anchor(anchor):
    if anchor is None:
        return None
    start, end, quote = anchor
    trim = " \t\r\n。！？；，、,;!?"
    left = quote.lstrip(trim)
    right = left.rstrip(trim)
    return start + utf16_size(quote[:len(quote)-len(left)]), end - utf16_size(left[len(right):]), right


_PARTY_ROLE = r"(?:被答辩人|答辩人|原告|被告|被申请人|申请人|被上诉人|上诉人)"
_PARTY_NAME = r"[\u3400-\u9fff·]{2,12}"
_PARTY_LABEL = re.compile(
    rf"(?P<role>{_PARTY_ROLE})(?:（(?P<extra>{_PARTY_ROLE})）|\((?P<ascii_extra>{_PARTY_ROLE})\))?[：:]\s*(?P<name>{_PARTY_NAME})")
_PARTY_PREDICATE = re.compile(
    rf"(?P<name>{_PARTY_NAME})(?:是|为|系)本案(?:的)?(?P<role>{_PARTY_ROLE})(?:[及和、](?P<extra>{_PARTY_ROLE}))?")


def same_party_declaration(check, quote, statement):
    """仅识别完整身份标签与其直接陈述，不能凭同一引文推定任意改写等价。"""
    if (check["element_type"] != "E-SUBJ" or check.get("polarity") != "AFFIRM"
            or check.get("modality") != "ASSERTED" or not isinstance(statement, str)
            or check["statement"].strip() != quote.strip()):
        return False
    label = _PARTY_LABEL.fullmatch(quote.strip())
    declaration = _PARTY_PREDICATE.fullmatch(statement.strip().removesuffix("。"))
    if not label or not declaration or label["name"] != declaration["name"]:
        return False
    roles = {label["role"], label["extra"] or label["ascii_extra"]}
    return roles == {declaration["role"], declaration["extra"]}


def partial_party_declaration(check, quote, statement):
    """同名且角色只有部分重合时，关联证据供核对，不签发完整身份结论。"""
    if (check["element_type"] != "E-SUBJ" or check.get("polarity") != "AFFIRM"
            or check.get("modality") != "ASSERTED" or not isinstance(statement, str)
            or check["statement"].strip() != quote.strip()):
        return False
    label = _PARTY_LABEL.fullmatch(quote.replace("\u200b", "").strip())
    text = statement.strip().removesuffix("。")
    declaration = _PARTY_PREDICATE.fullmatch(text) or re.fullmatch(
        rf"本案(?P<role>{_PARTY_ROLE})(?:是|为|系)(?P<name>{_PARTY_NAME})", text)
    if not label or not declaration or label["name"] != declaration["name"]:
        return False
    expected = {label["role"], label["extra"] or label["ascii_extra"]} - {None}
    actual = {declaration["role"], declaration.groupdict().get("extra")} - {None}
    return expected < actual or actual < expected


def ordinary_matches(check, mapping, fragment, item):
    if not fragment or not item or len(expected_anchors(mapping)) != 1:
        return []
    expected, = expected_anchors(mapping)
    expected = content_anchor(expected)
    result = item["result"]
    if check["element_type"] in {"E-LAW", "E-CASE"}:
        source_kind = "STATUTE" if check["element_type"] == "E-LAW" else "CASE"
        return [("LEGAL_REFERENCE", row) for row in result.get("legal_references", {}).get("items", [])
                if content_anchor(fragment_anchor(row.get("anchor", {}), fragment, item["text"])) == expected
                and str(row.get("kind", "")).upper() in ({"STATUTE", "LAW"} if source_kind == "STATUTE" else {"CASE", "PRECEDENT", "GUIDING_CASE"})]
    if check["element_type"] in {"E-FACT", "E-SUBJ", "E-EVID", "E-PURP", "E-CLAIM", "E-FOCUS"}:
        matches = []
        for row in result.get("evidence", {}).get("claims", []):
            if content_anchor(fragment_anchor(row, fragment, item["text"])) != expected:
                continue
            statement = row.get("statement", row["quote"])
            if isinstance(statement, str) and (
                    compact(statement).rstrip("。！？；，、,;!?") == compact(check["statement"]).rstrip("。！？；，、,;!?")
                    or same_party_declaration(check, expected[2], statement)):
                matches.append(("EVIDENCE_CLAIM", row))
        return matches
    return []


def nested_citation(check, mapping, fragment, item):
    """引文在主张内部时仅复用出处核验，不外推整句适用性。"""
    kinds = {"E-LAW": {"STATUTE", "LAW"}, "E-CASE": {"CASE", "PRECEDENT", "GUIDING_CASE"}}
    allowed = kinds.get(check["element_type"])
    if not allowed or not fragment or not item or len(expected_anchors(mapping)) != 1:
        return None
    start, end, quote = expected_anchors(mapping)[0]
    matches = []
    for law in item["result"].get("legal_references", {}).get("items", []):
        anchor = fragment_anchor(law.get("anchor", {}), fragment, item["text"])
        if (anchor and start <= anchor[0] < anchor[1] <= end and anchor[2] in quote
                and str(law.get("kind", "")).upper() in allowed):
            matches.append(law)
    if len(matches) == 1:
        law = matches[0]
        if (law.get("status") == "SOURCE_LINKED" and law.get("identity") and isinstance(law.get("verification"), dict)
                and law["verification"].get("source_status") == "LOCATED"):
            return law


def alignment_options(check, mapping, fragment, item, actual, hits):
    if (check["element_type"] not in {"E-FACT", "E-SUBJ", "E-EVID", "E-PURP", "E-CLAIM", "E-FOCUS"}
            or not item or not fragment or len(expected_anchors(mapping)) != 1 or check.get("manual_edit_id")):
        return []
    expected = content_anchor(expected_anchors(mapping)[0])
    options = []
    for claim in item["result"].get("evidence", {}).get("claims", []):
        anchor = content_anchor(fragment_anchor(claim, fragment, item["text"]))
        rid = claim.get("claim_id")
        if (not anchor or min(anchor[1], expected[1]) <= max(anchor[0], expected[0])
                or not isinstance(rid, str) or not rid or ("EVIDENCE_CLAIM", mapping["fragment_id"], rid) in hits
                or claim.get("assessment_complete") is not True or not valid_refs(claim.get("references", []), actual, {})):
            continue
        # 缺少或新增诉讼角色时，不能由模型用近义判断覆盖主体的确定性约束。
        options.append((claim, anchor == expected and check["element_type"] != "E-SUBJ"))
    return options


def approved_matches(mapping, item, approved_rows):
    if not item:
        return []
    expected = expected_anchors(mapping)
    matches = []
    for row in approved_rows:
        if row.get("fragment_id") != item["fragment_id"] or row.get("status") != "SELECTED":
            continue
        if [(a["start"], a["end"], a["quote"]) for a in row.get("anchors", [])] != expected:
            continue
        for result in item["result"].get("review", {}).get("checks", []):
            if result.get("check_id") != row["check_id"]:
                continue
            anchors = [(a["utf16"]["start"], a["utf16"]["end"], a["utf16"]["quote"]) for a in result.get("anchors", []) if "utf16" in a]
            if anchors == expected:
                matches.append(("REVIEW_CHECK", result))
    return matches


def source_status(rows, actual):
    if not rows:
        return "NEEDS_REVIEW", [], "VERIFICATION_SOURCE_RESULT_MISSING"
    outcomes, references = [], []
    for row in rows:
        refs = valid_refs(row.get("references", []), actual, {})
        if refs is None:
            return "NEEDS_REVIEW", [], "REFERENCE_REVALIDATION_FAILED"
        status = result_status(row) if row.get("assessment_complete") is True else "INCOMPLETE"
        if status == "SUPPORTED":
            relations = {ref.get("relation") for ref in row.get("references", [])}
            if "OPPOSE" in relations:
                status = "CONTRADICTED"
            elif "SUPPORT" not in relations:
                status = "NEEDS_REVIEW"
        if row.get("necessary", True) or status == "CONTRADICTED":
            outcomes.append(status)
        references.extend(refs)
    return aggregate_status(outcomes), list(dict.fromkeys(references)), None


def aggregate_status(states):
    states = set(states)
    for state in ("CONTRADICTED", "INCOMPLETE", "MISSING_EVIDENCE", "NEEDS_REVIEW"):
        if state in states:
            return state
    return "SUPPORTED" if states == {"SUPPORTED"} else "NEEDS_REVIEW"


def link_loan_request(rows, case, matched, actual, materials, blocked):
    """诉请金额只对照同一笔已核实的本金余额，保留模型对流水的原始意见。"""
    balances = [calc for calc in case.get("calculations", []) if calc.get("kind") == "loan_balance"]
    if len(balances) != 1:
        return
    calc = balances[0]
    target = next((r for r in rows if r["check_id"] == calc.get("target_check_id")), None)
    if not target or target["status"] != "SUPPORTED" or calc.get("status") != "SUPPORTED":
        return
    borrower = calc.get("inputs", {}).get("borrower")
    amount = calc.get("calculated")
    if (not borrower or not isinstance(amount, str) or not re.fullmatch(r"[0-9]{1,16}\.\d{2}", amount)
            or calc.get("currency") != "CNY" or calc.get("asserted") != amount or calc.get("difference") != "0.00"):
        return
    defendants = [r for r in rows if r["element_type"] == "E-SUBJ" and r["statement"].startswith(("被告：", "被告:"))]
    if (len(defendants) != 1 or defendants[0]["status"] != "SUPPORTED"
            or defendants[0]["statement"][3:].strip() != borrower):
        return
    references = calc.get("references", [])
    if not references or not valid_refs(references, actual, {}) or any(ref.get("relation") != "SUPPORT" for ref in references):
        return
    ledgers = [ref["evidence_id"] for ref in references
               if materials.get(ref["document_id"], {}).get("kind") == "放款及还款流水"]
    if len(ledgers) != 1:
        return
    for row in rows:
        if (row["element_type"] != "E-CLAIM" or row["modality"] != "REQUEST" or row["polarity"] != "AFFIRM"
                or row["speaker"] != target["speaker"] or row["status"] != "NEEDS_REVIEW"
                or row["check_id"] in blocked or row["dispatch_state"] != "APPROVED_EXECUTED"
                or len(row["anchors"]) != 1 or row["anchors"][0]["quote"] != row["statement"]):
            continue
        request = re.fullmatch(r"请求判令被告" + re.escape(borrower) + r"偿还借款本金([0-9]{1,16}(?:\.\d{1,2})?)元", row["statement"])
        if not request or Decimal(request[1]) != Decimal(amount):
            continue
        sources = matched[row["check_id"]][1].get("sources", [])
        if len(sources) != 1 or sources[0].get("verdict") != "PARTIAL" or not sources[0].get("assessment_complete"):
            continue
        refs = sources[0].get("references", [])
        if valid_refs(refs, actual, {}) != ledgers:
            continue
        # 模型可将原始放款、还本金额标为背景。只接受复算实际引用的流水
        # 内的两项精确金额，并要求有同一借款人的支持引文且无反证。
        context = [ref for ref in refs if ref["relation"] == "CONTEXT"]
        if any(ref["relation"] not in ("SUPPORT", "CONTEXT") for ref in refs):
            continue
        if context:
            inputs = calc["inputs"]
            ledger = next(ref for ref in references if ref["evidence_id"] == ledgers[0])
            if (not any(ref["relation"] == "SUPPORT" and ref["quote"] == borrower for ref in refs)
                    or sorted(ref["quote"] for ref in context) != sorted([inputs.get("principal", ""), inputs.get("paid", "")])
                    or any(not ledger["start"] <= ref["start"] < ref["end"] <= ledger["end"] for ref in context)):
                continue
        elif not refs:
            continue
        evidence = [s for s in row["source_results"] if s["source_kind"] == "CASE_EVIDENCE"]
        if len(evidence) != 1 or evidence[0]["reference_ids"] != ledgers or evidence[0]["status"] != "MISSING_EVIDENCE":
            continue
        evidence[0].update(status="SUPPORTED", reason="诉请本金与同一借款人的已核实本金余额一致，流水版本相同。")
        row["result_refs"].append({"kind": "CASE_REVIEW", "fragment_id": target["fragment_id"],
                                   "result_id": calc["calculation_id"]})
        row.update(status="SUPPORTED", reason=None)


def release_gaps(plan):
    """按原文锚点与类型定位最后一次拆解复核意见，仅用于解释，不能据此放行。"""
    reviews = {entry["target_id"]: entry for attempt in plan.get("review", {}).get("repair_history", [])
               for call in attempt.get("calls", []) for entry in call.get("target_reviews", [])}
    if not reviews:
        return {}
    gaps = {}
    for check in plan["checks"]:
        if check["state"] == "VERIFIED":
            continue
        review = reviews.get(stable_id("repair-target", check_signature(check)))
        if review and review.get("reason"):
            reason = review["reason"]
            if reason == "COMPLETE_ASSERTION":
                reason = "UNRESOLVED_ATTRIBUTES_OR_DEPENDENCY" if review.get("exact_confirmation") else "ANCHOR_NOT_CONFIRMED"
            gaps[check["check_id"]] = reason
    return gaps


def build_claim_review(plan, receipt, approved_mapping, index, authority, *, sources=None, completion=None):
    from .case_sources import current_sources, receipt_references

    identity = plan["input_identity"]
    if (receipt.get("snapshot") != plan["snapshot"] or any(
            receipt["scope"].get(key) != identity[key] for key in ("case_id", "snapshot_id", "index_generation"))):
        raise ValueError("独立审计的案卷、快照或索引代次不一致。")
    association = plan.get("association", {})
    mappings = {row["check_id"]: row for row in plan["dispatch_mapping"]}
    fragments = {row["fragment_id"]: row for row in association.get("fragments", [])}
    items = {row["fragment_id"]: row for row in receipt["items"]}
    approved_rows = (approved_mapping or {}).get("checks", [])
    direct_approvals = {row["check_id"]: row for row in approved_rows}
    try:
        actual = sources
        if actual is None:
            references = list(receipt_references(receipt))
            actual = current_sources(index, receipt["scope"], references) if authority and references else {}
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        actual = {}
    procedural = {row["evidence_id"]: row for row in authority.get("procedure_sources", [])} if authority else {}
    scoped_materials = {row["document_id"]: row for row in (authority or {}).get("materials", [])}
    procedure_index = {eid: record for eid, record in actual.items() if record["evidence"]["document_id"] in scoped_materials
                       and scoped_materials[record["evidence"]["document_id"]].get("kind") not in {None,"未分类"}
                       and scoped_materials[record["evidence"]["document_id"]]["document_version"] == record["evidence"]["document_version"]}
    extra = {}
    if completion and completion[1] and association and authority:
        # 只有本轮已分配给获批主张且已交给该段的普通证据可进入补核，专项与仅供参考材料不进入。
        allocated = {eid for cid, mapping in mappings.items() if cid in completion[0] and cid not in direct_approvals
                     for eid in mapping.get("initial_evidence_ids", [])}
        catalog = {r["evidence_id"]: r for r in association.get("candidate_catalog", [])
                   if r["evidence_id"] in allocated and r.get("source_channel") == "ORDINARY_INDEX" and not r.get("reference_only")}
        if catalog:
            try:
                found = current_sources(index, receipt["scope"], catalog.values())
                extra = {eid: record["evidence"] for eid, record in found.items() if eid in catalog and all(
                    record["evidence"].get(k) == catalog[eid].get(k) for k in ("document_id", "document_version", "text", "locator"))}
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
                extra = {}
    if (actual or extra) and association:
        from document_review.association import source_catalog
        from document_review.decomposition_association import ordinary_allowed, ordinary_guard

        try:
            scope, documents = source_catalog(index)
            if scope != receipt["scope"]:
                raise ValueError("核验回执与当前索引代次不一致。")
            banned, excluded = ordinary_guard(index, scope, documents, plan["input_identity"], authority,
                                               association["input_identity"]["retrieval"].get("own_cases", {}))
            actual = {eid: record for eid, record in actual.items() if ordinary_allowed(record["evidence"], banned, excluded)}
            extra = {eid: evidence for eid, evidence in extra.items() if ordinary_allowed(evidence, banned, excluded)}
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            actual = {}
            extra = {}
            procedure_index = {}
    requirements = defaultdict(list)
    for row in plan["source_requirements"]:
        requirements[row["check_id"]].append(row)
    candidates = {row["requirement_id"]: row for row in association.get("source_results", [])}
    from document_review.association import get_json

    connections_path = index.parent / "associated" / "connections.json"
    initial_by_fragment = {block["id"]: block["initial_evidence_ids"] for block in get_json(connections_path)["blocks"]} if connections_path.is_file() else {}
    matched, hits = {}, defaultdict(list)
    nested, partial_parties, alignments, pending = set(), set(), {}, []
    for check in plan["checks"]:
        mapping = mappings.get(check["check_id"], {})
        fragment_id = mapping.get("fragment_id")
        result = items.get(fragment_id)
        options = approved_matches(mapping, result, approved_rows) or ordinary_matches(check, mapping, fragments.get(fragment_id), result)
        cid = check["check_id"]
        if (not options and check["state"] == "VERIFIED" and cid not in direct_approvals and result
                and len(check["statement"]) <= 4000 and cid not in plan["review"].get("original_only_check_ids", [])
                and result["result"].get("conclusion", {}).get("status") not in {None, "INCOMPLETE", "INVALID_INPUT"}):
            law = nested_citation(check, mapping, fragments.get(fragment_id), result)
            if law:
                options = [("LEGAL_REFERENCE", law)]
                nested.add(cid)
            elif completion and completion[0].get(cid) == claim_binding(plan, check):
                pending.append((check, mapping, result))
        if check["state"] == "VERIFIED" and len(options) == 1:
            kind, row = options[0]
            rid = row.get({"REVIEW_CHECK": "check_id", "EVIDENCE_CLAIM": "claim_id", "LEGAL_REFERENCE": "citation_id"}[kind])
            if isinstance(rid, str) and rid:
                key = (kind, fragment_id, rid)
                matched[check["check_id"]] = (key, row)
                hits[key].append(check["check_id"])
    tasks, comparisons, assessments, supplements, unavailable = {}, {}, {}, {}, {}
    for check, mapping, item in pending:
        cid, fid = check["check_id"], mapping["fragment_id"]
        if (check["element_type"] not in {"E-FACT", "E-SUBJ", "E-EVID", "E-PURP", "E-CLAIM", "E-FOCUS"}
                or len(expected_anchors(mapping)) != 1 or check.get("manual_edit_id") or fid not in fragments
                or item["result"].get("evidence", {}).get("run_status") != "COMPLETE"):
            continue
        options = alignment_options(check, mapping, fragments.get(fid), item, actual, hits)
        if len(options) == 1 and check["element_type"] == "E-SUBJ":
            value = options[0][0]
            expected = content_anchor(expected_anchors(mapping)[0])
            if (content_anchor(fragment_anchor(value, fragments[fid], item["text"])) == expected
                    and partial_party_declaration(check, expected[2], value.get("statement"))):
                key = ("EVIDENCE_CLAIM", fid, value["claim_id"])
                matched[cid] = (key, value)
                hits[key].append(cid)
                partial_parties.add(cid)
                continue
        if not completion[1] or len(options) > 8:
            continue
        ids = mapping.get("initial_evidence_ids", [])
        invalid_refs = any(valid_refs(r.get("references", []), actual, {}) is None
                           for r in item["result"].get("evidence", {}).get("claims", []))
        evidence_task = None
        if (not invalid_refs and 0 < len(ids) <= 8 and all(
                eid in extra and eid in initial_by_fragment.get(fid, []) and 0 < len(extra[eid]["text"]) <= 1200
                for eid in ids)):
            assessments[cid] = [extra[eid] for eid in ids]
            evidence_task = {"binding": completion[0][cid], "fragment": fid, "statement": check["statement"],
                             "quote": expected_anchors(mapping)[0][2], "mode": "evidence", "ids": ids,
                             "candidates": [{"quote": r["text"]} for r in assessments[cid]]}
        if not options:
            # 既有引用损坏时不能用重新推断的结论掩盖原错误。
            if invalid_refs:
                unavailable[cid] = "REFERENCE_REVALIDATION_FAILED"
                continue
            required = [candidates.get(s["requirement_id"], {}) for s in requirements[cid]
                        if s["source_kind"] == "CASE_EVIDENCE" and s["required"]]
            if not ids and required:
                unavailable[cid] = ("CLAIM_NO_CANDIDATE" if all(s.get("state") == "NO_RESULTS" for s in required)
                                    else "CLAIM_CANDIDATE_PENDING")
                continue
            if not evidence_task:
                if ids:
                    unavailable[cid] = "CLAIM_CANDIDATE_PENDING"
                continue
            tasks[cid] = evidence_task
            continue
        comparisons[cid] = options
        tasks[cid] = {"binding": completion[0][cid], "fragment": fid, "statement": check["statement"],
                      "proofs": [(r["claim_id"], r.get("verdict"), r["references"]) for r, _ in options],
                      "quote": expected_anchors(mapping)[0][2],
                      "candidates": [{"statement": r.get("statement", r["quote"]), "quote": r["quote"],
                                      "references": [ref["quote"] for ref in r["references"]]} for r, _ in options]}
        if evidence_task:
            tasks[cid]["fallback"] = evidence_task
    if tasks:
        alignments = completion[1](tasks)
        for cid, decision in alignments.items():
            if decision.get("blocked"):
                unavailable[cid] = decision["blocked"]
                continue
            if cid not in comparisons or decision.get("assessment"):
                evidence_task = tasks[cid].get("fallback", tasks[cid])
                decision = decision.get("assessment", decision)
                refs = []
                if decision["relation"] != "NONE":
                    src = assessments[cid][decision["candidate"]]
                    refs.append({**{k: src[k] for k in ("evidence_id", "document_id", "document_version", "locator")},
                                 "start": 0, "end": len(src["text"]), "quote": src["text"], "relation": decision["relation"]})
                key = ("SUPPLEMENT", tasks[cid]["fragment"], cid)
                supplements[cid] = {"references": refs, "reviewed_evidence_ids": evidence_task["ids"],
                                    "assessment_complete": True, "verdict": "CONFLICT" if decision["relation"] == "OPPOSE" else "NEEDS_REVIEW"}
                matched[cid] = (key, supplements[cid])
                hits[key].append(cid)
                continue
            if decision["relation"] == "NONE":
                continue
            value, exact = comparisons[cid][decision["candidate"]]
            key = ("EVIDENCE_CLAIM", tasks[cid]["fragment"], value["claim_id"])
            if not exact:
                decision["relation"] = "PARTIAL"
            matched[cid] = (key, value)
            hits[key].append(cid)
    case = receipt.get("case_review", {})
    clause_checks = {row["check_id"]: row for row in case.get("statements", [])
                     if row.get("independent_proof", {}).get("kind") == "EXACT_PAYMENT_REQUEST"
                     and row.get("status") == "VERIFIED"}
    conflict_ids = {cid for conflict in case.get("professional_conflicts", []) for cid in conflict["check_ids"]}
    blocked_events = {cid for event in case.get("events", []) if event["status"] != "VERIFIED" for cid in event["check_ids"]}
    invalid_checks = {entry.get("check_id") for entry in case.get("limitations", [])
                      if entry.get("reason") in {"CHECK_REVALIDATION_FAILED", "SOURCE_REVALIDATION_FAILED"}}
    rows, diagnostics = [], []
    gaps = release_gaps(plan)
    for check in plan["checks"]:
        cid = check["check_id"]
        mapping = mappings.get(cid, {})
        fid = mapping.get("fragment_id")
        item = items.get(fid, {})
        outcome = item.get("result", {})
        approval = direct_approvals.get(cid)
        approval_state = "INVALID" if approval and approval.get("status") == "INVALID" else "APPROVED" if approval else "NOT_APPROVED"
        row = {"check_id": cid, "binding": claim_binding(plan, check), "fragment_id": fid,
               **{name: check[name] for name in ("element_type", "statement", "anchors", "speaker", "polarity", "modality", "group_ids")},
               "approval_state": approval_state, "dispatch_state": "NOT_EXECUTED", "status": "NEEDS_REVIEW", "reason": None, "result_refs": [], "source_results": []}
        if check.get("manual_edit_id"):
            row["manual_edit_id"] = check["manual_edit_id"]
        if cid in alignments:
            row["alignment"] = alignments[cid]
        if cid in supplements:
            row["supplement"] = supplements[cid]
        if cid in plan.get("review", {}).get("original_only_check_ids", []):
            row["original_only"] = True
        match = matched.get(cid)
        key = match[0] if match else None
        if key and len(hits[key]) != 1:
            match = None
        if check["state"] != "VERIFIED":
            row["reason"] = "D5_CHECK_NOT_RELEASED"
            if cid in gaps:
                row["release_gap"] = gaps[cid]
        elif not fid:
            row["reason"] = mapping.get("reason") or association.get("reason", "CLAIM_NOT_MAPPED")
        elif len(expected_anchors(mapping)) > 20 or len(check["statement"]) > 4000:
            row["reason"] = "APPROVED_CHECK_ANCHOR_OR_TEXT_LIMIT"
        elif not match:
            row["status"] = "INCOMPLETE" if outcome.get("conclusion", {}).get("status") in {None, "INCOMPLETE", "INVALID_INPUT"} else "NEEDS_REVIEW"
            row["reason"] = (approval or {}).get("reason") or ("RESULT_MAPPING_AMBIGUOUS" if key else "CLAIM_RESULT_MISSING")
            if cid in unavailable:
                row["reason"] = unavailable[cid]
                if row["reason"] == "CLAIM_NO_CANDIDATE":
                    row["status"] = "MISSING_EVIDENCE"
            elif cid in alignments and not key:
                row["reason"] = "CLAIM_SCOPE_DIFFERENT"
            elif cid in tasks and cid not in alignments:
                row["reason"] = "CLAIM_ALIGNMENT_INCOMPLETE"
        if match:
            (kind, _, rid), value = match
            row["result_refs"].append({"kind": kind, "fragment_id": fid, "result_id": rid})
            row["dispatch_state"] = "APPROVED_EXECUTED" if kind == "REVIEW_CHECK" else "ORDINARY_EXECUTED"
            if kind == "REVIEW_CHECK":
                row["approval_state"] = "APPROVED"

                if rid in invalid_checks:
                    match = None
                    row.update(status="NEEDS_REVIEW", reason="CHECK_REVALIDATION_FAILED", dispatch_state="NOT_EXECUTED", result_refs=[])
        for source in requirements[cid]:
            requirement_id, kind = source["requirement_id"], source["source_kind"]
            prepared = candidates.get(requirement_id, {})
            state, refs, reason = "NEEDS_REVIEW", [], prepared.get("reason") or "SOURCE_RESULT_NOT_EXECUTED"
            if check["state"] == "VERIFIED" and kind == "DOCUMENT":
                state, reason = "SUPPORTED", None
            elif row["reason"] == "CLAIM_NO_CANDIDATE" and kind == "CASE_EVIDENCE":
                state, reason = "MISSING_EVIDENCE", row["reason"]
            elif match and match[0][0] == "REVIEW_CHECK" and kind == "CASE_EVIDENCE":
                sources = [entry for entry in match[1].get("sources", []) if ".procedure." not in entry.get("requirement_id", "")]
                # 回证仅对当前期限专项的明确绑定项生效，不能用于其他普通证据检查。
                deadline_ids = set(mapping.get("deadline_source_ids", []))
                approved = actual | {eid: procedure_index[eid] for eid in deadline_ids if eid in procedure_index}
                state, refs, reason = source_status(sources, approved)
                clause = clause_checks.get(rid)
                if (clause and check["element_type"] == "E-CLAIM" and check["modality"] == "REQUEST"
                        and check["polarity"] == "AFFIRM" and state in {"NEEDS_REVIEW", "MISSING_EVIDENCE"}
                        and clause["fragment_id"] == fid and clause["anchor"]["quote"] == check["statement"]
                        and refs == [clause["independent_proof"]["evidence_id"]]
                        and len(sources) == 1 and sources[0]["verdict"] == "PARTIAL"
                        and len(clause["references"]) == 1 and clause["references"][0]["source_status"] == "VERIFIED"
                        and check["statement"] == "请求" + approved[refs[0]]["evidence"]["text"]
                        and any(rid in issue["check_ids"] and issue["status"] == "COMPLETE"
                                and issue.get("reasoning", {}).get("status") == "COMPLETE"
                                and any(rule["status"] == "REVIEWED_RULE_MATCH" for rule in issue.get("applicability", []))
                                for issue in case.get("issues", []))):
                    state, reason = "SUPPORTED", "合同标题和完整付款条款与诉请逐字核对一致；模型原判保留为部分支持。"
                if check["element_type"] == "E-CALC":
                    calculations = [r for r in receipt.get("case_review", {}).get("calculations", []) if r.get("target_check_id") == match[0][2]]
                    if len(calculations) == 1 and isinstance(calculations[0].get("calculation_id"), str):
                        calculation = calculations[0]
                        row["result_refs"].append({"kind": "CASE_REVIEW", "fragment_id": fid, "result_id": calculation["calculation_id"]})
                        if calculation.get("kind") == "appeal_deadline":
                            for check_id in calculation.get("check_ids", []):
                                deadline_ids.update(mappings.get(check_id, {}).get("deadline_source_ids", []))
                            approved = actual | {eid: procedure_index[eid] for eid in deadline_ids if eid in procedure_index}
                        if valid_refs(calculation.get("references", []), approved, {}) is None:
                            state, reason = "NEEDS_REVIEW", "REFERENCE_REVALIDATION_FAILED"
                        elif not calculation.get("references") and calculation.get("status") == "SUPPORTED":
                            state, reason = "NEEDS_REVIEW", "CALCULATION_REFERENCE_MISSING"
                        else:
                            state = aggregate_status([state, result_status(calculation)])
                    else:
                        state, reason = "NEEDS_REVIEW", "CALCULATION_RESULT_MISSING"
            elif match and match[0][0] == "SUPPLEMENT" and kind == "CASE_EVIDENCE":
                state, refs, reason = source_status([match[1]], {eid: {"evidence": r} for eid, r in extra.items()})
            elif match and match[0][0] == "EVIDENCE_CLAIM" and kind == "CASE_EVIDENCE":
                state, refs, reason = source_status([match[1]], actual)
            elif match and match[0][0] == "LEGAL_REFERENCE" and kind in {"STATUTE", "PRECEDENT"}:
                legal = match[1]
                state = "SUPPORTED" if legal.get("status") == "SOURCE_LINKED" and legal.get("identity") and legal.get("verification") else "NEEDS_REVIEW"
                refs, reason = [match[0][2]], None if state == "SUPPORTED" else legal.get("status")
            elif match and match[0][0] == "REVIEW_CHECK" and kind == "PROCEDURE_SOURCE":
                section = {"first_instance": "first_instance", "second_instance": "appeal_comparison", "final_award": "arbitration"}.get(receipt["procedure"]["stage"])
                specialist = [entry for entry in outcome.get("review", {}).get(section, {}).get("checks", []) if entry.get("check_id") == match[0][2]]
                if len(specialist) == 1:
                    specialized = specialist[0]
                    checked = valid_refs(specialized.get("references", []), procedure_index, procedural)
                    if (checked is not None and source.get("purpose") == "核对一审答辩对应文书"
                            and not set(checked).issubset(prepared["candidate_ids"])):
                        checked = None
                    anchor = fragment_anchor(specialized.get("anchor", {}), {"start":0}, (authority or {}).get("text", ""))
                    if checked is not None and anchor in expected_anchors(mapping):
                        state, refs, reason = result_status(specialized), checked, specialized.get("reason")
                        if state == "SUPPORTED" and not checked:
                            state, reason = "NEEDS_REVIEW", "PROCEDURE_REFERENCE_MISSING"
                    else:
                        reason = "REFERENCE_REVALIDATION_FAILED"
            if kind == "CASE_EVIDENCE" and state == "SUPPORTED" and check["polarity"] == "NEGATE" and source.get("purpose") == "核对付款事件或完整否定期间":
                from document_review.decomposition_association import confirmed_period_ids

                confirmed = confirmed_period_ids(check, source, authority or {}, {eid:record["evidence"] for eid,record in actual.items()})
                if not set(confirmed).intersection(refs):
                    state, reason = "NEEDS_REVIEW", "COMPLETE_ACCOUNT_PERIOD_NOT_CONFIRMED"
            if (kind == "CASE_EVIDENCE" and state == "NEEDS_REVIEW" and prepared.get("allocated_ids") and fid in initial_by_fragment
                    and not set(prepared["allocated_ids"]) <= set(initial_by_fragment[fid])):
                reason = reason if reason not in {None,"SOURCE_RESULT_NOT_EXECUTED"} else "DISPATCH_EVIDENCE_BUDGET_PENDING"
            row["source_results"].append({"requirement_id": requirement_id, "source_kind": kind, "required": source["required"],
                                          "status": state, "reference_ids": refs, "reason": reason})
        if match:
            relevant = [entry["status"] for entry in row["source_results"] if entry["required"] or entry["status"] == "CONTRADICTED"]
            if not any(entry["source_kind"] != "DOCUMENT" and entry["status"] == "SUPPORTED" for entry in row["source_results"]):
                relevant.append("NEEDS_REVIEW")
            row["status"] = aggregate_status(relevant)
            row["reason"] = None if row["status"] == "SUPPORTED" else "REQUIRED_SOURCE_OR_DEPENDENCY_UNRESOLVED"
            if cid in supplements:
                relation = alignments[cid].get("assessment", alignments[cid])["relation"]
                if relation == "OPPOSE":
                    row.update(status="CONTRADICTED", reason="CLAIM_SUPPLEMENT_CONFLICT")
                elif relation == "NONE":
                    row.update(status="NEEDS_REVIEW", reason="CLAIM_SUPPLEMENT_GAP")
                else:
                    row.update(status="NEEDS_REVIEW", reason="CLAIM_SUPPLEMENT_REVIEW")
            if cid in nested or cid in partial_parties or alignments.get(cid, {}).get("relation") == "PARTIAL":
                if row["status"] not in {"INCOMPLETE", "CONTRADICTED", "MISSING_EVIDENCE"}:
                    row.update(status="NEEDS_REVIEW", reason="LEGAL_APPLICATION_REVIEW" if cid in nested else "CLAIM_PARTIAL_MATCH")
        if match and match[0][0] == "REVIEW_CHECK" and row["status"] == "SUPPORTED":
            if rid in conflict_ids:
                row.update(status="NEEDS_REVIEW", reason="PROFESSIONAL_CONFLICT")
            elif rid in blocked_events:
                row.update(status="NEEDS_REVIEW", reason="EVENT_PREREQUISITES_UNRESOLVED")
        if row["dispatch_state"] == "NOT_EXECUTED":
            diagnostics.append({"kind": "CLAIM_NOT_EXECUTED", "check_id": cid, "reason": row["reason"], "anchor_refs": row["anchors"]})
        rows.append(row)
    # 新发现的原文范围进入待拆解诊断，只有 D4/D5 已验证事项进入正式主张结果集合。
    for fid, item in items.items():
        fragment = fragments.get(fid)
        if not fragment:
            continue
        for claim in item["result"].get("evidence", {}).get("claims", []):
            rid = claim.get("claim_id")
            if ("EVIDENCE_CLAIM", fid, rid) in hits:
                continue
            anchor = fragment_anchor(claim, fragment, item["text"])
            if anchor and not any(any(content_anchor((a["start"],a["end"],a["quote"])) == content_anchor(anchor) for a in row["anchors"])
                                  for row in rows if row["fragment_id"] == fid):
                diagnostics.append({"kind": "HARNESS_DISCOVERED_CLAIM", "reason": "INDEPENDENT_DECOMPOSITION_REVIEW_REQUIRED",
                                    "anchor_refs": [{"origin": "WORKING_DOCUMENT", "block_id": fragment["block_id"], "start": anchor[0], "end": anchor[1], "quote": anchor[2]}]})
    diagnostics.extend({"kind": "DECOMPOSITION_UNRESOLVED", "reason": gap.get("reason", "D5_UNRESOLVED"), "anchor_refs": [gap]}
                       for gap in plan["review"].get("unresolved_ranges", []))
    for field in plan["missing_fields"]:
        diagnostic = {"kind": "MISSING_FIELD", "reason": field.get("reason", field.get("rule_id", "MISSING_FIELD_CANDIDATE")),
                      "anchor_refs": field.get("checked_ranges", field.get("anchors", field.get("ranges", [])))}
        if (field.get("review_state") == "ABSENCE_OF_EXPLICIT_FIELD_SIGNAL" and field.get("state") == "CANDIDATE"
                and field.get("requires_professional_confirmation") is True and field.get("missing_id")):
            diagnostic.update(field_id=field["missing_id"], field=field["field"], rule_id=field["rule_id"])
        diagnostics.append(diagnostic)
    if plan["coverage"].get("blocked_reason"):
        diagnostics.append({"kind": "DOCUMENT_BLOCKED", "reason": plan["coverage"]["blocked_reason"], "anchor_refs": []})
    for edit_id in plan.get("manual_edits", {}).get("pending_edit_ids", []):
        diagnostics.append({"kind": "CLAIM_EDIT_PENDING", "reason": "CLAIM_EDIT_IDENTITY_CHANGED", "edit_id": edit_id, "anchor_refs": []})
    blocks = {block["block_id"]: block for block in plan["blocks"]}
    for denial, payment in payment_period_conflicts(rows, blocks):
        for row in (denial, payment):
            row.update(status="CONTRADICTED", reason="PAYMENT_PERIOD_CONFLICT")
    link_loan_request(rows, case, matched, actual, scoped_materials, conflict_ids | blocked_events | invalid_checks)
    by_id = {row["check_id"]: row for row in rows}
    relations = []
    dependencies = [relation for relation in plan["relations"] if relation["relation_type"] in {"CALC_INPUT", "REQUIRES"}]
    for _ in range(len(rows)):
        changed = False
        for relation in dependencies:
            src, target = relation["source_check_id"], relation["target_check_id"]
            if src in by_id and target in by_id and by_id[src]["status"] != "SUPPORTED" and by_id[target]["status"] == "SUPPORTED":
                by_id[target].update(status="NEEDS_REVIEW", reason="DEPENDENCY_NOT_RESOLVED")
                changed = True
        if not changed:
            break
    for relation in plan["relations"]:
        src, target = relation["source_check_id"], relation["target_check_id"]
        established = src in by_id and target in by_id and by_id[src]["status"] == "SUPPORTED" and by_id[target]["status"] == "SUPPORTED"
        state = "CURRENT_MEMBERS_CHECKED" if established else "NEEDS_REVIEW"
        relations.append({key: relation[key] for key in ("relation_id", "relation_type", "source_check_id", "target_check_id")} |
                         {"state": state, "reason": None if established else "DEPENDENCY_NOT_RESOLVED"})
    groups = []
    for group in plan["groups"]:
        state = aggregate_status([by_id[cid]["status"] for cid in group["member_check_ids"] if cid in by_id])
        groups.append({"group_id":group["group_id"],"member_check_ids":group["member_check_ids"],"status":state,
                       "reason":None if state=="SUPPORTED" else "MEMBER_RESULT_UNRESOLVED"})
    return {"schema_version": 1, "binding": {"document_version": plan["input_identity"]["document_version"],
            "index_generation": plan["input_identity"]["index_generation"], "review_run_id": plan["review"].get("run_id"),
            "association_run_key": association.get("run_key"), **{key: value for key, value in plan.get("manual_edits", {}).items() if key in {"edit_revision", "edit_digest"}}},
            "status": "UNAVAILABLE" if not association or association["state"] == "UNAVAILABLE" else "PARTIAL" if diagnostics or any(row["status"] != "SUPPORTED" for row in rows) else "COMPLETE",
            "checks": rows, "groups": groups, "relations": relations, "diagnostics": diagnostics}
