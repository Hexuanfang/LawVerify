"""在检索运行环境中启动一次核验使用的回环服务。"""

import os
import sys
from importlib import import_module
from pathlib import Path
from threading import Thread

def main(index, ready):
    # 随包 Python 使用隔离的搜索路径，显式加入项目根目录。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from retrieval.doclingrag.http_search import create_server

    # Windows 下先完成 NumPy 初始化，避免其首次加载与后台 stdin 管道读取相互等待。
    if os.name == "nt":
        import_module("numpy")

    with create_server(Path(index), os.environ["LOCAL_SEARCH_TOKEN"], 0, preload=True) as server:
        ready = Path(ready)
        pending = ready.with_suffix(".tmp")
        pending.write_text(str(server.server_port), encoding="ascii")
        pending.replace(ready)
        def shutdown_on_parent_exit():
            sys.stdin.buffer.read(1)
            server.shutdown()

        Thread(target=shutdown_on_parent_exit, daemon=True).start()
        server.serve_forever(poll_interval=0.05)


if __name__ == "__main__":
    main(*sys.argv[1:])
