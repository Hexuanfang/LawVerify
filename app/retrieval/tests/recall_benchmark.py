"""生成中文模拟案卷并测量 Top 5 召回、精确率和 CPU 查询延迟。"""

import argparse
import hashlib
import json
import math
import sqlite3
import statistics
import sys
from contextlib import closing
from pathlib import Path
from time import perf_counter


ROOT = Path(__file__).resolve().parents[2]


def make_fixture(index_path, dataset_path):
    from doclingrag.evidence_v2 import Cell, Record
    from doclingrag.index import Evidence, add_evidence, initialize
    from doclingrag.neural import add_vectors, bundled_models

    evidence, cases = [], []

    def paragraph(source, text, title, *, page=1, position=0, record=None):
        item = Evidence(source, f"第 {page} 页 · #/texts/{position}", (page,), text, title)
        evidence.append((item, Record(record or title, title)))
        return item

    def transfer(source, position, payer, recipient, amount, usage):
        values = (payer, recipient, str(amount), usage)
        labels = ("付款户名", "收款户名", "金额（元）", "用途")
        cells = []
        start = 0
        for column, (label, value) in enumerate(zip(labels, values, strict=True)):
            cells.append(Cell(column, label, start, start + len(value)))
            start += len(value) + 1
        item = Evidence(source, position, (), "\t".join(values), "银行流水")
        evidence.append((item, Record(position, "银行流水", "table", tuple(cells))))
        return item

    def case(category, query, *items, source=None):
        row = {
            "query": query,
            "category": category,
            "relevant": [
                dict(source=item.source, quote=item.text, **({"page": item.pages[0]} if item.pages else {}))
                for item in items
            ],
        }
        if source is not None:
            row["source"] = source
        cases.append(row)

    transfers = (
        ("青沚", "青沚设备公司", "方迢", "验收费"),
        ("鹿洺", "鹿洺勘测公司", "林瓒", "勘测费"),
        ("涟谷", "涟谷仓储公司", "乔沐", "保证金"),
        ("新芃", "新芃运维公司", "叶汀", "维修费"),
        ("枝瀚", "枝瀚运输公司", "宁葵", "运输费"),
        ("桐璞", "桐璞实业公司", "蒋泠", "押金"),
        ("溪徊", "溪徊建设公司", "宋皙", "工程款"),
        ("澄霁", "澄霁租赁公司", "徐棠", "租金"),
    )
    for n, (name, payer, recipient, usage) in enumerate(transfers):
        source = name + "案/银行流水.xlsx"
        amount = 4800 + 379 * n
        right = transfer(source, "第 2 条记录", payer, recipient, amount, usage)
        transfer(source, "第 3 条记录", recipient, payer, amount, "差旅费")
        transfer(source, "第 4 条记录", payer, recipient, amount + 600, "订金")
        case("流水方向", f"{payer}转给{recipient}的{usage}有多少？", right)
        case("流水方向", f"{recipient}收到的{usage}是谁汇的？", right, source=source)
        case("流水方向", f"{recipient}转给{payer}的{usage}有多少？")
        case("流水方向", f"{payer}退给{recipient}的{usage}有多少？", source=source)

        claim_source = name + "案/民事起诉状.pdf"
        order_source = name + "案/一审判决书.pdf"
        claim = paragraph(
            claim_source, f"原告{payer}请求判令被告{recipient}支付{usage}{amount * 2}元。", "诉请"
        )
        order = paragraph(
            order_source, f"一、{recipient}向{payer}支付{usage}{amount}元。", "判决主文", page=3, position=1
        )
        paragraph(order_source, claim.text, "诉称", position=0)
        case("诉请与判项", f"{payer}诉请{recipient}支付多少{usage}？", claim)
        case("诉请与判项", f"法院一审判{recipient}给{payer}多少{usage}？", order)
        case("诉请与判项", f"法院二审判{recipient}给{payer}多少{usage}？")

    for n, name in enumerate(("来料", "检修", "监理", "安装", "交付", "测绘", "仓储", "供电")):
        code = f"DL-{605 + n}-T"
        source = name + "交接记录.pdf"
        title = name + "交接记录"
        paragraph(source, f"协议编号：{code}。", title)
        right = paragraph(source, f"施工地点：{name}车间东侧装配间。", title, page=2, position=1)
        paragraph(source, "施工地点：物业班办公室。", title, page=3, position=2, record="另一份记录")
        paragraph(name + "交接附录.pdf", f"协议编号：{code}。", title)
        case("编号跨段", f"{code} 这份协议的施工地点在何处？", right)
        case("编号跨段", f"{code} 的施工地点在哪里？\u201c物业班办公室\u201d")
        case("编号跨段", f"{code} 的施工地点在哪里？", source=name + "交接附录.pdf")

    for name, recipient, amount in (
        ("迢溪", "余霁", 6370), ("风桥", "罗沁", 27350), ("石榆", "江绫", 4100),
        ("云岚", "元芮", 18470), ("枫湾", "仲澄", 9370), ("杉潭", "冷澈", 25400),
    ):
        source = name + "案/民事判决书.docx"
        title = "经审理查明"
        right = paragraph(source, f"原告按林某的指示将现金{amount}元划入案外人{recipient}的账户。", title)
        paragraph(source, f"被告指示林某将现金{amount}元划入案外人{recipient}的账户。", title, position=1)
        case("履行与指令", "原告将款项划入何人的账户？", right, source=source)
        case("履行与指令", "被告将款项划入何人的账户？", source=source)

    for name in ("北港", "西浦", "东泽", "南沄"):
        source = name + "调度记录.pdf"
        phrase = f"{name}应急调度单"
        first = paragraph(source, f"上午启用{phrase}，调拨车辆三台。", "调度", page=2, position=0)
        second = paragraph(source, f"下午关闭{phrase}，剩余车辆两台。", "调度", page=3, position=1)
        third = paragraph(source, f"培训材料引用了{phrase}式样。", "培训", page=1, position=2)
        # 原文短语的所有出现位置均是独立金标，片段需要可定位到各自页码。
        case("多引文", f'“{phrase}”', first, second, third, source=source)
        case("多引文", f'“{name}日常调度单”', source=source)

    for n in range(480):
        name, payer, recipient, usage = transfers[n % len(transfers)]
        paragraph(
            f"资料汇编/{name}案往来记录-{n:03d}.pdf",
            f"整理旧档第{n + 1}份。{payer}与{recipient}曾讨论{usage}，"
            f"暂估金额{3900 + 37 * n}元，金额和付款日期仍待确认。"
            "本页用于记录联络情况，页末附旧邮件归档流程。",
            "往来记录",
        )

    with index_path.open("xb"):
        pass
    with closing(sqlite3.connect(index_path)) as db, db:
        initialize(db, version=2)
        add_evidence(db, evidence, structured=True)
        add_vectors(db, bundled_models()["encoder"])
    with dataset_path.open("x", encoding="utf-8") as stream:
        for row in cases:
            print(json.dumps(row, ensure_ascii=False), file=stream)
    return {"fragments": len(evidence), "queries": len(cases)}


def run_benchmark(index_path, dataset_path):
    from doclingrag.__main__ import _query_models
    from doclingrag.evaluate import _labels, _matching_labels
    from doclingrag.index import open_index, search

    dataset = dataset_path.read_bytes()
    cases = [json.loads(line) for line in dataset.decode("utf-8").splitlines()]
    outcomes = []
    times = []
    with open_index(index_path) as db:
        fragments = db.execute("SELECT count(*) FROM evidence").fetchone()[0]
        models = _query_models(db)

        def query(row):
            return search(db, row["query"], 5, row.get("source"), **models)

        started = perf_counter()
        query(cases[0])
        cold_ms = (perf_counter() - started) * 1000
        for row in cases:
            gold = _labels(row["relevant"])
            started = perf_counter()
            result = query(row)
            times.append((perf_counter() - started) * 1000)
            related = [_matching_labels(gold, item) for item in result.matches]
            candidate = [_matching_labels(gold, item) for item in result.candidates]
            outcomes.append({
                "category": row.get("category", "自带示例"),
                "query": row["query"],
                "gold": len(gold),
                "found": len(set().union(*related)),
                "candidate_found": len(set().union(*candidate)),
                "returned": len(related),
                "correct": sum(bool(labels) for labels in related),
            })
    positive = [row for row in outcomes if row["gold"]]
    negative = [row for row in outcomes if not row["gold"]]
    correct = sum(row["correct"] for row in outcomes)
    returned = sum(row["returned"] for row in outcomes)
    with index_path.open("rb") as stream:
        index_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "index_sha256": index_sha256,
        "dataset_sha256": hashlib.sha256(dataset).hexdigest(),
        "fragments": fragments,
        "positive": len(positive),
        "negative": len(negative),
        "candidate_recall_at_40": statistics.mean(row["candidate_found"] / row["gold"] for row in positive),
        "recall_at_5": statistics.mean(row["found"] / row["gold"] for row in positive),
        "precision": correct / returned if returned else 0,
        "correct": correct,
        "returned": returned,
        "false_return": sum(bool(row["returned"]) for row in negative),
        "cold_ms": round(cold_ms, 2),
        "p50_ms": round(statistics.median(times), 2),
        "p95_ms": round(sorted(times)[math.ceil(0.95 * len(times)) - 1], 2),
        "cases": outcomes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--generate", action="store_true")
    parser.add_argument("--compare", type=Path, help="历史基准 JSON，提供后校验模拟题验收门槛")
    args = parser.parse_args()
    if args.compare and args.generate:
        parser.error("--compare 用于评测现有索引和题集")
    sys.path.insert(0, str(ROOT / "retrieval"))
    sys.stdout.reconfigure(encoding="utf-8")
    report = (
        make_fixture(args.index, args.dataset) if args.generate
        else run_benchmark(args.index, args.dataset)
    )
    if args.compare:
        previous = json.loads(args.compare.read_text(encoding="utf-8-sig"))
        if any(previous[key] != report[key] for key in ("index_sha256", "dataset_sha256")):
            parser.error("对照结果须使用同一索引和题集")
        report["passed"] = (
            report["recall_at_5"] > 0.95
            and report["precision"] >= 0.95
            and report["false_return"] == 0
            and report["p95_ms"] <= 100
            and report["p95_ms"] < previous["p95_ms"] / 2
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("passed", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
