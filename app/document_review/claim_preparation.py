"""文书 D3、D5 独立模型轮次的受限准备编排。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

from .decomposition_claims import claim_source_blocks, extract_decomposition
from .decomposition_review import first_pass_identity_ok, review_decomposition, review_inputs, run_model
from .decomposition_review_rules import validate_structure


# 真实整体性能、质量和计费门禁通过后才接入正常准备流程。
_ENABLE_INDEPENDENT_CLAIM_OVERLAP = True


class _PreparationMarker:
    """单次文书准备的独立模型轮次共用运行时请求池。"""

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


def prepare_independent_claims(structure, marker, *, progress=None):
    validate_structure(structure)
    blocks, regions = claim_source_blocks(structure)
    inputs = review_inputs(structure, blocks, regions)
    if not inputs:
        return review_decomposition(structure, extract_decomposition(structure, marker, progress=progress), marker, progress=progress)
    width = min(4, max(2, getattr(marker, "claim_run_parallelism", 2)))
    cancelled = Event()
    progress_lock = Lock()
    review_started = False
    pending_progress = []

    def review_progress(*event):
        with progress_lock:
            if review_started:
                progress(*event)
            else:
                pending_progress.append(event)

    with (ThreadPoolExecutor(max_workers=width) as batches,
          ThreadPoolExecutor(max_workers=1) as independent):
        shared = _PreparationMarker(marker, batches, cancelled)
        second = independent.submit(run_model, inputs, regions, shared.review_claims,
                                    marker=shared, progress=review_progress if progress is not None else None)
        try:
            first = extract_decomposition(structure, shared, progress=progress)
            if not first_pass_identity_ok(structure, first):
                cancelled.set()
                return review_decomposition(structure, first, shared, progress=progress)
            if progress is not None:
                # 维持原有阶段事件次序，同时在 D3 完成后接续独立复核实际进度。
                with progress_lock:
                    progress("decomposition_review", 0, 0)
                    for event in pending_progress:
                        progress(*event)
                    pending_progress.clear()
                    review_started = True
            result = second.result()
            return review_decomposition(structure, first, shared, progress=progress,
                                        _independent_model_result=result)
        except BaseException:
            cancelled.set()
            raise
