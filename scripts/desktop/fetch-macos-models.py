"""Fetch the exact release models, using pinned public sources and resumable TAR ranges."""

import concurrent.futures
import hashlib
import http.client
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ARCHIVE = "https://lawverify.zhijing.fun/assets/mac-build-0.4.0-bf99946/models.tar"
MANIFEST = Path(__file__).with_name("macos-model-manifest.json")
CHUNK = 4 * 1024 * 1024


def verify(path, record):
    if path.stat().st_size != record["size"]:
        raise ValueError(f"size mismatch: {record['path']}")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != record["sha256"]:
        raise ValueError(f"digest mismatch: {record['path']}")


def public_source(part, record):
    request = urllib.request.Request(record["upstream"], headers={"User-Agent": "LawVerify-release"})
    with urllib.request.urlopen(request, timeout=90) as response, part.open("wb") as out:
        shutil.copyfileobj(response, out, CHUNK)
    verify(part, record)


def ranged_source(part, record):
    end = record["offset"] + record["size"] - 1
    for attempt in range(12):
        received = part.stat().st_size if part.exists() else 0
        if received == record["size"]:
            verify(part, record)
            return
        start = record["offset"] + received
        request = urllib.request.Request(
            ARCHIVE, headers={"Range": f"bytes={start}-{end}", "User-Agent": "LawVerify-release"}
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                expected_range = f"bytes {start}-{end}/687082496"
                if response.status != 206 or response.headers.get("Content-Range") != expected_range:
                    raise ValueError(f"unexpected range response for {record['path']}")
                with part.open("ab") as out:
                    shutil.copyfileobj(response, out, CHUNK)
            verify(part, record)
            return
        except (OSError, ValueError, http.client.HTTPException) as error:
            print(f"Retry {record['path']} ({attempt + 1}/12): {error}", flush=True)
            if part.exists() and part.stat().st_size >= record["size"]:
                part.unlink()
            time.sleep(min(30, 2 ** attempt))
    raise RuntimeError(f"Range transfer failed: {record['path']}")


def fetch(record):
    destination = ROOT / record["path"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_suffix(destination.suffix + ".part")
    if "upstream" in record:
        try:
            public_source(part, record)
            part.replace(destination)
            print(f"PASS upstream {record['path']}", flush=True)
            return
        except (OSError, ValueError, http.client.HTTPException) as error:
            print(f"Upstream unavailable; using verified archive range: {record['path']}: {error}", flush=True)
            part.unlink(missing_ok=True)
    ranged_source(part, record)
    part.replace(destination)
    print(f"PASS archive range {record['path']}", flush=True)


if __name__ == "__main__":
    ROOT = Path(sys.argv[1]).resolve()
    records = json.loads(MANIFEST.read_text(encoding="utf-8"))
    ROOT.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(fetch, records))
    print(f"Verified {len(records)} exact release files", flush=True)
