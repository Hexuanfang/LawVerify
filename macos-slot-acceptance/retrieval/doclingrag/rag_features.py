"""文书候选的冻结六项综合评分。"""

from collections import Counter, defaultdict
import math
import re
import unicodedata

import numpy as np

from . import index


LITERAL = re.compile(r"(?<![a-z0-9])(?:[a-z][a-z0-9._/-]*\d[a-z0-9._/-]*|\d+(?:[,.]\d+)*)(?![a-z0-9])", re.I)
NUMERIC = re.compile(r"\d+(?:[,，.．]\d+)*")


def literal_tokens(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return {
        word.replace(",", "") for word in LITERAL.findall(text) if len(word.replace(",", "")) >= 2
    } | {
        word.replace(",", "") for word in NUMERIC.findall(text) if len(word.replace(",", "")) >= 2
    }


def chargrams(text):
    value = "".join(ch for ch in index.normalize(text) if ch.isalnum())
    return {value[n:n + 3] for n in range(len(value) - 2)}


def information_mass(terms, body, weights):
    total = sum(weights.get(term, 0) for term in terms)
    return sum(weights.get(term, 0) for term in terms & body) / math.sqrt(max(total, 1e-9))


def corpus_weights(collection):
    frequency = Counter(term for terms in collection.values() for term in terms)
    return {word: math.log((len(collection) + 1) / (count + 1)) + 1 for word, count in frequency.items()}


def percentile(values):
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(counts) - counts / 2) / len(values)
    return ranks[inverse]


def fingerprint(case, key):
    row = case["rows"][str(key)]
    return row["source"], tuple(row["pages"]), row["context"]


def rank_max(lists, keys):
    values = defaultdict(float)
    for order in lists:
        for n, key in enumerate(order, 1):
            values[key] = max(values[key], 1 / math.sqrt(n))
    return np.array([values[key] for key in keys])


def dense_features(matrix, view_vectors, whole_vectors):
    local = matrix @ view_vectors.T
    whole = matrix @ whole_vectors.T
    normalized = (local - local.mean(axis=0)) / np.maximum(local.std(axis=0), 1e-8)
    return local.max(axis=1), normalized.max(axis=1), whole.max(axis=1)


def model_values(work, keys, scores):
    maximum = defaultdict(lambda: -1e6)
    normalized = defaultdict(lambda: -1e6)
    reciprocal_rank = defaultdict(float)
    whole = defaultdict(lambda: -1e6)
    first_by_part = {}
    for view in work["views"]:
        first_by_part.setdefault(view["part"], view["text"])
        values = [scores[entry["pair"]] for entry in view["entries"]]
        if not values:
            continue
        average = float(np.mean(values))
        deviation = max(float(np.std(values)), 1e-8)
        order = sorted(view["entries"], key=lambda entry: (-scores[entry["pair"]], entry["rank"], entry["candidate"]))
        for rank, entry in enumerate(order, 1):
            key = entry["candidate"]
            score = scores[entry["pair"]]
            maximum[key] = max(maximum[key], score)
            normalized[key] = max(normalized[key], (score - average) / deviation)
            reciprocal_rank[key] = max(reciprocal_rank[key], 1 / math.sqrt(rank))
            if view["text"] == first_by_part[view["part"]]:
                whole[key] = max(whole[key], score)
    return [np.array([values[key] for key in keys]) for values in (maximum, normalized, reciprocal_rank, whole)]


def source_values(candidate, case, keys):
    scores = Counter()
    for part in candidate["parts"]:
        for order in part["view_rrf"]:
            seen = set()
            for n, key in enumerate(order, 1):
                source = case["rows"][str(key)]["source"]
                if source not in seen:
                    seen.add(source)
                    scores[source] += 1 / (60 + n)
    return np.array([scores[case["rows"][str(key)]["source"]] for key in keys])


def combine(columns):
    return np.column_stack([percentile(np.asarray(col, dtype=float)) for col in columns]).mean(axis=1)


def build_item(item, candidate, work, case, vectors, encoder, context_terms, term_weights,
               literals, literal_weights, grams, gram_weights, scores):
    keys = candidate["parent"]
    views = [view for part in candidate["parts"] for view in part["views"]]
    view_text = list(dict.fromkeys(view["text"] for view in views))
    whole_text = list(dict.fromkeys(item[part["start"]:part["end"]] for part in candidate["parts"]))
    query_terms = [set(index._tokens(query)) for query in view_text]
    whole_terms = [set(index._tokens(query)) for query in whole_text]
    nums = [literal_tokens(query) for query in view_text]
    phrases = [chargrams(query) for query in view_text]
    view_vectors = encoder.encode(view_text, query=True)
    whole_vectors = encoder.encode(whole_text, query=True)
    vector_matrix = np.stack([vectors[key] for key in keys])
    dense = combine(dense_features(vector_matrix, view_vectors, whole_vectors))
    bm25 = rank_max([view["bm25"] for view in views], keys)
    e5 = rank_max([view["e5"] for view in views], keys)
    rrf = rank_max([order for part in candidate["parts"] for order in part["view_rrf"]], keys)
    retrieval = combine((bm25, e5, rrf))
    lexical = combine((
        [max(information_mass(query, context_terms[key], term_weights) for query in query_terms) for key in keys],
        [max(information_mass(query, context_terms[key], term_weights) for query in whole_terms) for key in keys],
    ))
    literal = combine((
        [max(information_mass(query, literals[key], literal_weights) for query in nums) for key in keys],
        [max(information_mass(query, grams[key], gram_weights) for query in phrases) for key in keys],
    ))
    model = combine(model_values(work, keys, scores))
    source = percentile(source_values(candidate, case, keys))
    features = np.column_stack([retrieval, dense, lexical, literal, model, source])
    # 同来源、同页、相同回填原文的候选合并，保留各分量的最高支持。
    canonical = {}
    merged = {}
    for n, key in enumerate(keys):
        signature = fingerprint(case, key)
        representative = canonical.setdefault(signature, key)
        if representative in merged:
            merged[representative] = np.maximum(merged[representative], features[n])
        else:
            merged[representative] = features[n].copy()
    return list(merged), np.stack(list(merged.values()))
