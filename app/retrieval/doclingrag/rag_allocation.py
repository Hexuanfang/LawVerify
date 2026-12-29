"""原文事实支持强度及增量价值驱动的候选位替换。"""

from collections import defaultdict

import numpy as np

from .rag_support import anchor_values, compatible_value, text_terms


def needed_slots(matrix, anchors, selected):
    best = matrix.max(axis=0)
    current = matrix[selected].max(axis=0)
    missing = anchors & (best - current > 1e-9)
    # 每个候选能把几个未满足字面事实提升到候选池可达的支持值。
    supports = (matrix >= best - 1e-9) & missing
    slots = 0
    while missing.any() and slots < 10:
        gain = (supports & missing).sum(axis=1)
        candidate = int(np.argmax(gain))
        if gain[candidate] == 0:
            break
        missing &= ~supports[candidate]
        slots += 1
    return slots


def support_swaps(matrix, mass, initial, prior, protected, anchors=None):
    """候选位替换须保持现有文字事实支持，并增加加权支持总量。"""
    selected = list(initial)
    for _ in range(len(initial)):
        previous = matrix[selected].max(axis=0)
        available = np.array([i for i in range(len(matrix)) if i not in selected])
        if not len(available):
            break
        best = None
        for at in range(protected, len(selected)):
            remaining = matrix[[idx for n, idx in enumerate(selected) if n != at]].max(axis=0)
            after = np.maximum(matrix[available], remaining)
            if anchors is None:
                valid = np.all(after >= previous - 1e-12, axis=1)
            else:
                # 明确值保留存在性，文字事实仍保护原支持强度。
                valid = np.all(after[:, anchors] > np.where(previous[anchors] > 0, 0., -1.), axis=1)
                valid &= np.all(after[:, ~anchors] >= previous[~anchors] - 1e-12, axis=1)
            gains = (after - previous) @ mass
            for n in np.flatnonzero(valid & (gains > 1e-9)):
                idx = int(available[n])
                choice = (float(gains[n]), float(prior[idx]), -idx, -at)
                if best is None or choice > best:
                    best = choice
        if best is None:
            break
        selected[-best[3]] = -best[2]
    return selected


def group_mass(mass, anchors, owners):
    adjusted = mass.copy()
    groups = defaultdict(list)
    for j, owner in enumerate(owners):
        if anchors[j]:
            groups[owner].append(j)
    for indexes in groups.values():
        adjusted[indexes] /= len(indexes)
    return adjusted


def replace_unbound(matrix, joint, mass, initial, prior, protected, anchors, guard):
    """允许一个缺乏上下文字面关系的候选让位给有关系增量的候选。"""
    current = matrix[initial].max(axis=0)
    reference = joint[initial].max(axis=0)
    guard_reference = guard[initial].max(axis=0)
    available = np.asarray([i for i in range(len(matrix)) if i not in initial])
    best = None
    for pos in range(protected, len(initial)):
        removed = initial[pos]
        if not np.any(matrix[removed, anchors] > 0) or np.any(guard[removed, anchors] > 1e-12):
            continue
        remaining = [idx for n, idx in enumerate(initial) if n != pos]
        after = np.maximum(matrix[available], matrix[remaining].max(axis=0))
        total = np.maximum(joint[available], joint[remaining].max(axis=0))
        guard_after = np.maximum(guard[available], guard[remaining].max(axis=0))
        valid = np.all(after[:, ~anchors] >= current[~anchors] - 1e-12, axis=1)
        valid &= np.all(guard_after[:, anchors] > np.where(guard_reference[anchors] > 1e-12, 1e-12, -1.), axis=1)
        valid &= np.any(total[:, anchors] > reference[anchors] + 1e-12, axis=1)
        gain = (total - reference) @ mass
        for i in np.flatnonzero(valid & (gain > 1e-9)):
            candidate = int(available[i])
            choice = (float(gain[i]), float(prior[candidate]), -candidate, -pos)
            if best is None or choice > best:
                best = choice
    answer = list(initial)
    if best:
        answer[-best[3]] = -best[2]
    return answer


def structured_values(text):
    """表格原行中存在值与其他文字字段时，保留结构证据可能性。"""
    values = set()
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.split("\t") if cell.strip()]
        if len(cells) < 2:
            continue
        terms = [text_terms(cell) for cell in cells]
        for i, cell in enumerate(cells):
            if any(words for j, words in enumerate(terms) if j != i):
                values.update(anchor_values(cell))
    return frozenset(values)


def structural_guard(matrix, joint, anchors, facts, texts, tables):
    guard = joint.copy()
    for i, is_table in enumerate(tables):
        if not is_table:
            continue
        values = structured_values(texts[i])
        if not values:
            continue
        for j in np.flatnonzero(anchors & (matrix[i] > 0)):
            if all(compatible_value(value, values) > 0 for value in facts[j]["values"]):
                guard[i, j] = max(guard[i, j], matrix[i, j])
    return guard
