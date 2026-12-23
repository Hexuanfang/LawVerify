import unittest
from threading import Barrier, Event

from evidence_harness.runtime.task_runtime import Task, TaskExecutor


class TaskRuntimeTests(unittest.TestCase):
    def test_shared_dependencies_and_parallel_children_run_once(self):
        barrier = Barrier(2, timeout=2)
        calls = []

        def root(_):
            calls.append("root")
            return 3

        def child(inputs):
            barrier.wait()
            return inputs["root"] + 1

        executor = TaskExecutor(workers=2)
        results = executor.run([Task("join", lambda inputs: sum(inputs.values()), ("left", "right")),
                                Task("left", child, ("root",)), Task("right", child, ("root",)),
                                Task("root", root)])
        self.assertEqual(results["join"], 8)
        self.assertEqual(calls, ["root"])
        self.assertEqual(sum(event["state"] == "COMPLETED" for event in executor.events), 4)

    def test_invalid_graph_rejected_before_side_effects(self):
        called = Event()
        action = lambda _: called.set()
        for tasks in ([Task("x", action, ("missing",))],
                      [Task("x", action, ("y",)), Task("y", action, ("x",))],
                      [Task("x", action), Task("x", action)]):
            with self.assertRaises(ValueError):
                TaskExecutor(workers=2).run(tasks)
        self.assertFalse(called.is_set())

    def test_guard_failure_or_cancel_blocks_dependants(self):
        called = Event()
        def guard(task, _):
            raise PermissionError(task.key)
        executor = TaskExecutor(workers=2, before=guard)
        with self.assertRaises(PermissionError):
            executor.run([Task("root", lambda _: called.set()), Task("child", lambda _: called.set(), ("root",))])
        self.assertFalse(called.is_set())
        self.assertEqual([(e["task"], e["state"]) for e in executor.events],
                         [("root", "STARTED"), ("root", "FAILED"), ("child", "CANCELLED")])
        with self.assertRaisesRegex(RuntimeError, "TASK_RUN_CANCELLED"):
            executor.run([Task("root", lambda _: called.set())])
