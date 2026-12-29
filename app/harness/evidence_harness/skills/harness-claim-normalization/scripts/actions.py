"""原文锚点对应的主张字段。"""
from .case_fields import _normalize_field as field
from .claim import statement_role as role


def normalize(plan, extracted, progress):
    from .normalize import normalize_candidates
    return normalize_candidates(plan, extracted, progress)


def claim(check):
    from .claim import canonical_claim
    return canonical_claim(check)


def fields(row):
    from .decomposition_normalization import fields_for
    return fields_for(row)


def identity(value):
    from unicodedata import normalize
    return "".join(normalize("NFKC", value).split())


def statement(value):
    from unicodedata import normalize
    return " ".join(normalize("NFC", value).split()).removesuffix("。").rstrip()


def roles(quotes):
    return {quote: role(quote) for quote in quotes}


ACTIONS = {"roles": roles, "role": role, "statement": statement, "identity": identity, "fields": fields, "field": field, "normalize": normalize, "claim": claim}
