from importlib import import_module
from time import monotonic


# 保持旧 CLI 和服务编排的 Python 入口，核验执行归 S1。
_S1 = f"{__package__}.skills.harness-verify-evidence.scripts"
_Run = import_module(f"{_S1}.facts")._Run
_ReviewedRun = import_module(f"{_S1}.reviewed")._ReviewedRun
BatchItem = import_module(f"{_S1}.batch_evidence").BatchItem


class Verification:
    def __init__(self, settings, model, retrieval, clock=monotonic):
        self.settings = settings
        self.model = model
        self.retrieval = retrieval
        self.clock = clock
        self.payment_proofs = {}

    def verify(self, value):
        return _Run(self, value).execute()

    def _verify_reviewed(self, request, authority):
        return _ReviewedRun(self, request, authority).execute()
