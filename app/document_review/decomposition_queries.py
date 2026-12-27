"""D6 原文查询视角、片段映射和证据候选预算。"""

import re
from collections import defaultdict
from unicodedata import normalize

from harness.evidence_harness.core.payment_records import payment_record, payment_records

from .decomposition import fingerprint, utf16_size
from .decomposition_claims import AMOUNT, NEGATIVE
from .decomposition_normalization import FACT_CONTEXT_REASON, anchor_key, amount_currency, amount_value, compatible_amount, date_value, monetary_fields, monetary_values, stable_id, values
from .statement_patterns import IDENTIFIER


QUERY_RULE_VERSION = "claim-query-v1.4"
ALLOCATION_RULE_VERSION = "claim-allocation-v1.5"
FRAGMENT_LIMIT = 4000
INITIAL_LIMIT = 20
CATALOG_LIMIT = 500
CONTEXT_REFERENCE = re.compile(r"此后|其后|随后|上述|前述|该笔|此笔|该款|该证据|于同日|同一笔")
ACCOUNT_REF = re.compile(r"(?:账户|账号|卡号)\s*(?:为|[:：])?\s*([A-Za-z\d-]+)")
EVIDENCE_DATE = re.compile(r"(?<!\d)(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日|(?<!\d)\d{4}\s*[-/]\s*\d{1,2}\s*[-/]\s*\d{1,2}(?!\d)")
IDENTIFIED_TOTAL = re.compile(r"(合同|订单)(?:总价(?:款)?|总金额|金额)\s*(?:为|[:：]|共计|合计)?\s*(?P<amount>" + AMOUNT.pattern + r")")
VIEW_PRIORITY = {"CLAIM": 0, "CLAIM_PART": 0, "CALC_INPUT": 0, "CLAIM_CONTEXT": 1, "ORIGINAL_FRAGMENT": 2}


def fragment_ranges(plan, blocks):
    original = {row["block_id"]: row for row in plan["blocks"]}
    fragments = {}
    for row in blocks:
        block_id = row.get("parent_id", row["id"])
        source = original[block_id]
        left = row.get("_fragment_start", 0)
        right = left + len(row["text"])
        if row["id"] in fragments or source["text"][left:right] != row["text"] or len(row["text"]) > FRAGMENT_LIMIT:
            raise ValueError("D6 原段关联片段与当前工作稿不符。")
        start = source["snapshot_anchor"]["start"] + utf16_size(source["text"][:left])
        fragments[row["id"]] = {"fragment_id": row["id"], "block_id": block_id, "region_id": source["region_id"],
                                "start": start, "end": start + utf16_size(row["text"]), "text": row["text"],
                                "text_sha256": fingerprint(row["text"])}
    return fragments


def fragment_ref(fragment):
    return {"origin": "WORKING_DOCUMENT", "block_id": fragment["block_id"], "start": fragment["start"],
            "end": fragment["end"], "quote": fragment["text"]}


def map_check(row, fragments):
    occurrences = []
    for anchor in row["anchors"]:
        matches = [f["fragment_id"] for f in fragments.values() if anchor["origin"] == "WORKING_DOCUMENT" and
                   anchor["block_id"] == f["block_id"] and f["start"] <= anchor["start"] < anchor["end"] <= f["end"]]
        overlaps = [f["fragment_id"] for f in fragments.values() if anchor["origin"] == "WORKING_DOCUMENT" and
                    anchor["block_id"] == f["block_id"] and anchor["start"] < f["end"] and f["start"] < anchor["end"]]
        occurrences.append({"anchor": anchor, "fragment_ids": matches, "overlap_fragment_ids": overlaps})
    common = set.intersection(*(set(item["fragment_ids"]) for item in occurrences)) if occurrences else set()
    available = [item for item in occurrences if len(item["fragment_ids"]) == 1]
    fragment_id = None
    primary = []
    if len(common) == 1:
        fragment_id = next(iter(common))
        primary = row["anchors"]
        state = "EXACT"
    elif available and len({a["quote"] for a in row["anchors"]}) == 1 and all(a["origin"] == "WORKING_DOCUMENT" for a in row["anchors"]):
        fragment_id = available[0]["fragment_ids"][0]
        primary = [available[0]["anchor"]]
        state = "REPEATED_ANCHOR"
    elif any(a["origin"] != "WORKING_DOCUMENT" for a in row["anchors"]):
        state = "ATTACHMENT_MAPPING_PENDING"
    elif any(item["fragment_ids"] for item in occurrences) or any(a["block_id"] in {f["block_id"] for f in fragments.values()} for a in row["anchors"]):
        state = "CROSS_FRAGMENT_MAPPING_PENDING"
    else:
        state = "ORIGINAL_FRAGMENT_NOT_SELECTED"
    return {"check_id": row["check_id"], "fragment_id": fragment_id, "mapping_state": state,
            "anchor_refs": row["anchors"], "primary_anchor_refs": primary, "occurrences": occurrences,
            "group_ids": row["group_ids"], "requirement_ids": row["source_requirements"],
            "approval_state": "AWAITING_EXISTING_APPROVAL", "dispatch_state": "INTERNAL_CANDIDATE" if fragment_id else "UNSCHEDULED",
            "reason": None if fragment_id else state, "initial_evidence_ids": [], "procedure_candidate_ids": []}


def related_context(plan, check, released):
    """仅复用同区已放行的明确指代对象或计算输入，保留各自原文身份。"""
    related = []
    if check["element_type"] == "E-FACT":
        for relation in plan["relations"]:
            if (relation["relation_type"] == "DEPENDS_ON" and relation["source_check_id"] == check["check_id"]
                    and relation["target_check_id"] in released and relation["reason"] == FACT_CONTEXT_REASON):
                related.append(("CLAIM_CONTEXT", released[relation["target_check_id"]]))
    if check["element_type"] == "E-CALC":
        for relation in plan["relations"]:
            if relation["relation_type"] == "CALC_INPUT" and relation["target_check_id"] == check["check_id"] and relation["source_check_id"] in released:
                related.append(("CALC_INPUT", released[relation["source_check_id"]]))
        # 结果金额通常不会出现在合同里。只用同区同一陈述人唯一的借款编号检索原件，
        # 作为候选线索，专项批准和复算仍须独立验证合同、流水及借款人。
        if re.fullmatch(r"(?:借款本金余额|利息合计)\s*[:：]\s*\d{1,16}(?:\.\d{1,2})?\s*元", check["statement"]):
            numbers = [row for row in released.values()
                       if row["element_type"] == "E-FACT" and row["region_id"] == check["region_id"]
                       and row["speaker"] == check["speaker"] and row["polarity"] == "AFFIRM"
                       and row["modality"] == "ASSERTED" and row["statement"].startswith(("借款编号：", "借款编号:"))]
            if len(numbers) == 1 and ("CALC_INPUT", numbers[0]) not in related:
                related.append(("CALC_INPUT", numbers[0]))
    for group in plan["groups"]:
        if group["group_id"] not in check["group_ids"]:
            continue
        if check["element_type"] == "E-PURP" and group["group_kind"] == "EVIDENCE":
            target = released.get(group.get("target_check_id"))
            if target and target["element_type"] == "E-EVID":
                related.append(("CLAIM_CONTEXT", target))
        if check["element_type"] == "E-FACT" and CONTEXT_REFERENCE.search(check["statement"]) and group["group_kind"] == "RESPONSE":
            index = group["member_check_ids"].index(check["check_id"])
            for cid in reversed(group["member_check_ids"][:index]):
                target = released.get(cid)
                if target and target["element_type"] == "E-FACT" and target["speaker"] == check["speaker"]:
                    related.append(("CLAIM_CONTEXT", target))
                    break
    if check["element_type"] == "E-FACT" and CONTEXT_REFERENCE.search(check["statement"]) and not any(kind == "CLAIM_CONTEXT" for kind, _ in related):
        block_order = {row["block_id"]: i for i, row in enumerate(plan["blocks"])}
        first = check["anchors"][0]
        prior = [row for row in released.values() if row["check_id"] != check["check_id"] and row["element_type"] == "E-FACT" and
                 row["region_id"] == check["region_id"] and row["speaker"] == check["speaker"] and row["anchors"][-1]["origin"] == first["origin"] == "WORKING_DOCUMENT" and
                 row["anchors"][-1]["end"] <= first["start"] and block_order.get(first["block_id"], -10) - block_order.get(row["anchors"][-1]["block_id"], -20) in (0, 1)]
        # 只有唯一的相邻已复核事实才作为指代查询线索。
        if len(prior) == 1:
            related.append(("CLAIM_CONTEXT", prior[0]))
    return [(kind, row) for kind, row in related if row["region_id"] == check["region_id"] and row["check_id"] != check["check_id"]]


def query_views(check, related, fragments, mapping):
    """查询文本始终逐字来自受管原文；多处摘录以换行保留边界。"""
    views = []
    def add(kind, anchors, related_id=None, fragment_id=None):
        text = "\n".join(dict.fromkeys(a["quote"] for a in anchors))
        if text.strip() and len(text) <= FRAGMENT_LIMIT:
            views.append({"text": text, "view_kind": kind, "anchor_refs": anchors, "related_check_id": related_id,
                          "fragment_id": fragment_id})
    anchors = check["anchors"]
    if len("\n".join(dict.fromkeys(a["quote"] for a in anchors))) <= FRAGMENT_LIMIT:
        add("CLAIM", anchors)
    else:
        for a in anchors:
            # 真实长锚点切成可精确回查的连续原文范围，保留全部范围。
            for left in range(0, len(a["quote"]), FRAGMENT_LIMIT):
                quote = a["quote"][left:left+FRAGMENT_LIMIT]
                start = a["start"] + utf16_size(a["quote"][:left])
                add("CLAIM_PART", [{**a, "start": start, "end": start + utf16_size(quote), "quote": quote}])
    # 完整陈述中的金额和结论可能压低同一编号的反向记录。仅对唯一明确编号增加逐字原文视角。
    identifier_anchors = {}
    for a in anchors:
        for match in IDENTIFIER.finditer(a["quote"]):
            quote = match[2]
            start = a["start"] + utf16_size(a["quote"][:match.start(2)])
            identifier_anchors.setdefault((identifier_kind(match[1]), compact(quote)), {
                **a, "start": start, "end": start + utf16_size(quote), "quote": quote})
    if len(identifier_anchors) == 1:
        identifier = next(iter(identifier_anchors.values()))
        if len(identifier["quote"]) >= 4:
            add("CLAIM_PART", [identifier])
    for kind, row in related:
        if kind == "CALC_INPUT":
            add(kind, row["anchors"], row["check_id"])
        else:
            combined = sorted(row["anchors"] + check["anchors"], key=lambda a: (a["origin"], a.get("attachment_id", ""), a["start"], a["end"]))
            add(kind, combined, row["check_id"])
    ids = list(dict.fromkeys(fid for occurrence in mapping["occurrences"] for fid in occurrence["overlap_fragment_ids"]))
    for fid in ids:
        add("ORIGINAL_FRAGMENT", [fragment_ref(fragments[fid])], fragment_id=fid)
    return views


def read_query_plan(plan, fragments, mappings, released):
    queries, requirements = {}, {}
    mapping_by_id = {row["check_id"]: row for row in mappings}
    for requirement in plan["source_requirements"]:
        rid, cid = requirement["requirement_id"], requirement["check_id"]
        row = {"requirement_id": rid, "check_id": cid, "source_kind": requirement["source_kind"], "required": requirement["required"],
               "state": "NOT_RELEASED" if cid not in released else "PLANNED", "query_ids": [], "candidate_ids": [],
               "allocated_ids": [], "missing_inputs": list(requirement["missing_inputs"]), "slots": [], "reason": None}
        requirements[rid] = row
        if cid not in released or row["source_kind"] != "CASE_EVIDENCE":
            continue
        check = released[cid]
        related = related_context(plan, check, released)
        slots = {"PRIMARY": {"slot_id": stable_id("slot", [rid, "PRIMARY"]), "kind": "PRIMARY", "query_ids": [], "candidate_ids": [], "allocated_ids": []}}
        for view in query_views(check, related, fragments, mapping_by_id[cid]):
            qid = stable_id("query", [QUERY_RULE_VERSION, view["text"]])
            query = queries.setdefault(qid, {"query_id": qid, "text": view["text"], "views": [], "state": "PLANNED", "candidate_ids": []})
            entry = {**{key: value for key, value in view.items() if key != "text"}, "check_id": cid, "requirement_id": rid}
            query["views"].append(entry)
            if qid not in row["query_ids"]:
                row["query_ids"].append(qid)
            slot_key = view["related_check_id"] if view["view_kind"] == "CALC_INPUT" else "PRIMARY"
            slot = slots.setdefault(slot_key, {"slot_id": stable_id("slot", [rid, slot_key]), "kind": "CALC_INPUT", "related_check_id": slot_key,
                                                "query_ids": [], "candidate_ids": [], "allocated_ids": []})
            if qid not in slot["query_ids"]:
                slot["query_ids"].append(qid)
        row["slots"] = list(slots.values())
    return queries, requirements


def compact(value):
    return re.sub(r"\s+", "", normalize("NFKC", value).casefold())


def identifier_kind(label):
    return "合同" if label.startswith("合同") else "订单" if label.startswith("订单") else "交易"


def identified_numbers(text):
    result = defaultdict(set)
    for match in IDENTIFIER.finditer(text):
        result[identifier_kind(match[1])].add(compact(match[2]))
    return result


def identified_totals(text):
    result = defaultdict(set)
    for match in IDENTIFIED_TOTAL.finditer(text):
        raw = match["amount"]
        result[match[1]].update(monetary_values([(amount_value(raw), amount_currency(raw))]))
    return result


def candidate_features(check, evidence, requirement):
    raw = normalize("NFKC", evidence["text"])
    claim = normalize("NFKC", check["statement"])
    identifiers = identified_numbers(claim)
    evidence_ids = identified_numbers(raw)
    shared_kinds = identifiers.keys() & evidence_ids.keys()
    matched_kinds = {kind for kind in shared_kinds if identifiers[kind] & evidence_ids[kind]}
    exact_transaction = "交易" in matched_kinds
    accounts = {compact(match[1]) for match in ACCOUNT_REF.finditer(claim)}
    evidence_accounts = {compact(match[1]) for match in ACCOUNT_REF.finditer(raw)}
    exact_account = bool(accounts & evidence_accounts)
    raw_key = compact(raw)
    hints = [compact(v) for v in requirement["source_hint"] if v]
    amount = monetary_values((amount_value(match.group()), amount_currency(match.group())) for match in AMOUNT.finditer(raw))
    expected_amount = monetary_fields(check)
    same_amount = any(compatible_amount(a, b) for a in amount for b in expected_amount)
    claim_dates = {date_value(match.group()) for match in EVIDENCE_DATE.finditer(claim)} - {None}
    evidence_dates = {date_value(match.group()) for match in EVIDENCE_DATE.finditer(raw)} - {None}
    same_date = bool(claim_dates & evidence_dates)
    counter = exact_transaction and ((len(expected_amount) == len(amount) == 1 and not same_amount) or
                                     ((check["polarity"] == "NEGATE") != bool(NEGATIVE.search(raw))) or
                                     bool(accounts and evidence_accounts and not exact_account))
    scope_conflict = not exact_transaction and (bool(shared_kinds - matched_kinds) or
                                                bool(accounts and evidence_accounts and not exact_account))
    # 合同或订单编号相同不等于同一付款事件。只有同一明确编号下的同类总额差异才作为待查反证。
    if not scope_conflict and matched_kinds & {"合同", "订单"}:
        claim_totals, evidence_totals = identified_totals(claim), identified_totals(raw)
        counter |= any(len(identifiers[kind]) == len(evidence_ids[kind]) == 1 and
                       len(claim_totals[kind]) == len(evidence_totals[kind]) == 1 and
                       not any(compatible_amount(a, b) for a in claim_totals[kind] for b in evidence_totals[kind])
                       for kind in matched_kinds & {"合同", "订单"})
    identity_match = 4 if exact_transaction else 0
    identity_match += 3 * len(matched_kinds & {"合同", "订单"})
    identity_match += 3 if exact_account else 0
    identity_match += 2 * sum(bool(hint in raw_key) for hint in hints)
    field_match = int(same_amount) + int(same_date)
    # 单笔交易以完整事件身份聚合。不同编号的同额记录不能挤占必要来源名额。
    target = payment_record(check["statement"]) if check["polarity"] == "AFFIRM" else None
    if target:
        records = list(payment_records(evidence["text"], path=evidence.get("path", "")))
        matched = [record for record in records if record.identity == target.identity]
        if matched:
            identity_match = max(identity_match, 4)
            field_match = 1 + int(any(record.amount == target.amount for record in matched))
            counter = any(record.amount != target.amount for record in matched)
            scope_conflict = False
        elif records and len(records) == len(evidence["text"].strip().splitlines()):
            scope_conflict = True
    material_kind = evidence.get("material_kind", "")
    if material_kind and any(kind in material_kind or material_kind in kind for kind in requirement["expected_material_kinds"]):
        field_match += 1
    return identity_match, field_match, counter, scope_conflict


def rank_slot(slot, requirement, source, check, queries, catalog):
    ranks = defaultdict(list)
    for qid in slot["query_ids"]:
        query = queries[qid]
        relevant = [view for view in query["views"] if view["requirement_id"] == requirement["requirement_id"] and
                    (view["related_check_id"] == slot.get("related_check_id") if slot["kind"] == "CALC_INPUT" else view["view_kind"] != "CALC_INPUT")]
        if not relevant:
            continue
        priority = min(VIEW_PRIORITY[view["view_kind"]] for view in relevant)
        for rank, eid in enumerate(query["candidate_ids"], 1):
            ranks[eid].append((priority, rank))
    ordered = []
    for eid, evidence_ranks in ranks.items():
        identity, field_match, counter, scope_conflict = candidate_features(check, catalog[eid], source)
        exact_statement = compact(check["statement"]) in compact(catalog[eid]["text"])
        strongest = min(evidence_ranks, key=lambda pair: (pair[1], pair[0]))
        fusion = sum(1 / (60 + rank) for _, rank in evidence_ranks)
        ordered.append((eid, {"identity_match": identity, "field_match": field_match, "fusion_score": fusion,
                              "exact_statement_match": exact_statement,
                              "candidate_role": "POTENTIAL_COUNTEREVIDENCE" if counter else "SCOPE_CONFLICT" if scope_conflict else "CANDIDATE",
                              "view_ranks": [list(pair) for pair in sorted(set(evidence_ranks))], "best_view_rank": list(strongest)}))
    ordered.sort(key=lambda row: (row[1]["candidate_role"] == "SCOPE_CONFLICT", -row[1]["identity_match"], not row[1]["exact_statement_match"], -row[1]["fusion_score"],
                                  row[1]["best_view_rank"][1], -row[1]["field_match"], row[1]["best_view_rank"][0], row[0]))
    slot["candidate_ids"] = [eid for eid, _ in ordered]
    slot["candidate_details"] = {eid: data for eid, data in ordered}
    return slot["candidate_details"]


def allocate_candidates(requirements, mappings, catalog, *, fragment_limit=INITIAL_LIMIT, catalog_limit=CATALOG_LIMIT):
    """先为各项必要来源分配首位候选，再保留候选反证、辅助来源及佐证。"""
    by_check = {row["check_id"]: row for row in mappings}
    fragments, initial = defaultdict(list), {}
    tasks = []
    for row in requirements.values():
        mapping = by_check.get(row["check_id"])
        fid = mapping["fragment_id"] if mapping else None
        if row["source_kind"] != "CASE_EVIDENCE" or not fid:
            continue
        for slot in row["slots"]:
            tasks.append((row, slot, fid))

    def offer(row, slot, fid, options):
        for eid in options:
            if eid in slot["allocated_ids"] or eid not in catalog:
                continue
            if slot.get("candidate_details", row.get("candidate_details", {})).get(eid, {}).get("candidate_role") == "SCOPE_CONFLICT":
                continue
            if eid not in fragments[fid] and len(fragments[fid]) >= fragment_limit:
                continue
            if eid not in initial and len(initial) >= catalog_limit:
                continue
            initial[eid] = None
            if eid not in fragments[fid]:
                fragments[fid].append(eid)
            slot["allocated_ids"].append(eid)
            if eid not in row["allocated_ids"]:
                row["allocated_ids"].append(eid)
            return True
        return False

    def original_rank(detail):
        return min((rank for priority, rank in detail.get("view_ranks", ()) if priority == VIEW_PRIORITY["ORIGINAL_FRAGMENT"]), default=None)

    def original_options(row, slot):
        details = slot.get("candidate_details", row.get("candidate_details", {}))
        ranked = [(rank, eid) for eid in slot["candidate_ids"] if (rank := original_rank(details.get(eid, {}))) is not None]
        return [eid for _, eid in sorted(ranked)]

    necessary = [task for task in tasks if task[0]["required"]]
    auxiliary = [task for task in tasks if not task[0]["required"]]
    fragment_checks = defaultdict(set)
    for row, _, fid in tasks:
        fragment_checks[fid].add(row["check_id"])
    for row, slot, fid in necessary:
        details = slot.get("candidate_details", row.get("candidate_details", {}))
        primary_candidates = [eid for eid in slot["candidate_ids"] if details.get(eid, {}).get("candidate_role") != "POTENTIAL_COUNTEREVIDENCE"]
        # 原段检索已包含事实支持分配；只有明确的原文或身份线索才值得优先挤占其候选预算。
        specific = [eid for eid in primary_candidates if details.get(eid, {}).get("candidate_role") == "SPECIFIED_SOURCE_CANDIDATE"
                    or details.get(eid, {}).get("exact_statement_match") or details.get(eid, {}).get("identity_match", 0) > 0]
        if not offer(row, slot, fid, specific):
            if not offer(row, slot, fid, [eid for eid in original_options(row, slot) if eid in primary_candidates]):
                if not offer(row, slot, fid, primary_candidates):
                    offer(row, slot, fid, slot["candidate_ids"])
    for row, slot, fid in necessary:
        counters = [eid for eid in slot["candidate_ids"] if slot.get("candidate_details", row.get("candidate_details", {})).get(eid, {}).get("candidate_role") == "POTENTIAL_COUNTEREVIDENCE"]
        if not any(eid in slot["allocated_ids"] for eid in counters):
            offer(row, slot, fid, counters)
    for row, slot, fid in auxiliary:
        offer(row, slot, fid, slot["candidate_ids"])
    # 必要来源及明确反证获得首位候选后，优先补全仍适用的原段候选，再扩展独立视角。
    for rank in range(1, 6):
        for row, slot, fid in necessary + auxiliary:
            details = slot.get("candidate_details", row.get("candidate_details", {}))
            offer(row, slot, fid, [eid for eid in slot["candidate_ids"] if original_rank(details.get(eid, {})) == rank])
    # 同段拆成多个事实后，每项仍有必要来源和反证的首位候选。
    # 扩展时复用已分配原文，独立新增候选须有更明确的身份、字段或反证线索，避免弱相关结果随主张数累积。
    for _ in range(fragment_limit):
        changed = False
        for row, slot, fid in necessary + auxiliary:
            options = slot["candidate_ids"]
            if len(fragment_checks[fid]) > 1:
                details = slot.get("candidate_details", row.get("candidate_details", {}))
                def eligible(eid):
                    detail = details.get(eid, {})
                    return (eid in fragments[fid] or detail.get("candidate_role") in {"SPECIFIED_SOURCE_CANDIDATE", "POTENTIAL_COUNTEREVIDENCE"}
                            or detail.get("exact_statement_match") or detail.get("identity_match", 0) > 0
                            or detail.get("field_match", 0) >= 2 and any(
                                priority == VIEW_PRIORITY["CLAIM"] and rank <= 2 for priority, rank in detail.get("view_ranks", [])))
                options = [eid for eid in options if eligible(eid)]
            changed |= offer(row, slot, fid, options)
        if not changed:
            break

    for row, slot, fid in tasks:
        slot["unallocated_candidate_ids"] = [eid for eid in slot["candidate_ids"] if eid not in slot["allocated_ids"]]
        eligible = [eid for eid in slot["candidate_ids"] if slot.get("candidate_details", row.get("candidate_details", {})).get(eid, {}).get("candidate_role") != "SCOPE_CONFLICT"]
        slot["allocation_state"] = "ALLOCATED" if slot["allocated_ids"] else "BUDGET_PENDING" if eligible else "SCOPE_CONFLICT" if slot["candidate_ids"] else "NO_CANDIDATE"
        by_check[row["check_id"]]["initial_evidence_ids"] = list(dict.fromkeys(by_check[row["check_id"]]["initial_evidence_ids"] + row["allocated_ids"]))
    return list(initial), [{"fragment_id": fid, "initial_evidence_ids": ids} for fid, ids in fragments.items()]
