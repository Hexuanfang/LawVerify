"""由 LawVerify 启动和监督原 Docling 分支的核验服务。"""

import os
import sys
from pathlib import Path
from threading import Thread


def exit_with_parent():
    # Go 消失时，关闭管道的写端，服务也会退出。
    try:
        while os.read(0, 1):
            pass
    finally:
        os._exit(0)


def main():
    directory = Path(__file__).resolve().parent
    sys.path[:0] = [str(directory), str(directory / "site-packages")]

    import uvicorn
    from web.provenance import create_app

    app = create_app()
    output = sys.stdout
    sys.stdout = sys.stderr
    Thread(target=exit_with_parent, daemon=True).start()

    class ManagedServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                print(self.servers[0].sockets[0].getsockname()[1], file=output, flush=True)

    config = uvicorn.Config(
        app, host="127.0.0.1", port=0,
        loop="asyncio", http="h11", ws="none", proxy_headers=False,
        access_log=False, use_colors=False,
    )
    ManagedServer(config).run()


if __name__ == "__main__":
    main()
