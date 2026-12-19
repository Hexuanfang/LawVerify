"""Stage LawVerify's Python code and non-code resources for a desktop release."""

import argparse
import importlib.util
import py_compile
import shutil
import subprocess
from pathlib import Path


PACKAGE_TREES = ("retrieval/doclingrag", "harness/evidence_harness", "parsing/adapter")
TOP_LEVEL_PACKAGES = ("desktop_backend", "document_review")
ENTRY_FILES = ("retrieval/run.py", "retrieval/evidence.cmd", "parsing/parse.py",
               "parsing/parse.cmd", "harness/config.example.toml")
THIRD_PARTY = Path("parsing/adapter/_glm_sdk")


def stage_file(source, destination, relative):
    target = destination / relative
    if relative.suffix == ".py":
        target = target.with_suffix(".pyc")
    target.parent.mkdir(parents=True, exist_ok=True)
    if relative.suffix == ".py":
        py_compile.compile(str(source / relative), str(target), dfile=relative.as_posix(),
                           doraise=True, optimize=0,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
    else:
        shutil.copy2(source / relative, target)


def stage(source, destination, harness_python):
    # 两个随包解释器都会加载同一份业务字节码。
    magic = subprocess.check_output([str(harness_python), "-I", "-B", "-c",
                                     "import importlib.util; print(importlib.util.MAGIC_NUMBER.hex())"],
                                    text=True).strip()
    if magic != importlib.util.MAGIC_NUMBER.hex():
        raise ValueError("The retrieval and Harness Python bytecode versions must match.")
    destination.mkdir(parents=True, exist_ok=True)
    if any(destination.iterdir()):
        raise ValueError("The release staging directory must be empty.")

    files = [source / relative for relative in ENTRY_FILES]
    for package in TOP_LEVEL_PACKAGES:
        modules = sorted((source / package).glob("*.py"))
        if not modules:
            raise ValueError(f"Python package missing: {package}")
        files.extend(modules)
    for package in PACKAGE_TREES:
        if not (source / package).is_dir():
            raise ValueError(f"Python package missing: {package}")
        for path in (source / package).rglob("*"):
            relative = path.relative_to(source)
            if relative.is_relative_to(THIRD_PARTY) or {"__pycache__", "tests"}.intersection(relative.parts):
                continue
            if path.is_file() and path.suffix != ".pyc":
                files.append(path)
    for path in sorted(files):
        stage_file(source, destination, path.relative_to(source))

    if any(destination.rglob("*.py")):
        raise ValueError("Python source found in staged LawVerify code.")
    shutil.copytree(source / THIRD_PARTY, destination / THIRD_PARTY,
                    ignore=shutil.ignore_patterns("__pycache__"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--harness-python", required=True, type=Path)
    args = parser.parse_args()
    stage(args.source.resolve(strict=True), args.destination.resolve(), args.harness_python.resolve(strict=True))


if __name__ == "__main__":
    main()
