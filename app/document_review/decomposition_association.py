"""D6 基于复核放行主张的内部证据关联，复用现有原文检索及索引回查。"""

import json
import re
import sqlite3
from collections import defaultdict
from copy import deepcopy
from pathlib import PurePosixPath

from harness.evidence_harness.core.payment_records import payment_record
from retrieval.doclingrag.index import open_index
from retrieval.doclingrag.provenance import index_scope

from .decomposition import fingerprint
from .decomposition_claims import claim_source_blocks
from .decomposition_normalization import anchor_key, stable_id, values
from .decomposition_queries import (ALLOCATION_RULE_VERSION, CATALOG_LIMIT, INITIAL_LIMIT, QUERY_RULE_VERSION,
                                    allocate_candidates, compact, fragment_ranges, map_check, rank_slot, read_query_plan)
from .decomposition_review import validate_final_graph
from .decomposition_review_rules import source_index, validate_anchor, validate_structure


RULE_VERSION = "decomposition-association-v2"
QUERY_LIMIT = 5
SOURCE_DESCRIPTOR = ("evidence_id", "document_id", "document_version", "kind")
JUDGMENT = re.compile(r"判决书|裁定书|调解书|裁决书")
PROCEDURAL_MATERIAL = re.compile(r"送达回证|送达凭证|开庭传票|传票|应诉通知书|举证通知书|保全裁定|程序文书|机构仲裁规则|仲裁(?:受理|答辩|反请求)通知书|仲裁异议提交记录|仲裁庭审记录")
EVIDENCE_REFERENCE = re.compile(r"证据\s*(?:第|编号|序号)?\s*([A-Za-z\d一二三四五六七八九十]+)")


def procedure_descriptor(row):
    return {key: row[key] for key in SOURCE_DESCRIPTOR}


def candidate_location(row):
    location = row["locator"]["location"]
    if not isinstance(location["position"], str) or not location["position"] or not isinstance(location["pages"], list) or any(type(page) is not int or page <= 0 for page in location["pages"]) or len(set(location["pages"])) != len(location["pages"]):
        raise ValueError("D6 证据位置无效。")
    return location


def validate_d5_input(plan, index, scope, documents, authority):
    from .association import source_catalog

    validate_structure(plan)
    identity = plan["input_identity"]
    if (identity["case_id"] != scope["case_id"] or identity["snapshot_id"] != scope["snapshot_id"] or identity["index_generation"] != scope["index_generation"] or
            authority["snapshot"] != plan["snapshot"] or "\n".join(b["text"] for b in plan["blocks"]) != authority["text"]):
        raise ValueError("D6 复核稿件、授权快照或索引身份不符。")
    actual_scope, actual_documents = source_catalog(index)
    expected = {row["path"]: row for row in identity["materials"]}
    if (scope != actual_scope or documents != actual_documents or expected != documents or
            {(r["document_id"], r["document_version"]) for r in authority["materials"]} != {(r["document_id"], r["document_version"]) for r in documents.values()}):
        raise ValueError("D6 当前索引材料版本或授权范围不符。")
    descriptors = [procedure_descriptor(row) for row in authority.get("procedure_sources", [])]
    if descriptors != identity["procedure_sources"] or len({row["evidence_id"] for row in descriptors}) != len(descriptors):
        raise ValueError("D6 专项来源范围与复核输入不符。")
    for row in authority.get("procedure_sources", []):
        candidate_location(row)
        if not isinstance(row["text"], str) or not row["text"].strip() or len(row["text"]) > 4000:
            raise ValueError("D6 专项来源原文超限或为空。")
    released_ids = plan["review"]["released_check_ids"]
    if released_ids and (plan["review"]["bound_snapshot"] != plan["snapshot"] or plan["review"]["bound_run_key"] != plan["run_key"] or
                         plan["review"]["state"] not in {"VERIFIED", "PARTIAL"}):
        raise ValueError("D6 放行清单未绑定当前复核快照。")
    validate_final_graph(plan)
    if len(set(released_ids)) != len(released_ids):
        raise ValueError("D6 放行清单重复。")
    blocks, regions = claim_source_blocks(plan)
    indexed = source_index(blocks)
    released = {row["check_id"]: row for row in plan["checks"] if row["state"] == "VERIFIED"}
    for row in released.values():
        if row["element_type"] not in regions[row["region_id"]]["allowed_elements"] or not row["anchors"]:
            raise ValueError("D6 主张超出复核类型范围。")
        for a in row["anchors"]:
            validate_anchor(a, indexed, allowed_region=row["region_id"], element=row["element_type"])
    return released, indexed


def ordinary_guard(index, scope, documents, identity, authority, own_cases):
    """沿用材料排除及专项来源隔离；额外识别未管理入口的明确文书正文。"""
    from desktop_backend.material_scope import MIXED_NAME, PLEADING, SOURCE_TITLE, statement_page_kinds, title

    restrictions = {row["materialId"]: row for row in identity["material_restrictions"]}
    banned, excluded_pages = set(own_cases or {}), defaultdict(set)
    banned.update(row["document_id"] for row in authority["materials"] if PROCEDURAL_MATERIAL.search(row.get("kind", "")))
    by_path = {path: row["document_id"] for path, row in documents.items()}
    for doc_id, restriction in restrictions.items():
        if restriction.get("excluded") and doc_id in by_path.values():
            raise ValueError("D6 索引包含整份已排除材料。")
        excluded_pages[doc_id].update(restriction.get("pages", []))
        excluded_pages[doc_id].update(restriction.get("lockedPages", []))
    for row in authority.get("procedure_sources", []):
        pages = candidate_location(row)["pages"]
        if pages:
            excluded_pages[row["document_id"]].update(pages)
        else:
            banned.add(row["document_id"])
    # 索引本身应已投影排除页；无有效页号的受限来源不得进入普通查询结果。
    heads = defaultdict(lambda: defaultdict(list))
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("D6 校验时索引代次已变化。")
        for row in db.execute("SELECT source,pages,body FROM evidence ORDER BY id"):
            doc_id = by_path[row["source"]]
            pages = json.loads(row["pages"])
            explicitly_excluded = set(restrictions.get(doc_id, {}).get("pages", []))
            if explicitly_excluded and (not pages or explicitly_excluded.intersection(pages)):
                raise ValueError("D6 索引包含已排除页或不可验证页范围。")
            for page in pages or [0]:
                if len(heads[doc_id][page]) < 12:
                    heads[doc_id][page].extend(row["body"].splitlines()[:12-len(heads[doc_id][page])])
    for path, document in documents.items():
        doc_id = document["document_id"]
        name = PurePosixPath(path.replace("\\", "/")).name
        pages = heads.get(doc_id, {})
        if title(pages.get(0, [])):
            banned.add(doc_id)
        paged = {page: lines for page, lines in pages.items() if page}
        excluded_pages[doc_id].update(statement_page_kinds(paged, max(paged, default=0)))
        if PLEADING.search(name):
            # 混合文书名须有受管排除页或明确独立原件页依据。
            if not MIXED_NAME.search(name):
                banned.add(doc_id)
            elif not excluded_pages[doc_id] and not any(SOURCE_TITLE.match(compact(line)) for lines in paged.values() for line in lines[:5]):
                banned.add(doc_id)
    return banned, excluded_pages


def ordinary_allowed(row, banned, excluded_pages):
    from desktop_backend.material_scope import title

    doc_id = row["document_id"]
    pages = candidate_location(row)["pages"]
    return (doc_id not in banned and (not excluded_pages[doc_id] or bool(pages) and not excluded_pages[doc_id].intersection(pages)) and
            not title(row["text"].splitlines()))


def valid_index_candidates(index, scope, rows):
    from .case_sources import current_sources

    actual = current_sources(index, scope, rows)
    return {row["evidence_id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("evidence_id"), str) and row["evidence_id"] in actual and actual[row["evidence_id"]]["evidence"] == row}


def procedure_target(check, source, row, target_role=None):
    """目的限定在当前授权专项来源类型及真实对象线索。"""
    kind, text, statement = row["kind"], row["text"], check["statement"]
    evidence_refs = {compact(match[1]) for match in EVIDENCE_REFERENCE.finditer(statement)}
    if check["element_type"] == "E-CLAIM" and source["purpose"] == "核对一审答辩对应文书":
        return kind in source["expected_material_kinds"]
    if check["element_type"] == "E-CROSS":
        if evidence_refs:
            return kind in {"证据清单", "证据目录"} and bool(evidence_refs.intersection(compact(match[1]) for match in EVIDENCE_REFERENCE.finditer(text)))
        role_kinds = {"原告": ("起诉状", "反诉状"), "反诉原告": ("反诉状",), "被告": ("答辩状", "答辩书"),
                      "上诉人": ("上诉状",), "被上诉人": ("二审答辩状",), "申请人": ("仲裁申请书", "仲裁反请求申请书"),
                      "被申请人": ("仲裁答辩书", "仲裁答辩状")}
        return any(expected in kind for expected in role_kinds.get(target_role or check["speaker"], ()))
    if check["element_type"] == "E-ERR":
        cases = values(check, "case_number")
        return bool(JUDGMENT.search(kind)) and (not cases or any(compact(case) in compact(text) for case in cases))
    if check["element_type"] == "E-PROC":
        if source["purpose"] in {"核对仲裁程序期限", "核对仲裁异议时间"}:
            return kind in source["expected_material_kinds"]
        expected = ((r"送达|期限|开庭", r"送达|通知书|传票|裁定书"), (r"管辖|保全|回避|执行", r"裁定书|判决书|申请书"),
                    (r"仲裁协议|仲裁规则", r"仲裁规则|裁决书|仲裁申请书"))
        return any(re.search(signal, statement) and re.search(target, kind) for signal, target in expected)
    return False


def procedure_rank(check, row):
    quote = compact(check["statement"])
    raw = compact(row["text"])
    # 只用于候选排序。相同来源出现矛盾文字仍保留供核对。
    grams = {quote[i:i+4] for i in range(max(0, len(quote)-3))}
    return (int(bool(quote and quote in raw)), sum(gram in raw for gram in grams))


def authorized_procedure_candidates(check, requirement, authority, ordinary, own_cases, target_role=None):
    from .upstream import case_identity

    rows = []
    for row in authority.get("procedure_sources", []):
        if procedure_target(check, requirement, row, target_role):
            candidate_location(row)
            rows.append({**row, "source_channel": "PROCEDURE_AUTHORITY"})
    if requirement["purpose"] == "核对一审答辩对应文书":
        # 证据清单和起诉状有不同用途，由用户逐份确认，禁止从普通证据索引补入。
        return rows[:QUERY_LIMIT], False
    # 仅已有案卷确认的本案裁判原件可从当前索引回查为专项来源。
    kinds = {m["document_id"]: m["kind"] for m in authority["materials"]}
    for row in ordinary:
        doc_id = row["document_id"]
        if doc_id in (own_cases or {}) or PROCEDURAL_MATERIAL.search(kinds.get(doc_id, "")):
            record = {**row, "kind": kinds.get(doc_id, ""), "source_channel": "AUTHORIZED_INDEX_PROCEDURE"}
            cases = values(check, "case_number")
            known_case = own_cases.get(doc_id) if own_cases else None
            confirmed_own_case = check["element_type"] == "E-ERR" and known_case and cases and any(case_identity(case) == case_identity(known_case) for case in cases)
            appeal_request = (check["element_type"] == "E-CLAIM" and known_case
                              and requirement["purpose"] == "核对上诉请求对应的原审判项"
                              and record["kind"] in {"民事判决书", "民事裁定书"})
            if appeal_request or confirmed_own_case or procedure_target(check, requirement, record, target_role):
                rows.append(record)
    rows.sort(key=lambda row: (-procedure_rank(check, row)[0], -procedure_rank(check, row)[1], row["evidence_id"]))
    if requirement["purpose"] in {"核对仲裁程序期限", "核对仲裁异议时间"}:
        # 不同用途的程序原件须分别确认，保留同类候选供选择。
        return rows[:QUERY_LIMIT], False
    return rows[:QUERY_LIMIT], len({row["document_id"] for row in rows}) > 1


def indexed_procedure_sources(index, scope, documents, authority, own_cases):
    from .association import candidate
    from .upstream import case_identity
    from retrieval.doclingrag.rag import citation_rows

    kinds = {row["document_id"]: row["kind"] for row in authority["materials"]}
    result = []
    with open_index(index) as db:
        db.execute("BEGIN")
        if index_scope(db) != scope:
            raise ValueError("D6 专项来源索引已变化。")
        for path, doc in documents.items():
            did = doc["document_id"]
            if did not in (own_cases or {}) and not PROCEDURAL_MATERIAL.search(kinds.get(did, "")):
                continue
            rows = [row for row in citation_rows(db, path) if row["body"].strip() and len(row["body"]) <= 4000]
            if did in (own_cases or {}) and not any(case_identity(own_cases[did]) in case_identity(row["body"]) for row in rows):
                continue
            for row in rows:
                result.append(candidate({"case_id": scope["case_id"], "path": path, "document_id": did, "document_version": doc["document_version"],
                                         "text": row["body"], "location": {"position": row["position"], "pages": json.loads(row["pages"])}}, documents, scope["case_id"]))
    return result


def deadline_candidates(plan, released, indexed, kinds, excluded_pages):
    """送达回证只作为上诉期限的指定候选，不进入普通召回或其他主张。"""
    from harness.evidence_harness.runtime.skill_runtime import invoke_skill

    def field(text, label):
        value = invoke_skill("F1", "field", text, label)
        return value["value"] if value else ""

    result = {}
    for region in plan["regions"]:
        if region.get("subtype") != "appeal" or region.get("stage") != "second_instance":
            continue
        checks = [row for row in released.values() if row["region_id"] == region["region_id"]
                  and row["polarity"] == "AFFIRM" and row["modality"] == "ASSERTED"]
        targets = [row for row in checks if row["element_type"] == "E-CALC" and row["statement"].startswith("上诉期限")]
        if len(targets) != 1:
            continue
        text = "\n".join(row["statement"] for row in checks)
        number = field(text, "原审案号") or field(text, "一审案号")
        party = field(text, "上诉人")
        if not number or not party:
            continue
        for row in indexed:
            did = row["document_id"]
            kind = kinds.get(did)
            pages = candidate_location(row)["pages"]
            if excluded_pages[did] and (not pages or excluded_pages[did].intersection(pages)):
                continue
            if compact(field(row["text"], "案号")) != compact(number):
                continue
            if kind in {"送达回证", "民事送达回证"} and field(row["text"], "受送达人") == party:
                labels = ("上诉人", "送达日期")
            elif kind in {"民事判决书", "民事裁定书"}:
                labels = ("原审案号", "一审案号", "裁判类型", "上诉期限")
            else:
                continue
            for check in checks:
                if any(field(check["statement"], name) for name in labels):
                    result.setdefault(check["check_id"], []).append({**row, "kind": kind,
                                                                     "source_channel": "AUTHORIZED_INDEX_PROCEDURE"})
    return result


def confirmed_source_map(plan, review_plan, upstream):
    """沿用旧批准检查的指定证据，只有当前原文锚点完全对应时才进入新候选。"""
    if not upstream or not review_plan:
        return {}
    choices = upstream.get("confirmed", {}).get("checks", {})
    if not isinstance(choices, dict):
        return {}
    from .claim_handoff import approved_choice

    verified, result = {}, {}
    for candidate in review_plan["candidates"]:
        choice = choices.get(candidate["candidate_id"])
        if approved_choice(candidate, choice) and isinstance(choice.get("evidenceId"), str):
            if "claim" in candidate:
                result[candidate["claim"]["check_id"]] = [choice["evidenceId"]]
                continue
            key = tuple((a["start"], a["end"], a["quote"]) for a in candidate["anchors"])
            verified.setdefault(key, set()).add(choice["evidenceId"])
    for row in plan["checks"]:
        if row["state"] == "VERIFIED" and all(a["origin"] == "WORKING_DOCUMENT" for a in row["anchors"]):
            key = tuple((a["start"], a["end"], a["quote"]) for a in row["anchors"])
            if key in verified:
                result[row["check_id"]] = sorted(set(result.get(row["check_id"], [])) | verified[key])
    return result


def confirmed_period_ids(check, requirement, authority, specified):
    """完整期间仅按原文明确期间、账户、渠道及现有批准源确定候选。"""
    from .decomposition_queries import ACCOUNT_REF

    if check["polarity"] != "NEGATE" or not requirement["account"] or not requirement["channel"] or "complete_period" in requirement["missing_inputs"]:
        return []
    dates = sorted({field["value"] for field in check["fields"] if field["name"] == "date" and field.get("precision") == "DAY" and field["value"]})
    if len(dates) < 2:
        return []
    def account_key(value):
        match = ACCOUNT_REF.search(value)
        return compact(match[1] if match else value)
    accounts = {account_key(value) for value in requirement["account"]}
    channels = {compact(value) for value in requirement["channel"]}
    materials = {row["document_id"]: row for row in authority["materials"]}
    result = []
    for item in authority.get("complete_periods", []):
        eid = item["evidence_id"]
        row = specified.get(eid)
        material = materials.get(row["document_id"]) if row else None
        period = item["period"]
        if material and material.get("account") and material.get("channel") and account_key(material["account"]) in accounts and compact(material["channel"]) in channels and period["first"] <= dates[0] <= dates[-1] <= period["last"]:
            result.append(eid)
    return result


def candidate_clusters(catalog):
    """相同来源位置或同页相邻摘录组织成簇，每个真实引用保留自身身份。"""
    parent = {eid: eid for eid in catalog}
    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    by_page = defaultdict(list)
    for eid, row in catalog.items():
        location = candidate_location(row)
        key = (row["source_channel"], row["document_id"], row["document_version"], tuple(location["pages"]))
        by_page[key].append((eid, location["position"], compact(row["text"])))
    for items in by_page.values():
        for index, (eid, position, quote) in enumerate(items):
            for other_id, other_position, other_quote in items[index+1:]:
                overlap = min(len(quote), len(other_quote)) >= 12 and (quote in other_quote or other_quote in quote)
                ordinal = re.search(r"(?:段落|片段|第\s*)(\d+)(?:\s*[段行]|$)", position)
                other_ordinal = re.search(r"(?:段落|片段|第\s*)(\d+)(?:\s*[段行]|$)", other_position)
                adjacent = bool(catalog[eid]["locator"]["location"]["pages"] and ordinal and other_ordinal and abs(int(ordinal[1])-int(other_ordinal[1])) <= 1)
                if position == other_position or overlap or adjacent:
                    parent[root(other_id)] = root(eid)
    members = defaultdict(list)
    for eid in catalog:
        members[root(eid)].append(eid)
    return [{"cluster_id": stable_id("cluster", sorted(ids)), "candidate_ids": sorted(ids)} for ids in members.values()]


def execute_queries(queries, blocks, retrieve, index, scope, banned, excluded_pages, legacy_top_k=QUERY_LIMIT):
    legacy = {}
    for block in blocks:
        check, = block["checks"]
        if check["status"] == "no_results" or check["status"] == "candidates" and legacy_top_k >= QUERY_LIMIT:
            legacy[block["text"]] = block["citations"]["evidence"][:QUERY_LIMIT]
    # 仅复用原段完整单笔交易视角。编号、条件、其他段落及缺口仍按独立查询执行。
    normalized = {text.rstrip("。."): rows for text, rows in legacy.items() if payment_record(text)}
    for query in queries.values():
        text = query["text"]
        if text not in legacy and payment_record(text) and text.rstrip("。.") in normalized:
            legacy[text] = normalized[text.rstrip("。.")]
    needed = [row["text"] for row in queries.values() if row["text"] not in legacy]
    try:
        found = retrieve(needed) if needed else {}
    except (OSError, sqlite3.Error):
        found = {text: None for text in needed}
    if not isinstance(found, dict):
        found = {text: None for text in needed}
    raw_results = {**legacy, **found}
    references = [row for raw in raw_results.values() if isinstance(raw, list) for row in raw[:QUERY_LIMIT] if isinstance(row, dict)]
    verified = valid_index_candidates(index, scope, references) if references else {}
    catalog = {}
    for query in queries.values():
        raw = raw_results.get(query["text"])
        query["reused_original"] = query["text"] in legacy
        if not isinstance(raw, list):
            query.update(state="QUERY_FAILED", reason="LOCAL_QUERY_UNAVAILABLE_OR_INVALID")
            continue
        rejected = 0
        for row in raw[:QUERY_LIMIT] if isinstance(raw, list) else []:
            try:
                if verified.get(row["evidence_id"]) != row or not ordinary_allowed(row, banned, excluded_pages):
                    rejected += 1
                    continue
                eid = row["evidence_id"]
                if eid not in query["candidate_ids"]:
                    query["candidate_ids"].append(eid)
                    catalog[eid] = {**row, "source_channel": "ORDINARY_INDEX"}
            except (KeyError, ValueError, TypeError):
                rejected += 1
        if rejected:
            query["rejected_candidates"] = rejected
        query["state"] = "CANDIDATES_PARTIAL" if query["candidate_ids"] and rejected else "CANDIDATES" if query["candidate_ids"] else "INVALID_OR_OUT_OF_SCOPE_RESULTS" if rejected else "NO_RESULTS"
    return catalog


def association_identity(plan, scope, authority, retrieval):
    return {"scope": scope, "snapshot": plan["snapshot"], "document_version": plan["input_identity"]["document_version"],
            "review_bound_run_key": plan["run_key"], "review_run_id": plan["review"].get("run_id"),
            "released_digest": fingerprint(plan["review"]["released_check_ids"]), "materials_digest": fingerprint(plan["input_identity"]["materials"]),
            "restrictions_digest": fingerprint(plan["input_identity"]["material_restrictions"]),
            "procedure_sources_digest": fingerprint(authority.get("procedure_sources", [])), "authority_materials_digest": fingerprint(authority["materials"]),
            "complete_periods_digest": fingerprint(authority.get("complete_periods", [])), "retrieval": retrieval,
            "rule_version": RULE_VERSION, "query_rule_version": QUERY_RULE_VERSION, "allocation_rule_version": ALLOCATION_RULE_VERSION}


def seal_association(plan, result, mappings):
    payload = {key: item for key, item in plan.items() if key != "plan_digest"}
    result["association_digest"] = fingerprint(result)
    payload.update(association=result, dispatch_mapping=mappings)
    return {**payload, "plan_digest": fingerprint(payload)}


def associate_claims(plan, index, scope, documents, blocks, authority, legacy_initial, *, retrieve, own_cases=None, retrieval=None,
                     review_plan=None, upstream=None):
    from desktop_backend.files import MAX_MESSAGE
    from .association import indexed_evidence

    confirmed = confirmed_source_map(plan, review_plan, upstream)
    retrieval = {**(retrieval or {"mode": "local", "top_k": QUERY_LIMIT}), "own_cases": own_cases or {}, "specified_sources_digest": fingerprint(confirmed)}
    identity = association_identity(plan, scope, authority, retrieval)
    result = {"schema_version": 1, "input_identity": identity, "run_key": fingerprint(identity), "state": "UNAVAILABLE", "queries": [],
              "source_results": [], "candidate_catalog": [], "clusters": [], "initial_evidence_ids": [], "fragment_allocations": [], "fragments": [],
              "limits": {"query_top_k": QUERY_LIMIT, "per_fragment": INITIAL_LIMIT, "initial_catalog": CATALOG_LIMIT}}
    try:
        released, _ = validate_d5_input(plan, index, scope, documents, authority)
        fragments = fragment_ranges(plan, blocks)
        mappings = [map_check(row, fragments) for row in released.values()]
        queries, requirements = read_query_plan(plan, fragments, mappings, released)
        if not released:
            for row in requirements.values():
                row["reason"] = "D5_CHECK_NOT_RELEASED"
            result.update(reason="NO_RELEASED_CHECKS", source_results=list(requirements.values()))
            return seal_association(plan, result, [])
        banned, excluded_pages = ordinary_guard(index, scope, documents, plan["input_identity"], authority, own_cases)
        catalog = execute_queries(queries, blocks, retrieve, index, scope, banned, excluded_pages,
                                  retrieval.get("legacy_top_k", QUERY_LIMIT))
        material_kinds = {row["document_id"]: row.get("kind", "未分类") for row in authority["materials"]}
        for item in catalog.values():
            item["material_kind"] = material_kinds.get(item["document_id"], "未分类")
        # 既有完整期间及本案裁判的指定来源均须从当前索引重新回查。
        wanted = {row["evidence_id"] for row in authority.get("complete_periods", [])}
        wanted.update(row["evidence_id"] for row in legacy_initial if row["document_id"] in (own_cases or {}))
        wanted.update(eid for ids in confirmed.values() for eid in ids)
        specified = indexed_evidence(index, scope, documents, wanted, CATALOG_LIMIT)
        has_deadline = any(row["statement"].startswith("上诉期限") and row["element_type"] == "E-CALC"
                           for row in released.values())
        procedural_index = indexed_procedure_sources(index, scope, documents, authority, own_cases) if has_deadline or any(
            r["source_kind"] == "PROCEDURE_SOURCE" and r["check_id"] in released for r in plan["source_requirements"]) else []
        if has_deadline:
            deadlines = deadline_candidates(plan, released, procedural_index, material_kinds, excluded_pages)
            for mapping in mappings:
                candidates = deadlines.get(mapping["check_id"], [])[:QUERY_LIMIT]
                if candidates:
                    mapping["deadline_source_ids"] = [item["evidence_id"] for item in candidates]
                    mapping["procedure_candidate_ids"].extend(mapping["deadline_source_ids"])
                    catalog.update({item["evidence_id"]: item for item in candidates})
        sources = {row["requirement_id"]: row for row in plan["source_requirements"]}
        for rid, row in requirements.items():
            if row["check_id"] not in released:
                row["reason"] = "D5_CHECK_NOT_RELEASED"
                continue
            check, source = released[row["check_id"]], sources[rid]
            kind = row["source_kind"]
            if kind == "DOCUMENT":
                row.update(state="DOCUMENT_CONFIRMED", anchor_refs=check["anchors"])
            elif kind in {"STATUTE", "PRECEDENT"}:
                row.update(state="PERMISSION_REQUIRED" if source["state"] == "PERMISSION_REQUIRED" else "DEFERRED_LEGAL_LOOKUP",
                           legal_intent={"source_kind": kind, "source_hint": source["source_hint"], "event_date": plan["input_identity"]["event_date"]},
                           reason="EXISTING_LEGAL_ENTRY_REQUIRED")
            elif kind == "PROCEDURE_SOURCE":
                region = next(region for region in plan["regions"] if region["region_id"] == check["region_id"])
                target_role = region.get("counterparty_role") if check["speaker"] == "对方" else None
                candidates, ambiguous = authorized_procedure_candidates(check, source, authority, procedural_index, own_cases, target_role)
                for item in candidates:
                    catalog[item["evidence_id"]] = item
                row["candidate_ids"] = [item["evidence_id"] for item in candidates]
                row["state"] = "AMBIGUOUS_PROCEDURE_TARGET" if ambiguous else "PROCEDURE_CANDIDATES" if candidates else "NO_PROCEDURE_SOURCE" if authority.get("procedure_sources") or own_cases or procedural_index else "SOURCE_SCOPE_UNCONFIRMED"
                if not candidates or ambiguous:
                    row["reason"] = "PROCEDURE_TARGET_NOT_UNIQUELY_LOCATED"
                mapping = next(m for m in mappings if m["check_id"] == row["check_id"])
                mapping["procedure_candidate_ids"] = list(dict.fromkeys(mapping["procedure_candidate_ids"] + row["candidate_ids"]))
            elif kind == "CASE_EVIDENCE":
                details = {}
                for slot in row["slots"]:
                    context_check = released.get(slot.get("related_check_id"), check)
                    details.update(rank_slot(slot, row, source, context_check, queries, catalog))
                requested_ids = list(dict.fromkeys(confirmed.get(row["check_id"], []) + confirmed_period_ids(check, source, authority, specified)))
                specified_ids = []
                for eid in requested_ids:
                    item = specified.get(eid)
                    if item and ordinary_allowed(item, banned, excluded_pages):
                        catalog[eid] = {**item, "source_channel": "ORDINARY_INDEX", "material_kind": material_kinds.get(item["document_id"], "未分类")}
                        details[eid] = {**details.get(eid, {}), "candidate_role": "SPECIFIED_SOURCE_CANDIDATE"}
                        specified_ids.append(eid)
                if specified_ids and row["slots"]:
                    row["slots"][0]["candidate_ids"] = list(dict.fromkeys(specified_ids + row["slots"][0]["candidate_ids"]))
                    row["slots"][0].setdefault("candidate_details", {}).update({eid: details[eid] for eid in specified_ids})
                if requested_ids:
                    row.update(specified_candidate_ids=specified_ids, unavailable_specified_ids=[eid for eid in requested_ids if eid not in specified_ids])
                row["candidate_details"] = details
                row["candidate_ids"] = list(dict.fromkeys(eid for slot in row["slots"] for eid in slot["candidate_ids"]))
                states = [queries[qid]["state"] for qid in row["query_ids"]]
                row["state"] = ("SPECIFIED_SOURCE_UNAVAILABLE" if row.get("unavailable_specified_ids") else
                                "CANDIDATES_WITH_INPUT_GAPS" if row["candidate_ids"] and row["missing_inputs"] else
                                "PARTIAL_QUERY_RESULTS" if row["candidate_ids"] and any(state in {"QUERY_FAILED", "CANDIDATES_PARTIAL", "INVALID_OR_OUT_OF_SCOPE_RESULTS"} for state in states) else "CANDIDATES" if row["candidate_ids"] else
                                "QUERY_FAILED" if "QUERY_FAILED" in states else "NO_RESULTS" if states else "QUERY_NOT_MAPPABLE")
                if not row["candidate_ids"]:
                    row["reason"] = "NO_CURRENT_AUTHORIZED_CANDIDATE"
        initial, allocations = allocate_candidates(requirements, mappings, catalog)
        clusters = candidate_clusters(catalog)
        clusters_by_id = {eid: cluster["cluster_id"] for cluster in clusters for eid in cluster["candidate_ids"]}
        for row in requirements.values():
            if row["source_kind"] == "CASE_EVIDENCE" and row["candidate_ids"]:
                row["unallocated_candidate_ids"] = [eid for eid in row["candidate_ids"] if eid not in row["allocated_ids"]]
                mapping = next(m for m in mappings if m["check_id"] == row["check_id"])
                row["allocation_state"] = ("UNMAPPABLE" if mapping["fragment_id"] is None else "SCOPE_CONFLICT" if not row["allocated_ids"] and all(s["allocation_state"] in {"SCOPE_CONFLICT", "NO_CANDIDATE"} for s in row["slots"]) else
                                           "BUDGET_PENDING" if not row["allocated_ids"] or any(s["allocation_state"] == "BUDGET_PENDING" for s in row["slots"]) else
                                           "PARTIAL_SLOT" if any(s["kind"] == "CALC_INPUT" and not s["allocated_ids"] for s in row["slots"]) else "ALLOCATED")
                counters = list(dict.fromkeys(eid for eid, detail in row.get("candidate_details", {}).items() if detail["candidate_role"] == "POTENTIAL_COUNTEREVIDENCE"))
                ordinary = [eid for eid in row["allocated_ids"] if eid not in counters]
                primary = ordinary[0] if ordinary else None
                seen_clusters = {clusters_by_id[primary]} if primary else set()
                supplementary = []
                for eid in ordinary[1:]:
                    if clusters_by_id[eid] not in seen_clusters and len(supplementary) < 2:
                        supplementary.append(eid)
                        seen_clusters.add(clusters_by_id[eid])
                row["candidate_package"] = {"primary_candidate_id": primary, "supplementary_candidate_ids": supplementary,
                                             "potential_counterevidence_ids": counters}
        incomplete = any(row["required"] and row["check_id"] in released and (row["state"] not in {"DOCUMENT_CONFIRMED", "CANDIDATES", "PROCEDURE_CANDIDATES"} or row["missing_inputs"] or row.get("allocation_state") in {"BUDGET_PENDING", "UNMAPPABLE", "PARTIAL_SLOT", "SCOPE_CONFLICT"}) for row in requirements.values())
        result.update(state="UNAVAILABLE" if not released else "PARTIAL" if incomplete or any(m["fragment_id"] is None for m in mappings) else "COMPLETE",
                      queries=list(queries.values()), source_results=list(requirements.values()), candidate_catalog=list(catalog.values()), clusters=clusters,
                      initial_evidence_ids=initial, fragment_allocations=allocations,
                      fragments=[{k: v for k, v in item.items() if k != "text"} for item in fragments.values()])
        output = seal_association(plan, result, mappings)
        if len(json.dumps(output, ensure_ascii=False, indent=2).encode("utf-8")) + 1 <= MAX_MESSAGE:
            validate_association_binding(output, scope)
            return output
        # 优先压缩未分配的普通候选原文，仍保留版本、定位、原文哈希及证据 ID。
        initial_set = set(initial)
        compacted = []
        for row in result["candidate_catalog"]:
            if row["source_channel"] == "ORDINARY_INDEX" and row["evidence_id"] not in initial_set:
                compacted.append({**{k: v for k, v in row.items() if k != "text"}, "text_digest": fingerprint(row["text"]), "reference_only": True})
            else:
                compacted.append(row)
        result.pop("association_digest", None)
        result.update(candidate_catalog=compacted, compacted_candidates=sum(row.get("reference_only", False) for row in compacted))
        output = seal_association(plan, result, mappings)
        if len(json.dumps(output, ensure_ascii=False, indent=2).encode("utf-8")) + 1 <= MAX_MESSAGE:
            verify_association_sources(output, scope, index, authority)
            return output
        # 审计及完整原文优先；超限任务仍逐必要来源登记未调度原因。
        reason = "ASSOCIATION_OUTPUT_LIMIT"
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        reason = "ASSOCIATION_SCOPE_OR_INDEX_INVALID" if isinstance(error, ValueError) else "ASSOCIATION_UNAVAILABLE"
        result["failure_type"] = type(error).__name__
    result = {key: value for key, value in result.items() if key not in {"association_digest", "queries", "candidate_catalog", "clusters", "initial_evidence_ids", "fragment_allocations", "source_results", "fragments"}}
    result.update(state="UNAVAILABLE", reason=reason, queries=[], candidate_catalog=[], clusters=[], initial_evidence_ids=[], fragment_allocations=[],
                  fragments=[],
                  source_results=[{"requirement_id": row["requirement_id"], "check_id": row["check_id"], "source_kind": row["source_kind"],
                                   "required": row["required"], "state": "UNAVAILABLE", "reason": reason, "candidate_ids": [], "allocated_ids": []}
                                  for row in plan["source_requirements"]])
    return seal_association(plan, result, [])


def ordinary_row(row):
    return {key: row[key] for key in ("evidence_id", "path", "document_id", "document_version", "text", "locator") if key in row}


def validate_association_binding(plan, scope):
    """验证内部关联产物的版本、原文、引用、范围与预算；旧版本不走此入口。"""
    from .association import candidate

    value = plan["association"]
    identity = value["input_identity"]
    original = plan["input_identity"]
    if (value["schema_version"] != 1 or value["run_key"] != fingerprint(identity) or
            value["association_digest"] != fingerprint({k: v for k, v in value.items() if k != "association_digest"}) or
            identity["rule_version"] != RULE_VERSION or identity["query_rule_version"] != QUERY_RULE_VERSION or identity["allocation_rule_version"] != ALLOCATION_RULE_VERSION or
            identity["scope"] != scope or identity["snapshot"] != plan["snapshot"] or identity["review_run_id"] != plan["review"].get("run_id") or
            identity["document_version"] != original["document_version"] or identity["review_bound_run_key"] != plan["run_key"] or
            identity["released_digest"] != fingerprint(plan["review"]["released_check_ids"]) or
            identity["materials_digest"] != fingerprint(original["materials"]) or identity["restrictions_digest"] != fingerprint(original["material_restrictions"])):
        raise ValueError("D6 主张关联版本或案卷身份不符。")
    if value["state"] not in {"COMPLETE", "PARTIAL", "UNAVAILABLE"} or value["limits"] != {"query_top_k": QUERY_LIMIT, "per_fragment": INITIAL_LIMIT, "initial_catalog": CATALOG_LIMIT}:
        raise ValueError("D6 关联状态或预算无效。")
    released = set(plan["review"]["released_check_ids"])
    constraints = {row["materialId"]: row for row in original["material_restrictions"]}
    docs = {row["path"]: row for row in original["materials"]}
    procedural = {row["evidence_id"]: row for row in original["procedure_sources"]}
    catalog = {row["evidence_id"]: row for row in value["candidate_catalog"]}
    if len(catalog) != len(value["candidate_catalog"]):
        raise ValueError("D6 候选证据身份重复。")
    for row in catalog.values():
        candidate_location(row)
        if row["source_channel"] == "PROCEDURE_AUTHORITY":
            if procedural.get(row["evidence_id"]) != procedure_descriptor(row):
                raise ValueError("D6 专项来源不在当前授权内。")
        elif row["source_channel"] in {"ORDINARY_INDEX", "AUTHORIZED_INDEX_PROCEDURE"}:
            if row.get("reference_only"):
                document = docs.get(row["path"])
                if (not document or any(document[k] != row[k] for k in ("document_id", "document_version")) or
                        not re.fullmatch(r"local-[a-f0-9]{64}", row["evidence_id"]) or not re.fullmatch(r"[a-f0-9]{64}", row["text_digest"])):
                    raise ValueError("D6 紧凑候选身份无效。")
            else:
                actual = candidate({"case_id": scope["case_id"], **ordinary_row(row), "location": row["locator"]["location"]}, docs, scope["case_id"])
                if actual != ordinary_row(row):
                    raise ValueError("D6 索引候选身份无效。")
            if row["source_channel"] == "ORDINARY_INDEX":
                restriction = constraints.get(row["document_id"], {})
                pages = set(candidate_location(row)["pages"])
                blocked = set(restriction.get("pages", [])) | set(restriction.get("lockedPages", []))
                if restriction.get("excluded") or blocked and (not pages or blocked.intersection(pages)):
                    raise ValueError("D6 普通候选超出材料范围。")
        else:
            raise ValueError("D6 候选来源类型无效。")
    blocks, _ = claim_source_blocks(plan)
    indexed = source_index(blocks)
    sources = {row["requirement_id"]: row for row in plan["source_requirements"]}
    checks = {row["check_id"]: row for row in plan["checks"]}
    released_rows = {cid: checks[cid] for cid in released}
    query_ids = {row["query_id"] for row in value["queries"]}
    if len(query_ids) != len(value["queries"]):
        raise ValueError("D6 查询身份重复。")
    for query in value["queries"]:
        if query["query_id"] != stable_id("query", [QUERY_RULE_VERSION, query["text"]]) or len(query["candidate_ids"]) > QUERY_LIMIT or len(set(query["candidate_ids"])) != len(query["candidate_ids"]):
            raise ValueError("D6 查询或返回预算无效。")
        if any(eid not in catalog or catalog[eid]["source_channel"] != "ORDINARY_INDEX" for eid in query["candidate_ids"]):
            raise ValueError("D6 普通查询候选范围无效。")
        for view in query["views"]:
            cid, requirement_id = view["check_id"], view["requirement_id"]
            if (cid not in released or requirement_id not in sources or sources[requirement_id]["check_id"] != cid or sources[requirement_id]["source_kind"] != "CASE_EVIDENCE" or
                    "\n".join(dict.fromkeys(a["quote"] for a in view["anchor_refs"])) != query["text"]):
                raise ValueError("D6 查询与放行原文不符。")
            allowed_anchors = list(checks[cid]["anchors"])
            if view["view_kind"] in {"CLAIM_CONTEXT", "CALC_INPUT"}:
                from .decomposition_queries import related_context

                allowed_related = {row["check_id"] for kind, row in related_context(plan, checks[cid], released_rows) if kind == view["view_kind"]}
                if view["related_check_id"] not in allowed_related:
                    raise ValueError("D6 查询上下文未由当前主张关系确认。")
                allowed_anchors.extend(checks[view["related_check_id"]]["anchors"])
            elif view["view_kind"] not in {"CLAIM", "CLAIM_PART", "ORIGINAL_FRAGMENT"}:
                raise ValueError("D6 查询视角无效。")
            for a in view["anchor_refs"]:
                validate_anchor(a, indexed, allowed_region=checks[cid]["region_id"])
                if view["view_kind"] != "ORIGINAL_FRAGMENT" and not any(anchor_key(b)[:3] == anchor_key(a)[:3] and b["start"] <= a["start"] < a["end"] <= b["end"] for b in allowed_anchors):
                    raise ValueError("D6 查询超出已复核主张定位。")
    results = {row["requirement_id"]: row for row in value["source_results"]}
    if len(results) != len(value["source_results"]) or results.keys() != sources.keys():
        raise ValueError("D6 必要来源结果覆盖不完整。")
    initial = value["initial_evidence_ids"]
    if len(initial) > CATALOG_LIMIT or len(set(initial)) != len(initial) or any(eid not in catalog or catalog[eid]["source_channel"] != "ORDINARY_INDEX" or catalog[eid].get("reference_only") for eid in initial):
        raise ValueError("D6 初始证据目录无效。")
    for rid, row in results.items():
        source = sources[rid]
        if any(row[k] != source[k] for k in ("check_id", "source_kind", "required")) or not set(row.get("query_ids", [])) <= query_ids or not set(row["candidate_ids"]) <= catalog.keys() or not set(row["allocated_ids"]) <= set(initial).intersection(row["candidate_ids"]):
            raise ValueError("D6 来源结果引用无效。")
        if row["check_id"] not in released and (row.get("query_ids") or row["candidate_ids"] or row["allocated_ids"]):
            raise ValueError("D6 未放行事项包含检索或调度。")
        if (row["source_kind"] == "CASE_EVIDENCE" and any(catalog[eid]["source_channel"] != "ORDINARY_INDEX" for eid in row["candidate_ids"]) or
                row["source_kind"] == "PROCEDURE_SOURCE" and any(catalog[eid]["source_channel"] == "ORDINARY_INDEX" for eid in row["candidate_ids"]) or
                row["source_kind"] not in {"CASE_EVIDENCE", "PROCEDURE_SOURCE"} and (row["candidate_ids"] or row.get("query_ids"))):
            raise ValueError("D6 专项陈述混入普通证据。")
        if row["source_kind"] != "CASE_EVIDENCE" and row["allocated_ids"]:
            raise ValueError("D6 非普通来源分配至普通证据目录。")
        if row["source_kind"] in {"STATUTE", "PRECEDENT"} and row["check_id"] in released and value["state"] != "UNAVAILABLE" and row["state"] != ("PERMISSION_REQUIRED" if source["state"] == "PERMISSION_REQUIRED" else "DEFERRED_LEGAL_LOOKUP"):
            raise ValueError("D6 法源意图未遵守原授权状态。")
    fragments = {row["fragment_id"]: row for row in value["fragments"]}
    if len(fragments) != len(value["fragments"]):
        raise ValueError("D6 原段映射身份重复。")
    for f in fragments.values():
        block = indexed[("WORKING_DOCUMENT", "", f["block_id"])]
        start = block["snapshot_anchor"]["start"]
        if not start <= f["start"] < f["end"] <= block["snapshot_anchor"]["end"]:
            raise ValueError("D6 原段映射范围无效。")
        text = block["text"].encode("utf-16-le")[(f["start"]-start)*2:(f["end"]-start)*2].decode("utf-16-le")
        if len(text) > 4000 or f["text_sha256"] != fingerprint(text):
            raise ValueError("D6 原段映射原文不符。")
    mappings = plan["dispatch_mapping"]
    if len({row["check_id"] for row in mappings}) != len(mappings) or any(row["check_id"] not in released for row in mappings) or value["state"] != "UNAVAILABLE" and {row["check_id"] for row in mappings} != released:
        raise ValueError("D6 调度候选与 D5 放行集合不符。")
    by_fragment = defaultdict(set)
    for mapping in mappings:
        check = checks[mapping["check_id"]]
        if mapping["anchor_refs"] != check["anchors"] or mapping["requirement_ids"] != check["source_requirements"]:
            raise ValueError("D6 调度候选原文或来源身份不符。")
        expected = map_check(check, fragments)
        if any(mapping[key] != expected[key] for key in ("fragment_id", "mapping_state", "primary_anchor_refs", "occurrences", "dispatch_state", "approval_state")):
            raise ValueError("D6 片段映射或内部候选状态不符。")
        fid = mapping["fragment_id"]
        if fid is not None:
            f = fragments[fid]
            if not mapping["primary_anchor_refs"] or any(a["origin"] != "WORKING_DOCUMENT" or a["block_id"] != f["block_id"] or not f["start"] <= a["start"] < a["end"] <= f["end"] for a in mapping["primary_anchor_refs"]):
                raise ValueError("D6 片段调度候选无法回切。")
            by_fragment[fid].update(mapping["initial_evidence_ids"])
        elif mapping["initial_evidence_ids"]:
            raise ValueError("D6 未映射事项分配了普通证据。")
        if not set(mapping["initial_evidence_ids"]) <= set(initial):
            raise ValueError("D6 调度候选含越界证据。")
        mapped_sources = [results[rid] for rid in mapping["requirement_ids"]]
        deadline_ids = set(mapping.get("deadline_source_ids", []))
        if any(eid not in catalog or catalog[eid]["source_channel"] != "AUTHORIZED_INDEX_PROCEDURE" for eid in deadline_ids):
            raise ValueError("上诉期限来源未绑定当前专项原件。")
        if (set(mapping["initial_evidence_ids"]) != {eid for row in mapped_sources for eid in row["allocated_ids"]} or
                set(mapping["procedure_candidate_ids"]) != deadline_ids | {eid for row in mapped_sources if row["source_kind"] == "PROCEDURE_SOURCE" for eid in row["candidate_ids"]}):
            raise ValueError("D6 主张映射与来源分配不一致。")
    mapping_lookup = {row["check_id"]: row for row in mappings}
    for query in value["queries"]:
        for view in query["views"]:
            if view["view_kind"] == "ORIGINAL_FRAGMENT":
                mapping = mapping_lookup[view["check_id"]]
                fid = view["fragment_id"]
                f = fragments.get(fid)
                if not f or fid not in {item for occurrence in mapping["occurrences"] for item in occurrence["overlap_fragment_ids"]} or len(view["anchor_refs"]) != 1 or any(view["anchor_refs"][0][key] != f[key] for key in ("block_id", "start", "end")):
                    raise ValueError("D6 原段查询与主张片段映射不符。")
    allocation = {row["fragment_id"]: set(row["initial_evidence_ids"]) for row in value["fragment_allocations"]}
    if (len(allocation) != len(value["fragment_allocations"]) or any(len(row["initial_evidence_ids"]) != len(allocation[row["fragment_id"]]) for row in value["fragment_allocations"]) or
            any(fid not in fragments or len(ids) > INITIAL_LIMIT or ids != by_fragment[fid] for fid, ids in allocation.items()) or any(ids and allocation.get(fid) != ids for fid, ids in by_fragment.items())):
        raise ValueError("D6 片段证据预算或映射引用无效。")
    clustered = [eid for row in value["clusters"] for eid in row["candidate_ids"]]
    if len(clustered) != len(set(clustered)) or set(clustered) != set(catalog) or any(row["cluster_id"] != stable_id("cluster", sorted(row["candidate_ids"])) for row in value["clusters"]):
        raise ValueError("D6 候选聚簇身份无效。")


def rebind_association(plan, rebound, scope):
    value = deepcopy(plan["association"])
    identity = {**value["input_identity"], "scope": scope, "snapshot": rebound["snapshot"], "review_bound_run_key": rebound["run_key"]}
    value.update(input_identity=identity, run_key=fingerprint(identity))
    value["association_digest"] = fingerprint({k: v for k, v in value.items() if k != "association_digest"})
    return value


def verify_association_sources(plan, scope, index, authority):
    value = plan["association"]
    validate_association_binding(plan, scope)
    identity = value["input_identity"]
    if (authority["snapshot"] != plan["snapshot"] or identity["procedure_sources_digest"] != fingerprint(authority.get("procedure_sources", [])) or
            identity["authority_materials_digest"] != fingerprint(authority["materials"]) or identity["complete_periods_digest"] != fingerprint(authority.get("complete_periods", []))):
        raise ValueError("D6 缓存专项来源、材料或已确认期间发生变化。")
    from .case_sources import current_sources

    ordinary = [row for row in value["candidate_catalog"] if row["source_channel"] != "PROCEDURE_AUTHORITY"]
    if ordinary:
        from .association import source_catalog

        actual_scope, documents = source_catalog(index)
        if actual_scope != scope or documents != {row["path"]: row for row in plan["input_identity"]["materials"]}:
            raise ValueError("D6 缓存材料版本或索引代次发生变化。")
        banned, excluded_pages = ordinary_guard(index, scope, documents, plan["input_identity"], authority, identity["retrieval"].get("own_cases", {}))
        actual_index = current_sources(index, scope, [ordinary_row(row) for row in ordinary])
        for row in ordinary:
            actual_row = actual_index.get(row["evidence_id"], {}).get("evidence")
            if not actual_row or (row.get("reference_only") and (ordinary_row(row) != {k: v for k, v in actual_row.items() if k != "text"} or row["text_digest"] != fingerprint(actual_row["text"]))) or (not row.get("reference_only") and actual_row != ordinary_row(row)):
                raise ValueError("D6 缓存候选无法从当前索引回查。")
            if row["source_channel"] == "ORDINARY_INDEX" and not ordinary_allowed(actual_row, banned, excluded_pages):
                raise ValueError("D6 缓存普通候选超出授权范围。")
        scoped_procedural = [row for row in ordinary if row["source_channel"] == "AUTHORIZED_INDEX_PROCEDURE"]
        if scoped_procedural:
            own_cases = identity["retrieval"].get("own_cases", {})
            indexed = indexed_procedure_sources(index, scope, documents, authority, own_cases)
            procedure_ids = {row["evidence_id"] for row in indexed}
            kinds = {m["document_id"]: m["kind"] for m in authority["materials"]}
            if any(row["evidence_id"] not in procedure_ids or row["kind"] != kinds.get(row["document_id"]) for row in scoped_procedural):
                raise ValueError("D6 缓存索引专项来源不在当前确认范围。")
            if any(mapping.get("deadline_source_ids") for mapping in plan["dispatch_mapping"]):
                released = {row["check_id"]: row for row in plan["checks"] if row["state"] == "VERIFIED"}
                deadlines = deadline_candidates(plan, released, indexed, kinds, excluded_pages)
                for mapping in plan["dispatch_mapping"]:
                    expected = [item["evidence_id"] for item in deadlines.get(mapping["check_id"], [])[:QUERY_LIMIT]]
                    if expected != mapping.get("deadline_source_ids", []):
                        raise ValueError("上诉期限专项来源与当前上诉人或案号不符。")
    actual = {row["evidence_id"]: row for row in authority.get("procedure_sources", [])}
    for row in value["candidate_catalog"]:
        if row["source_channel"] == "PROCEDURE_AUTHORITY" and actual.get(row["evidence_id"]) != {key: item for key, item in row.items() if key != "source_channel"}:
            raise ValueError("D6 缓存专项来源原文或定位变化。")
