"""保留 doclingrag.parsing 的导入路径，解析实现存放在 parsing/adapter。"""

from pathlib import Path

__path__ = [str(Path(__file__).resolve().parents[3] / "parsing" / "adapter")]
