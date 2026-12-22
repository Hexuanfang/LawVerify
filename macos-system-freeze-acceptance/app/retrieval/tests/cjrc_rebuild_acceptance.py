"""从归档 DOCX 经默认建库入口重建四组索引并对照验收。"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from tempfile import mkdtemp
from zipfile import ZipFile

if __name__ == "__main__":
    tests_dir = Path(__file__).resolve().parent
    sys.path[:0] = [str(tests_dir), str(tests_dir.parent)]

from cjrc_acceptance import APP, FIXTURES, GROUPS, run_acceptance


ROOT = APP.parent
REPORT_ROOT = ROOT.parent / ".work" / "regression"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack_sources(destination, manifest):
    archive = FIXTURES / "source-docx.zip"
    if sha256(archive) != manifest["documents_archive_sha256"]:
        raise ValueError("原始 DOCX 归档 SHA-256 不符")
    with ZipFile(archive) as corpus:
        documents = json.loads(corpus.read("manifest.json"))
        members = {"manifest.json"} | {
            f"{group}/{source}" for group in GROUPS for source in documents[group]
        }
        if len(corpus.namelist()) != len(members) or set(corpus.namelist()) != members:
            raise ValueError("原件归档文件清单不符")
        for group in GROUPS:
            if len(documents[group]) != manifest["groups"][group]["source_documents"]:
                raise ValueError(f"{group} 原件数量不符")
            for source, digest in documents[group].items():
                relative = PurePosixPath(source)
                if (
                    relative.as_posix() != source or relative.is_absolute()
                    or relative.suffix != ".docx" or ".." in relative.parts
                    or "\\" in source or ":" in source
                ):
                    raise ValueError(f"{group} 原件相对路径无效。{source}")
                data = corpus.read(f"{group}/{source}")
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError(f"{group} 原件 SHA-256 不符。{source}")
                target = destination / group / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(data)
    return documents


def fragment_count(path, expected_sources):
    from doclingrag.index import open_index

    with open_index(path) as db:
        counts = dict(db.execute("SELECT source, count(*) FROM evidence GROUP BY source"))
    if counts.keys() != expected_sources.keys():
        raise ValueError(f"{path.name} 的索引来源与原件清单不符")
    return sum(counts.values())


def rebuild_indexes(run_dir, report):
    manifest = json.loads((FIXTURES / "manifest.json").read_bytes())
    materials = run_dir / "materials"
    documents = unpack_sources(materials, manifest)
    indexes = run_dir / "indexes"
    indexes.mkdir()
    shell = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    for group in GROUPS:
        original = FIXTURES / f"{group}.sqlite"
        if sha256(original) != manifest["groups"][group]["index_sha256"]:
            raise ValueError(f"{group} 对照索引 SHA-256 不符")

    for group in GROUPS:
        original = FIXTURES / f"{group}.sqlite"
        rebuilt = indexes / original.name
        build_log = run_dir / f"build-{group}.log"
        print(f"{group} 使用默认 build 建库", file=sys.stderr, flush=True)
        # 运行目录在仓库根目录的 .work 下，使用绝对路径传递给 app 的建库入口。
        command = [
            str(shell), "/d", "/c", r"retrieval\evidence.cmd", "build",
            "--corpus", str(materials / group),
            "--index", str(rebuilt),
        ]
        with build_log.open("xb") as log:
            result = subprocess.run(
                command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, timeout=240, check=False,
            )
        if result.returncode != 0:
            raise RuntimeError(f"{group} 默认建库退出 {result.returncode}，日志 {build_log}")

        report["groups"][group] = {
            "source_documents": len(documents[group]),
            "baseline_fragments": fragment_count(original, documents[group]),
            "rebuilt_fragments": fragment_count(rebuilt, documents[group]),
            "build_log": build_log.name,
        }
        manifest["groups"][group]["index_sha256"] = sha256(rebuilt)

    for name in (*GROUPS, "v19-holdout-court"):
        dataset = FIXTURES / f"{name}.jsonl"
        shutil.copyfile(dataset, indexes / dataset.name)
    (indexes / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return indexes


def main():
    output = None
    report = {"groups": {}, "passed": False}
    code = 2
    try:
        REPORT_ROOT.mkdir(parents=True, exist_ok=True)
        run_dir = Path(mkdtemp(prefix="cjrc-rebuild-", dir=REPORT_ROOT))
        output = run_dir / "cjrc-rebuild-acceptance.json"
        print(f"端到端报告 {output}", file=sys.stderr, flush=True)
        indexes = rebuild_indexes(run_dir, report)
        report["fragment_counts"] = {
            name: sum(group[f"{name}_fragments"] for group in report["groups"].values())
            for name in ("baseline", "rebuilt")
        }
        report["baseline"] = run_acceptance()
        report["rebuilt"] = run_acceptance(indexes)
        report["passed"] = all(
            report[index][mode]["passed"]
            for index in ("baseline", "rebuilt") for mode in ("original", "court")
        )
        code = 0 if report["passed"] else 1
    except Exception as exc:
        report["error"] = f"{type(exc).__name__} {exc}"
    report["exit_code"] = code
    if output is not None:
        try:
            with output.open("x", encoding="utf-8") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        except OSError as exc:
            print(f"端到端报告写入失败。{exc}", file=sys.stderr)
            return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
