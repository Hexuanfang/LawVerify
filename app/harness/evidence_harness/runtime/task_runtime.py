"""单次案卷工作图的有界执行。任务仅由可信业务调用方注册。"""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import Callable


@dataclass(frozen=True)
class Task:
    key: str
    action: Callable
    requires: tuple[str, ...] = ()


class TaskExecutor:
    """已完成的依赖只执行一次，事件只记录任务身份和真实生命周期。"""

    def __init__(self, *, workers, cancelled=None, before=None, after=None):
        if type(workers) is not int or workers < 1:
            raise ValueError("任务并发上限无效")
        self.workers = workers
        self.cancelled = cancelled if cancelled is not None else Event()
        self.before = before
        self.after = after
        self.events = []

    @staticmethod
    def validate(tasks):
        registry = {}
        for task in tasks:
            if not task.key or task.key in registry or not callable(task.action):
                raise ValueError("任务身份重复或动作无效")
            registry[task.key] = task
        remaining = dict(registry)
        known = set()
        while remaining:
            ready = [key for key, task in remaining.items() if set(task.requires) <= known]
            if not ready:
                raise ValueError("任务依赖缺失或存在环")
            for key in ready:
                known.add(key)
                del remaining[key]
        return registry

    def run(self, tasks):
        pending = self.validate(tasks)
        self.events.clear()
        completed, active = {}, {}
        started = monotonic()

        def emit(task, state):
            self.events.append({"task": task.key, "state": state,
                                "elapsed_ms": round((monotonic() - started) * 1000, 3)})

        def invoke(task, inputs):
            if self.cancelled.is_set():
                raise RuntimeError("TASK_RUN_CANCELLED")
            if self.before is not None:
                self.before(task, inputs)
            result = task.action(inputs)
            if self.after is not None:
                self.after(task, inputs, result)
            return result

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            try:
                while pending or active:
                    if self.cancelled.is_set():
                        raise RuntimeError("TASK_RUN_CANCELLED")
                    ready = [task for task in pending.values() if all(key in completed for key in task.requires)]
                    for task in ready[:self.workers - len(active)]:
                        inputs = {key: completed[key] for key in task.requires}
                        del pending[task.key]
                        emit(task, "STARTED")
                        active[pool.submit(invoke, task, inputs)] = task
                    done, _ = wait(active, return_when=FIRST_COMPLETED)
                    for future in done:
                        task = active.pop(future)
                        try:
                            completed[task.key] = future.result()
                        except BaseException:
                            emit(task, "FAILED")
                            raise
                        emit(task, "COMPLETED")
            except BaseException:
                self.cancelled.set()
                for future, task in active.items():
                    if future.cancel():
                        emit(task, "CANCELLED")
                    else:
                        try:
                            future.result()
                        except BaseException:
                            emit(task, "FAILED")
                        else:
                            emit(task, "COMPLETED")
                for task in pending.values():
                    emit(task, "CANCELLED")
                raise
        return completed
