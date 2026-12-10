"""按上游清单准备离线运行所需的四个模型。"""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen
from zipfile import ZipFile


def matches(path, entry):
    if not path.is_file() or path.stat().st_size != entry["bytes"]:
        return False
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest() == entry["sha256"]


def fetch(entry, candidate, url):
    limit = 128 * 1024 * 1024 if "archive_member" in entry else entry["bytes"]
    with urlopen(url, timeout=20) as response, candidate.open("wb") as stream:
        remaining = limit + 1
        while remaining and (chunk := response.read(min(remaining, 1024 * 1024))):
            stream.write(chunk)
            remaining -= len(chunk)
    if "archive_member" in entry:
        with candidate.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != entry["archive_sha256"]:
                raise ValueError("OCR 方向模型来源校验失败")
        with ZipFile(candidate) as archive:
            data = archive.read(entry["archive_member"])
        candidate.write_bytes(data)


def download(entry, candidate):
    primary = entry["url"]
    for url in (primary, entry.get("mirror", primary)):
        try:
            fetch(entry, candidate, url)
            if not matches(candidate, entry):
                raise ValueError("下载内容与模型清单不匹配")
            return
        except (URLError, TimeoutError, ValueError) as error:
            last_error = error
    raise ValueError(f'模型下载失败：{entry["file"]}。可用 --models 指定已校验的模型目录。') from last_error


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("target", type=Path)
    parser.add_argument("--models", type=Path)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[2]
    model_dir = args.target.resolve()
    if not model_dir.is_relative_to(project) or model_dir == project:
        parser.error("模型输出必须位于项目目录内")
    vendor = project / "document-parser/textualization"
    entries = [entry for entry in json.loads((vendor / "MODELS.json").read_bytes()) if entry["tier"] == "tiny"]
    entries.append(json.loads((vendor / "CLASSIFIER.json").read_bytes()))
    orientation = json.loads((vendor / "DOC_ORIENTATION.json").read_bytes())
    entries.append({**orientation, "file": f'{orientation["name"]}.onnx'})
    model_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=model_dir, prefix=".models-") as directory:
        for entry in entries:
            target = model_dir / entry["file"]
            if matches(target, entry):
                continue
            candidate = Path(directory) / entry["file"]
            if args.models is None:
                download(entry, candidate)
            else:
                shutil.copyfile(args.models / entry["file"], candidate)
            if not matches(candidate, entry):
                raise ValueError(f'模型校验失败：{entry["file"]}')
            candidate.replace(target)


if __name__ == "__main__":
    main()
