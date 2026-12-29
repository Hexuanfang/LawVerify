from dataclasses import dataclass, field
from datetime import date

from evidence_harness.core.calculation_inputs import field_value
from evidence_harness.core.contracts import Document, Evidence, HarnessError, get_text, require


@dataclass(frozen=True)
class _SnapshotRef:
    case_id: str
    snapshot_id: str
    document_version: str
    parse_version: str
    rule_version: str


@dataclass(frozen=True)
class _Anchor:
    start: int
    end: int
    quote: str

    def codepoints(self, text):
        code = "INVALID_UTF16_ANCHOR"
        require(type(self.start) is int and type(self.end) is int and 0 <= self.start < self.end, code)
        try:
            data = text.encode("utf-16-le")
            require(self.end * 2 <= len(data), code)
            start = len(data[:self.start * 2].decode("utf-16-le"))
            end = len(data[:self.end * 2].decode("utf-16-le"))
        except UnicodeError:
            raise HarnessError(code) from None
        require(get_text(self.quote, code) == text[start:end], code)
        return {"start": start, "end": end, "unit": "unicode_codepoint", "quote": self.quote}

    def utf16(self):
        return {"start": self.start, "end": self.end, "unit": "utf16", "quote": self.quote}


@dataclass(frozen=True, order=True)
class _Period:
    first: date
    last: date

    def __post_init__(self):
        require(type(self.first) is date and type(self.last) is date and self.first <= self.last,
                "INVALID_PERIOD")

    def covers(self, periods):
        cursor = self.first.toordinal()
        last = self.last.toordinal()
        for period in sorted(periods):
            if period.last.toordinal() < cursor:
                continue
            if period.first.toordinal() > cursor:
                return False
            cursor = period.last.toordinal() + 1
            if cursor > last:
                return True
        return False

    def label(self):
        return [self.first.isoformat(), self.last.isoformat()]


@dataclass(frozen=True)
class _MaterialScope:
    document: Document
    kind: str
    subject: str = ""
    matter: str = ""
    account: str = ""
    channel: str = ""


@dataclass(frozen=True)
class _Requirement:
    requirement_id: str
    purpose: str
    kinds: tuple[str, ...]
    necessary: bool = True
    subject: str = ""
    matter: str = ""
    account: str = ""
    channel: str = ""
    document_id: str = ""
    document_version: str = ""
    evidence_id: str = ""
    period: _Period | None = None
    complete_period: bool = False
    evidence_fields: tuple[tuple[str, str], ...] = ()

    def validate(self):
        code = "INVALID_SOURCE_REQUIREMENT"
        get_text(self.requirement_id, code, 160)
        get_text(self.purpose, code, 500)
        require(bool(self.kinds) and type(self.necessary) is bool and type(self.complete_period) is bool, code)
        for kind in self.kinds:
            get_text(kind, code, 60)
        for key in ("subject", "matter", "account", "channel", "document_id", "document_version", "evidence_id"):
            value = getattr(self, key)
            if value != "":
                get_text(value, code, 500)
        require(not self.document_version or bool(self.document_id), code)
        require(not self.complete_period or bool(self.period and self.account and self.channel), code)
        for name, value in self.evidence_fields:
            get_text(name, code, 60)
            get_text(value, code, 500)

    def matches(self, scope):
        return scope.kind in self.kinds and self.same_scope(scope)

    def accepts(self, item, scope):
        return ((not self.evidence_id or item.evidence_id == self.evidence_id) and self.matches(scope)
                and all(field_value(item.text, name) == value for name, value in self.evidence_fields))

    def same_scope(self, scope):
        return all(
            not value or value == actual
            for value, actual in (
                (self.subject, scope.subject), (self.matter, scope.matter),
                (self.account, scope.account), (self.channel, scope.channel),
                (self.document_id, scope.document.document_id),
                (self.document_version, scope.document.document_version),
            )
        )


@dataclass(frozen=True)
class _Check:
    check_id: str
    statement: str
    anchors: tuple[_Anchor, ...]
    requirements: tuple[_Requirement, ...]


@dataclass(frozen=True)
class _ReviewedRequest:
    snapshot: _SnapshotRef
    checks: tuple[_Check, ...]
    initial_ids: tuple[str, ...]


@dataclass(frozen=True)
class _AuthorizedSnapshot:
    snapshot: _SnapshotRef
    text: str
    materials: dict[str, _MaterialScope]
    # 完整期间是经过核准的片段属性，不能从文件名或文件级日期范围推导。
    complete_periods: dict[tuple, _Period] = field(default_factory=dict)
    procedure_sources: dict[str, "_ProcedureSource"] = field(default_factory=dict)


@dataclass(frozen=True)
class _ProcedureSource:
    evidence: Evidence
    scope: _MaterialScope
