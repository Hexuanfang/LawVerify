from dataclasses import dataclass
from functools import cache
from importlib import import_module, resources
from importlib.util import find_spec
import json
from pathlib import Path
import re
from types import MappingProxyType

from evidence_harness.core.contracts import HarnessError


_HARNESS_PACKAGE = "evidence_harness"


# 内置脚本导出动作；目标函数仍须与 Harness 的白名单一致。
_BUILTINS = {
    "harness-verify-evidence": ("S1", {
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
        "appeal": ("appeal_deadline", "appeal_deadline_check"),
        "arbitration": ("arbitration_deadline", "calculate_period"),
        "objection": ("arbitration_deadline", "objection_timing"),
    }),
    "harness-recalculate-amount": ("S4", {
        "loan": ("loan_interest", "loan_interest_check"),
        "sale": ("sale_balance", "sale_balance_check"),
        "loss_share": ("loss_share", "loss_share_checks"),
    }),
    "harness-verify-statute-citation": ("S5", {
        "citation": ("statute", "statute_review"),
        "applicability": ("applicability", "apply_rule"),
    }),
    "harness-review-legal-elements": ("S6", {
        "reasoning": ("direction_reasoning", "analyze_argument"),
    }),
    "harness-verify-case-citation": ("S7", {
        "citation": ("case_citation", "case_citation_review"),
        "candidates": ("case_citation", "review_case_candidates"),
    }),
    "harness-compare-related-cases": ("S8", {
        "comparison": ("direction_cases", "search_issue_cases"),
    }),
}


@dataclass(frozen=True)
class Skill:
    name: str
    skill_id: str
    description: str
    instructions: str
    handlers: MappingProxyType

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
        return Skill(name, skill_id, description, body, MappingProxyType(dict(handlers)))
    except (OSError, KeyError, TypeError, ValueError, ImportError, AttributeError) as error:
        raise HarnessError("INVALID_BUILTIN_SKILL") from error


@cache
def load_skill(name):
    return read_skill(name, resources.files(_HARNESS_PACKAGE).joinpath("skills", name))


def preload_skills():
    return tuple(load_skill(name) for name in _BUILTINS)


def skill_handler(name, action):
    return load_skill(name).handler(action)
