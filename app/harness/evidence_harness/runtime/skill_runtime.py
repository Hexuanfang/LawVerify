from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date
from hashlib import sha256
from time import monotonic
from uuid import uuid4
from functools import cache, partial, wraps
from inspect import signature
from importlib import import_module, resources
from importlib.util import find_spec
import json
from pathlib import Path
import re
from concurrent.futures import Future
from threading import Lock, get_ident
from types import FunctionType, MappingProxyType

from ..core.contracts import HarnessError, require
from .plugins import Plugin, invoke, plugin_scope, registry
from .tasks import RuntimeEvent


_HARNESS_PACKAGE = __package__.rsplit(".", 1)[0]
_execution = ContextVar("skill_execution", default=None)
_observer = ContextVar("skill_observer", default=None)


def observe_skills(observer, handler, *args, **kwargs):
    """由受信服务绑定本次请求的审计回调，避免线程池复用上一次请求的状态。"""
    token = _observer.set(observer)
    try:
        return handler(*args, **kwargs)
    finally:
        _observer.reset(token)


class SkillExecution:
    """一个核验请求内的专业任务。副作用、模型和法源调用只能通过各自的授权路径执行。"""

    def __init__(self):
        self.run_id = uuid4().hex
        self.events = []
        self.lock = Lock()
        self.results = {}
        self.pending = {}
        self.contexts = {}
        self.observer = _observer.get()

    def _input(self, value):
        if is_dataclass(value):
            return asdict(value)
        from ..verification.review_services import ReviewServices

        if isinstance(value, ReviewServices):
            # 保持对象身份有效，并区分同一快照内的不同争点配置与授权目录。
            self.contexts[id(value)] = value
            return {"context": id(value), "snapshot": asdict(value.authority.snapshot), "profile": value.profile}
        raise TypeError

    def dependency(self, name, inputs, compute, *, reusable=True):
        key = None
        if reusable:
            try:
                data = json.dumps([self.run_id, name, inputs], sort_keys=True, ensure_ascii=True,
                                  allow_nan=False, default=self._input)
                key = sha256(data.encode("ascii")).hexdigest()
            except (TypeError, ValueError, RecursionError):
                pass
        task_id = key or uuid4().hex

        def emit(state):
            with self.lock:
                event = RuntimeEvent(len(self.events) + 1, self.run_id, task_id, name, state, monotonic())
                self.events.append(event)
                if self.observer:
                    self.observer(event)

        # 只合并同一请求内版本和输入完全相同的确定性动作。等待者不占用调度锁。
        owner = False
        shared = None
        if key:
            with self.lock:
                shared = self.results.get(key)
                if shared is None and key in self.pending:
                    thread, shared = self.pending[key]
                    require(thread != get_ident(), "RECURSIVE_SKILL_DEPENDENCY")
                elif shared is None and len(self.results) + len(self.pending) < 128:
                    shared = Future()
                    self.pending[key] = (get_ident(), shared)
                    owner = True
        if shared is not None and not owner:
            try:
                result = invoke(name, task_id, lambda: deepcopy(shared.result()))
            except BaseException:
                emit("failed")
                raise
            emit("reused")
            return result
        try:
            emit("started")
            result = invoke(name, task_id, compute)
            if owner:
                stored = deepcopy(result)
                result = deepcopy(stored)
            emit("completed")
        except BaseException as error:
            if owner:
                with self.lock:
                    self.pending.pop(key)
                shared.set_exception(error)
            emit("not_sent" if isinstance(error, HarnessError) and getattr(error, "before_send", False) else "failed")
            raise
        if owner:
            with self.lock:
                self.pending.pop(key)
                self.results[key] = shared
            shared.set_result(stored)
        return result

    def invoke(self, skill_id, action, spec, handler, args, kwargs):
        return self.dependency(f"{skill_id}.{action}", (spec.version, args, kwargs),
                               lambda: spec.invoke(handler, args, kwargs), reusable=spec.reusable)


def skill_run(handler):
    """同一请求的嵌套 Skill 共用任务结果，终止后立即解除绑定。"""
    @wraps(handler)
    def run(*args, **kwargs):
        if _execution.get() is not None:
            with plugin_scope():
                return handler(*args, **kwargs)
        token = _execution.set(SkillExecution())
        try:
            with plugin_scope():
                return handler(*args, **kwargs)
        finally:
            _execution.reset(token)
    return run


_FOUNDATIONS = {
    "F1": ("harness-source-projection", "source_role", (bool,)),
    "F2": ("harness-document-coverage", "coverage", (dict,)),
    "F3": ("harness-claim-normalization", "field", (dict, type(None))),
    "F4": ("harness-event-identification", "events", (tuple,)),
    "F5": ("harness-evidence-retrieval", "supplement", (tuple,)),
    "F6": ("harness-deterministic-proof", "verified_fact", (dict,)),
    "F7": ("harness-semantic-assessment", "evaluate", (dict,)),
    "F8": ("harness-legal-resolution", "resolve", (tuple,)),
    "F9": ("harness-independent-audit", "audit", (dict,)),
}

# 内置脚本导出动作；目标函数仍须与 Harness 的白名单一致。
_BUILTINS = {
    "harness-verify-evidence": ("S1", {
        "statements": ("case_statements", "collect_statements"),
        "facts": ("case_statements", "case_facts"),
        "single": ("facts", "_Run.evaluate"),
        "batch": ("batch_evidence", "verify_batch_evidence"),
        "reviewed": ("reviewed", "_ReviewedRun.execute_validated"),
    }),
    "harness-verify-document-consistency": ("S2", {
        "first_instance": ("first_instance", "review_first_instance"),
        "appeal": ("appeal_comparison", "review_appeal"),
        "arbitration": ("arbitration_review", "review_arbitration"),
    }),
    "harness-recalculate-deadline": ("S3", {
        "calculate": ("case_inputs", "calculate"),
        "appeal": ("appeal_deadline", "appeal_deadline_check"),
        "arbitration": ("arbitration_deadline", "calculate_period"),
        "objection": ("arbitration_deadline", "objection_timing"),
    }),
    "harness-recalculate-amount": ("S4", {
        "calculate": ("case_inputs", "calculate"),
        "loan": ("loan_interest", "loan_interest_check"),
        "sale": ("sale_balance", "sale_balance_check"),
        "loss_share": ("loss_share", "loss_share_checks"),
    }),
    "harness-verify-statute-citation": ("S5", {
        "references": ("planning", "statute_references"),
        "plan": ("planning", "plan_statute"),
        "citation": ("statute", "statute_review"),
        "applicability": ("applicability", "apply_rule"),
    }),
    "harness-review-legal-elements": ("S6", {
        "reconcile": ("conflicts", "reconcile"),
        "issues": ("case_issues", "issue_results"),
        "conflicts": ("conflicts", "shared_conflicts"),
        "reasoning": ("direction_reasoning", "analyze_argument"),
    }),
    "harness-verify-case-citation": ("S7", {
        "references": ("planning", "case_references"),
        "plan": ("planning", "plan_case"),
        "citation": ("case_citation", "case_citation_review"),
        "candidates": ("case_citation", "review_case_candidates"),
    }),
    "harness-compare-related-cases": ("S8", {
        "comparison": ("direction_cases", "search_issue_cases"),
    }),
}
_EXTRA_ACTIONS = {
    "F1": {"line": (bool,), "field": (dict, type(None)), "project": (dict,)},
    "F2": {"substance": (str,), "sections": (list,), "structure": (dict,)},
    "F3": {"roles": (dict,), "role": (str,), "statement": (str,), "identity": (str,), "fields": (list,), "normalize": (dict,), "claim": (dict,)},
    "F4": {"transactions": (list,), "prerequisites": (list,), "affected": (list,)},
    "F5": {"support": (list,), "candidates": (dict,), "retrieve": (dict,), "transactions": (dict,)},
    "F6": {"scope": (dict,), "prove": (dict,), "payment": (dict, type(None)), "amount": (dict,)},
    "F7": {"focus": (list,), "prepare": (dict,)},
    "F8": {"date": (date,), "source": (dict, type(None)), "lookup": (tuple,)},
    "F9": {"targets": (tuple,), "recheck": (list,), "release": (type(None),), "checks": (tuple,), "quote": (dict,), "ledger": (dict,), "claims": (dict,), "verify": (tuple, type(None))},
}
for _id, (_name, _action, _) in _FOUNDATIONS.items():
    _actions = (_action, *_EXTRA_ACTIONS.get(_id, {}))
    _BUILTINS[_name] = (_id, {action: ("actions", action) for action in _actions})
for _name, (_id, _bindings) in _BUILTINS.items():
    registry.register(Plugin(_name, actions=tuple(f"{_id}.{action}" for action in _bindings)))


@dataclass(frozen=True)
class ActionSpec:
    parameters: object
    result_types: tuple[type, ...]
    resource: str
    version: str
    reusable: bool

    def invoke(self, handler, args, kwargs):
        try:
            self.parameters.bind(*args, **kwargs)
        except TypeError as error:
            raise HarnessError("INVALID_SKILL_ARGUMENTS") from error
        result = handler(*args, **kwargs)
        require(isinstance(result, self.result_types), "INVALID_SKILL_RESULT")
        return result


def action_spec(skill_id, action, handler, version):
    if skill_id in _FOUNDATIONS:
        resource = {"F5": "evidence", "F7": "model", "F8": "legal"}.get(skill_id, "local")
        extra = _EXTRA_ACTIONS.get(skill_id, {}).get(action)
        reusable = {"F1": {"source_role", "field", "line"},
                    "F2": {"sections", "substance"},
                    "F3": {"field", "identity", "statement", "claim", "role", "roles"},
                    "F4": {"events", "prerequisites", "transactions"},
                    "F5": {"support"}, "F6": {"verified_fact"}, "F8": {"date", "lookup", "source"}}
        return ActionSpec(signature(handler), extra or _FOUNDATIONS[skill_id][2], resource, version,
                          action in reusable.get(skill_id, ()))
    resource = {"S1": "evidence", "S5": "legal", "S7": "legal", "S8": "legal"}.get(skill_id, "local")
    results = (dict,)
    if (skill_id, action) in {("S1", "batch"), ("S6", "conflicts")}:
        results = (type(None),)
    elif (skill_id, action) in {("S4", "loss_share"), ("S6", "issues"), ("S6", "reconcile")}:
        results = (list,)
    elif action == "references" and skill_id in {"S5", "S7"}:
        results = (list,)
    elif (skill_id, action) == ("S1", "statements"):
        results = (tuple,)
    elif action == "plan" and skill_id in {"S5", "S7"}:
        results = (dict, partial, FunctionType)
    elif skill_id in {"S3", "S4"}:
        results = (dict, type(None))
    return ActionSpec(signature(handler), results, resource, version, skill_id in {"S3", "S4"} and action != "calculate")


@dataclass(frozen=True)
class Skill:
    name: str
    skill_id: str
    description: str
    instructions: str
    handlers: MappingProxyType
    actions: MappingProxyType
    version: str

    def handler(self, action):
        return self.handlers[action]


def read_actions(name, script):
    if not script.is_file():
        script = script.with_suffix(".pyc")
    if not script.is_file():
        raise FileNotFoundError("missing skill action entry")
    module_name = f"{_HARNESS_PACKAGE}.skills.{name}.scripts.actions"
    spec = find_spec(module_name)
    if spec is None or spec.origin is None or Path(spec.origin).resolve() != Path(script).resolve():
        raise ValueError("skill action entry is outside the installed package")
    return import_module(module_name).ACTIONS


def read_skill(name, root):
    try:
        skill_id, bindings = _BUILTINS[name]
        document = (root / "SKILL.md").read_text(encoding="utf-8")
        # 内置包使用 YAML 兼容的双引号标量，读取时无需通用 YAML 依赖。
        fields = re.fullmatch(r"---\nname: (\"[^\n]+\")\ndescription: (\"[^\n]+\")\n---\n(.+)", document, re.DOTALL)
        if fields is None:
            raise ValueError("invalid frontmatter")
        declared_name = json.loads(fields[1])
        description = json.loads(fields[2])
        body = fields[3].strip()
        if declared_name != name or not description.strip() or len(description) > 1024 or not body:
            raise ValueError("invalid skill metadata")
        handlers = read_actions(name, root.joinpath("scripts", "actions.py"))
        if not isinstance(handlers, dict) or handlers.keys() != bindings.keys():
            raise ValueError("invalid skill action names")
        for action, (module, target) in bindings.items():
            expected = import_module(f".skills.{name}.scripts.{module}", _HARNESS_PACKAGE)
            for part in target.split("."):
                expected = getattr(expected, part)
            if not callable(expected) or handlers[action] is not expected:
                raise ValueError("invalid skill handler")
        # 版本身份覆盖声明及实际受信脚本，源码与随包字节码分别计算。
        version = sha256(document.encode("utf-8"))
        for path in sorted(root.joinpath("scripts").iterdir(), key=lambda entry: entry.name):
            if path.name.endswith((".py", ".pyc")) and path.is_file():
                version.update(path.name.encode("utf-8"))
                version.update(sha256(path.read_bytes()).digest())
        actions = {action: action_spec(skill_id, action, handler, version.hexdigest()) for action, handler in handlers.items()}
        return Skill(name, skill_id, description, body, MappingProxyType(dict(handlers)), MappingProxyType(actions),
                     version.hexdigest())
    except (OSError, KeyError, TypeError, ValueError, ImportError, AttributeError) as error:
        raise HarnessError("INVALID_BUILTIN_SKILL") from error


@cache
def load_skill(name):
    return read_skill(name, resources.files(_HARNESS_PACKAGE).joinpath("skills", name))


def preload_skills():
    return tuple(load_skill(name) for name, (key, _) in _BUILTINS.items() if key.startswith("S"))


def preload_foundations():
    return tuple(load_skill(name) for name, _, _ in _FOUNDATIONS.values())


_SKILL_NAMES = {key: name for name, (key, _) in _BUILTINS.items()}


def invoke_skill(skill_id, action, *args, dependency=None, **kwargs):
    """基础与专业动作使用同一注册校验、权限、钩子和执行上下文。"""
    name = _SKILL_NAMES.get(skill_id, skill_id)
    return skill_handler(name, action, dependency=dependency)(*args, **kwargs)


def foundation(skill_id, *args, dependency=None, action=None, **kwargs):
    _, default, _ = _FOUNDATIONS[skill_id]
    return invoke_skill(skill_id, action or default, *args, dependency=dependency, **kwargs)


def skill_handler(name, action, *, dependency=None):
    skill = load_skill(name)
    require(isinstance(action, str) and action in skill.actions
            and registry.actions.get(f"{skill.skill_id}.{action}") == name, "UNREGISTERED_SKILL_ACTION")
    spec = skill.actions[action]
    handler = skill.handler(action)

    @wraps(handler)
    def dispatch(*args, **kwargs):
        execution = _execution.get()
        if execution is not None:
            if dependency is not None:
                return execution.dependency(f"{skill.skill_id}.{action}", (spec.version, dependency),
                                            lambda: spec.invoke(handler, args, kwargs), reusable=spec.reusable)
            return execution.invoke(skill.skill_id, action, spec, handler, args, kwargs)
        return invoke(f"{skill.skill_id}.{action}", None, lambda: spec.invoke(handler, args, kwargs))

    return dispatch
