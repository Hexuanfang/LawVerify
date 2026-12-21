"""Verify HTTPS account transport with the Python interpreter from a macOS app bundle."""

import argparse
import io
import json
import os
import platform
import ssl
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.request import HTTPSHandler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="LawVerify.app/Contents/Resources/local-evidence-cpu")
    parser.add_argument("--baseline", action="store_true", help="Test the original 0.4.0 account behavior")
    args = parser.parse_args()
    bundle = args.bundle.resolve(strict=True)
    assert sys.platform == "darwin"
    assert Path(sys.prefix).resolve() == (bundle / "parsing/docling-cpu/runtime").resolve()
    sys.path.insert(0, str(bundle))
    from desktop_backend.account import run_account
    from desktop_backend.files import RequestError

    origin = "https://lawverify.zhijing.fun"
    os.environ["LAWVERIFY_ACCOUNT_URL"] = origin
    for variable in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        os.environ.pop(variable, None)

    def probe():
        profile = run_account(io.BytesIO(b'{"action":"profile"}'))
        login = run_account(io.BytesIO(b'{"action":"login","body":{}}'))
        assert (profile["status"], profile["envelope"]["error"]["code"]) == (401, "UNAUTHORIZED")
        assert (login["status"], login["envelope"]["error"]["code"]) == (400, "VALIDATION_ERROR")
        return {"profile": 401, "login": 400}

    result = {"architecture": platform.machine(), "python": sys.version.split()[0], "openssl": ssl.OPENSSL_VERSION}
    if args.baseline:
        try:
            result["normal"] = probe()
        except RequestError as error:
            result["normal"] = str(error)
    else:
        import truststore
        from desktop_backend.account import account_opener

        handler = next(h for h in account_opener(origin).handlers if isinstance(h, HTTPSHandler))
        assert isinstance(handler._context, truststore.SSLContext)
        assert handler._context.verify_mode == ssl.CERT_REQUIRED and handler._context.check_hostname
        result["normal"] = probe()

    # 模拟默认 OpenSSL 信任库不可用，TLS 仍要求证书校验。
    with patch.object(ssl, "_create_default_https_context", return_value=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)):
        if args.baseline:
            try:
                probe()
            except RequestError as error:
                assert "暂时无法连接平台账号服务" in str(error)
                result["empty_default_trust"] = str(error)
            else:
                raise AssertionError("Original TLS transport accepted a request with no trust roots")
        else:
            result["empty_default_trust"] = probe()

    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
