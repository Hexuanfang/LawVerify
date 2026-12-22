"""校验 Docling 测试资源包，并将缺失的数据恢复到原有路径。"""

import argparse
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
from shutil import copyfileobj
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "tests/resources/docling-test-data.json"
DOCLING_ROOT = ROOT / "app/parsing/docling-cpu"
DATA_DIRECTORIES = (PurePosixPath("tests/data"), PurePosixPath("docs/examples/data"))


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def restore(archive, manifest, destination):
    if digest(archive) != manifest["sha256"]:
        raise ValueError(f"资源包 SHA-256 校验失败：{archive}")

    destination = destination.resolve()
    with ZipFile(archive) as resources:
        entries = resources.infolist()
        if (len(entries) != manifest["file_count"]
                or sum(entry.file_size for entry in entries) != manifest["uncompressed_bytes"]):
            raise ValueError("资源包文件数量或大小与清单不符")

        missing = []
        targets = set()
        for entry in entries:
            name = PurePosixPath(entry.filename)
            target = destination / name
            resolved = target.resolve()
            if (entry.is_dir() or name.as_posix() != entry.filename or "\\" in entry.filename
                    or name.is_absolute() or ".." in name.parts
                    or not any(directory in name.parents for directory in DATA_DIRECTORIES)
                    or not resolved.is_relative_to(destination) or resolved in targets):
                raise ValueError(f"资源包含有无效或重复路径：{entry.filename}")
            targets.add(resolved)
            if not target.exists():
                missing.append((entry, target))
                continue
            with resources.open(entry) as source:
                if not target.is_file() or digest(target) != file_digest(source, "sha256").hexdigest():
                    raise ValueError(f"本地资源与清单不一致，请先保留并检查：{target}")

        # 完整检查已有文件后才恢复缺失文件，独占创建避免覆盖本地修改。
        for entry, target in missing:
            target.parent.mkdir(parents=True, exist_ok=True)
            with resources.open(entry) as source:
                output = target.open("xb")
                try:
                    with output:
                        copyfileobj(source, output)
                except BaseException:
                    target.unlink(missing_ok=True)
                    raise

    print(f"Docling 测试资源共 {len(entries)} 个，恢复 {len(missing)} 个，校验通过。")


def main():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=MANIFEST.parent / "docling" / manifest["archive"])
    parser.add_argument("--docling-root", type=Path, default=DOCLING_ROOT)
    args = parser.parse_args()
    try:
        restore(args.archive, manifest, args.docling_root)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Docling 测试资源恢复失败：{error}\n")


if __name__ == "__main__":
    main()
