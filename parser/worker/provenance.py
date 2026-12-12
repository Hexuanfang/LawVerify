# SPDX-FileCopyrightText: The Docling Contributors
# SPDX-License-Identifier: MIT

import re
import unicodedata
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, Field
from .provenance_evidence import Basis, Clause, corroborating_clause, query_clauses
from .semantic import Sentence, get_encoder

MIN_SIMILARITY = 0.80
MAX_CANDIDATES = 3
NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
NEGATION = re.compile(
    r"不得|禁止|无需|不包含|未通过|\b(?:not|never|prohibited|no)\b", re.I
)
CLOCK = r"(?:凌晨|早上|上午|中午|下午|傍晚|晚上)?\d{1,2}:\d{2}(?::\d{2})?"
CHAT_TIMESTAMP = re.compile(
    rf"(?:(?:\d{{4}}年)?\d{{1,2}}月\d{{1,2}}[日号]"
    rf"|\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|今天|昨天|前天)"
    rf"(?:(?:星期|周)[一二三四五六日天])?(?:{CLOCK})?|{CLOCK}"
)
ACKNOWLEDGMENTS = {"", "好", "好的", "是的", "嗯", "嗯嗯", "收到", "ok"}
CHAT_PUNCTUATION = "。.!?,、👍👌\ufe0f"
Text = Annotated[str, Field(min_length=1, max_length=4000)]

class MatchRequest(BaseModel):
    queries: list[Text] = Field(min_length=1, max_length=400)
    segments: list[Text] = Field(max_length=3000)


class Candidate(BaseModel):
    segment: int
    similarity: float
    basis: Basis
    status: Literal["review", "possible_conflict"]
    differences: list[str]

def _is_chat_metadata(text: str) -> bool:
    normalized = "".join(unicodedata.normalize("NFKC", text).split()).casefold()
    timestamp = CHAT_TIMESTAMP.match(normalized)
    remainder = normalized[timestamp.end() :] if timestamp is not None else normalized
    return remainder.strip(CHAT_PUNCTUATION) in ACKNOWLEDGMENTS

def _differences(query: str, source: str) -> list[str]:
    query = unicodedata.normalize("NFKC", query)
    source = unicodedata.normalize("NFKC", source)
    values = [
        {Decimal(value.replace(",", "")) for value in NUMBER.findall(text)}
        for text in (query, source)
    ]
    differences = []
    if all(values) and values[0] != values[1]:
        differences.append("数字不一致")
    if bool(NEGATION.search(query)) != bool(NEGATION.search(source)):
        differences.append("否定或限制措辞不同")
    return differences

def rank_candidates(
    request: MatchRequest, query_vectors: np.ndarray, source_vectors: np.ndarray
) -> list[list[Candidate]]:
    scores = np.clip(query_vectors @ source_vectors.T, -1, 1)
    metadata = np.array(
        [_is_chat_metadata(segment) for segment in request.segments], dtype=bool
    )
    scores[:, metadata] = -np.inf
    sources = [Clause.parse(segment) for segment in request.segments]
    results: list[list[Candidate]] = []
    for query, row in zip(request.queries, scores, strict=True):
        clauses = query_clauses(query)
        matches: list[Candidate] = []
        for index in np.argsort(-row, kind="stable"):
            score = float(row[index])
            if score < MIN_SIMILARITY:
                break
            source = sources[index]
            corroboration = corroborating_clause(clauses, source)
            if corroboration is None:
                continue
            basis, clause = corroboration
            differences = (
                _differences(clause.text, source.text) if basis == "text" else []
            )
            matches.append(
                Candidate(
                    segment=int(index),
                    similarity=round(score, 3),
                    basis=basis,
                    status="possible_conflict" if differences else "review",
                    differences=differences,
                )
            )
            if len(matches) == MAX_CANDIDATES:
                break
        results.append(matches)
    return results

def encode_and_rank(request: MatchRequest, model_dir: Path) -> list[list[Candidate]]:
    if not request.segments:
        return [[] for _ in request.queries]
    encoder = get_encoder(model_dir)
    texts = request.queries + request.segments
    vectors = np.asarray(
        encoder.encode([Sentence(i, (), 0, text) for i, text in enumerate(texts)]),
        dtype=np.float32,
    )
    split = len(request.queries)
    return rank_candidates(request, vectors[:split], vectors[split:])
