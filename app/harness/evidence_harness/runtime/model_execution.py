from threading import Lock
from uuid import uuid4

from evidence_harness.core.contracts import HarnessError, require


MODEL_CALL_MAX_SECONDS = 30


class RunContext:
    def __init__(self, verifier, procedure):
        self.settings = verifier.settings
        self.model = verifier.model
        self.retrieval = verifier.retrieval
        self.clock = verifier.clock
        self.deadline = self.clock() + self.settings.timeout
        self.procedure = procedure
        self.case_context = None
        self.run_id = uuid4().hex
        self.progress = None
        self.fragment_id = None
        self.retry_model = True

    def call(self, operation, timeout, *, model=False, retry=True):
        for attempt in range(2):
            budget = min(timeout, self.deadline - self.clock())
            require(budget > 0, "CALL_DEADLINE" if attempt else "RUN_DEADLINE")
            try:
                result = operation(budget)
                require(self.clock() < self.deadline, "CALL_DEADLINE")
                return result
            except HarnessError as error:
                if attempt or not retry or not error.retryable or (model and not self.retry_model):
                    raise
                if model and error.code == "TIMEOUT" and timeout >= 15 and self.deadline - self.clock() < 6:
                    # 剩余时间不足以完成一次常规核验请求，保留明确的超时状态供续跑。
                    raise
                if model:
                    self.retry_model = False

    def emit(self, stage, state, *, fragment_id=None, **metrics):
        if self.progress is not None:
            fragment_id = self.fragment_id if fragment_id is None else fragment_id
            if fragment_id is not None:
                metrics["fragment_id"] = fragment_id
            self.progress.emit(stage, state, **metrics)

    def duration_ms(self, started):
        return round((self.clock() - started) * 1000)

    def model_call(self, stage, payload, *, phase=None, fragment_id=None, retry=True):
        if self.procedure is not None:
            payload = {**payload, "procedure": self.procedure}
        if self.case_context:
            payload = {**payload, "case_context": self.case_context}
        operation = lambda budget: self.model.call(stage, payload, budget)
        timeout = min(self.settings.model.timeout, MODEL_CALL_MAX_SECONDS)
        if self.progress is None:
            return self.call(operation, timeout, model=True, retry=retry)
        phase = phase or {"split": "model_split", "batch_reassess": "model_reassess"}.get(stage, "model_initial")
        if getattr(self.progress, "include_model_output", False) and hasattr(self.model, "call_stream"):
            def operation(budget):
                return self.stream_model(stage, payload, budget, phase, fragment_id)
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
