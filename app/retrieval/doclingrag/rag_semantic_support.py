"""E5 局部原文与事实的语义、词元支持评分。"""
from collections import Counter, defaultdict
import math

import numpy as np

from .rag_features import percentile
from .rag_support import anchor_values, compatible_value


def encode_spans(encoder, texts, query):
    if hasattr(encoder, "span_features"):
        groups = [encoder.span_features(texts[start:start + 32], query) for start in range(0, len(texts), 32)]
        return np.concatenate([group[0] for group in groups]), [v for group in groups for v in group[1]], [
            ids for group in groups for ids in group[2]]
    prefix = "query: " if query else "passage: "
    pooled, vectors, ids = [], [], []
    for start in range(0, len(texts), 32):
        batch = [prefix + text for text in texts[start:start + 32]]
        encodings = encoder.tokenizer.encode_batch(batch)
        output, mask = encoder.run(batch)
        mean = (output * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1)[:, None]
        norm = np.linalg.norm(mean, axis=1, keepdims=True)
        pooled.extend((mean / np.maximum(norm, 1e-12)).astype("<f4"))
        for encoding, sequence in zip(encodings, output, strict=True):
            positions = [i for i, ((_, end), special) in enumerate(
                zip(encoding.offsets, encoding.special_tokens_mask, strict=True)
            ) if end > len(prefix) and not special]
            positions = positions or [0]
            hidden = sequence[positions]
            norm = np.linalg.norm(hidden, axis=1, keepdims=True)
            vectors.append((hidden / np.maximum(norm, 1e-12)).astype(np.float32))
            ids.append([encoding.ids[i] for i in positions])
    return np.stack(pooled), vectors, ids


def maxsim(query, weights, passage_vectors, indices):
    result = {}
    for start in range(0, len(indices), 32):
        indexes = indices[start:start + 32]
        length = max(len(passage_vectors[n]) for n in indexes)
        padded = np.zeros((len(indexes), length, query.shape[1]), dtype=np.float32)
        mask = np.zeros((len(indexes), length), dtype=bool)
        for i, n in enumerate(indexes):
            current = passage_vectors[n]
            padded[i, :len(current)] = current
            mask[i, :len(current)] = True
        similarity = padded @ query.T
        similarity[~mask] = -2.
        scores = (similarity.max(axis=1) @ weights) / weights.sum()
        result.update(zip(indexes, scores.tolist(), strict=True))
    return result


def support_scores(records, encoder):
    """同文书所涉及的局部证据共同计算词元信息权重，按原段返回局部余弦及词元相似度。"""
    passages = sorted({text for record in records for row in record["spans"] for text in row})
    queries = sorted({fact["text"] for record in records for fact in record["facts"]})
    p_lookup = {text: n for n, text in enumerate(passages)}
    q_lookup = {text: n for n, text in enumerate(queries)}
    pairs = defaultdict(set)
    locations = []
    for record in records:
        qids = [q_lookup[fact["text"]] for fact in record["facts"]]
        pids = [[p_lookup[text] for text in row] for row in record["spans"]]
        locations.append((qids, pids))
        for row in pids:
            for q, p in zip(qids, row, strict=True):
                pairs[q].add(p)
    passage_mean, passage_vectors, passage_ids = encode_spans(encoder, passages, False)
    query_mean, query_vectors, query_ids = encode_spans(encoder, queries, True)
    frequency = Counter(token for ids in passage_ids for token in set(ids))
    values = {}
    for q, indices in sorted(pairs.items()):
        weights = np.asarray([
            math.log((len(passage_ids) + 1) / (frequency.get(token, 0) + 1)) + 1
            for token in query_ids[q]
        ], dtype=np.float32)
        values[q] = maxsim(query_vectors[q], weights, passage_vectors, sorted(indices))
    for qids, pids in locations:
        semantic = np.einsum("ijh,jh->ij", passage_mean[np.asarray(pids)], query_mean[qids])
        token = np.asarray([[values[q][p] for q, p in zip(qids, row, strict=True)] for row in pids])
        yield semantic, token


def support_matrices(raw, anchors, semantic, token):
    semantic_rank = np.column_stack([percentile(semantic[:, j]) for j in range(semantic.shape[1])])
    token_rank = np.column_stack([percentile(token[:, j]) for j in range(token.shape[1])])
    blended_rank = (semantic_rank + token_rank) / 2

    def combine(relative):
        combined = (raw + relative) / 2
        combined[:, anchors] = raw[:, anchors] * (.5 + .5 * relative[:, anchors])
        return combined

    return combine(semantic_rank), combine(blended_rank)


def contextual_support(raw, blended, facts, spans, anchors):
    joint = blended.copy()
    for j, fact in enumerate(facts):
        if not anchors[j] or not fact["terms"]:
            continue
        for i in np.flatnonzero(blended[:, j] > 0):
            available = anchor_values(spans[i][j])
            match = max((compatible_value(value, available) for value in fact["values"]), default=0.)
            contextual = max(0., 2 * raw[i, j] - match) if match > 0 else 0.
            joint[i, j] = contextual * blended[i, j] / max(raw[i, j], 1e-12)
    return joint
