"""文书任务跨阶段交接。只传递已验证产物的身份，业务内容仍由原有快照和回执保存。"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import json
from threading import Lock
from time import monotonic
from uuid import uuid4

from harness.evidence_harness.runtime.tasks import RuntimeEvent, TaskGraph, TaskSpec, task_identity
from harness.evidence_harness.runtime.plugins import plugin_scope, task_identity as active_task
from harness.evidence_harness.runtime.skill_runtime import observe_skills, preload_foundations, skill_run

_current = ContextVar("document_flow", default=None)
_parent = ContextVar("gateway_parent", default=None)
_stage_parent = ContextVar("stage_parent", default=None)


def gateway_parent():
    return _parent.get() or active_task()


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def current():
    return _current.get()


def compatibility():
    flow = current()
    return flow is not None and flow.mode == "compatibility"


@contextmanager
def bind(flow, parent=None):
    preload_foundations()
    token = _current.set(flow)
    caller = _parent.set(parent)
    try:
        with plugin_scope():
            yield
    finally:
        _parent.reset(caller)
        _current.reset(token)


def document_execution(handler):
    """桌面子进程继承作业身份，独立调用也使用同一套调度逻辑。"""
    @wraps(handler)
    def run(*args, **kwargs):
        if current() is not None:
            return handler(*args, **kwargs)
        with bind(DocumentFlow(uuid4().hex)):
            return handler(*args, **kwargs)
    return run


class DocumentFlow:
    """跨请求的 D6 交接由桌面验证，单轮中只允许依赖已完成的前置任务。"""

    def __init__(self, run_id, mode="candidate", observer=None, *, prepared=None, audit=None):
        self.run_id = run_id
        self.audit = audit
        self.mode = mode
        self.observer = observer
        self._lock = Lock()
        self._stages = {"D6": prepared} if prepared else {}
        self._proofs = {}
        self._batches = []

    def graph(self, actions, *, after=(), upstream=(), **options):
        with self._lock:
            upstream += tuple(self._stages[name] for name in after)
        if self.observer and self.mode == "candidate":
            actions = {name: self.observed(handler) for name, handler in actions.items()}
        return TaskGraph(self.run_id, actions, upstream=upstream, observer=self.observer, **options)

    def observed(self, handler):
        """将阶段内部的实际技能事件挂到当前任务，独立阶段各自持有本轮复用表。"""
        @wraps(handler)
        def run(*args, **kwargs):
            token = _stage_parent.set(active_task())
            try:
                def observe(event):
                    parent = _stage_parent.get()
                    self.observe_skill(event, (parent,) if parent else self.parents())

                return observe_skills(observe, skill_run(handler), *args, **kwargs)
            finally:
                _stage_parent.reset(token)
        return run

    def batch_spec(self, payload):
        proofs = tuple(self._proofs[item["fragment_id"]] for item in payload["items"]
                       if item["fragment_id"] in self._proofs)
        coverage = self._stages.get("F2.coverage")
        return TaskSpec("D7", digest(payload), artifacts=(*proofs, coverage) if coverage else proofs)

    def batch_identity(self, payload):
        spec = self.batch_spec(payload)
        return task_identity(self.run_id, spec.action, spec.value, (self.prepared, *spec.artifacts))

    def batch_observer(self, payload):
        parent = self.batch_identity(payload)
        return lambda event: self.observe_skill(event, (parent,))

    def observe_skill(self, event, parents=None):
        if self.observer:
            identity = digest([self.run_id, event.run_id, event.task_id])
            self.observer(RuntimeEvent(0, self.run_id, identity, event.action, event.state, event.timestamp),
                          self.parents() if parents is None else parents)

    def parents(self):
        with self._lock:
            if "F9.audit" in self._stages:
                return (self._stages["F9.audit"],)
            if self._batches:
                return tuple(self._batches)
            return (self._stages["D6"],) if "D6" in self._stages else ()

    def has_stage(self, name):
        with self._lock:
            return name in self._stages

    def stage(self, name, task_id):
        with self._lock:
            self._stages[name] = task_id

    def verified_inputs(self, identities):
        with self._lock:
            self._proofs.update(identities)

    def accepted_result(self, task_id):
        with self._lock:
            self._batches.append(task_id)

    @property
    def prepared(self):
        return self._stages.get("D6")

    @property
    def resumed(self):
        return self._stages.get("D7.resume")

    def task(self, action, value, handler, *, after):
        graph = self.graph({action: lambda _, inputs: handler()}, after=after)
        result = graph.run({action: TaskSpec(action, value)})[action]
        self.stage(action, graph.identities[action])
        return result

    def restored(self, stage, artifact, *, after=(), previous=None):
        # 复用、延期及未放行均保留真实状态，不模拟已执行的模型任务。
        with self._lock:
            parents = tuple(self._stages[name] for name in after)
        if previous:
            parents += (previous,)
        identity = digest([self.run_id, stage, artifact, parents])
        self.stage(stage, identity)
        if self.observer:
            self.observer(RuntimeEvent(0, self.run_id, identity, stage, "reused", monotonic()), parents)
        return identity

    def reused_batch(self, key):
        self.checkpoint("F7.prepare", key, "reused", previous=_stage_parent.get())

    def checkpoint(self, action, value, state, *, previous=None):
        parents = (previous,) if previous else self.parents()
        if self.observer:
            identity = digest([self.run_id, action, value, parents])
            self.observer(RuntimeEvent(0, self.run_id, identity, action, state, monotonic()), parents)


def run_stage(name, value, handler, *, after):
    flow = current()
    if flow is None or compatibility():
        return handler()
    return flow.task(name, value, handler, after=after)
