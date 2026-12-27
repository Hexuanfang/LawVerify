from dataclasses import asdict

from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import get_object, get_text, require
from evidence_harness.verification.direction_review import REVIEW_IDS, annotate_coverage, bind_review, has_unchecked_text, shared_conflicts
from evidence_harness.verification.procedure_review import statement_document_ids
from evidence_harness.legal.legal_egress import identity_text
from evidence_harness.legal.legal_references import CASE_NUMBER, finish_references, references_in, schedule_references
from evidence_harness.core.service_contracts import fields, require_snapshot_fragment, snapshot_ref
from evidence_harness.runtime.skill_runtime import invoke_skill, skill_run
from evidence_harness.verify import BatchItem, _Run


PROCEDURES = {
    "litigation": {"first_instance", "second_instance"},
    "arbitration": {"final_award"},
}


def verification_context(authority, value, *required):
    code = "INVALID_VERIFY_REQUEST"
    data = fields(value, code, ("schema_version", "track", "stage", *required),
                  ("snapshot", "event_date", *((REVIEW_IDS, "fragment_anchor") if "fragment" in required else ())))
    require(type(data["schema_version"]) is int and data["schema_version"] == 2, code)
    track = get_text(data["track"], "INVALID_PROCEDURE", 32)
    stage = get_text(data["stage"], "INVALID_PROCEDURE", 32)
    require(stage in PROCEDURES.get(track, ()), "INVALID_PROCEDURE")
    if "snapshot" in data:
        require(snapshot_ref(data["snapshot"], code) == authority.snapshot, "SNAPSHOT_MISMATCH")
    if "fragment_anchor" in data:
        require("snapshot" in data, "FRAGMENT_ANCHOR_REQUIRES_SNAPSHOT")
    event_date = parse_date(data["event_date"], "INVALID_EVENT_DATE").isoformat() if "event_date" in data else None
    return {"track": track, "stage": stage}, event_date


def deterministic_check(review, procedure, fragment, evidence, fragment_start=None):
    return (invoke_skill("S3", "appeal", review, procedure, fragment, evidence, fragment_start=fragment_start)
            or invoke_skill("S4", "loan", review, fragment, evidence, fragment_start=fragment_start)
            or invoke_skill("S4", "sale", review, fragment, evidence, fragment_start=fragment_start))


def fragment_calculations(review, procedure, fragment, evidence, structured, fragment_start=None):
    check = deterministic_check(review, procedure, fragment, evidence, fragment_start)
    if check is not None:
        return [check]
    if structured is None:
        return []
    results, offset = [], 0
    for line in fragment.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        if content != fragment:
            check = deterministic_check(review, procedure, content, evidence,
                                        None if fragment_start is None else fragment_start + offset)
            if check is not None:
                results.append(check | {"claim_id": f"d{len(results) + 1}", "start": offset,
                                        "end": offset + len(content)})
        offset += len(line)
    return results


def fragment_inputs(verifier, authority, review, procedure, data, run, coordinator):
    fragment, evidence = verifier.settings.catalog.request({"schema_version": 1, "fragment": data["fragment"],
                                                             "initial_evidence": data["initial_evidence"]})
    anchor = get_object(data["fragment_anchor"], "INVALID_FRAGMENT_ANCHOR") if "fragment_anchor" in data else None
    start = require_snapshot_fragment(authority, fragment, anchor)
    run.fragment_start = start if anchor is not None else None
    structured = bind_review(review, authority, verifier, coordinator, data, fragment, evidence, procedure,
                             start=start, explicit_anchor=anchor is not None)
    run.authority = authority
    run.private_documents = statement_document_ids(authority)
    evidence = [item for item in evidence if not run.private_evidence(item)]
    if structured is not None:
        structured.runner.fragment_id = run.fragment_id
    references = references_in(fragment, review.citation_policy)
    calculations = (fragment_calculations(review, procedure, fragment, evidence, structured, run.fragment_start)
                    if "amounts" in review.categories else [])
    checked = tuple((item["start"], item["end"]) for item in calculations)
    checked += structured.spans if structured is not None else ()
    run.citation_spans = [(item.start, item.end) for item in references] + list(checked)
    ordinary = has_unchecked_text(fragment, run.citation_spans, references) if structured is not None else not calculations
    # 文书列值的算术复算不代替同一原文中的真实事实核验。
    if "amounts" in review.categories:
        for arithmetic in invoke_skill("S4", "loss_share", fragment):
            calculations.append(arithmetic | {"claim_id": f"d{len(calculations) + 1}"})
    if "facts" not in review.categories:
        ordinary = False
        if has_unchecked_text(fragment, run.citation_spans, references):
            run.issue("UNPROCESSED_FRAGMENT", "split")
            run.unprocessed = [{"start": 0, "end": len(fragment), "quote": fragment}]
    if structured is not None and structured.private_numbers:
        references = [item for item in references if item.identity.get("case_number") not in structured.private_numbers]
    if structured is not None and structured.procedural:
        run.private_documents |= structured.runner.private_documents
        evidence = [item for item in evidence if not run.private_evidence(item)]
        procedural_ids = {row["check_id"] for group in structured.procedural.values() for row in group["checks"]}
        run.redactions = tuple(
            (anchor["codepoints"]["start"] - structured.fragment_start,
             anchor["codepoints"]["end"] - structured.fragment_start)
            for key in procedural_ids for anchor in structured.runner.anchors[key]
        ) + tuple(match.span() for match in CASE_NUMBER.finditer(fragment)
                  if identity_text(match[0]) in structured.private_numbers)
    return fragment, evidence, references, calculations, structured, ordinary


def legal_progress(run, references, structured):
    if run.progress is not None and (references or structured is not None):
        run.emit("legal_sources", "started", reference_count=len(references))
        return run.clock()
    return None


def fragment_result(run, fragment, calculations, structured, review, procedure, event_date, scheduled=None,
                    *, legal_started=None):
    run.claims.extend(calculations)
    evidence = run.finish()
    reviewed = structured.result(scheduled, procedure) if structured is not None else None
    law = scheduled() if scheduled is not None else {"status": "COMPLETE", "items": [], "issues": []}
    finish_references(fragment, evidence["claims"], law, review.citation_policy, procedure, event_date,
                      fragment_start=getattr(run, "fragment_start", None))
    if structured is not None:
        structured.link_citations(reviewed, law)
    if legal_started is not None:
        run.emit("legal_sources", "completed", reference_count=len(law["items"]),
                 duration_ms=run.duration_ms(legal_started))
    run.emit("fragment", "completed", claim_count=len(evidence["claims"]))
    return verification_result(evidence, law, reviewed)


@skill_run
def verify_document(verifier, authority, review, data, *, progress=None):
    procedure, event_date = verification_context(authority, data, "fragment", "initial_evidence")
    run = _Run(verifier, None, procedure)
    run.case_context = review.case_context
    run.progress = progress
    fragment, evidence, references, calculations, structured, ordinary = fragment_inputs(
        verifier, authority, review, procedure, data, run, run)
    if progress is not None:
        progress.begin(run.run_id)
        run.emit("fragment", "started")
    if not ordinary and structured is None and (not references or "facts" in review.categories):
        result = fragment_result(run, fragment, calculations, structured, review, procedure, event_date)
    else:
        legal_started = legal_progress(run, references, structured)
        with schedule_references([(fragment, references)], review, run.clock, run.deadline, event_date, procedure) as reviews:
            if ordinary:
                if evidence and getattr(verifier.model, "supports_combined_evidence", False):
                    invoke_skill("S1", "batch",
                        run, [BatchItem("single", "b1", run, fragment, evidence)])
                else:
                    invoke_skill("S1", "single", run, fragment, evidence)
            result = fragment_result(run, fragment, calculations, structured, review, procedure, event_date,
                                     reviews[0], legal_started=legal_started)
    shared_conflicts(review, [result])
    annotate_coverage(result)
    return {"schema_version": 2, "model_id": verifier.settings.model_id, "procedure": procedure,
            "snapshot": asdict(authority.snapshot), "event_date": event_date, **result}


def verification_result(old, legal, reviewed=None):
    review_status = reviewed["status"] if reviewed is not None else None
    if old["run_status"] == "INCOMPLETE" or legal["status"] == "INCOMPLETE" or review_status == "INCOMPLETE":
        status = "INCOMPLETE"
    elif (old["summary"]["status"] == "REVIEW_REQUIRED" or review_status == "REVIEW_REQUIRED"
          or legal.get("citation_policy", {}).get("status") == "REVIEW_REQUIRED"
          or any(item["status"] == "REVIEW_REQUIRED" for item in legal["items"])):
        status = "REVIEW_REQUIRED"
    elif not old["claims"] and not legal["items"] and reviewed is None:
        status = "NO_VERIFIABLE_CONTENT"
    else:
        status = "ALL_CHECKED_SUPPORTED"
    return {
        "run_id": old["run_id"],
        "conclusion": {"status": status, "claim_counts": old["summary"]["counts"],
                       "legal_reference_count": len(legal["items"])},
        "evidence": {key: old[key] for key in ("run_status", "summary", "claims", "excluded_spans", "unprocessed_spans", "issues")},
        "legal_references": legal,
        **({"review": reviewed} if reviewed is not None else {}),
    }
