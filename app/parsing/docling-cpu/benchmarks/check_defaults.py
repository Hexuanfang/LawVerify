"""对比未指定解析参数的两次输出。"""

import json
import sys
from pathlib import Path


def load(path):
    meta, *items = [json.loads(s) for s in path.read_text("utf8").splitlines()]
    assert len(items) == len(meta["input_hashes"]) == 37
    assert set(meta["input_hashes"]) == {row["k"] for row in items}
    assert meta["threads"] == meta["layout_batch"] == 4
    return meta, items


def main(folder):
    if not __debug__:
        raise RuntimeError("必须启用断言")
    a, left = load(folder / "default-A.jsonl")
    b, right = load(folder / "default-B.jsonl")
    assert a["baseline"] and b == dict(a, baseline=False)
    for x, y in zip(left, right):
        for key in ("k", "doc", "md", "rich", "bbox", "cell", "score"):
            assert x[key] == y[key], (x["k"], key)
    for name in ("sec", "cpu", "peak"):
        agg = max if name == "peak" else sum
        old, new = (agg(r[name] for r in batch) for batch in (left, right))
        print(name, old, new, "ratio", old / new, "saving", 1 - new / old)
    print("37 x 6 OK")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
