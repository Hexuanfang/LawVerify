"""Read-only risk leads from the current working document, before cloud preparation."""

import re

from .docx import read_document_data
from .decomposition_claims import clauses


SIGNALS = (
    ("期限表述待核", re.compile(r"逾期|超过.{0,8}期限|期满|最迟.{0,12}(?:前|日)|送达.{0,12}(?:起算|期限)")),
    ("证据缺口待核", re.compile(r"(?:未|没有|未能|无法).{0,5}(?:提供|提交|出示|举证|证明|查明|核实)|缺乏.{0,8}(?:证据|凭证|依据)|证据不足")),
    ("争议表述待核", re.compile(r"不予认可|不予承认|与事实不符|并非|不同意|予以否认|不构成|不能认定|无法认定|主张.{0,12}(?:无依据|不能成立)")),
    ("争议金额待核", re.compile(r"尚欠|未付|未偿还|应返还|实际损失|应退还|应赔偿|金额.{0,8}(?:不符|有误|不一致)")),
)


def risk_leads(data, name):
    report = read_document_data(data, name)
    leads = []
    seen = set()
    for block in report["blocks"]:
        if block["kind"] == "heading" or block["limitations"]:
            continue
        raw = block["text"]
        for left, right in clauses(raw, request=block["kind"] == "request"):
            text = raw[left:right]
            for rank, (label, signal) in enumerate(SIGNALS):
                found = signal.search(text)
                if not found or len(text.strip()) < 8:
                    continue
                start = max(0, found.start() - 55) if len(text) > 180 else 0
                quote = text[start:start + 180].strip()
                if quote not in seen:
                    seen.add(quote)
                    position = block["segments"][0]
                    leads.append((rank, {"label": label, "quote": quote, "blockId": block["id"],
                                         "bodyIndex": position["body_index"], "section": block["section"] or ""}))
                break
    # Keep the first leads of different kinds visible in the existing compact plan panel.
    leads.sort(key=lambda row: row[0])
    first = {item["label"]: item for _, item in reversed(leads)}
    diverse = [first[label] for label, _ in SIGNALS if label in first]
    return (diverse + [item for _, item in leads if item is not first[item["label"]]])[:4]
