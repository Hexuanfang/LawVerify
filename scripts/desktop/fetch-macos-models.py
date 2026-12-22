"""Fetch the published retrieval models for testing the thin macOS packages."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
import http.client
import json
from pathlib import Path, PurePosixPath
import sys
import time
from urllib.request import Request, urlopen

MANIFEST = Path(__file__).with_name("macos-model-manifest.json")
ORIGIN = "https://lawverify.zhijing.fun"
SEGMENT = 8 * 1024 * 1024


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fetch(root, entry):
    relative = PurePosixPath(entry["path"])
    assert relative.parts[:2] == ("retrieval", "models") and len(relative.parts) == 4
    target = root.joinpath(*relative.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    size, expected = entry["size"], entry["sha256"]
    url = f"{ORIGIN}/api/web/models/{expected}/{relative.name}"
    for attempt in range(15):
        try:
            while (start := part.stat().st_size if part.exists() else 0) < size:
                end = min(start + SEGMENT - 1, size - 1)
                request = Request(url, headers={"Range": f"bytes={start}-{end}",
                                  "If-Range": f'"{expected}"', "Accept-Encoding": "identity",
                                  "User-Agent": "LawVerify-macOS-release-0.4.1"})
                with urlopen(request, timeout=60) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ValueError(f"Unexpected range for {relative}: {response.status}")
                    with part.open("ab") as stream:
                        while chunk := response.read(1024 * 1024):
                            stream.write(chunk)
                if part.stat().st_size != end + 1:
                    raise ValueError(f"Interrupted range for {relative}")
            if part.stat().st_size != size or digest(part) != expected:
                part.unlink()
                raise ValueError(f"Model digest mismatch: {relative}")
            part.replace(target)
            print(f"PASS {relative} {size} bytes", flush=True)
            return
        except (OSError, ValueError, http.client.HTTPException) as exc:
            print(f"Retry {relative}: {attempt + 1}/15 {exc}", flush=True)
            if part.exists() and part.stat().st_size > size:
                part.unlink()
            time.sleep(min(10, 1 + attempt))
    raise RuntimeError(f"Model download failed: {relative}")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["schemaVersion"] == 1 and len(manifest["files"]) == 4
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda entry: fetch(root, entry), manifest["files"]))
