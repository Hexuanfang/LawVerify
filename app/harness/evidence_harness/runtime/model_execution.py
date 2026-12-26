from importlib import import_module
from uuid import uuid4

from evidence_harness.core.contracts import HarnessError, require
from .skill_runtime import invoke_skill


_semantic = import_module("evidence_harness.skills.harness-semantic-assessment.scripts.actions")
MODEL_CALL_MAX_SECONDS, SEMANTIC_ACTIONS = _semantic.MODEL_CALL_MAX_SECONDS, _semantic.SEMANTIC_ACTIONS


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
        # F7 仅允许已登记的候选生成与复核任务。补检和复判沿用原有轮次、请求上限及截止时间。
        require(stage in SEMANTIC_ACTIONS and isinstance(payload, dict), "INVALID_MODEL_TASK")
        require(self.settings.allow_model_transfer, "MODEL_TRANSFER_NOT_ALLOWED")
        return invoke_skill("F7", "evaluate", self, stage, payload, phase, fragment_id, retry)

    _model_call = _semantic.evaluate
    stream_model = _semantic.stream_model
