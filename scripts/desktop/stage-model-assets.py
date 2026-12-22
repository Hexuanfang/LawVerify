"""生成随轻量安装包交付的模型清单，并归档可独立下载的模型文件。"""

import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile


REQUIRED_FILES = {
    "retrieval/models/e5/model.onnx",
    "retrieval/models/e5/tokenizer.json",
    "retrieval/models/rerank/model.onnx",
    "retrieval/models/rerank/tokenizer.json",
}


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def stage(source, release, manifest):
    missing = sorted(name for name in REQUIRED_FILES if not (source / name).is_file())
    if missing:
        raise ValueError(f"Required model resources missing: {', '.join(missing)}")
    files = []
    for relative in sorted(REQUIRED_FILES):
        path = source / relative
        sha256 = digest(path)
        target = release / sha256 / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
                with path.open("rb") as raw:
                    shutil.copyfileobj(raw, stream)
            if digest(temporary) != sha256:
                raise ValueError(f"Model changed during staging: {path}")
            temporary.replace(target)
        if digest(target) != sha256:
            raise ValueError(f"Published asset checksum mismatch: {target}")
        files.append({"path": relative, "size": path.stat().st_size, "sha256": sha256})
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"schemaVersion": 1, "files": files},
                                   ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("release", type=Path)
    parser.add_argument("manifest", type=Path)
    options = parser.parse_args()
    stage(options.source.resolve(strict=True), options.release.resolve(), options.manifest.resolve())
