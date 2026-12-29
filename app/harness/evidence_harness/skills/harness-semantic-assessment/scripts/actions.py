"""受控模型调用、限时重试和流式结果收口。"""
from threading import Lock
from uuid import uuid4

from ....core.contracts import require
from ....runtime.config import MODEL_CALL_MAX_SECONDS, model_call_limit


SEMANTIC_ACTIONS = frozenset({"split", "assess", "assess_requirements", "batch_initial", "batch_reassess", "single_reassess"})


def evaluate(self, stage, payload, phase, fragment_id, retry):
    require(stage in SEMANTIC_ACTIONS and isinstance(payload, dict), "INVALID_MODEL_TASK")
    require(self.settings.allow_model_transfer, "MODEL_TRANSFER_NOT_ALLOWED")
    if self.procedure is not None:
        payload = {**payload, "procedure": self.procedure}
    if self.case_context:
        payload = {**payload, "case_context": self.case_context}
    operation = lambda budget: self.model.call(stage, payload, budget)
    timeout = min(self.settings.model.timeout, model_call_limit(self.settings.model))
    if self.progress is None:
        return self.call(operation, timeout, model=True, retry=retry)
    phase = phase or {"split": "model_split", "batch_reassess": "model_reassess"}.get(stage, "model_initial")
    if getattr(self.progress, "include_model_output", False) and hasattr(self.model, "call_stream"):
        def operation(budget):
            return stream_model(self, stage, payload, budget, phase, fragment_id)
    self.emit(phase, "started", fragment_id=fragment_id, fragment_count=len(payload["items"]) if "items" in payload else 1)
    started = self.clock()
    state = "failed"
    try:
        result = self.call(operation, timeout, model=True, retry=retry)
        state = "completed"
        return result
    finally:
        self.emit(phase, state, fragment_id=fragment_id, duration_ms=self.duration_ms(started))

def stream_model(self, stage, payload, budget, phase, fragment_id):
    call_id, offset, active = uuid4().hex, 0, True
    lock = Lock()
    metrics = {"fragment_id": fragment_id, "call_id": call_id, "model_stage": phase, "model_id": self.settings.model_id}
    self.emit("model_output", "started", **metrics, offset=offset)

    def output(text):
        nonlocal offset
        with lock:
            if active:
                self.emit("model_output", "streaming", **metrics, offset=offset, text=text)
                offset += len(text)

    state = "failed"
    try:
        result = self.model.call_stream(stage, payload, budget, output)
        state = "completed"
        return result
    finally:
        # HTTP 后台线程可能在调用超时后才返回，终态之后不再发布该次输出。
        with lock:
            active = False
            self.emit("model_output", state, **metrics, offset=offset)


def prepare(phase, payload, request):
    """D3 首抽与 D5 独立复核、定向修复使用各自的已授权批次。"""
    from ....core.contracts import require

    require(isinstance(phase, str), "INVALID_MODEL_TASK")
    stage = phase.partition(":")[0]
    require(stage in {"D3", "decomposition_review", "decomposition_repair_1", "decomposition_repair_2", "decomposition_repair_3"},
            "INVALID_MODEL_TASK")
    blocks = payload if stage == "D3" else payload.get("blocks") if isinstance(payload, dict) else None
    require(isinstance(blocks, list) and bool(blocks) and callable(request), "INVALID_MODEL_TASK")
    result = request()
    if not isinstance(result, dict):
        raise ValueError("模型批次未返回结构化结果")
    return result


def focus(targets, pending):
    from .focus import focused_repair_inputs
    return list(focused_repair_inputs(targets, pending))


ACTIONS = {"focus": focus, "prepare": prepare, "evaluate": evaluate}
