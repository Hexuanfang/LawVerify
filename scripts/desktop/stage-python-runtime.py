"""组装桌面 Python 运行时和原生文档读取源码。"""

import argparse
from collections import defaultdict
from importlib.metadata import distributions
from importlib.util import cache_from_source, source_from_cache
import os
from pathlib import Path
import py_compile
import re
import shutil


RETIRED_INFERENCE_DISTRIBUTIONS = frozenset({
    "torch", "torchvision", "transformers", "docling-ibm-models", "rapidocr",
    "scipy", "sympy", "mpmath", "networkx", "safetensors", "matplotlib",
    "contourpy", "cycler", "kiwisolver",
})


def retired_entries(source, replace_docling=False):
    """按安装元数据识别废弃包，保留其他分发包共享的路径。"""
    owners = defaultdict(set)
    package_roots = defaultdict(set)
    retired = set()
    site_packages = [source / "Lib/site-packages", *source.glob("lib/python*/site-packages")]
    for site in site_packages:
        if not site.is_dir():
            continue
        if replace_docling:
            retired.add((site / "docling").relative_to(source))
        for distribution in distributions(path=[str(site)]):
            name = re.sub(r"[-_.]+", "-", distribution.metadata["Name"]).lower()
            for record in distribution.files or ():
                file = Path(os.path.abspath(distribution.locate_file(record)))
                if not file.is_relative_to(source):
                    continue
                relative = file.relative_to(source)
                owners[relative].add(name)
                if name in {"docling", "docling-slim"} and file.name == "entry_points.txt":
                    retired.add(relative)
                if file.is_relative_to(site) and file != site:
                    top = file.relative_to(site).parts[0]
                    if top != "__pycache__":
                        package_roots[(site / top).relative_to(source)].add(name)
    ignored = retired | {path for path, names in owners.items() if names <= RETIRED_INFERENCE_DISTRIBUTIONS}
    ignored.update(path for path, names in package_roots.items()
                   if names <= RETIRED_INFERENCE_DISTRIBUTIONS)
    return ignored


def source_backed_cache(directory):
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        return False
    for entry in directory.iterdir():
        if not entry.is_file() or entry.is_symlink() or entry.suffix != ".pyc":
            return False
        try:
            if not Path(source_from_cache(str(entry))).is_file():
                return False
        except ValueError:
            return False
    return True


def ignored_entries(source, directory, names, retired):
    directory = Path(directory)
    relative = directory.relative_to(source)
    ignored = {name for name in names if relative / name in retired}
    if (source / "python.exe").is_file():
        # Windows 运行时使用预编译扩展和 DLL，不需要 C/C++ 头文件及链接库。
        torch = Path("Lib/site-packages/torch")
        if relative == Path("."):
            ignored.update({"include", "libs"}.intersection(names))
        if relative == torch and "include" in names:
            ignored.add("include")
        if relative.is_relative_to(torch / "lib"):
            ignored.update(name for name in names if Path(name).suffix == ".lib")
    if "__pycache__" in names and source_backed_cache(directory / "__pycache__"):
        ignored.add("__pycache__")
    return ignored


def stage(source, destination, *, replace_docling=False):
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if not ((source / "python.exe").is_file() or (source / "bin/python3").is_file()):
        raise ValueError("未找到待组装的 Python 解释器")
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError("运行时源目录与目标目录必须分离")
    retired = retired_entries(source, replace_docling)
    shutil.copytree(
        source, destination, symlinks=True,
        ignore=lambda directory, names: ignored_entries(source, directory, names, retired),
    )


def precompile_parsing_dependencies(runtime):
    # 桌面后端以 -B 启动。仅在新暂存目录生成解析热路径的缓存，保留分发包源码。
    site = runtime / "Lib/site-packages"
    for package in ("pandas", "numpy", "docling_core", "pydantic", "pydantic_settings"):
        for source in sorted((site / package).rglob("*.py")):
            if {"tests", "test", "__pycache__"}.intersection(source.parts):
                continue
            if not source.resolve().is_relative_to(site.resolve()):
                raise ValueError(f"Dependency outside staged runtime: {source}")
            cache = cache_from_source(str(source))
            if os.name == "nt" and not cache.startswith("\\\\?\\"):
                # py_compile 还会在目标路径后追加临时文件名。
                cache = "\\\\?\\UNC\\" + cache[2:] if cache.startswith("\\\\") else "\\\\?\\" + cache
            py_compile.compile(
                str(source), cfile=cache, dfile=source.relative_to(runtime).as_posix(), doraise=True,
                invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--docling-source", type=Path)
    parser.add_argument("--precompile-parsing", action="store_true")
    args = parser.parse_args()
    stage(args.source, args.destination, replace_docling=args.docling_source is not None)
    if args.precompile_parsing:
        precompile_parsing_dependencies(args.destination.resolve())
    if args.docling_source is not None:
        shutil.copytree(
            args.docling_source,
            args.destination.parent / "docling",
            ignore=shutil.ignore_patterns("__pycache__", ".agents"),
        )


if __name__ == "__main__":
    main()
