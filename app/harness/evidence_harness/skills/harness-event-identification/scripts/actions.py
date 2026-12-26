"""事件识别与冲突核查。"""


def events(context, checks, facts, evidence, statements):
    from .events import _review_events
    return _review_events(context, checks, facts, evidence, statements)


def affected(fragment, claims, added, authority):
    from .evidence_scope import affected_claims
    return affected_claims(fragment, claims, added, authority)


def prerequisites(events):
    return sorted({key for event in events if event["status"] != "VERIFIED" for key in event["check_ids"]})


def transactions(lines, invalid_row, duplicate):
    """结构化流水以当前台账的交易号为身份。重复或缺失身份时拒绝整组。"""
    from ....core.contracts import require

    rows, seen = [], set()
    for line in lines:
        if not line.strip():
            continue
        columns = [column.strip() for column in line.split("|")]
        require(len(columns) == 4, invalid_row)
        require(columns[0] and columns[0] not in seen, duplicate)
        seen.add(columns[0])
        rows.append(columns)
    return rows


ACTIONS = {"transactions": transactions, "prerequisites": prerequisites, "affected": affected, "events": events}
