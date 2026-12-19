"""运行项目检索回归并保留真实裁判文书验收报告。"""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp


ROOT = Path(__file__).resolve().parents[2]
REPORT_ROOT = ROOT.parent / ".work" / "regression"
UNIT_TESTS = (
    "import sys, unittest; sys.path.insert(0,'retrieval'); "
    "unittest.main(module=None, argv=['unittest','discover','-s','retrieval/tests','-q'])"
)


def run_python(*args, **options):
    return subprocess.run([sys.executable, "-B", *args], cwd=ROOT, **options)


def check_stage(label, *args, **options):
    try:
        code = run_python(*args, **options).returncode
    except OSError as exc:
        print(f"{label}执行失败。{exc}", file=sys.stderr)
        return 2
    print(f"{label}退出码 {code}", flush=True)
    return code if code in (0, 1) else 2


def check_cjrc(report_path):
    try:
        result = run_python(
            "retrieval/tests/cjrc_acceptance.py",
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        code = result.returncode
        if code in (0, 1):
            report = json.loads(result.stdout)
            outcomes = [report[name]["passed"] for name in ("original", "court")]
            if any(type(passed) is not bool for passed in outcomes) or (code == 0) != all(outcomes):
                raise ValueError("CJRC 结果与门禁退出码不一致")
            report["exit_code"] = code
        else:
            report = {
                "exit_code": 2,
                "gate_exit_code": code,
                "error": result.stderr.strip() or "CJRC 门禁未生成可用结果",
            }
    except (OSError, ValueError, KeyError, TypeError) as exc:
        report = {"exit_code": 2, "error": str(exc)}

    with report_path.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(f"CJRC 门禁退出码 {report['exit_code']}，报告 {report_path}", flush=True)
    return report["exit_code"]


def main():
    try:
        REPORT_ROOT.mkdir(parents=True, exist_ok=True)
        report_path = Path(mkdtemp(prefix="run-", dir=REPORT_ROOT)) / "cjrc-acceptance.json"
        print(f"CJRC 报告将写入 {report_path}", flush=True)
        tests = check_stage("检索测试", "-c", UNIT_TESTS)
        example = check_stage(
            "随包示例评测", "retrieval/run.py", "evaluate",
            "--index", "retrieval/example/demo.sqlite", "--dataset", "retrieval/example/cases.jsonl",
            stdout=subprocess.DEVNULL,
        )
        cjrc = check_cjrc(report_path)
    except OSError as exc:
        print(f"回归报告写入失败。{exc}", file=sys.stderr)
        return 2
    return max(tests, example, cjrc)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
