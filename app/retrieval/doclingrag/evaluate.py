import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .index import CANDIDATE_LIMIT, DEFAULT_LIMIT, Evidence, normalize, search


@dataclass(frozen=True)
class Label:
    source: str
    quote: str
    page: int | None

    def matches(self, item: Evidence, text: str) -> bool:
        if self.source != item.source or (
            self.page is not None and self.page not in item.pages
        ):
            return False
        start = (
            r"(?<![a-z0-9])"
            if self.quote[0].isascii() and self.quote[0].isalnum()
            else ""
        )
        end = (
            r"(?![a-z0-9])"
            if self.quote[-1].isascii() and self.quote[-1].isalnum()
            else ""
        )
        return re.search(start + re.escape(self.quote) + end, text) is not None


def _labels(raw) -> list[Label]:
    if not isinstance(raw, list):
        raise TypeError("relevant 须为数组，空数组表示无匹配。")
    labels = []
    for item in raw:
        if (
            not isinstance(item, dict)
            or not {"source", "quote"} <= item.keys()
            or item.keys() - {"source", "quote", "page"}
        ):
            raise ValueError("每条证据须包含 source、quote，可选 page。")
        source, quote, page = item["source"], item["quote"], item.get("page")
        if not isinstance(source, str) or not source or "\\" in source:
            raise ValueError("source 须为建库时以 / 分隔的相对路径。")
        path = PurePosixPath(source)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.as_posix() != source
            or source == "."
        ):
            raise ValueError("source 须为建库时以 / 分隔的相对路径。")
        if not isinstance(quote, str) or not normalize(quote):
            raise ValueError("quote 须为非空的原文引文。")
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("page 须为从 1 开始的 PDF 页码。")
        labels.append(Label(source, normalize(quote), page))
    if len(set(labels)) != len(labels):
        raise ValueError("存在重复的证据标注。")
    return labels


def _matching_labels(labels: list[Label], item: Evidence) -> set[Label]:
    text = normalize(item.text)
    return {label for label in labels if label.matches(item, text)}


def evaluate(
    db: sqlite3.Connection,
    dataset: Path,
    limit: int = DEFAULT_LIMIT,
    *,
    encoder=None,
    reranker=None,
) -> dict:
    positive = negative = returned = correct = hits = false_returns = 0
    final_recall_sum = candidate_recall_sum = 0.0
    cases = []
    with dataset.open(encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line)
                if not isinstance(case, dict) or not isinstance(case.get("query"), str):
                    raise TypeError("每行须为含 query 和 relevant 的 JSON 对象。")
                labels = _labels(case.get("relevant"))
                source = case.get("source")
                if source is not None and not isinstance(source, str):
                    raise TypeError("source 须为相对文件名。")
                result = search(
                    db, case["query"], limit, source, encoder=encoder, reranker=reranker
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"评测集第 {line_number} 行无效。{exc}") from exc

            matched = sum(
                bool(_matching_labels(labels, item)) for item in result.matches
            )
            found = set().union(
                *(_matching_labels(labels, item) for item in result.candidates)
            )
            returned += len(result.matches)
            correct += matched
            if labels:
                final_found = set().union(
                    *(_matching_labels(labels, x) for x in result.matches)
                )
                final_recall_sum += len(final_found) / len(labels)
                positive += 1
                hits += bool(matched)
                candidate_recall_sum += len(found) / len(labels)
            else:
                negative += 1
                false_returns += bool(result.matches)
            cases.append(
                {
                    "line": line_number,
                    "expected_evidence": len(labels),
                    "returned": len(result.matches),
                    "correct": matched,
                    "candidate_evidence_found": len(found),
                }
            )

    precision = correct / returned if returned else None
    hit_rate = hits / positive if positive else None
    false_return_rate = false_returns / negative if negative else None
    return {
        "passed": (
            precision is not None
            and precision >= 0.95
            and positive > 0
            and final_recall_sum / positive >= 0.95
            and hit_rate is not None
            and hit_rate >= 0.95
            and negative > 0
            and false_returns == 0
        ),
        "precision": precision,
        "final_recall_at_k": final_recall_sum / positive if positive else None,
        "k": limit,
        "false_return_queries": false_returns,
        "positive_hit_rate": hit_rate,
        "negative_false_return_rate": false_return_rate,
        f"candidate_recall_at_{CANDIDATE_LIMIT}": candidate_recall_sum / positive
        if positive
        else None,
        "positive_queries": positive,
        "negative_queries": negative,
        "returned_fragments": returned,
        "correct_fragments": correct,
        "cases": cases,
    }
