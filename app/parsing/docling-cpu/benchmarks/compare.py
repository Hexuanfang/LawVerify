"""复算成对性能指标并逐份核查 SDK 输出。无需加载模型。"""

import csv
import json
import sys
from pathlib import Path
from statistics import median

FIELDS = ("doc", "md", "rich", "cell", "bbox", "score")
MODELS = (
    "layout_calls",
    "layout_raw",
    "distinct",
    "unordered_set",
    "rec_raw",
    "rec_calls",
    "values",
    "lines",
)


def load(path):
    header, *items = [
        json.loads(s) for s in path.read_text(encoding="utf8").splitlines()
    ]
    rows = {i["k"]: i for i in items}
    assert header["threads"] == 4 and header["workers"] == 1
    assert len(items) == len(rows) == 37 and set(rows) == set(header["input_hashes"])
    assert sum(r["layout_calls"] for r in items) == 78
    assert sum(r["distinct"] for r in items) == 810
    assert sum(r["rec_calls"] for r in items) == 668
    assert sum(r["lines"] for r in items) == 2957
    assert sum(r["values"] for r in items) == 2395778080
    return header, rows


def verify(first, current):
    assert list(first) == list(current)
    for key, item in current.items():
        reference = first[key]
        for col in (*FIELDS, *MODELS):
            assert item[col] == reference[col], (key, col)
        if key not in {"P06", "P07"}:
            assert item["raw"] == reference["raw"], key


def describe(rows, keys):
    return [
        sum(rows[k][metric] for k in keys) for metric in ("sec", "cpu", "hash_s")
    ] + [max(rows[k]["peak"] for k in keys)]


def export(folder, name, columns, rows):
    with (folder / (name + ".csv")).open(
        "w", newline="", encoding="utf-8-sig"
    ) as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([round(v, 7) if isinstance(v, float) else v for v in row])


def main(folder, n):
    if not __debug__ or not 1 <= n <= 3:
        raise ValueError("需要 1 至 3 对记录并启用断言")
    pairs = []
    table = []
    details = []
    ref_header, ref = load(folder / "A1.jsonl")
    for i in range(1, n + 1):
        tags = [s + str(i) for s in "AB"]
        left, right = [load(folder / (name + ".jsonl")) for name in tags]
        for tag, (meta, rows) in zip(tags, (left, right)):
            assert meta == dict(ref_header, baseline=tag.startswith("A"))
            verify(ref, rows)
        a, b = left[1], right[1]
        pairs.append((a, b))
        t, c, h, m = describe(a, a)
        u, v, j, k = describe(b, b)
        table.append([i, t, u, t / u, c, v, 100 * (1 - v / c), m, k, k - m, h, j])
        for key, x in a.items():
            y = b[key]
            details.append(
                [
                    i,
                    key,
                    x["sec"],
                    y["sec"],
                    x["sec"] / y["sec"],
                    x["cpu"],
                    y["cpu"],
                    x["n_det"],
                    y["n_det"],
                    y["distinct"],
                    y["layout_calls"],
                    y["rec_calls"],
                    y["lines"],
                    y["values"],
                    sum(x[f] == y[f] for f in FIELDS),
                    int(x["raw"] == y["raw"]),
                    int(x["unordered_set"] == y["unordered_set"]),
                    int(x["layout_raw"] == y["layout_raw"]),
                    int(x["rec_raw"] == y["rec_raw"]),
                ]
            )
    for row in table:
        print(row)
    print(
        "speed", median(x[3] for x in table), "cpu saving", median(x[6] for x in table)
    )
    if n < 3:
        return
    export(
        folder,
        "pairs",
        [
            "对次",
            "第十轮秒",
            "SDK秒",
            "提速倍数",
            "第十轮CPU秒",
            "SDK CPU秒",
            "CPU降幅%",
            "第十轮峰值MiB",
            "SDK峰值MiB",
            "峰值增量MiB",
            "第十轮检测识别摘要秒",
            "SDK检测识别摘要秒",
        ],
        table,
    )
    export(
        folder,
        "details",
        [
            "对次",
            "文件",
            "第十轮秒",
            "SDK秒",
            "提速倍数",
            "第十轮CPU秒",
            "SDK CPU秒",
            "原检测次数",
            "SDK检测次数",
            "不同检测图",
            "版面批次",
            "识别批次",
            "行",
            "FP32值",
            "文档一致项",
            "检测含重复次数一致",
            "检测集合一致",
            "版面一致",
            "识别一致",
        ],
        details,
    )

    def group(keys):
        stats = [(describe(a, keys), describe(b, keys)) for a, b in pairs]
        return [
            median(x[0] for x, y in stats),
            median(y[0] for x, y in stats),
            median(x[0] / y[0] for x, y in stats),
            median(y[0] - x[0] for x, y in stats),
            median(x[1] for x, y in stats),
            median(y[1] for x, y in stats),
            median(y[1] - x[1] for x, y in stats),
            sum(x[0] > y[0] for x, y in stats),
            sum(x[1] < y[1] for x, y in stats),
        ]

    cols = [
        "基准秒",
        "SDK秒",
        "提速倍数",
        "配对增量秒",
        "基准CPU秒",
        "SDK CPU秒",
        "配对CPU增量秒",
        "更快对数",
        "CPU增加对数",
    ]
    files = [[key, *group([key])] for key in ref]
    export(folder, "files", ["文件", *cols], files)
    by_type = [
        [label, len(keys), *group(keys)]
        for label, keys in [
            ("整批", list(ref)),
            ("慢文件", ["P06", "P07"]),
            ("其余35份", [k for k in ref if k not in ("P06", "P07")]),
            *[
                (title, [k for k in ref if k.startswith(p)])
                for p, title in [
                    ("P", "PDF"),
                    ("I", "图片"),
                    ("W", "DOCX"),
                    ("M", "Markdown"),
                ]
            ],
        ]
    ]
    export(folder, "groups", ["类别", "份数", *cols], by_type)
    print(*by_type, sep="\n")
    print("slower", [(r[0], r[4]) for r in files if r[4] > 0])
    print("higher CPU", [(r[0], r[7]) for r in files if r[7] > 0])
    print("CPU gate", all(x[5] <= x[4] for x in table))


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 3)
