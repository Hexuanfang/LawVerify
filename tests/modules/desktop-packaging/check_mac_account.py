"""Verify HTTPS account transport with the Python interpreter from a macOS app bundle."""

import argparse
import json
import os
import platform
import select
import socket
import ssl
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from unittest.mock import patch


HOST = "lawverify.zhijing.fun"


def read_exact(connection, size):
    data = bytearray()
    while len(data) < size:
        part = connection.recv(size - len(data))
        if not part:
            raise EOFError("Incomplete TLS record")
        data.extend(part)
    return bytes(data)


@contextmanager
def handshake_limited_proxy():
    """Simulate an HTTP CONNECT relay which closes TLS records larger than 1460 bytes."""
    records = []
    errors = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(20)

        def serve():
            try:
                for _ in range(2):
                    try:
                        downstream, _ = listener.accept()
                    except TimeoutError:
                        return
                    listener.settimeout(5)
                    with downstream:
                        downstream.settimeout(12)
                        with downstream.makefile("rb") as headers:
                            assert headers.readline().startswith(f"CONNECT {HOST}:443 ".encode())
                            while line := headers.readline():
                                if line in (b"\r\n", b"\n"):
                                    break
                        downstream.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                        header = read_exact(downstream, 5)
                        record = header + read_exact(downstream, int.from_bytes(header[3:5], "big"))
                        records.append(len(record))
                        if len(record) > 1460:
                            continue
                        with socket.create_connection((HOST, 443), timeout=12) as upstream:
                            upstream.sendall(record)
                            peers = {upstream: downstream, downstream: upstream}
                            while True:
                                readable, _, _ = select.select(list(peers), [], [], 12)
                                if not readable:
                                    return
                                for source in readable:
                                    data = source.recv(65536)
                                    if not data:
                                        return
                                    peers[source].sendall(data)
            except (AssertionError, OSError, EOFError) as error:
                errors.append(str(error))

        thread = Thread(target=serve, daemon=True)
        thread.start()
        port = listener.getsockname()[1]
        environment = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        environment["https_proxy"] = f"http://127.0.0.1:{port}"
        with patch.dict(os.environ, environment, clear=True):
            yield records
        thread.join(timeout=10)
        assert not thread.is_alive() and not errors, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="LawVerify.app/Contents/Resources/local-evidence-cpu")
    parser.add_argument("--baseline", action="store_true", help="Verify the original handshake EOF on 0.4.0")
    parser.add_argument("--simulate-handshake-eof", action="store_true", help="Exercise a length-sensitive TLS relay")
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    assert sys.platform == "darwin"
    assert Path(sys.prefix).resolve() == (bundle / "parsing/docling-cpu/runtime").resolve()
    sys.path.insert(0, str(bundle))
    from desktop_backend.files import RequestError

    os.environ.pop("LAWVERIFY_ACCOUNT_URL", None)

    actions = (("profile", b'{"action":"profile"}', 401, "UNAUTHORIZED"),
               ("login", b'{"action":"login","body":{}}', 400, "VALIDATION_ERROR"))
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-u", "-c",
               "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module('desktop_backend', run_name='__main__')",
               "account"]

    def probe(payload, status, code):
        completed = subprocess.run(command, cwd=bundle, input=payload, capture_output=True, timeout=45)
        if completed.returncode:
            raise RequestError(completed.stderr.decode("utf-8", errors="replace").strip())
        reply = json.loads(completed.stdout)
        assert (reply["status"], reply["envelope"]["error"]["code"]) == (status, code)
        return status

    result = {"architecture": platform.machine(), "python": sys.version.split()[0], "openssl": ssl.OPENSSL_VERSION}
    try:
        result["normal"] = {action: probe(payload, status, code) for action, payload, status, code in actions}
    except RequestError as error:
        if not args.baseline:
            raise
        result["normal"] = str(error)

    if args.baseline or args.simulate_handshake_eof:
        result["length_sensitive_relay"] = {}
        for action, payload, status, code in actions:
            with handshake_limited_proxy() as records:
                if args.baseline:
                    try:
                        probe(payload, status, code)
                    except RequestError as error:
                        assert "暂时无法连接平台账号服务" in str(error)
                        outcome = str(error)
                    else:
                        raise AssertionError("Original account transport did not reproduce the handshake error")
                    assert len(records) == 1 and records[0] > 1460, records
                else:
                    outcome = probe(payload, status, code)
                    assert len(records) == 2 and records[0] > 1460 >= records[1], records
            result["length_sensitive_relay"][action] = {"record_bytes": records, "result": outcome}
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
