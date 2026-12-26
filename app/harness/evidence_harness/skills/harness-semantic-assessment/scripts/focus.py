"""复杂语义任务的受限原文窗口。"""
from collections import defaultdict
import re


def merged_intervals(intervals):
    result = []
    for left, right in sorted(intervals):
        if result and left <= result[-1][1]:
            result[-1] = (result[-1][0], max(right, result[-1][1]))
        else:
            result.append((left, right))
    return result


def focused_repair_inputs(targets, pending):
    """以完整分句为边界，仅保留涉及争议锚点的局部上下文。"""
    from document_review.decomposition_claims import anchor, clauses
    from document_review.decomposition_normalization import anchor_key, overlaps
    by_block = defaultdict(list)
    for span in pending:
        by_block[anchor_key(span)[:3]].append(span)
    for item, block, start in targets:
        text = item["text"]
        source = anchor(block, start, start + len(text))
        offset = source["start"]
        positions = {offset: 0}
        for index, char in enumerate(text, 1):
            offset += 2 if ord(char) > 0xffff else 1
            positions[offset] = index
        intervals = []
        for span in by_block[anchor_key(source)[:3]]:
            if not overlaps(source, span):
                continue
            left = positions.get(max(span["start"], source["start"]))
            right = positions.get(min(span["end"], source["end"]))
            # 无法精确回切的锚点仍保留待复核，避免错误扩大模型可见范围。
            if left is not None and right is not None and left < right:
                intervals.append((left, right))
        focus = merged_intervals(intervals)
        # 保留同一分句内的条件、否定与陈述主体。
        units = list(clauses(text, request=block["kind"] == "request"))
        windows = merged_intervals([*focus, *((left, right) for left, right in units
                                               if any(a < right and left < b for a, b in focus))])
        for left, right in windows:
            inside = [anchor(block, start + a, start + b) for a, b in focus if left <= a and b <= right]
            if not any(re.search(r"\w", span["quote"]) for span in inside):
                continue
            complete = left == 0 and right == len(text)
            window = {**item, "repair_focus": inside}
            if not complete:
                window.update(id=f"{item['id']}~{left}-{right}", text=text[left:right],
                              source_spans=[text[max(left, a):min(right, b)].strip() for a, b in units
                                            if a < right and left < b], field_rules=[])
            yield window, block, start + left
