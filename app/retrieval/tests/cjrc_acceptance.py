"""运行四组真实 CJRC 裁判文书的双口径回归验收。"""

import hashlib
import json
import math
import sys
from contextlib import ExitStack
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "cjrc"
GROUPS = ("v17", "v18", "v19", "v19-holdout")
TOP_K = 5
P95_LIMIT_MS = 20


def read_cases(path, expected_digest):
    data = path.read_bytes()
    plain = data.replace(b"\r\n", b"\n")
    # 允许检出的行尾转换，同时核对题标正文。
    digests = {hashlib.sha256(content).hexdigest() for content in (
        data, plain, plain.replace(b"\n", b"\r\n"),
    )}
    if expected_digest not in digests:
        raise ValueError(f"题标 SHA-256 不符，{path.name}")
    return [json.loads(line) for line in data.splitlines()]


def p95(samples):
    return sorted(samples)[math.ceil(0.95 * len(samples)) - 1]


def score(db, dataset, rows, results):
    from doclingrag import evaluate

    pending = iter(zip(rows, results, strict=True))

    def replay(connection, query, limit, source, **_models):
        row, result = next(pending)
        if connection is not db or (query, limit, source) != (row["query"], TOP_K, row["source"]):
            raise ValueError(f"查询顺序或来源不一致，{dataset.name}")
        return result

    # 官方评测函数复用同一批已计时结果，每道题只运行一次检索。
    with patch.object(evaluate, "search", replay):
        report = evaluate.evaluate(db, dataset, TOP_K)
    if next(pending, None) is not None:
        raise ValueError(f"题标与计时记录的题数不一致，{dataset.name}")
    return report


def summarize(groups, pooled_p95, group_p95):
    positive = sum(group["positive_queries"] for group in groups.values())
    negative = sum(group["negative_queries"] for group in groups.values())
    false_returns = sum(group["false_return_queries"] for group in groups.values())
    correct = sum(group["correct_fragments"] for group in groups.values())
    returned = sum(group["returned_fragments"] for group in groups.values())
    recall = math.fsum(
        group["final_recall_at_k"] * group["positive_queries"] for group in groups.values()
    ) / positive
    precision = correct / returned if returned else 0
    checks = [
        ("overall", "recall_at_5", recall, ">", 0.95, recall > 0.95),
        ("overall", "precision", precision, ">=", 0.95, precision >= 0.95),
        ("overall", "false_return_queries", false_returns, "==", 0, false_returns == 0),
    ]
    checks.extend(
        (name, "p95_ms", value, "<=", P95_LIMIT_MS, value <= P95_LIMIT_MS)
        for name, value in (("overall", pooled_p95), *group_p95.items())
    )
    violations = [
        {"group": name, "metric": metric, "actual": actual, "operator": operator, "threshold": threshold}
        for name, metric, actual, operator, threshold, passed in checks if not passed
    ]
    return {
        "recall_at_5": recall,
        "positive_queries": positive,
        "false_return_queries": false_returns,
        "negative_queries": negative,
        "negative_false_return_rate": false_returns / negative,
        "precision": precision,
        "p95_ms": round(pooled_p95, 2),
        "group_p95_ms": {name: round(value, 2) for name, value in group_p95.items()},
        "groups": {
            name: {
                "recall_at_5": group["final_recall_at_k"],
                "positive_queries": group["positive_queries"],
                "negative_queries": group["negative_queries"],
                "false_return_queries": group["false_return_queries"],
                "precision": group["precision"],
                "p95_ms": round(group_p95[name], 2),
            }
            for name, group in groups.items()
        },
        "violations": violations,
        "passed": not violations,
    }


def run_acceptance(fixtures=None):
    from doclingrag.__main__ import _query_models
    from doclingrag.index import STRUCTURED_INDEX_VERSION, open_index, search

    fixtures = FIXTURES if fixtures is None else fixtures
    manifest = json.loads((fixtures / "manifest.json").read_bytes())
    datasets = {name: fixtures / f"{name}.jsonl" for name in GROUPS}
    rows = {
        name: read_cases(datasets[name], manifest["groups"][name]["dataset_sha256"])
        for name in GROUPS
    }
    court_dataset = fixtures / "v19-holdout-court.jsonl"
    court_rows = read_cases(court_dataset, manifest["court_dataset_sha256"])
    holdout = rows["v19-holdout"]
    revised = holdout.copy()
    revised[5] = dict(holdout[5], relevant=[])
    if not holdout[5]["relevant"] or court_rows != revised:
        raise ValueError("法院认定版仅可将角色留出组第 6 题改为无答案")
    if sum(map(len, rows.values())) != 116 or any(
        len(rows[name]) != manifest["groups"][name]["questions"] for name in GROUPS
    ):
        raise ValueError("四组题数与发布时记录不一致")

    times = {}
    results = {}
    with ExitStack() as stack:
        indexes = {}
        for name in GROUPS:
            path = fixtures / f"{name}.sqlite"
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if digest != manifest["groups"][name]["index_sha256"]:
                raise ValueError(f"索引 SHA-256 不符，{path.name}")
            db = stack.enter_context(open_index(path))
            if db.execute("PRAGMA user_version").fetchone()[0] != STRUCTURED_INDEX_VERSION:
                raise ValueError(f"结构化索引版本不符，{path.name}")
            indexes[name] = db

        models = _query_models(indexes[GROUPS[0]])
        if models["encoder"].fingerprint != manifest["encoder_fingerprint"]:
            raise ValueError("验收索引对应的 E5 指纹不符")
        for name, db in indexes.items():
            warm = rows[name][0]
            search(db, warm["query"], TOP_K, warm["source"], **models)
        for name, db in indexes.items():
            elapsed = times[name] = []
            matches = results[name] = []
            for row in rows[name]:
                started = perf_counter_ns()
                result = search(db, row["query"], TOP_K, row["source"], **models)
                elapsed.append((perf_counter_ns() - started) / 1_000_000)
                matches.append(result)

        original = {
            name: score(db, datasets[name], rows[name], results[name])
            for name, db in indexes.items()
        }
        court = dict(original)
        court["v19-holdout"] = score(
            indexes["v19-holdout"], court_dataset, court_rows, results["v19-holdout"]
        )

    pooled_p95 = p95([sample for elapsed in times.values() for sample in elapsed])
    group_p95 = {name: p95(elapsed) for name, elapsed in times.items()}
    return {
        "original": summarize(original, pooled_p95, group_p95),
        "court": summarize(court, pooled_p95, group_p95),
    }


def main():
    try:
        report = run_acceptance()
    except Exception as exc:
        print(f"回归验收运行失败。{type(exc).__name__} {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["original"]["passed"] and report["court"]["passed"] else 1


if __name__ == "__main__":
    sys.path.insert(0, str(APP))
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
