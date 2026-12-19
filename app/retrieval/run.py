"""启动本地证据查询、建库和文书核验。"""

import sys
from pathlib import Path

if __name__ == "__main__":
    project = Path(__file__).resolve().parent
    if len(sys.argv) > 1 and sys.argv[1] == "document":
        sys.path.insert(0, str(project.parent))
        del sys.argv[1]
        from document_review.__main__ import main

        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        raise SystemExit(main())
    else:
        sys.path.insert(0, str(project))
        from doclingrag.__main__ import main

        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        raise SystemExit(main())
