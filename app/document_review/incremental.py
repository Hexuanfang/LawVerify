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
LOCAL_PROFILES = {"direction_review", "facts", "case_events", "case_calculations"}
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


def runtime_fingerprint(settings, legal):
    code = []
    for folder in (ROOT / "harness/evidence_harness", ROOT / "document_review", ROOT / "retrieval/doclingrag"):
        for path in sorted(folder.rglob("*")):
            if (path.suffix in {".py", ".pyc", ".md", ".txt"} and "tests" not in path.parts
                    and "__pycache__" not in path.parts and path.is_file()):
                code.append((path.relative_to(ROOT).as_posix(), sha256(path.read_bytes()).hexdigest()))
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


def fragment_dependencies(work, authority, settings, legal, profile, connections, mapping, anchors):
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
        if (projection or not ids or not span or block.get("verification_error") or mapping["invalid"]
                or block.get("initial_evidence_omitted") or authority.text.count(block["text"]) != 1):
            continue
        try:
            scoped_checks, spans, matters = [], [], set()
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
                    if not requirement.evidence_id or not requirement.matter or requirement.complete_period or requirement.period is not None:
                        raise ValueError("OPEN_SOURCE_DEPENDENCY")
                    evidence = settings.catalog.initial.get(requirement.evidence_id)
                    if evidence is None or not requirement.accepts(evidence, authority.materials[evidence.document.document_id]):
                        raise ValueError("REQUIRED_SOURCE_NOT_RESOLVED")
                    matters.add(requirement.matter)
                scoped_checks.append({"check_id": key, "definition": definition | {"anchors": relative}, "issue": issue})
            if has_unchecked_text(block["text"], spans, ()):
                raise ValueError("ORDINARY_TEXT_DEPENDENCY")
            related = {key: value for key, value in materials.items() if not value["matter"] or value["matter"] in matters}
            config = related_config(profile, ids)
            for key in ("case_events", "case_calculations"):
                section = profile.get(key)
                if section is not None and (section.get("approved") is not True or section.get("snapshot") != asdict(authority.snapshot)):
                    raise ValueError("RELATED_APPROVAL_NOT_CURRENT")
            dependency = {"general": general_id, "position": entry["position"], "text": block["text"],
                          "checks": scoped_checks, "related": config, "materials": related}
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
    return {"schema_version": 1, "snapshot": asdict(authority.snapshot), "scope": scope,
            "profile_sha256": fingerprint({"profile": profile, "procedure_sources": procedure_sources}) if procedure_sources else fingerprint(profile),
            "runtime_sha256": runtime, "event_date": connections.get("event_date"), "materials": materials, "projection": projection is not None,
            "projection_sha256": projection, "fragments": entries}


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


def plan_reuse(work, authority, settings, profile, dependencies, anchors, previous):
    entries = dependencies["fragments"]
    reused, reasons = {}, {key: row["reason"] if not row["eligible"] else "NO_COMPATIBLE_HISTORY" for key, row in entries.items()}
    if previous is None:
        return reused, {"source_run_id": None, "reused_fragment_ids": [], "rerun_fragment_ids": list(entries), "reasons": reasons}
    try:
        prior, old = previous["receipt"], previous["dependencies"]
        if (old["schema_version"] != 1 or prior["snapshot"] != old["snapshot"] or prior["scope"] != old["scope"]
                or old["snapshot"]["case_id"] != authority.snapshot.case_id or prior["procedure"] != previous["procedure"]
                or fingerprint(prior) != previous["receipt_sha256"] or not prior["summary"]["complete"]):
            raise ValueError("HISTORY_SCOPE_MISMATCH")
        previous_items = {row["fragment_id"]: row for row in prior["items"]}
        candidates = {}
        references = []
        for key, entry in entries.items():
            prior_entry = old["fragments"].get(key, {})
            prior_result = previous_items.get(key, {}).get("result", {})
            if (entry["eligible"] and prior_entry.get("eligible") and prior_entry.get("fingerprint") == entry["fingerprint"]
                    and fingerprint(previous_items[key]["text"]) == entry["text_sha256"] and closed_result(prior_result, prior_entry["check_ids"])):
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
                reused[key] = rebind_result(prior_result, authority, profile, anchors[key], evidence)
                reasons[key] = "CURRENT_CLOSED_DEPENDENCIES_AND_REFERENCES_MATCH"
            except (KeyError, ValueError, TypeError, HarnessError):
                reasons[key] = "HISTORICAL_SOURCE_REVALIDATION_FAILED"
    except (KeyError, ValueError, TypeError, HarnessError, OSError, sqlite3.Error):
        reasons = {key: "HISTORY_UNUSABLE" for key in entries}
        reused = {}
    return reused, {"source_run_id": previous.get("run_id"), "reused_fragment_ids": list(reused),
                    "rerun_fragment_ids": [key for key in entries if key not in reused], "reasons": reasons}


def plan_resume(work, authority, settings, dependencies, connections, previous):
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
                or prior["initial_candidates"] != candidate_rows
                or len(prior_rows) != len(prior["items"]) or prior_rows.keys() != current_rows.keys()
                or old["fragments"].keys() != entries.keys()
                or any(old["fragments"][key].get(field) != entry.get(field) for key, entry in entries.items()
                       for field in ("text_sha256", "position", "check_ids", "manual_edits"))):
            raise ValueError("PARTIAL_INPUT_CHANGED")

        candidates, references = {}, {}
        for key, block in current_rows.items():
            row = prior_rows[key]
            reasons[key] = "PARTIAL_FRAGMENT_REQUIRES_REVIEW"
            try:
                result = row["result"]
                evidence = result["evidence"]
                legal = result["legal_references"]
                if (row["text"] != block["text"] or row["position"] != block["segments"][0]
                        or result["fragment_id"] != key or entries[key]["check_ids"] or result.get("review") is not None
                        or result["conclusion"]["status"] not in {"ALL_CHECKED_SUPPORTED", "REVIEW_REQUIRED", "NO_VERIFIABLE_CONTENT"}
                        or evidence["run_status"] != "COMPLETE" or evidence["summary"]["incomplete"] != 0
                        or evidence.get("unprocessed_spans") or legal["status"] != "COMPLETE" or legal["items"]):
                    continue
                refs = []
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


def finish_dependencies(dependencies, receipt):
    case = receipt.get("case_review", {})
    blocked = {key for event in case.get("events", []) if event["status"] != "VERIFIED" for key in event["check_ids"]}
    for row in receipt["items"]:
        entry = dependencies["fragments"][row["fragment_id"]]
        if entry["eligible"] and (case.get("status") == "INVALID" or blocked.intersection(entry["check_ids"]) or
                                  not closed_result(row["result"], entry["check_ids"])):
            entry.update(eligible=False, reason="RESULT_NOT_CLOSED_AND_SUCCESSFUL")
    return dependencies
