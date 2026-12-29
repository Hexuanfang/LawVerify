from importlib import import_module
import re
from dataclasses import replace
from threading import Lock
from unicodedata import normalize

from ....core.contracts import HarnessError, TOP_K, require
from ....runtime.tasks import TaskGraph, TaskSpec

_fields = import_module("...harness-source-projection.scripts.text_fields", __package__)
DATE, QUANTITY, compact_numbers = _fields.DATE, _fields.QUANTITY, _fields.compact_numbers
FACT_TERMS = import_module("...harness-event-identification.scripts.event_terms", __package__).FACT_TERMS
_events = import_module("...harness-event-identification.scripts.payment_events", __package__)
payment_in, sentence_text = _events.payment_in, _events.sentence_text


MAX_ROUNDS = 3
MAX_REQUEST_QUERIES = 30
STOP_ERRORS = {"HTTP_401", "HTTP_403", "INDEX_PROVENANCE_MISMATCH", "INDEX_PROVENANCE_REQUIRED",
               "UNVERIFIED_INDEX_PROVENANCE", "SEARCH_CASE_SCOPE_MISMATCH",
               "UNAUTHORIZED_SEARCH_RESULT", "SEARCH_DOCUMENT_VERSION_MISMATCH", "QUERY_LIMIT",
               "RUN_DEADLINE", "CALL_DEADLINE", "EVIDENCE_LIMIT"}
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9])[A-Z0-9]{1,16}(?:-[A-Z0-9]{1,16}){1,3}(?![A-Za-z0-9])")
AMOUNT = re.compile(r"\d+(?:\.\d{1,2})?元")
SHARING = re.compile(r"五五(?:比例)?|各(?:承担|分担)?一半|一人一半")
TRADE = re.compile(r"持仓|股票|证券|盈利|亏损|盈亏|买入|卖出|分担|选股")


def queries_for(quote, first, index, *, terms=()):
    if index == 0:
        return (first,)
    normalized = normalize("NFKC", quote)
    payment = payment_in(sentence_text(quote))
    if payment is not None:
        day = f"{payment.day.year}年{payment.day.month}月{payment.day.day}日"
        amount = f"{payment.amount}元"
        if index == 1:
            return (f"{payment.device} {amount}", f"{day} {amount} {payment.payee}")
        return (f"{payment.device} {payment.payer} {payment.payee} {payment.purpose}",)
    identifiers = tuple(dict.fromkeys(piece for piece in IDENTIFIER.findall(normalized)
                                     if any(char.isalpha() for char in piece)))
    fields = tuple(dict.fromkeys(value.strip() for value in terms if value.strip() and len(value.strip()) <= 120))
    if not identifiers and not fields:
        # 长段原文可能同时包含事件叙述与账表数值；用原文中明确的数值及事项再查一次。
        text = compact_numbers(quote)
        dates = tuple(dict.fromkeys(match[0] for match in DATE.finditer(text)))
        quantities = tuple(dict.fromkeys(match[0] for match in QUANTITY.finditer(text)))
        ratio = bool(SHARING.search(text))
        if ratio and TRADE.search(text):
            return ("盈亏 一人一半",) if index == 1 else ("亏损 五五分担",)
        if not any("." in quantity or quantity.endswith("天") for quantity in quantities) and len(dates) < 2 and not (quantities and TRADE.search(text)):
            return ()
        events = [aliases[0] for aliases in FACT_TERMS if any(alias in text for alias in aliases)]
        if not events:
            events = list(dict.fromkeys(TRADE.findall(text)))
        if index == 1:
            return (" ".join((*dates, *quantities, *events))[:512],)
        if quantities and dates:
            return (" ".join((*quantities, *events))[:512],)
        if quantities and TRADE.search(text):
            return tuple(" ".join((quantity, *events[:2]))[:512] for quantity in quantities[:2])
        return ()
    key = " ".join((*identifiers, *fields))[:380]
    if index == 1:
        return (key,)
    # 第二种写法保留原文已有的金额或整句上下文。
    tail = " ".join(dict.fromkeys(AMOUNT.findall(normalized)))
    return (f"{key} {tail or quote.strip()}"[:512],)


class SupplementSearch:
    def __init__(self):
        self.results = {}
        self._lock = Lock()
        self._scope = None
        self.events = []

    def fetch(self, run, queries):
        with self._lock:
            scope = (run.authority, run.retrieval, run.deadline)
            if self._scope is None:
                self._scope = scope
                self._run_id = run.run_id
            require(run.authority is self._scope[0] and run.retrieval is self._scope[1]
                    and run.deadline == self._scope[2], "SEARCH_CASE_SCOPE_MISMATCH")
            available = MAX_REQUEST_QUERIES - len(self.results)
            pending = [query for query in dict.fromkeys(queries) if query not in self.results][:available]
            if not pending:
                return
            from ....runtime.skill_runtime import invoke_skill
            graph = TaskGraph(self._run_id, {"search": lambda query, _: invoke_skill("F5", "supplement", run, query)}, workers=2,
                              clock=run.clock)
            try:
                self.results.update(graph.run({query: TaskSpec("search", query) for query in pending}))
            finally:
                for event in graph.events:
                    self.events.append(replace(event, sequence=len(self.events) + 1))

    def result(self, query):
        return self.results.get(query, ((), "QUERY_LIMIT"))

    @staticmethod
    def search(run, query):
        try:
            hits = run.call(lambda budget: run.retrieval.search(query, budget), run.settings.retrieval.timeout)
            require(isinstance(hits, (list, tuple)) and len(hits) <= TOP_K, "INVALID_SEARCH_RESPONSE")
            if run.authority is not None:
                for hit in hits:
                    scope = run.authority.materials.get(hit.document.document_id)
                    require(scope is not None, "UNAUTHORIZED_SEARCH_RESULT")
                    require(scope.document == hit.document, "SEARCH_DOCUMENT_VERSION_MISMATCH")
            return hits, None
        except HarnessError as error:
            return (), error.code


def unresolved_claim(claim):
    return not claim["assessment_complete"] or claim["coverage"] != "FULL" or claim["verdict"] == "CONFLICT"


def fresh_queries(row, choices, used, *, errors):
    if errors & STOP_ERRORS:
        return ()
    seen = used.setdefault(row["claim_id"], set())
    selected = tuple(query for query in dict.fromkeys(choices) if query and query not in seen)
    seen.update(selected)
    return selected


def mark_search(row, new, errors):
    if errors:
        row["search_status"] = "NOT_RUN" if set(errors) <= {"RUN_DEADLINE", "CALL_DEADLINE"} else "ERROR"
    elif new:
        row["search_status"] = "OK_WITH_NEW"
    elif row["search_status"] not in {"OK_WITH_NEW", "ERROR"}:
        row["search_status"] = "OK_NO_NEW"
