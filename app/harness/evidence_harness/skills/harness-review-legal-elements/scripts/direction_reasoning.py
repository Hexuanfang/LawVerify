from decimal import Decimal

from evidence_harness.core.calculation_inputs import DECIMAL_TEXT
from evidence_harness.legal.citation_policy import known_anchor
from evidence_harness.legal.citations import parse_date
from evidence_harness.core.contracts import get_array, get_text, require
from evidence_harness.legal.legal_egress import identity_text
from .dependencies import check_dependencies
from evidence_harness.core.service_contracts import fields
from evidence_harness.runtime.skill_runtime import invoke_skill
from evidence_harness.verification.verified_facts import verified_fact


CODE = "INVALID_STRUCTURED_ARGUMENT"
DIMENSIONS = ("authenticity", "legality", "relevance", "probative_value")
REQUEST_KIND = {"first_instance": "CLAIM", "second_instance": "APPEAL", "final_award": "ARBITRATION"}
CONTRACT_ELEMENTS = {
    "sale_price": {
        "agreement": ("买卖关系", {"买卖合同", "订单", "对账单"}),
        "delivery": ("同一合同标的交付", {"交付凭证", "签收单", "送货单", "验收单"}),
        "payment_due": ("付款条件与到期", {"买卖合同", "对账单", "付款通知"}),
        "settlement": ("货款结算与已付范围", {"对账单", "银行回单", "付款流水", "货款分配流水"}),
    },
    "loan_repayment": {
        "agreement": ("借款关系", {"借款合同", "借据"}),
        "disbursement": ("实际放款", {"放款及还款流水", "放款凭证", "银行回单"}),
        "repayment_due": ("还款义务到期", {"借款合同", "催收通知", "到期通知", "补充协议"}),
        "principal_balance": ("本金变动及余额", {"放款及还款流水", "还款凭证", "对账单"}),
    },
}


def texts(value, limit=30):
    result = [get_text(item, CODE, 160) for item in get_array(value, CODE, limit)]
    require(len(result) == len(set(result)), CODE)
    return result


def anchor(context, value):
    quote = known_anchor(context.authority, value)
    offset = context.authority.text.index(quote)
    return {"start": offset, "end": offset + len(quote), "quote": quote, "unit": "unicode_codepoint"}


def support_for(run, facts):
    ids = {fact.get("check_id") for fact in facts.values() if fact["status"] == "VERIFIED"}
    checks = {row["check_id"]: row for row in run["checks"] if row["check_id"] in ids}
    return invoke_skill("F5", "support", checks, list(checks), include_opposition=True)


def check_element(context, value, run, rule_ready):
    row = fields(value, CODE, ("id", "name", "burden", "standard", "facts"),
                 ("review", "analysis_anchor", "kind", "intermediate_facts"))
    identifier = get_text(row["id"], CODE, 160)
    kind = get_text(row.get("kind", "ELEMENT"), CODE, 32)
    require(kind in {"ELEMENT", "CAUSAL", "STATUTORY_VALUE"}, CODE)
    fact_ids = texts(row["facts"])
    require(bool(fact_ids), CODE)
    intermediate = texts(row.get("intermediate_facts", []))
    facts = {key: verified_fact(context, run, key) for key in dict.fromkeys([*fact_ids, *intermediate])}
    refs = support_for(run, facts)
    supporting = {ref["evidence_id"] for ref in refs if ref["relation"] == "SUPPORT"}
    missing = [key for key, fact in facts.items() if fact["status"] != "VERIFIED"]
    problems = []
    if not rule_ready:
        problems.append("RULE_PREREQUISITE_REQUIRED")
    if missing:
        problems.append("ELEMENT_FACTS_REQUIRED")
    if kind == "CAUSAL" and (not intermediate or any(key in missing for key in intermediate)):
        problems.append("CAUSAL_PREMISE_REQUIRED")
    analysis = anchor(context, row["analysis_anchor"]) if "analysis_anchor" in row else None
    if analysis is None:
        problems.append("SUBSUMPTION_REASON_REQUIRED")
    assessment = None
    if "review" in row:
        reviewed = fields(row["review"], CODE, ("evidence_ids", "standard_met", *DIMENSIONS))
        selected = texts(reviewed["evidence_ids"])
        require(type(reviewed["standard_met"]) is bool, CODE)
        for key in DIMENSIONS:
            require(get_text(reviewed[key], CODE, 32) in {"CONFIRMED", "DISPUTED", "UNVERIFIED"}, CODE)
        reviewed_ids = set(selected)
        facts_covered = all(any(ref["relation"] == "SUPPORT" and ref["evidence_id"] in reviewed_ids
                               for ref in support_for(run, {key: fact})) for key, fact in facts.items())
        if selected and reviewed_ids <= supporting and facts_covered:
            assessment = reviewed
    if not assessment or not assessment["standard_met"] or any(assessment[key] != "CONFIRMED" for key in DIMENSIONS):
        problems.append("EVIDENCE_STANDARD_NOT_ESTABLISHED")
    return {"element_id": identifier, "name": get_text(row["name"], CODE, 500),
            "burden": get_text(row["burden"], CODE, 160), "standard": get_text(row["standard"], CODE, 500),
            "kind": kind, "facts": facts, "evidence": refs, "reviewed_evidence": assessment,
            "analysis": analysis, "missing_facts": missing, "reasons": problems,
            "status": "REVIEW_REQUIRED" if problems else "ELEMENT_ESTABLISHED"}


def check_cross_facts(context, values, run):
    issues = []
    for row in get_array(values, CODE, 30):
        entry = fields(row, CODE, ("left", "right", "test"))
        left, right = (verified_fact(context, run, get_text(entry[key], CODE, 160)) for key in ("left", "right"))
        test = get_text(entry["test"], CODE, 32)
        require(test in {"SAME_IDENTITY", "MUTUALLY_EXCLUSIVE"}, CODE)
        if {left["status"], right["status"]} != {"VERIFIED"}:
            reason = "COMPARISON_FACT_REQUIRED"
        elif test == "MUTUALLY_EXCLUSIVE":
            reason = "CONTRADICTORY_PREMISES"
        elif left["value"] != right["value"]:
            reason = "IDENTITY_MISMATCH"
        else:
            continue
        issues.append({"reason": reason, "facts": [left, right]})
    return issues


def check_responses(context, values, run):
    rows = []
    for row in get_array(values, CODE, 30):
        entry = fields(row, CODE, ("id", "kind", "anchor"), ("response_anchor", "facts"))
        kind = get_text(entry["kind"], CODE, 24)
        require(kind in {"DEFENSE", "REJOINDER", "EXCEPTION"}, CODE)
        facts = {key: verified_fact(context, run, key) for key in texts(entry.get("facts", []))}
        reasons = []
        response = anchor(context, entry["response_anchor"]) if "response_anchor" in entry else None
        if response is None:
            reasons.append("RESPONSE_REQUIRED")
        if any(fact["status"] != "VERIFIED" for fact in facts.values()):
            reasons.append("RESPONSE_FACT_REQUIRED")
        rows.append({"id": get_text(entry["id"], CODE, 160), "kind": kind,
                     "anchor": anchor(context, entry["anchor"]), "response": response, "facts": facts, "reasons": reasons})
    return rows


def reviewed_scope(context, raw, *, request):
    required = ("anchor", "subjects", "effect", "kind") if request else ("anchor", "subjects", "effect")
    row = fields(raw, CODE, required, ("amount", "currency", "first", "last"))
    bound = anchor(context, row["anchor"])
    subjects = texts(row["subjects"])
    require(subjects and all(subject in bound["quote"] for subject in subjects), CODE)
    require(get_text(row["effect"], CODE, 160) in bound["quote"], CODE)
    if "amount" in row:
        amount = get_text(row["amount"], CODE, 32)
        currency = get_text(row.get("currency"), CODE, 3)
        require(DECIMAL_TEXT.fullmatch(amount) is not None and amount in bound["quote"], CODE)
        require(len(currency) == 3 and currency.isascii() and currency.isupper(), CODE)
    if "first" in row or "last" in row:
        first, last = (parse_date(row.get(key), CODE) for key in ("first", "last"))
        require(first <= last and all(row[key] in bound["quote"] for key in ("first", "last")), CODE)
    return row | {"anchor": bound}


def check_conclusion(context, argument, procedure):
    request = reviewed_scope(context, argument["request"], request=True) if "request" in argument else None
    conclusion = reviewed_scope(context, argument["conclusion"], request=False) if "conclusion" in argument else None
    issues = []
    if request is None or request["kind"] != REQUEST_KIND.get(procedure["stage"]):
        issues.append("REQUEST_SCOPE_REQUIRED")
    if conclusion is None:
        issues.append("CONCLUSION_REQUIRED")
    if not issues:
        if set(conclusion["subjects"]) - set(request["subjects"]):
            issues.append("SUBJECT_OUTSIDE_REQUEST")
        if conclusion["effect"] != request["effect"]:
            issues.append("EFFECT_OUTSIDE_REQUEST")
        if conclusion["effect"] not in texts(argument["allowed_effects"], 15):
            issues.append("EFFECT_OUTSIDE_REVIEWED_RULE")
        if "amount" in conclusion:
            if "amount" not in request or conclusion["currency"] != request["currency"]:
                issues.append("AMOUNT_SCOPE_REQUIRED")
            elif Decimal(conclusion["amount"]) > Decimal(request["amount"]):
                issues.append("AMOUNT_OUTSIDE_REQUEST")
        if "first" in conclusion:
            if "first" not in request:
                issues.append("PERIOD_SCOPE_REQUIRED")
            elif conclusion["first"] < request["first"] or conclusion["last"] > request["last"]:
                issues.append("PERIOD_OUTSIDE_REQUEST")
    return {"request": request, "conclusion": conclusion, "reasons": issues}


def contract_elements(context, argument, elements, boundaries):
    if "contract_kind" not in argument:
        return elements
    kind = get_text(argument["contract_kind"], CODE, 40)
    require(kind in CONTRACT_ELEMENTS, CODE)
    matter = identity_text(get_text(argument["contract_matter"], CODE, 160)) if "contract_matter" in argument else ""
    required = CONTRACT_ELEMENTS[kind].copy()
    request = boundaries["request"]
    if kind == "loan_repayment" and request and "利息" in request["anchor"]["quote"]:
        required["interest_basis"] = ("利息约定及计息范围", {"借款合同", "补充协议", "结算协议"})
    by_id = {element["element_id"]: element for element in elements}
    for key, (name, kinds) in required.items():
        if key not in by_id:
            elements.append({"element_id": key, "name": name, "burden": None, "standard": None, "kind": "ELEMENT",
                             "facts": {}, "evidence": [], "reviewed_evidence": None, "analysis": None,
                             "missing_facts": [], "reasons": ["CONTRACT_ELEMENT_REQUIRED"], "status": "REVIEW_REQUIRED"})
            continue
        element = by_id[key]
        if not matter:
            element["reasons"].append("CONTRACT_SCOPE_REQUIRED")
            element["status"] = "REVIEW_REQUIRED"
            continue
        checked = set((element["reviewed_evidence"] or {}).get("evidence_ids", ()))
        scoped = any(ref["relation"] == "SUPPORT" and ref["evidence_id"] in checked
                     and context.authority.materials[ref["document_id"]].kind in kinds
                     and identity_text(context.authority.materials[ref["document_id"]].matter) == matter
                     for ref in element["evidence"])
        if not scoped:
            element["reasons"].append("CONTRACT_ELEMENT_SOURCE_REQUIRED")
            element["status"] = "REVIEW_REQUIRED"
    return elements


def analyze_argument(context, argument_id, run, applicable, procedure):
    raw = (context.profile_section("structured_arguments") or {}).get(argument_id)
    if raw is None:
        return {"argument_id": argument_id, "status": "REVIEW_REQUIRED", "reasons": ["ARGUMENT_NOT_CONFIGURED"]}
    argument = fields(raw, CODE, ("approved", "snapshot_rule_version", "rule_id", "elements", "premises", "allowed_effects"),
                      ("request", "conclusion", "responses", "comparisons", "contract_kind", "contract_matter"))
    if argument["approved"] is not True or argument["snapshot_rule_version"] != context.authority.snapshot.rule_version:
        return {"argument_id": argument_id, "status": "REVIEW_REQUIRED", "reasons": ["ARGUMENT_NOT_APPROVED"]}
    rule_id = get_text(argument["rule_id"], CODE, 160)
    rule_ready = any(row["rule_id"] == rule_id and row["status"] == "REVIEWED_RULE_MATCH" for row in applicable)
    elements = [check_element(context, item, run, rule_ready) for item in get_array(argument["elements"], CODE, 25)]
    require(bool(elements) and len({item["element_id"] for item in elements}) == len(elements), CODE)
    dependency = check_dependencies(context, argument_id, argument["premises"], run)
    logical = [*dependency["issues"], *check_cross_facts(context, argument.get("comparisons", []), run)]
    if not argument["premises"]:
        logical.append({"reason": "PREMISES_REQUIRED"})
    responses = check_responses(context, argument.get("responses", []), run)
    boundaries = check_conclusion(context, argument, procedure)
    elements = contract_elements(context, argument, elements, boundaries)
    reasons = list(dict.fromkeys([reason for entry in [*elements, *responses] for reason in entry["reasons"]]
                                 + [entry["reason"] for entry in logical] + boundaries["reasons"]))
    return {"argument_id": argument_id, "rule_id": rule_id, "rule_confirmed": rule_ready,
            "status": "REVIEW_REQUIRED" if reasons else "COMPLETE",
            "elements": elements, "reasoning_gaps": logical, "responses": responses, "boundaries": boundaries,
            "reasons": reasons,
            **({"review_instruction": "按列出的要件、证据和原文锚点人工复核，补足对应论证后再确认结论。"} if reasons else {})}
