"""文书 D3、D5 独立模型轮次的受限准备编排。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

from harness.evidence_harness.runtime.tasks import TaskGraph, TaskSpec
from .decomposition_claims import claim_source_blocks, extract_decomposition
from .decomposition_review import first_pass_identity_ok, review_decomposition, review_inputs, run_model
from .decomposition_review_rules import validate_structure
from .task_flow import current, run_stage


# 真实整体性能、质量和计费门禁通过后才接入正常准备流程。
_ENABLE_INDEPENDENT_CLAIM_OVERLAP = True


def prepare_payment_claims(structure, progress=None):
    """对整份逐笔付款稿件独立重切原文并校验首抽。文书有歧义时交回常规流程。"""
    from harness.evidence_harness.core.payment_records import payment_record

    identity = structure["input_identity"]
    if (not identity["model_transfer_allowed"] or identity["attachments"] or identity["procedure_sources"]
            or identity["material_restrictions"] or identity.get("harness_discoveries")
            or len(structure["regions"]) != 1 or structure["regions"][0]["confidence"] != "HIGH"):
        return None
    facts = []
    for block in structure["blocks"]:
        if not block["in_scope"] or block["quality"] != "READABLE":
            return None
        if block["kind"] == "heading" and all(r["disposition"] == "STRUCTURE" for r in block["dispositions"]):
            continue
        if (block["kind"] != "fact" or not payment_record(block["text"])
                or any(r["disposition"] != "SUBSTANTIVE" for r in block["dispositions"])):
            return None
        facts.append(block)
    if not facts:
        return None
    first = extract_decomposition(structure, progress=progress, mechanical_only=True)
    plan = run_stage("D5", first["plan_digest"],
                     lambda: review_decomposition(structure, first, progress=progress, verify_payments=True),
                     after=("D4",))
    checks = plan["checks"]
    if (plan["review"]["state"] != "VERIFIED" or plan["review"]["differences"] or plan["review"]["repair_history"]
            or len(checks) != len(facts) or any(row["element_type"] != "E-FACT" or row["review_basis"] != "INDEPENDENT_MECHANICAL"
                                               or row["polarity"] != "AFFIRM" or row["modality"] != "ASSERTED"
                                               or row["relations"] or row["group_ids"] or len(row["anchors"]) != 1
                                               for row in checks)):
        return None
    if {row["anchors"][0]["block_id"]: row["statement"] for row in checks} != {
            row["block_id"]: row["text"].rstrip("。.") for row in facts}:
        return None
    return plan


class _PreparationMarker:
    """单次文书准备的独立模型轮次共用同一有界执行池。"""

    def __init__(self, marker, executor, cancelled):
        self._marker = marker
        self._claim_batch_executor = executor
        self._claim_batch_cancelled = cancelled
        self._claim_batch_start_barrier = Barrier(2)

    def __getattr__(self, name):
        return getattr(self._marker, name)


def independent_overlap_allowed(structure, marker):
    return (_ENABLE_INDEPENDENT_CLAIM_OVERLAP and getattr(marker, "gateway", False)
            and structure["input_identity"]["model_transfer_allowed"]
            and not structure["coverage"]["blocked_reason"]
            and callable(getattr(marker, "extract_claims", None))
            and callable(getattr(marker, "review_claims", None)))


def prepare_independent_claims(structure, marker, *, progress=None, prior_reviewed=None, cancelled=None):
    validate_structure(structure)
    blocks, regions = claim_source_blocks(structure)
    inputs = review_inputs(structure, blocks, regions)
    if not inputs:
        first = extract_decomposition(structure, marker, progress=progress)
        return run_stage("D5", first["plan_digest"],
                         lambda: review_decomposition(structure, first, marker, progress=progress,
                                                      prior_reviewed=prior_reviewed), after=("D4",))
    width = min(2, max(1, getattr(marker, "claim_parallelism", 1)))
    shared_width = min(3, max(width, getattr(marker, "claim_preparation_parallelism", width)))
    cancelled = cancelled if cancelled is not None else Event()
    progress_lock = Lock()
    review_started = False
    pending_progress = []

    def review_progress(*event):
        with progress_lock:
            if review_started:
                progress(*event)
            else:
                pending_progress.append(event)

    with ThreadPoolExecutor(max_workers=shared_width) as batches:
        shared = _PreparationMarker(marker, batches, cancelled)

        def extract(_, dependencies):
            nonlocal review_started
            first = extract_decomposition(structure, shared, progress=progress)
            if progress is not None and first_pass_identity_ok(structure, first):
                # 维持原有阶段事件次序，同时在 D3 完成后接续独立复核实际进度。
                with progress_lock:
                    progress("decomposition_review", 0, 0)
                    for event in pending_progress:
                        progress(*event)
                    pending_progress.clear()
                    review_started = True
            return first

        def audit(_, dependencies):
            return run_model(inputs, regions, shared.review_claims, marker=shared,
                             progress=review_progress if progress is not None else None)

        def release(_, dependencies):
            first, result = dependencies
            return review_decomposition(structure, first, shared, progress=progress,
                                        _independent_model_result=result, prior_reviewed=prior_reviewed)

        flow = current()
        if flow is not None:
            graph = flow.graph({"extract": extract, "D5.audit": audit}, after=("D2",), workers=2, cancelled=cancelled)
            try:
                results = graph.run({"first": TaskSpec("extract", structure["run_key"]),
                                     "audit": TaskSpec("D5.audit", structure["run_key"])})
                flow.stage("D5.audit", graph.identities["audit"])
                return flow.task("D5", results["first"]["plan_digest"],
                                 lambda: release(None, (results["first"], results["audit"])), after=("D4", "D5.audit"))
            except BaseException:
                cancelled.set()
                raise
        graph = TaskGraph(structure["run_key"], {"D3": extract, "D5.audit": audit, "D5": release},
                          workers=2, cancelled=cancelled)
        try:
            result = graph.run({"first": TaskSpec("D3", structure["run_key"]),
                                "audit": TaskSpec("D5.audit", structure["run_key"]),
                                "reviewed": TaskSpec("D5", structure["run_key"], ("first", "audit"))})
            return result["reviewed"]
        except BaseException:
            cancelled.set()
            raise
