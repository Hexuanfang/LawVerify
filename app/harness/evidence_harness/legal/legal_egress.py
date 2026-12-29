from dataclasses import dataclass

from evidence_harness.core.contracts import get_array, get_text, require
from evidence_harness.core.service_contracts import fields


def identity_text(value):
    from ..runtime.skill_runtime import invoke_skill
    return invoke_skill("F3", "identity", value)


@dataclass(frozen=True)
class LegalEgress:
    statutes: bool
    guiding_cases: bool
    external_case_numbers: frozenset[str]
    issue_case_search: frozenset[str] = frozenset()

    @classmethod
    def load(cls, profile):
        code = "INVALID_LEGAL_EGRESS_PROFILE"
        values = fields(profile if profile is not None else {}, code, (),
                        ("statutes", "guiding_cases", "external_case_numbers", "issue_case_search"))
        statutes = values.get("statutes", False)
        guiding_cases = values.get("guiding_cases", False)
        require(type(statutes) is bool and type(guiding_cases) is bool, code)
        numbers = frozenset(identity_text(get_text(number, code, 160))
                            for number in get_array(values.get("external_case_numbers", []), code, 500))
        issues = frozenset(get_text(issue, code, 160)
                           for issue in get_array(values.get("issue_case_search", []), code, 500))
        return cls(statutes, guiding_cases, numbers, issues)
