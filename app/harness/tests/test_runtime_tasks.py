from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier, Event
import unittest

from evidence_harness.core.contracts import HarnessError
from evidence_harness.runtime.skill_runtime import _execution, skill_handler, skill_run
from evidence_harness.runtime.tasks import TaskGraph, TaskSpec


class RuntimeTasksTest(unittest.TestCase):
    def test_foundations_are_registered_and_executed_through_hooks(self):
        from contextlib import contextmanager
        from evidence_harness.runtime import plugins
        from evidence_harness.runtime.skill_runtime import foundation, preload_foundations

        skills = preload_foundations()
        self.assertEqual([skill.skill_id for skill in skills], [f"F{i}" for i in range(1, 10)])
        for skill in skills:
            for action in skill.actions:
                self.assertEqual(plugins.registry.actions[f"{skill.skill_id}.{action}"], skill.name)
        trace = []

        @contextmanager
        def lifecycle():
            trace.append("open")
            try:
                yield
            finally:
                trace.append("close")

        local = plugins.PluginRegistry()
        local.register(plugins.Plugin("audit", lifecycle, lambda event: trace.append(event.action),
                                      lambda event: trace.append(event.state)))
        local.register(plugins.Plugin("policy", before=lambda event: event.action != "F3.field"))
        with local.session():
            with self.assertRaisesRegex(HarnessError, "PLUGIN_ACTION_DENIED"):
                foundation("F3", "amount", "10元")
            with self.assertRaisesRegex(HarnessError, "PLUGIN_REGISTRY_ACTIVE"):
                local.register(plugins.Plugin("late"))
        self.assertEqual(trace, ["open", "F3.field", "denied", "close"])
        self.assertEqual(foundation("F3", "currency", "人民币"), {"value": "CNY"})

    def test_plugin_failure_releases_prior_resources_and_post_check_blocks_result(self):
        from contextlib import contextmanager
        from evidence_harness.runtime import plugins

        trace = []

        @contextmanager
        def start():
            try:
                yield
            finally:
                trace.append("released")

        @contextmanager
        def fail():
            raise RuntimeError("init")
            yield

        local = plugins.PluginRegistry()
        local.register(plugins.Plugin("first", start))
        local.register(plugins.Plugin("broken", fail))
        with self.assertRaisesRegex(RuntimeError, "init"), local.session():
            self.fail("unexpected dispatch")
        self.assertEqual(trace, ["released"])
        local = plugins.PluginRegistry()
        local.register(plugins.Plugin("post", after=lambda event: False))
        with local.session(), self.assertRaisesRegex(HarnessError, "PLUGIN_POST_CHECK_FAILED"):
            plugins.invoke("F1.source_role", None, lambda: True)

    def test_shared_verified_fact_is_bound_to_approval_and_current_check(self):
        from evidence_harness.verification.review_services import ReviewServices
        from evidence_harness.verification.verified_facts import verified_fact
        from test_reviewed import ReviewedTests

        fixture = ReviewedTests()
        fixture.setUp()
        fact = {"value": "借款", "check_id": "c", "anchor_quote": "约定借款"}
        context = ReviewServices(fixture.authority, fixture.settings.catalog, {"facts": {"f": fact}})
        check = {"check_id": "c", "anchors": [{"utf16": {"quote": "约定借款"}}],
                 "sources": [{"verdict": "SUPPORTED"}], "all_necessary_supported": True}
        run = {"checks": [check]}

        @skill_run
        def verify():
            verified_fact(context, run, "f")["anchors"].clear()
            self.assertEqual(verified_fact(context, run, "f")["value"], "借款")
            check["sources"][0]["verdict"] = "CONFLICT"
            self.assertEqual(verified_fact(context, run, "f")["status"], "CONFLICT")
            check["sources"][0]["verdict"] = "SUPPORTED"
            fact["value"] = "约定"
            self.assertEqual(verified_fact(context, run, "f")["value"], "约定")
            return [event.state for event in _execution.get().events]

        self.assertEqual(verify(), ["started", "completed", "reused", "started", "completed", "started", "completed"])

    def test_concurrent_consumers_share_one_result_and_retry_failures(self):
        from evidence_harness.runtime import plugins
        from evidence_harness.runtime.skill_runtime import invoke_skill

        entered, release = Event(), Event()
        calls = []

        def before(event):
            if event.action == "F3.field":
                calls.append(event.task_id)
                if len(calls) == 1:
                    entered.set()
                    self.assertTrue(release.wait(5))

        @skill_run
        def run():
            def calculate():
                return invoke_skill("F3", "field", "amount", "人民币10元")

            local = plugins.PluginRegistry()
            local.register(plugins.Plugin("check", before=before))
            with local.session(), ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(copy_context().run, calculate)
                self.assertTrue(entered.wait(5))
                second = pool.submit(copy_context().run, calculate)
                release.set()
                first.result(timeout=5)["value"] = "changed"
                self.assertEqual(second.result(timeout=5)["value"], "10")
            execution = _execution.get()
            self.assertEqual([event.state for event in execution.events], ["started", "completed", "reused"])
            self.assertEqual(len(set(calls)), 1)
            with self.assertRaisesRegex(HarnessError, "INVALID_SOURCE_CITATION"):
                invoke_skill("F9", "quote", "原文", {"spans": [{"start": 0, "end": 2, "quote": "伪造"}]})
            with self.assertRaisesRegex(HarnessError, "INVALID_SKILL_ARGUMENTS"):
                invoke_skill("F3", "field", "date")
            self.assertFalse(execution.pending)
            self.assertEqual(invoke_skill("F3", "field", "date", "2025-01-01")["value"], "2025-01-01")

        run()

    def test_cross_professional_conflict_and_directed_recheck(self):
        from evidence_harness.runtime.skill_runtime import invoke_skill

        checks = {"c1": {"issue_id": "i", "all_necessary_supported": True, "sources": []},
                  "c2": {"issue_id": "i", "all_necessary_supported": True, "sources": []}}
        report = {"issues": [{"issue_id": "i", "status": "COMPLETE", "reasons": [], "check_ids": ["c1", "c2"]}],
                  "calculations": [{"kind": "sale_balance", "target_check_id": "c1", "calculation_id": "sale",
                                    "status": "CONTRADICTED", "check_ids": ["c2"]}],
                  "statements": [{"check_id": key, "fragment_id": key, "anchor": {"quote": key}} for key in checks]}
        report["professional_conflicts"] = invoke_skill("S6", "reconcile", report, checks)
        conflict, = report["professional_conflicts"]
        self.assertEqual(conflict["skills"], ["S1", "S4"])
        self.assertEqual(report["issues"][0]["status"], "REVIEW_REQUIRED")
        task, = invoke_skill("F9", "recheck", {}, {"items": [], "case_review": report})
        self.assertEqual((task["check_id"], task["action"]), ("c1", "REVIEW_CONFLICT"))
        self.assertNotIn("c2", task["causes"])

    def test_deterministic_tasks_share_only_within_current_request(self):
        calculate = skill_handler("harness-recalculate-amount", "loss_share")

        @skill_run
        def run():
            first = calculate("分担金额")
            first.append({"unexpected": True})
            self.assertEqual(calculate("分担金额"), [])
            calculate("另一段")
            return _execution.get().events

        left, right = run(), run()
        self.assertEqual([e.state for e in left], ["started", "completed", "reused", "started", "completed"])
        self.assertEqual(left[0].task_id, left[2].task_id)
        self.assertNotEqual(left[0].task_id, right[0].task_id)
        self.assertIsNone(_execution.get())

    def test_professional_consumers_share_only_identical_verified_facts(self):
        from dataclasses import replace
        from evidence_harness.verification.review_services import ReviewServices
        from evidence_harness.verification.verified_facts import verified_fact
        from test_reviewed import ReviewedTests

        fixture = ReviewedTests()
        fixture.setUp()
        fact = {"value": "借款", "check_id": "c", "anchor_quote": "约定借款"}
        run = {"checks": [{"check_id": "c", "anchors": [{"utf16": {"quote": "约定借款"}}],
                           "sources": [{"verdict": "SUPPORTED"}], "all_necessary_supported": True}]}

        @skill_run
        def evaluate():
            for authority in (fixture.authority, fixture.authority,
                              replace(fixture.authority, snapshot=replace(fixture.ref, rule_version="rules-2"))):
                context = ReviewServices(authority, fixture.settings.catalog, {"facts": {"f": fact}})
                self.assertEqual(verified_fact(context, run, "f")["status"], "VERIFIED")
            return [event.state for event in _execution.get().events]

        self.assertEqual(evaluate(), ["started", "completed", "reused", "started", "completed"])

    def test_model_action_gate_checks_authorization_and_registry_before_dispatch(self):
        from types import SimpleNamespace
        from time import monotonic
        from evidence_harness.runtime.model_execution import RunContext

        settings = SimpleNamespace(timeout=10, allow_model_transfer=False)
        run = RunContext(SimpleNamespace(settings=settings, clock=monotonic, model=None, retrieval=None), None)
        with self.assertRaisesRegex(HarnessError, "MODEL_TRANSFER_NOT_ALLOWED"):
            run.model_call("assess", {})
        settings.allow_model_transfer = True
        with self.assertRaisesRegex(HarnessError, "INVALID_MODEL_TASK"):
            run.model_call("unregistered", {})

    def test_shared_dependency_runs_once_and_results_keep_input_order(self):
        barrier = Barrier(2)
        calls = []

        def read(value, inputs):
            calls.append(value)
            barrier.wait(timeout=2)
            return value

        graph = TaskGraph("run", {"read": read, "join": lambda value, inputs: value.join(inputs)})
        tasks = {"result": TaskSpec("join", "-", ("one", "two", "copy")),
                 "one": TaskSpec("read", "private-text"), "two": TaskSpec("read", "b"),
                 "copy": TaskSpec("read", "private-text")}
        result = graph.run(tasks)
        self.assertEqual(list(result), list(tasks))
        self.assertEqual(result["result"], "private-text-b-private-text")
        self.assertCountEqual(calls, ["private-text", "b"])
        self.assertEqual([event.sequence for event in graph.events], list(range(1, 7)))
        self.assertNotIn("private-text", repr(graph.events))
        with self.assertRaisesRegex(HarnessError, "ALREADY_STARTED"):
            graph.run(tasks)

    def test_invalid_plan_is_rejected_before_any_action(self):
        for spec, error in [(TaskSpec("shell", "x"), "UNREGISTERED_TASK"),
                            (TaskSpec("read", "x", ("missing",)), "INVALID_TASK_INPUT"),
                            (TaskSpec("read", "x", ("bad",)), "TASK_DEPENDENCY_CYCLE")]:
            graph = TaskGraph("run", {"read": lambda *_: self.fail("unexpected action")})
            with self.assertRaisesRegex(HarnessError, error):
                graph.run({"ok": TaskSpec("read", "a"), "bad": spec})
            self.assertFalse(graph.events)

    def test_cancel_deadline_and_failure_prevent_dependent_execution(self):
        for error in ("TASK_CANCELLED", "RUN_DEADLINE", "FAILED"):
            cancelled = Event()
            clock = [0]

            def execute(value, inputs):
                self.assertEqual(value, "first")
                if error == "TASK_CANCELLED":
                    cancelled.set()
                elif error == "RUN_DEADLINE":
                    clock[0] = 2
                else:
                    raise HarnessError(error)

            graph = TaskGraph("run", {"read": execute}, deadline=1, clock=lambda: clock[0], cancelled=cancelled)
            with self.assertRaisesRegex(HarnessError, error):
                graph.run({"first": TaskSpec("read", "first"), "last": TaskSpec("read", "last", ("first",))})
            self.assertEqual([event.state for event in graph.events], ["started", "failed"])

    def test_skill_rejects_unknown_action_and_invalid_signature(self):
        with self.assertRaisesRegex(HarnessError, "UNREGISTERED_SKILL_ACTION"):
            skill_handler("harness-recalculate-amount", "shell")
        with self.assertRaisesRegex(HarnessError, "INVALID_SKILL_ARGUMENTS"):
            skill_handler("harness-recalculate-amount", "loss_share")()
