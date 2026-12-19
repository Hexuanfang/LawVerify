"""汇总精度优先复测。输出逐组及逐文件数据。"""

import csv
import hashlib
import json
import math
import sys
from itertools import permutations
from pathlib import Path
from statistics import median

CHECKS = ("doc", "cell", "md", "rich", "bbox", "score")
FIELDS = (*CHECKS, "common", "texts", "structure", "tables", "ocr_score")
HERE = Path(__file__).resolve().parent


def read_data(path):
    head, *rows = [json.loads(line) for line in path.read_text("utf8").splitlines()]
    batch = {item["k"]: item for item in rows}
    assert len(rows) == len(batch) == 37
    return head, batch


def delta(x, y):
    if x is None or y is None:
        assert (x is None or math.isnan(x)) and (y is None or math.isnan(y))
        return 0.0
    if math.isnan(x) or math.isnan(y):
        assert math.isnan(x) and math.isnan(y)
        return 0.0
    return abs(x - y)


def compare_one(a, b):
    if a["structure"] != b["structure"]:
        raise ValueError(f"条目结构有变化 {a['k']}")
    changed = []
    for x, y in zip(a["coords"], b["coords"]):
        assert len(x[1]) == len(y[1])
        for first, second in zip(x[1], y[1]):
            if first != second:
                assert first[0] == second[0] and first[-1] == second[-1]
                changed.append(max(abs(c - d) for c, d in zip(first[1:5], second[1:5])))
    old, new = a["page_scores"], b["page_scores"]
    assert set(old) == set(new)
    scores = []
    for name in ("layout_score", "ocr_score", "table_score", "parse_score"):
        scores.append(
            max((delta(p[name], new[k][name]) for k, p in old.items()), default=0)
        )
    return len(changed), max(changed, default=0), *scores


def totals(rows):
    return (
        sum(x["sec"] for x in rows),
        sum(x["cpu"] for x in rows),
        max(x["peak"] for x in rows),
    )


def dump(target, headers, items):
    with target.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        w.writerows(items)


def valid_recipes():
    # 图表模型未启用。其可用引擎是集合。仅穷举这个集合在原始记录中的排列。
    config = json.loads((HERE / "precision_profiles.json").read_text("utf8"))
    valid = {}
    for tag, options in config.items():
        assert not options["do_chart_extraction"]
        model = options["chart_extraction_options"]["model_spec"]
        engines = model["supported_engines"]
        assert len(engines) == 5 and len(set(engines)) == 5
        hashes = set()
        for order in permutations(engines):
            model["supported_engines"] = order
            data = json.dumps(
                options, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            )
            hashes.add(hashlib.sha256(data.encode()).hexdigest())
        valid[tag] = hashes
    return valid


def main(folder, n):
    if not __debug__ or n not in (1, 2, 3):
        raise ValueError("需要 1 至 3 组数据并启用断言")
    fixed = read_data(HERE / "results/A1.jsonl")[1]
    all_pairs = []
    details = []
    sums = []
    recipes = valid_recipes()
    expected = json.loads((HERE / "inputs.json").read_text("utf8"))
    digest = hashlib.sha256(
        json.dumps(
            expected, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    for i in range(1, n + 1):
        (a, x), (b, y) = [read_data(folder / f"{tag}{i}.jsonl") for tag in "AB"]
        for tag, meta in [("A", a), ("B", b)]:
            assert (
                meta["threads"] == 4
                and meta["worker"] == 1
                and meta["aff"] == 0xFFFFFFFF
            )
            assert meta["layout"] == (4 if tag == "A" else 1)
            assert meta["flags"] == [tag == "B"] * 3
            assert meta["recipe"] in recipes[tag], (tag, i, "options")
            assert meta["inputs"] == digest
        assert list(x) == list(y) and set(x) == set(fixed)
        all_pairs.append((x, y))
        t, c, m = totals(x.values())
        u, v, h = totals(y.values())
        sums.append([i, t, u, (u / t - 1) * 100, c, v, (v / c - 1) * 100, m, h, h - m])
        print(i, [round(num, 5) for num in sums[-1]])
        for k, old in x.items():
            new = y[k]
            details.append(
                [
                    i,
                    k,
                    old["sec"],
                    new["sec"],
                    old["cpu"],
                    new["cpu"],
                    old["rss"],
                    new["rss"],
                    *(int(old[q] == new[q]) for q in FIELDS),
                    *compare_one(old, new),
                    sum(new[q] == fixed[k][q] for q in CHECKS),
                ]
            )
        print("match", {f: sum(x[k][f] == y[k][f] for k in x) for f in FIELDS})
        print("fixed", sum(row[-1] for row in details if row[0] == i))
        print(
            "retained",
            [
                [
                    sum(r[f] for r in items.values())
                    for f in (
                        "pages",
                        "images",
                        "pictures",
                        "parsed",
                        "cells",
                        "items",
                        "n_tables",
                    )
                ]
                for items in (x, y)
            ],
        )
    print("median", [round(median(col), 6) for col in zip(*sums)])
    grouped = []
    for title, keys in [
        ("整批", list(x)),
        ("P06+P07", ["P06", "P07"]),
        ("其余35份", [k for k in x if k not in ("P06", "P07")]),
        *[
            (name, [k for k in x if k.startswith(prefix)])
            for name, prefix in (
                ("PDF", "P"),
                ("图片", "I"),
                ("Word", "W"),
                ("Markdown", "M"),
            )
        ],
        *[(k, [k]) for k in x],
    ]:
        rows = []
        for first, second in all_pairs:
            t, c, _ = totals([first[k] for k in keys])
            u, v, _ = totals([second[k] for k in keys])
            rows.append([t, u, u - t, (u / t - 1) * 100, c, v, v - c])
        grouped.append([title, len(keys), *(median(col) for col in zip(*rows))])
    if n == 3:
        dump(
            folder / "pairs.csv",
            [
                "配对",
                "原秒",
                "新秒",
                "耗时变化%",
                "原CPU秒",
                "新CPU秒",
                "CPU变化%",
                "原峰值MiB",
                "新峰值MiB",
                "峰值增量MiB",
            ],
            sums,
        )
        dump(
            folder / "files.csv",
            [
                "范围",
                "数量",
                "原秒",
                "新秒",
                "配对增量秒",
                "配对耗时变化%",
                "原CPU秒",
                "新CPU秒",
                "配对CPU增量秒",
            ],
            grouped,
        )
        dump(
            folder / "quality.csv",
            [
                "配对",
                "文件",
                "原秒",
                "新秒",
                "原CPU秒",
                "新CPU秒",
                "原返回工作集MiB",
                "新返回工作集MiB",
                *FIELDS,
                "变化框数",
                "最大坐标差",
                "版面评分差",
                "OCR评分差",
                "表格评分差",
                "解码评分差",
                "与历史固定配置一致项",
            ],
            details,
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 3)
