"""Compare TLS ClientHello sizes and a length-sensitive local relay without credentials."""

import json
import platform
import select
import socket
import ssl
import threading
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

HOST = "lawverify.zhijing.fun"
URL = f"https://{HOST}/api/account/profile"


def context(kind):
    ctx = ssl.create_default_context()
    ctx.set_alpn_protocols(["http/1.1"])
    if kind == "TLS1.2":
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    elif kind == "X25519":
        ctx.set_ecdh_curve("X25519")
    return ctx


def client_hello(ctx):
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    connection = ctx.wrap_bio(incoming, outgoing, server_hostname=HOST)
    try:
        connection.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return len(outgoing.read())


def direct_http(ctx, bypass_proxy=False):
    handlers = [HTTPSHandler(context=ctx)]
    if bypass_proxy:
        handlers.append(ProxyHandler({}))
    try:
        with build_opener(*handlers).open(URL, timeout=12) as response:
            return response.status
    except HTTPError as error:
        with error:
            return error.code
    except URLError as error:
        return f"{type(error.reason).__name__}: {error.reason}"


def read_exact(connection, size):
    data = bytearray()
    while len(data) < size:
        part = connection.recv(size - len(data))
        if not part:
            raise EOFError("incomplete record")
        data.extend(part)
    return bytes(data)


def relay_test(ctx):
    errors = []
    records = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(15)

        def relay():
            try:
                with listener.accept()[0] as downstream:
                    downstream.settimeout(15)
                    header = read_exact(downstream, 5)
                    record = header + read_exact(downstream, int.from_bytes(header[3:5], "big"))
                    records.append(len(record))
                    if len(record) > 1460:
                        return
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
            except (OSError, EOFError) as error:
                errors.append(str(error))

        thread = threading.Thread(target=relay, daemon=True)
        thread.start()
        try:
            with socket.create_connection(listener.getsockname(), timeout=12) as incoming:
                with ctx.wrap_socket(incoming, server_hostname=HOST) as secured:
                    secured.sendall(f"GET /api/account/profile HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n".encode())
                    result = secured.makefile("rb").readline().decode().strip()
        except ssl.SSLEOFError as error:
            result = f"{type(error).__name__}: {error}"
        thread.join(timeout=2)
    return {"record_bytes": records, "result": result, "relay_errors": errors}


def main():
    result = {"platform": platform.platform(), "architecture": platform.machine(), "openssl": ssl.OPENSSL_VERSION}
    result["contexts"] = {
        name: {"client_hello_bytes": client_hello(context(name)), "http": direct_http(context(name))}
        for name in ("default", "TLS1.2", "X25519")
    }
    result["direct"] = direct_http(context("default"), bypass_proxy=True)
    result["length_sensitive_relay"] = {name: relay_test(context(name)) for name in ("default", "X25519")}
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
