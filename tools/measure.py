import hashlib
import json
from pathlib import Path
import sys

folder = Path(sys.argv[1])
sizes = {}
for pattern in ("*.exe", "*.dmg"):
    for path in sorted(folder.glob(pattern)):
        with path.open("rb") as file:
            sizes[path.name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(file, "sha256").hexdigest()}
print(json.dumps(sizes, indent=2))
assert sizes
