"""单次运行内的只读任务调度。执行函数由受信调用方绑定，任务输入只描述数据。"""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from json import dumps
from threading import Event, Lock
from time import monotonic
from types import MappingProxyType

from ..core.contracts import HarnessError, require
from .plugins import invoke


@dataclass(frozen=True)
class TaskSpec:
    action: str
    value: str
    dependencies: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuntimeEvent:
    sequence: int
    run_id: str
    task_id: str
    action: str
    state: str
    timestamp: float


def task_identity(run_id, action, value, parents):
    key = dumps([run_id, action, value, parents], ensure_ascii=True)
    return sha256(key.encode("ascii")).hexdigest()


class TaskGraph:
    """同一快照、权限和配置下执行一次。只在图内共享结果，不跨运行缓存。"""

    def __init__(self, run_id, actions, *, workers=2, deadline=None, clock=monotonic, cancelled=None,
                 upstream=(), observer=None):
        require(type(workers) is int and 1 <= workers <= 6, "INVALID_TASK_LIMIT")
        require(isinstance(run_id, str) and bool(run_id), "INVALID_RUN_ID")
        self.run_id = run_id
        self.actions = MappingProxyType(dict(actions))
        self.workers = workers
        self.deadline = deadline
        self.clock = clock
        self.cancelled = cancelled if cancelled is not None else Event()
        self.events = []
        self.upstream = tuple(upstream)
        self.observer = observer
        self.identities = {}
        self._lock = Lock()
        self._started = False

    def _check(self):
        require(not self.cancelled.is_set(), "TASK_CANCELLED")
        require(self.deadline is None or self.clock() < self.deadline, "RUN_DEADLINE")

    def _emit(self, task_id, action, state, dependencies):
        with self._lock:
            self.events.append(RuntimeEvent(len(self.events) + 1, self.run_id, task_id, action, state, self.clock()))
            if self.observer is not None:
                self.observer(self.events[-1], dependencies)

    def _execute(self, task_id, spec, inputs, dependencies):
        self._check()
        self._emit(task_id, spec.action, "started", dependencies)
        try:
            result = invoke(spec.action, task_id, lambda: self.actions[spec.action](spec.value, inputs))
            self._check()
        except BaseException:
            self._emit(task_id, spec.action, "failed", dependencies)
            raise
        self._emit(task_id, spec.action, "completed", dependencies)
        return result

    def run(self, tasks, *, on_result=None):
        with self._lock:
            require(not self._started, "TASK_GRAPH_ALREADY_STARTED")
            self._started = True
        tasks = dict(tasks)
        graph = TopologicalSorter()
        for name, spec in tasks.items():
            require(isinstance(spec, TaskSpec) and isinstance(spec.action, str)
                    and spec.action in self.actions, "UNREGISTERED_TASK")
            require(isinstance(name, str) and isinstance(spec.value, str) and isinstance(spec.dependencies, tuple)
                    and all(isinstance(dep, str) and dep in tasks for dep in spec.dependencies),
                    "INVALID_TASK_INPUT")
            require(isinstance(spec.artifacts, tuple) and all(isinstance(key, str) and len(key) == 64
                    and all(c in "0123456789abcdef" for c in key) for key in spec.artifacts), "INVALID_TASK_INPUT")
            graph.add(name, *spec.dependencies)
        try:
            graph.prepare()
        except CycleError as error:
            raise HarnessError("TASK_DEPENDENCY_CYCLE") from error

        self._check()
        identities, futures, results = self.identities, {}, {}
        active, ready = {}, []
        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="harness-task") as pool:
            try:
                while graph.is_active():
                    self._check()
                    ready.extend(graph.get_ready())
                    while ready and len(active) < self.workers:
                        name = ready.pop(0)
                        spec = tasks[name]
                        deps = [identities[dep] for dep in spec.dependencies]
                        parents = (tuple(deps) if deps else self.upstream) + spec.artifacts
                        task_id = identities[name] = task_identity(self.run_id, spec.action, spec.value, parents)
                        if task_id in results:
                            if on_result is not None:
                                on_result(name, results[task_id])
                            graph.done(name)
                            continue
                        if task_id not in futures:
                            inputs = tuple(results[dep] for dep in deps)
                            futures[task_id] = pool.submit(copy_context().run, self._execute, task_id, spec, inputs, parents)
                        active.setdefault(futures[task_id], []).append(name)
                    if active:
                        done, _ = wait(active, return_when=FIRST_COMPLETED)
                        failure = None
                        for future in done:
                            names = active.pop(future)
                            try:
                                result = future.result()
                            except Exception as error:
                                failure = error
                                continue
                            results[identities[names[0]]] = result
                            if on_result is not None:
                                for name in names:
                                    on_result(name, result)
                            graph.done(*names)
                        if failure is not None:
                            # 先保存已派发的成功结果，再向上层报告失败。不能追加新任务。
                            if on_result is not None:
                                for future, names in active.items():
                                    try:
                                        result = future.result()
                                    except Exception:
                                        continue
                                    for name in names:
                                        on_result(name, result)
                            raise failure
            except BaseException:
                for future in active:
                    future.cancel()
                raise
        self._check()
        return {name: results[identities[name]] for name in tasks}
