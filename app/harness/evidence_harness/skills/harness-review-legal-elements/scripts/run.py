"""单独运行本 Skill 的接口调用或本地验收。"""

from pathlib import Path
import sys


if __name__ == "__main__":
    skill_dir = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(skill_dir.parents[2]))
    from evidence_harness.runtime.skill_runner import main

    raise SystemExit(main(skill_dir))
