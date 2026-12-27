from collections import Counter
from dataclasses import asdict

from evidence_harness.core.contracts import HarnessError, get_array, get_object, get_text, require
from evidence_harness.verification.direction_review import REVIEW_IDS, annotate_coverage, shared_conflicts
from evidence_harness.legal.legal_references import schedule_references
from evidence_harness.core.service_contracts import fields
from evidence_harness.runtime.skill_runtime import invoke_skill, skill_run
from evidence_harness.verification.unified import fragment_inputs, fragment_result, legal_progress, verification_context
from evidence_harness.verify import BatchItem, _Run


MAX_BATCH_ITEMS = 4


@skill_run
def verify_batch(verifier, authority, review, data, *, progress=None):
    procedure, event_date = verification_context(authority, data, "items")
    code = "INVALID_BATCH_ITEMS"
    values = [get_object(value, code) for value in get_array(data["items"], code, MAX_BATCH_ITEMS)]
    ids = [get_text(value.get("fragment_id"), code, 160) for value in values]
    require(bool(ids) and len(set(ids)) == len(ids), code)

    coordinator = _Run(verifier, None, procedure)
    coordinator.authority = authority
    coordinator.case_context = review.case_context
    coordinator.progress = progress
    if progress is not None:
        progress.begin(coordinator.run_id)
    pending, results = [], {}
    for index, (fragment_id, value) in enumerate(zip(ids, values), 1):
        try:
            value = fields(value, code, ("fragment_id", "fragment", "initial_evidence"), (REVIEW_IDS, "fragment_anchor"))
            if "fragment_anchor" in value:
                require("snapshot" in data, "FRAGMENT_ANCHOR_REQUIRES_SNAPSHOT")
            run = _Run(verifier, None, procedure)
            run.case_context = review.case_context
            run.deadline = coordinator.deadline
            run.progress = progress
            run.fragment_id = fragment_id
            run.supplement_lookup = coordinator.supplement_lookup
            fragment, evidence, references, calculations, structured, ordinary = fragment_inputs(
                verifier, authority, review, procedure, value, run, coordinator)
        except HarnessError as error:
            coordinator.emit("fragment", "invalid", fragment_id=fragment_id)
            results[fragment_id] = {"fragment_id": fragment_id, "conclusion": {"status": "INVALID_INPUT"}, "error": error.code}
            continue
        run.emit("fragment", "started")
        if ordinary or structured is not None or (references and "facts" not in review.categories):
            item = BatchItem(fragment_id, f"b{index}", run, fragment, evidence, references)
            pending.append((item, calculations, structured, ordinary))
        else:
            result = fragment_result(run, fragment, calculations, structured, review, procedure, event_date)
            results[fragment_id] = {"fragment_id": fragment_id, **result}

    if pending:
        fragments = [(item.fragment, item.references) for item, _, _, _ in pending]
        starts = [legal_progress(item.run, item.references, structured) for item, _, structured, _ in pending]
        with schedule_references(fragments, review, coordinator.clock, coordinator.deadline, event_date, procedure) as reviews:
            ordinary_items = [item for item, _, _, ordinary in pending if ordinary]
            if ordinary_items:
                invoke_skill("S1", "batch", coordinator, ordinary_items)
            for (item, calculations, structured, _), complete_review, began in zip(pending, reviews, starts, strict=True):
                result = fragment_result(item.run, item.fragment, calculations, structured,
                                         review, procedure, event_date, complete_review, legal_started=began)
                results[item.fragment_id] = {"fragment_id": item.fragment_id, **result}

    ordered = [results[fragment_id] for fragment_id in ids]
    shared_conflicts(review, ordered)
    for result in ordered:
        annotate_coverage(result)
    return {"schema_version": 2, "run_id": coordinator.run_id, "model_id": verifier.settings.model_id,
            "procedure": procedure, "snapshot": asdict(authority.snapshot), "event_date": event_date,
            "summary": {"total": len(ids), "counts": dict(Counter(item["conclusion"]["status"] for item in ordered))},
            "items": ordered}
