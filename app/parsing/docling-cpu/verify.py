"""核对交付文件清单。只读。不会还原或删除文件。"""

import hashlib
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent
    manifest = root / "SHA256SUMS"
    count = 0
    failed = 0
    with manifest.open(encoding="utf8") as entries:
        for line in entries:
            expected, name = line.rstrip("\n").split("  ", 1)
            file = root / name
            if not file.resolve().is_relative_to(root):
                raise ValueError(name)
            try:
                with file.open("rb") as data:
                    digest = hashlib.file_digest(data, "sha256").hexdigest()
            except OSError:
                digest = ""
            if digest != expected:
                print("MISMATCH", name)
                failed += 1
            count += 1
    print(f"files={count} mismatch={failed}")
    if not count or failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
