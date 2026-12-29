"""受信历史回执的闭合片段依赖与安全增量调度。"""

from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import sqlite3

from evidence_harness.core.contracts import HarnessError, exact_span
from evidence_harness.verification.case_review import fingerprint
from evidence_harness.verification.case_validation import requested_check, validate_check, validate_reference
from evidence_harness.verification.direction_review import has_unchecked_text

from .association import get_json, source_catalog
from .case_sources import current_sources


ROOT = Path(__file__).resolve().parents[1]
LOCAL_PROFILES = {"direction_review", "facts", "case_events", "case_calculations", "claim_completion"}
PROCEDURAL = ("first_instance", "appeal_comparison", "arbitration")
IDENTITY_FIELDS = {"check_id", "check_ids", "requirement_id", "fact_id", "fact_ids", "event_id", "event_ids",
                   "calculation_id", "target_check_id", "required_check_ids", "source_id"}


def restrict_claim_reuse(dependencies, reused, report, selection):
    """指定范围强制重核，范围外仅沿用已通过既有复用校验的片段。"""
    required = set(selection["required_fragment_ids"])
    if not required or not required <= dependencies["fragments"].keys():
        raise ValueError("指定主张的片段映射已变化")
    for key in required:
        reused.pop(key, None)
        report["reasons"][key] = "CLAIM_SELECTION_REQUESTED"
    rerun = [key for key in dependencies["fragments"] if key not in reused]
    report.update(reused_fragment_ids=list(reused), rerun_fragment_ids=rerun)
    report["claimSelection"] = {**selection, "rerun_fragment_ids": rerun, "reused_fragment_ids": list(reused),
                                "expanded_fragment_ids": sorted(set(rerun) - required)}
    return bool(report["claimSelection"]["expanded_fragment_ids"]) and not selection["allow_expansion"]


def translate_claim_ids(value, aliases, field=None):
    """只重绑定结构化标识，原文、引用、规则及材料身份依原契约复验。"""
    def translate(key):
        if isinstance(key, str):
            for old, new in aliases.items():
                if key == old or key.startswith(old + "."):
                    return new + key[len(old):]
        return key
    if isinstance(value, list):
        return [translate_claim_ids(row, aliases, field) for row in value]
    if isinstance(value, dict):
        return {translate(key): translate_claim_ids(row, aliases, "fact_ids" if field in {"fields", "input_facts"} else key) for key, row in value.items()}
    return translate(value) if field in IDENTITY_FIELDS else value


def runtime_fingerprint(settings, legal, *, prior_patch=False, previous_patch=False, latest_patch=False,
                        compatible_patch=None):
    patch = "prior" if prior_patch else "previous" if previous_patch else "latest" if latest_patch else compatible_patch
    if patch:
        from desktop_backend.preparation import compatible_files

        changes = compatible_files()

    code = []
    for folder in (ROOT / "harness/evidence_harness", ROOT / "document_review", ROOT / "retrieval/doclingrag"):
        for path in sorted(folder.rglob("*")):
            if (path.suffix in {".py", ".pyc", ".md", ".txt"} and "tests" not in path.parts
                    and "__pycache__" not in path.parts and path.is_file()):
                name = path.relative_to(ROOT).as_posix()
                checksum = sha256(path.read_bytes()).hexdigest()
                if patch:
                    change = changes.get(name)
                    if change and change["current"] == checksum:
                        checksum = change.get(patch, checksum)
                code.append((name, checksum))
    return fingerprint({"model_id": settings.model_id, "model_endpoint": settings.model.url, "model_timeout": settings.model.timeout,
                        "model_transfer": settings.allow_model_transfer, "retrieval_timeout": settings.retrieval.timeout,
                        "run_timeout": settings.timeout, "legal_provider_config": sorted((str(key), value) for key, value in getattr(legal, "urls", {}).items()),
                        "legal_provider_order": getattr(legal, "order", ()), "legal_timeout": getattr(legal, "timeout", None), "code": code})


def material_dependencies(work, authority):
    scope, documents = source_catalog(work / "index.sqlite")
    by_id = {row["document_id"]: row for row in documents.values()}
    projection_path = work.parent / "projected-materials.json"
    projection = sha256(projection_path.read_bytes()).hexdigest() if projection_path.is_file() else None
    materials = {}
    for key, member in sorted(authority.materials.items()):
        row = by_id[key]
        materials[key] = {**row, "kind": member.kind, "subject": member.subject, "matter": member.matter,
                          "account": member.account, "channel": member.channel}
    return scope, materials, projection


def related_config(profile, check_ids):
    selected = set(check_ids)
    events = profile.get("case_events", {}).get("events", {})
    calculations = profile.get("case_calculations", {}).get("checks", {})
    return {"facts": {key: value for key, value in profile.get("facts", {}).items() if value.get("check_id") in selected},
            "events_approved": profile.get("case_events", {}).get("approved"),
            "calculations_approved": profile.get("case_calculations", {}).get("approved"),
            "events": {key: value for key, value in events.items() if selected.intersection(value.get("check_ids", []))},
            "calculations": {key: value for key, value in calculations.items() if value.get("target_check_id") in selected or
                             selected.intersection(value.get("required_check_ids", []))}}


def fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors, *, payment_proofs=None):
    scope, materials, projection = material_dependencies(work, authority)
    profile = profile or {}
    procedure_sources = [source.evidence.public() | {"kind": source.scope.kind, "matter": source.scope.matter}
                         for _, source in sorted(authority.procedure_sources.items())]
    runtime = runtime_fingerprint(settings, legal)
    direction = profile.get("direction_review", {})
    definitions, issues = direction.get("checks", {}), direction.get("issues", {})
    from .decomposition import PLAN_FILE

    plan_path = work / "associated" / PLAN_FILE
    plan = get_json(plan_path) if plan_path.is_file() else {}
    claim_checks = {row["check_id"]: row for row in plan.get("checks", []) if row["state"] == "VERIFIED"}
    claim_requirements = plan.get("source_requirements", [])
    edited_ids = {row["check_id"]: row["manual_edit_id"] for row in plan.get("checks", []) if row.get("manual_edit_id")}
    edited_fragments = {}
    for row in plan.get("dispatch_mapping", []):
        if row.get("fragment_id") and row["check_id"] in edited_ids:
            edited_fragments.setdefault(row["fragment_id"], []).append(edited_ids[row["check_id"]])
    for row in plan.get("checks", []):
        if row["check_id"] not in edited_ids:
            continue
        for fragment in plan.get("association", {}).get("fragments", []):
            if any(a["origin"] == "WORKING_DOCUMENT" and a["block_id"] == fragment["block_id"] and a["start"] < fragment["end"] and fragment["start"] < a["end"] for a in row["anchors"]):
                edited_fragments.setdefault(fragment["fragment_id"], []).append(edited_ids[row["check_id"]])
    general = {key: value for key, value in profile.items() if key not in LOCAL_PROFILES}
    general_id = fingerprint({"profile": general, "runtime": runtime, "procedure": connections["procedure"],
                              "event_date": connections["event_date"], "rule_version": authority.snapshot.rule_version,
                              "parse_version": authority.snapshot.parse_version})
    entries = {}
    for block in connections["blocks"]:
        fragment = block["id"]
        selected = mapping["items"].get(fragment, {})
        ids = selected.get("review_check_ids", [])
        span = anchors.get(fragment)
        reason = "OPEN_OR_UNAPPROVED_DEPENDENCIES"
        entry = {"eligible": False, "reason": reason, "check_ids": ids, "position": block["segments"],
                 "text_sha256": fingerprint(block["text"])}
        entries[fragment] = entry
        if fragment in edited_fragments:
            entry["manual_edits"] = sorted(set(edited_fragments[fragment]))
        proof = (payment_proofs or {}).get(fragment)
        if (projection or not span or block.get("verification_error") or mapping["invalid"]
                or block.get("initial_evidence_omitted") or authority.text.count(block["text"]) != 1):
            continue
        if not ids:
            # 桌面默认审批只确认核验范围。普通付款仍须在本轮重新证明交易号唯一及原件身份。
            if proof and fragment not in edited_fragments and proof[0] in claim_checks:
                from evidence_harness.core.payment_records import payment_record, payment_records

                source = proof[2]
                target = payment_record(block["text"])
                records = list(payment_records(source.text, path=source.document.path))
                if not target or len(records) != 1 or target.amount != records[0].amount:
                    continue
                claim = claim_checks[proof[0]]
                dependency = {"general": general_id, "position": entry["position"], "text": block["text"],
                              "source": source.public(), "material": materials[source.document.document_id],
                              "claim": claim, "requirements": [row for row in claim_requirements if row["check_id"] == proof[0]],
                              "related": related_config(profile, [proof[0]])}
                entry.update(eligible=True, reason="CLOSED_ORDINARY_PAYMENT", payment_source=source.evidence_id,
                             payment_claim=proof[0], fingerprint=fingerprint(dependency))
            continue
        try:
            scoped_checks, spans, matters = [], [], set()
            explicit_payment = False
            for key in ids:
                definition = definitions[key]
                issue = issues[definition["issue_id"]]
                if (definition.get("rule_ids") or issue.get("rule_ids") or issue.get("argument_id") or issue.get("case_search")
                        or issue.get("citation_anchors") or any(key in profile.get(name, {}).get("checks", {}) for name in PROCEDURAL)):
                    raise ValueError("OPEN_RULE_OR_PROCEDURE")
                expected = requested_check(asdict(authority.snapshot), key, definition)
                relative = []
                for anchor in expected.anchors:
                    absolute = anchor.codepoints(authority.text)
                    left, right = absolute["start"] - span["start"], absolute["end"] - span["start"]
                    if not 0 <= left < right <= len(block["text"]):
                        raise ValueError("FRAGMENT_ANCHOR_CHANGED")
                    relative.append({"start": left, "end": right, "quote": absolute["quote"]})
                    spans.append((left, right))
                for requirement in expected.requirements:
                    # 单笔付款已经在本轮完整索引中重查交易号及唯一原件，仍需核对批准的来源条件。
                    explicit_payment = (proof and ids == [proof[0]] and len(expected.requirements) == 1
                                        and requirement.evidence_id == proof[2].evidence_id)
                    if not requirement.evidence_id or not (requirement.matter or explicit_payment) or requirement.complete_period or requirement.period is not None:
                        raise ValueError("OPEN_SOURCE_DEPENDENCY")
                    evidence = settings.catalog.initial.get(requirement.evidence_id)
                    if evidence is None or not requirement.accepts(evidence, authority.materials[evidence.document.document_id]):
                        raise ValueError("REQUIRED_SOURCE_NOT_RESOLVED")
                    matters.add(requirement.matter)
                scoped_checks.append({"check_id": key, "definition": definition | {"anchors": relative}, "issue": issue})
            if has_unchecked_text(block["text"], spans, ()):
                raise ValueError("ORDINARY_TEXT_DEPENDENCY")
            related = {key: value for key, value in materials.items() if not value["matter"] or value["matter"] in matters}
            if explicit_payment:
                original = proof[2]
                related = {original.document.document_id: materials[original.document.document_id]}
                entry["payment_source"] = original.evidence_id
            config = related_config(profile, ids)
            for key in ("case_events", "case_calculations"):
                section = profile.get(key)
                if section is not None and (section.get("approved") is not True or section.get("snapshot") != asdict(authority.snapshot)):
                    raise ValueError("RELATED_APPROVAL_NOT_CURRENT")
            dependency = {"general": general_id, "position": entry["position"], "text": block["text"],
                          "checks": scoped_checks, "related": config, "materials": related}
            if "payment_source" in entry:
                dependency["payment"] = proof[2].public()
            if fragment in edited_fragments:
                dependency["manual_edits"] = entry["manual_edits"]
            if ids and all(cid in claim_checks for cid in ids):
                # 当前 D7 检查 ID 绑定整份工作稿。独立且闭合的片段按实际当前检查项定义建立等价映射。
                if any(claim_checks[cid]["group_ids"] or claim_checks[cid].get("relations") for cid in ids):
                    raise ValueError("OPEN_CLAIM_RELATION_DEPENDENCY")
                aliases = {cid: f"independent-check-{i}" for i, cid in enumerate(ids, 1)}
                dependency = translate_claim_ids(dependency, aliases)
                dependency["claim_semantics"] = [{key: claim_checks[cid][key] for key in ("element_type", "statement", "speaker", "polarity", "modality", "stance")} |
                     {"requirements": [{k:v for k,v in row.items() if k not in {"requirement_id","check_id"}} for row in claim_requirements if row["check_id"]==cid]}
                     for cid in ids]
                entry["claim_aliases"] = aliases
            entry.update(eligible=True, reason="CLOSED_APPROVED_DEPENDENCIES", matters=sorted(matters), fingerprint=fingerprint(dependency))
        except (KeyError, TypeError, ValueError, AttributeError, HarnessError) as error:
            entry["reason"] = error.code if isinstance(error, HarnessError) else str(error) if isinstance(error, ValueError) else reason
    # 本地收尾绑定在 F9 按项重验，不改变已签发的段落输入。
    profile = {key: value for key, value in profile.items() if key != "claim_completion"}
    return {"schema_version": 1, "snapshot": asdict(authority.snapshot), "scope": scope,
            "profile_sha256": fingerprint({"profile": profile, "procedure_sources": procedure_sources}) if procedure_sources else fingerprint(profile),
            "runtime_sha256": runtime, "event_date": connections.get("event_date"), "materials": materials, "projection": projection is not None,
            "projection_sha256": projection, "fragments": entries}


def closed_payment(row, entry, receipt):
    """仅沿用单笔交易的完整支持回执，禁止沿用反证、缺失、部分引文或多来源结果。"""
    result = row["result"]
    # D7 部分检查点包含未返回片段的占位结果，此时尚无证据和法源字段。
    if result["conclusion"]["status"] != "ALL_CHECKED_SUPPORTED":
        return False
    evidence = result["evidence"]
    legal = result["legal_references"]
    claims = evidence["claims"]
    checks = [check for check in receipt.get("claim_review", {}).get("checks", [])
              if check["fragment_id"] == row["fragment_id"]]
    if (len(claims) != 1 or len(checks) != 1 or result.get("review") is not None
            or result["fragment_id"] != row["fragment_id"]
            or evidence["run_status"] != "COMPLETE" or evidence["summary"]["status"] != "ALL_SUPPORTED"
            or evidence["summary"]["incomplete"] or any(evidence.get(key) for key in ("issues", "excluded_spans", "unprocessed_spans"))
            or legal["status"] != "COMPLETE" or legal["items"] or legal.get("issues")
            or checks[0]["check_id"] != entry["payment_claim"] or checks[0]["status"] != "SUPPORTED"
            or checks[0]["dispatch_state"] != "ORDINARY_EXECUTED"):
        return False
    claim = claims[0]
    refs = claim["references"]
    return (claim["verdict"] == "SUPPORTED" and claim["assessment_complete"] is True
            and claim["search_status"] == "NOT_NEEDED" and not claim["missing"]
            and claim["quote"] == claim["statement"] == row["text"] and claim["start"] == 0
            and claim["end"] == len(row["text"]) and len(refs) == 1 and refs[0]["relation"] == "SUPPORT"
            and refs[0]["evidence_id"] == entry["payment_source"])


def closed_result(result, ids):
    review = result.get("review", {})
    checks = review.get("checks", [])
    if (result.get("conclusion", {}).get("status") != "ALL_CHECKED_SUPPORTED" or review.get("status") != "COMPLETE"
            or result.get("evidence", {}).get("claims") or result.get("legal_references", {}).get("items")
            or [check.get("check_id") for check in checks] != ids):
        return False
    for check in checks:
        if not check.get("all_necessary_supported"):
            return False
        if any(not source.get("assessment_complete") or source.get("verdict") != "SUPPORTED" or source.get("error")
               or source.get("search_status") not in {"NOT_NEEDED", "NOT_REQUESTED"}
               or not source.get("references") or any(ref.get("relation") != "SUPPORT" for ref in source["references"])
               for source in check.get("sources", [])):
            return False
    return True


def rebind_result(result, authority, profile, span, evidence):
    replacements = {}
    expected_checks = {}
    definitions = profile["direction_review"]["checks"]
    snapshot = asdict(authority.snapshot)
    for check in result["review"]["checks"]:
        key = check["check_id"]
        expected = requested_check(snapshot, key, definitions[key])
        expected_checks[key] = expected
        for anchor in expected.anchors:
            original = anchor.codepoints(authority.text)
            relative = original | {"start": original["start"] - span["start"], "end": original["end"] - span["start"]}
            replacements[(relative["start"], relative["end"], relative["quote"])] = {
                "utf16": anchor.utf16(), "codepoints": original, "fragment": relative}

    def rebind(value):
        # 历史回执为 JSON，递归重建列表和字典即可保留原回执不可变。
        if isinstance(value, list):
            return [rebind(row) for row in value]
        if isinstance(value, dict):
            if {"fragment", "utf16", "codepoints"} <= value.keys():
                old = value["fragment"]
                return replacements[(old["start"], old["end"], old["quote"])]
            return {key: rebind(row) for key, row in value.items()}
        return value

    result = rebind(result)
    for check in result["review"]["checks"]:
        key = check["check_id"]
        verified = validate_check(authority, evidence, check, expected_checks[key], definitions[key]["issue_id"], span)
        if not verified["all_necessary_supported"]:
            raise ValueError("HISTORICAL_SOURCE_REVALIDATION_FAILED")
    return result


def plan_reuse(work, authority, settings, profile, dependencies, anchors, previous, *, allow_partial_checkpoint=False,
               supplement_payment_only=False):
    entries = dependencies["fragments"]
    reused, reasons = {}, {key: row["reason"] if not row["eligible"] else "NO_COMPATIBLE_HISTORY" for key, row in entries.items()}
    if previous is None:
        return reused, {"source_run_id": None, "reused_fragment_ids": [], "rerun_fragment_ids": list(entries), "reasons": reasons}
    try:
        prior, old = previous["receipt"], previous["dependencies"]
        if (old["schema_version"] != 1 or prior["snapshot"] != old["snapshot"] or prior["scope"] != old["scope"]
                or old["snapshot"]["case_id"] != authority.snapshot.case_id or prior["procedure"] != previous["procedure"]
                or fingerprint(prior) != previous["receipt_sha256"]
                or not prior["summary"]["complete"] and not (supplement_payment_only and previous.get("status") == "PARTIAL"
                    and not prior.get("omitted_materials") and not previous.get("identity")
                    and prior["document"]["sha256"] == authority.snapshot.document_version)
                and not (allow_partial_checkpoint and previous.get("status") == "PARTIAL"
                    and old["snapshot"] == dependencies["snapshot"] and old["scope"] == dependencies["scope"]
                    and all(old.get(key) == dependencies.get(key) for key in ("profile_sha256", "runtime_sha256", "projection_sha256", "materials")))):
            raise ValueError("HISTORY_SCOPE_MISMATCH")
        previous_items = {row["fragment_id"]: row for row in prior["items"]}
        targets = audit_targets(prior)
        candidates = {}
        references = []
        for key, entry in entries.items():
            if key in targets:
                reasons[key] = "INDEPENDENT_AUDIT_RECHECK"
                continue
            prior_entry = old["fragments"].get(key, {})
            prior_result = previous_items.get(key, {}).get("result", {})
            if supplement_payment_only and not entry.get("payment_source"):
                continue
            if (entry["eligible"] and prior_entry.get("eligible") and prior_entry.get("fingerprint") == entry["fingerprint"]
                    and fingerprint(previous_items[key]["text"]) == entry["text_sha256"]
                    and (closed_payment(previous_items[key], entry, prior) if entry.get("payment_claim")
                         else closed_result(prior_result, prior_entry["check_ids"]))):
                if entry.get("payment_claim"):
                    candidates[key] = prior_result
                    references.extend(prior_result["evidence"]["claims"][0]["references"])
                    continue
                if entry["check_ids"] == prior_entry["check_ids"]:
                    candidates[key] = prior_result
                elif entry.get("claim_aliases") and prior_entry.get("claim_aliases") and set(entry["claim_aliases"].values()) == set(prior_entry["claim_aliases"].values()):
                    current_ids = {value: cid for cid, value in entry["claim_aliases"].items()}
                    aliases = {cid: current_ids[value] for cid, value in prior_entry["claim_aliases"].items()}
                    candidates[key] = translate_claim_ids(prior_result, aliases)
                else:
                    reasons[key] = "DEPENDENCIES_CHANGED_OR_NOT_CLOSED"
                    continue
                references.extend(ref for check in prior_result["review"]["checks"] for source in check["sources"] for ref in source["references"])
            elif entry["eligible"]:
                reasons[key] = "DEPENDENCIES_CHANGED_OR_NOT_CLOSED"
        found = current_sources(work / "index.sqlite", dependencies["scope"], references)
        evidence = {key: settings.catalog.retrieved(row["evidence"] | {"location": row["evidence"]["locator"]["location"]}) for key, row in found.items()}
        for key, prior_result in candidates.items():
            try:
                if entries[key].get("payment_claim"):
                    ref = prior_result["evidence"]["claims"][0]["references"][0]
                    checked = validate_reference(authority, evidence, ref)
                    if checked is None or ref["quote"] != checked[0].text.strip():
                        raise ValueError("HISTORICAL_SOURCE_REVALIDATION_FAILED")
                    reused[key] = prior_result
                else:
                    reused[key] = rebind_result(prior_result, authority, profile, anchors[key], evidence)
                reasons[key] = "CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH"
            except (KeyError, ValueError, TypeError, HarnessError):
                reasons[key] = "HISTORICAL_SOURCE_REVALIDATION_FAILED"
    except (KeyError, ValueError, TypeError, HarnessError, OSError, sqlite3.Error):
        reasons = {key: "HISTORY_UNUSABLE" for key in entries}
        reused = {}
    return reused, {"source_run_id": previous.get("run_id"), "reused_fragment_ids": list(reused),
                    "rerun_fragment_ids": [key for key in entries if key not in reused], "reasons": reasons}


def completed_structured_references(result, ids, profile, authority, span, evidence):
    """仅在输入完全一致的未完成项重试中复验已执行的批准检查，保留原判定和缺口。"""
    review = result["review"]
    checks = review["checks"]
    if (not ids or [row["check_id"] for row in checks] != ids
            or review["status"] not in {"COMPLETE", "REVIEW_REQUIRED"}
            or profile["direction_review"]["snapshot"] != asdict(authority.snapshot)
            or any(review.get(name) for name in PROCEDURAL)):
        raise ValueError("UNVERIFIED_STRUCTURED_RESULT")
    definitions = profile["direction_review"]["checks"]
    refs = []
    for check in checks:
        key = check["check_id"]
        definition = definitions[key]
        expected = requested_check(asdict(authority.snapshot), key, definition)
        if any(not req.evidence_id for req in expected.requirements):
            raise ValueError("OPEN_SOURCE_DEPENDENCY")
        verified = validate_check(authority, evidence, check, expected, definition["issue_id"], span)
        if verified != check or any(not row["assessment_complete"] or row.get("error") or not row["references"]
                                    for row in verified["sources"]):
            raise ValueError("HISTORICAL_SOURCE_REVALIDATION_FAILED")
        refs.extend(ref for row in verified["sources"] for ref in row["references"])
    return refs


def reusable_legal_item(text, item, current_case_number, *, external_numbers=()):
    from evidence_harness.legal.legal_references import CASE_NUMBER, current_case_header

    anchor = exact_span(text, item["anchor"], "INVALID_LEGAL_ANCHOR")
    verification = item["verification"]
    if item["kind"] == "statute":
        return item["status"] == "SOURCE_LINKED" and verification["source_status"] == "LOCATED"
    if item["kind"] != "case":
        return False
    if verification.get("source_type") == "EXTERNAL_CASE":
        # 仅续跑同一回执时沿用已授权案号的检索结果。未命中仍须复核，不提升为支持。
        from evidence_harness.legal.legal_egress import identity_text

        number = identity_text(anchor["quote"])
        providers = verification.get("providers")
        if (not CASE_NUMBER.fullmatch(anchor["quote"]) or number not in external_numbers
                or item["identity"] != {"case_number": number} or verification.get("case_number") != number
                or not isinstance(providers, list) or not providers
                or not all(isinstance(p, dict) and p.get("provider") for p in providers)):
            return False
        if item["status"] == "REVIEW_REQUIRED":
            return (verification.get("source_status") == "NOT_FOUND" and "source" not in verification
                    and "citation" not in verification and all(p.get("status") == "NOT_FOUND" for p in providers))
        source = verification.get("source")
        return (item["status"] == "SOURCE_LINKED" and verification.get("source_status") == "LOCATED"
                and verification.get("citation") == {"status": "SOURCE_LOCATED", "spans": []}
                and isinstance(source, dict) and all(isinstance(source.get(k), str) and source[k].strip()
                    for k in ("authority", "url", "version", "provider", "source_id", "locator"))
                and source["url"].startswith("https://")
                and any(p["provider"] == source["provider"] and p.get("status") == "LOCATED" for p in providers))

    if item["status"] != "SOURCE_LINKED" or not current_case_number:
        return False
    header = current_case_header(text, anchor["start"], anchor["end"], current_case_number)
    return (header is not None and item["verification"] == header
            and item["identity"] == {"case_number": header["case_number"]})


def plan_resume(work, authority, settings, dependencies, connections, previous, *, incomplete_only=False,
                profile=None, anchors=None, current_case_number=None):
    """同一执行输入的可信片段复用；开放事实不能跨索引或授权配置复用。"""
    entries = dependencies["fragments"]
    reasons = dict.fromkeys(entries, "PARTIAL_INPUT_CHANGED")
    reused = {}
    try:
        prior, old = previous["receipt"], previous["dependencies"]
        prior_rows = {row["fragment_id"]: row for row in prior["items"]}
        current_rows = {block["id"]: block for block in connections["blocks"]}
        candidate_rows = {key: block["citations"]["evidence"] for key, block in current_rows.items()}
        if (previous.get("status") not in {"COMPLETE", "PARTIAL"} or old["schema_version"] != 1
                or prior["snapshot"] != old["snapshot"] or prior["scope"] != old["scope"]
                or prior["summary"]["complete"] is not (previous["status"] == "COMPLETE") or fingerprint(prior) != previous["receipt_sha256"]
                or prior["document"]["sha256"] != connections["sha256"]
                or prior["procedure"] != previous["procedure"] or prior["procedure"] != connections["procedure"]
                or old.get("event_date") != dependencies.get("event_date") or dependencies.get("event_date") != connections.get("event_date")
                or {**old["snapshot"], "snapshot_id": dependencies["snapshot"]["snapshot_id"]} != dependencies["snapshot"]
                or {**old["scope"], "snapshot_id": dependencies["scope"]["snapshot_id"]} != dependencies["scope"]
                or any(old[key] != dependencies[key] for key in ("materials", "projection_sha256", "profile_sha256", "runtime_sha256"))
                or prior["initial_candidates"].keys() != candidate_rows.keys()
                or ((incomplete_only or previous["status"] != "COMPLETE") and prior["initial_candidates"] != candidate_rows)
                or len(prior_rows) != len(prior["items"]) or prior_rows.keys() != current_rows.keys()
                or old["fragments"].keys() != entries.keys()
                or any(old["fragments"][key].get(field) != entry.get(field) for key, entry in entries.items()
                       for field in ("text_sha256", "position", "check_ids", "manual_edits"))):
            raise ValueError("PARTIAL_INPUT_CHANGED")

        candidates, references = {}, {}
        # 明确重试未完成项时，已执行片段的复核任务保留给最终独立审计。
        targets = set() if incomplete_only else audit_targets(prior)
        # 只有缺少主张映射时才可直接复用整段，再由 F9 重新核对原件。冲突、失效引文仍须重跑。
        bindings = (profile or {}).get("claim_completion", {})
        eligible = {row["check_id"] for row in prior.get("claim_review", {}).get("checks", [])
                    if row.get("binding") and row["binding"] == bindings.get(row["check_id"])}
        alignable = {task.get("fragment_id") for task in prior.get("recheck", {}).get("tasks", [])
                     if task.get("reason") == "CLAIM_RESULT_MISSING" and task.get("action") == "REVERIFY"
                     and task.get("check_id") in eligible}
        alignable.difference_update(task.get("fragment_id") for task in prior.get("recheck", {}).get("tasks", [])
                                    if task.get("action") in {"REVERIFY", "REVIEW_CONFLICT"}
                                    and (task.get("check_id") not in eligible or task.get("action") != "REVERIFY"
                                         or task.get("reason") != "CLAIM_RESULT_MISSING"
                                         or set(task.get("causes", [])) - {"CLAIM_RESULT_MISSING"}))
        targets -= alignable
        from evidence_harness.legal.legal_egress import LegalEgress

        external_numbers = (LegalEgress.load((profile or {}).get("legal_egress")).external_case_numbers
                            if incomplete_only and previous["status"] == "PARTIAL" else ())
        for key, block in current_rows.items():
            if prior["initial_candidates"][key] != candidate_rows[key]:
                reasons[key] = "FRAGMENT_CANDIDATES_CHANGED"
                continue
            if key in targets:
                reasons[key] = "INDEPENDENT_AUDIT_RECHECK"
                continue
            row = prior_rows[key]
            reasons[key] = "PARTIAL_FRAGMENT_REQUIRES_REVIEW"
            try:
                result = row["result"]
                evidence = result["evidence"]
                legal = result["legal_references"]
                if (row["text"] != block["text"] or row["position"] != block["segments"][0]
                        or result["fragment_id"] != key
                        or result["conclusion"]["status"] not in {"ALL_CHECKED_SUPPORTED", "REVIEW_REQUIRED", "NO_VERIFIABLE_CONTENT"}
                        or evidence["run_status"] != "COMPLETE" or evidence["summary"]["incomplete"] != 0
                        or evidence.get("unprocessed_spans") or legal["status"] != "COMPLETE"
                        or (legal["items"] and not incomplete_only and key not in alignable)):
                    continue
                if (incomplete_only or key in alignable) and any(
                        not reusable_legal_item(row["text"], item, current_case_number, external_numbers=external_numbers)
                        for item in legal["items"]):
                    continue
                refs = []
                if entries[key]["check_ids"] or result.get("review") is not None:
                    if not (incomplete_only and profile and anchors and not legal["items"]):
                        continue
                    refs.extend(completed_structured_references(result, entries[key]["check_ids"], profile, authority,
                                                                anchors[key], settings.catalog.initial))
                for claim in evidence["claims"]:
                    exact_span(row["text"], claim, "INVALID_CLAIM_ANCHOR")
                    if claim["assessment_complete"] is not True:
                        raise ValueError("INCOMPLETE_CLAIM")
                    refs.extend(claim["references"])
                candidates[key], references[key] = result, refs
            except (KeyError, TypeError, ValueError, HarnessError):
                continue

        found = current_sources(work / "index.sqlite", dependencies["scope"], (ref for refs in references.values() for ref in refs))
        evidence = {key: settings.catalog.retrieved(row["evidence"] | {"location": row["evidence"]["locator"]["location"]}) for key, row in found.items()}
        for key, result in candidates.items():
            if all(validate_reference(authority, evidence, ref) is not None for ref in references[key]):
                reused[key] = result
                reasons[key] = "SAME_INPUT_COMPLETED_FRAGMENT"
            else:
                reasons[key] = "HISTORICAL_SOURCE_REVALIDATION_FAILED"
    except (KeyError, TypeError, ValueError, AttributeError, HarnessError, OSError, sqlite3.Error):
        reused = {}
        reasons = dict.fromkeys(entries, "PARTIAL_INPUT_CHANGED")
    return reused, {"source_run_id": previous.get("run_id"), "reused_fragment_ids": list(reused),
                    "rerun_fragment_ids": [key for key in entries if key not in reused], "reasons": reasons}


def audit_targets(receipt):
    """只从已核验的同案回执读取目标。输入变更仍按原有依赖校验。"""
    return {task["fragment_id"] for task in receipt.get("recheck", {}).get("tasks", [])
            if task.get("fragment_id") and task.get("action") in {"REVERIFY", "REVIEW_CONFLICT"}}


def finish_dependencies(dependencies, receipt):
    case = receipt.get("case_review", {})
    targets = audit_targets(receipt)
    blocked = {key for event in case.get("events", []) if event["status"] != "VERIFIED" for key in event["check_ids"]}
    for row in receipt["items"]:
        entry = dependencies["fragments"][row["fragment_id"]]
        if row["fragment_id"] in targets:
            entry.update(eligible=False, reason="INDEPENDENT_AUDIT_RECHECK")
        elif entry["eligible"] and (case.get("status") == "INVALID" or blocked.intersection(entry["check_ids"]) or
                                  not (closed_payment(row, entry, receipt) if entry.get("payment_claim")
                                       else closed_result(row["result"], entry["check_ids"]))):
            entry.update(eligible=False, reason="RESULT_NOT_CLOSED_AND_SUCCESSFUL")
    return dependencies
