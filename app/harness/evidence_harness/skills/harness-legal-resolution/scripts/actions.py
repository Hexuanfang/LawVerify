"""权威法源解析。"""


def resolve(review, operation, args, remaining, *, issue_id=None):
    from .resolution import _resolve_source
    return _resolve_source(review, operation, args, remaining, issue_id=issue_id)


def lookup(profile, key):
    from .citations import _lookup
    return _lookup(profile, key)


def source(record):
    from .citations import _approved_source
    return _approved_source(record)


def date(value, code):
    from .citations import _parse_date
    return _parse_date(value, code)


ACTIONS = {"date": date, "source": source, "lookup": lookup, "resolve": resolve}
