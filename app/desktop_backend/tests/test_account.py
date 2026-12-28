import io
import os
import socket
import ssl
import sys
import unittest
from http.client import HTTPSConnection
from urllib.error import URLError
from unittest.mock import Mock, patch

from desktop_backend import account
from desktop_backend.account import run_account
from desktop_backend.files import RequestError, encode


class AccountConnectionTest(unittest.TestCase):
    def test_saved_login_requires_confirmation_and_never_returns_resume_token(self):
        vault = {}

        def credential(origin, data=None):
            if data is not None:
                vault[origin] = data
            return vault.get(origin)

        with patch.object(account, "credential", credential), patch.object(account, "build_opener") as opener:
            response = opener.return_value.open.return_value
            response.code = 200
            response.read.return_value = encode({"success": True, "data": {
                "token": "access", "resumeToken": "private", "resumeUntil": "2099-01-01T00:00:00Z",
            }})
            identity = "user@example.test"
            login = run_account(io.BytesIO(encode({"action": "login", "body": {
                "email": identity, "autoLogin": True,
            }})))
            self.assertEqual(login["envelope"]["data"], {"token": "access"})
            saved = run_account(io.BytesIO(b'{"action":"saved-login"}'))
            self.assertEqual(saved["envelope"]["data"], {"identity": identity, "expired": False})
            self.assertEqual(opener.call_count, 1)
            self.assertEqual(run_account(io.BytesIO(b'{"action":"resume"}'))["status"], 401)
            self.assertEqual(opener.call_count, 1)
            resume = run_account(io.BytesIO(encode({"action": "resume", "body": {"identity": identity}})))
            self.assertEqual(resume["envelope"]["data"], {"token": "access"})
            self.assertEqual(opener.return_value.open.call_args.args[0].headers["Authorization"], "Bearer private")
            run_account(io.BytesIO(b'{"action":"forget-login"}'))
            self.assertIsNone(run_account(io.BytesIO(b'{"action":"saved-login"}'))["envelope"]["data"]["identity"])

    def test_expired_login_is_removed_before_network_access(self):
        with patch.object(account, "credential", return_value=encode({
            "identity": "user@example.test", "token": "expired", "until": "2000-01-01T00:00:00Z",
        })) as vault, patch.object(account, "build_opener") as opener:
            saved = run_account(io.BytesIO(b'{"action":"saved-login"}'))
            self.assertEqual(saved["envelope"]["data"], {"identity": None, "expired": True})
            self.assertEqual(vault.call_args.args[1], b"")
            opener.assert_not_called()

    def test_non_object_and_malformed_response_is_rejected(self):
        with patch("desktop_backend.account.build_opener") as opener:
            response = opener.return_value.open.return_value
            response.code = 200
            for raw in (b"null", b"[]", b'{"success":1}', b'{"success":true,"data":NaN}', b"[" * 1500 + b"]" * 1500):
                with self.subTest(raw=raw[:16]):
                    response.read.return_value = raw
                    with self.assertRaisesRegex(RequestError, "无效回执"):
                        run_account(io.BytesIO(b'{"action":"profile"}'))

    def test_handshake_eof_reconnects_once_before_sending_request(self):
        connection = account.HandshakeRetryHTTPSConnection("example.invalid", timeout=12)
        failed_socket = Mock()
        connection.sock = failed_socket
        context = ssl.create_default_context()
        replacement = Mock(wraps=context)
        with (patch.object(HTTPSConnection, "connect", side_effect=[ssl.SSLEOFError("handshake"), None]) as connect,
              patch("desktop_backend.account.ssl.create_default_context", return_value=replacement)):
            connection.connect()
        self.assertEqual(connect.call_count, 2)
        failed_socket.close.assert_called_once()
        replacement.set_ecdh_curve.assert_called_once_with("X25519")
        replacement.set_alpn_protocols.assert_called_once_with(["http/1.1"])
        self.assertIs(connection._context, replacement)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreater(connection.timeout, 0)
        self.assertLessEqual(connection.timeout, 12)

    def test_handshake_certificate_error_is_never_retried(self):
        connection = account.HandshakeRetryHTTPSConnection("example.invalid", timeout=12)
        with patch.object(HTTPSConnection, "connect", side_effect=ssl.SSLCertVerificationError("certificate")) as connect:
            with self.assertRaises(ssl.SSLCertVerificationError):
                connection.connect()
        connect.assert_called_once()

    def test_compatibility_handshake_failure_does_not_retry_again(self):
        connection = account.HandshakeRetryHTTPSConnection("example.invalid", timeout=12)
        with patch.object(HTTPSConnection, "connect", side_effect=ssl.SSLEOFError("handshake")) as connect:
            with self.assertRaises(ssl.SSLEOFError):
                connection.connect()
        self.assertEqual(connect.call_count, 2)

    def test_uses_handshake_retry_handler_only_on_macos_https(self):
        for platform, origin, expected in (
            ("darwin", "https://example.invalid", True),
            ("darwin", "http://127.0.0.1:8788", False),
            ("win32", "https://example.invalid", False),
        ):
            with (self.subTest(platform=platform, origin=origin),
                  patch.object(sys, "platform", platform),
                  patch.dict(os.environ, {"LAWVERIFY_ACCOUNT_URL": origin}, clear=True),
                  patch("desktop_backend.account.build_opener") as opener):
                response = opener.return_value.open.return_value
                response.read.return_value = b'{"success":false}'
                response.code = 401
                self.assertEqual(run_account(io.BytesIO(b'{"action":"profile"}'))["status"], 401)
                self.assertEqual(any(isinstance(handler, account.HandshakeRetryHTTPSHandler)
                                     for handler in opener.call_args.args), expected)

    def test_reports_transport_failure_without_exposing_exception_details(self):
        failures = [
            (URLError(ssl.SSLCertVerificationError("private-detail")), "证书校验失败"),
            (URLError(ssl.SSLEOFError("private-detail")), "安全连接被提前关闭"),
            (URLError(ssl.SSLError("private-detail")), "安全连接失败"),
            (URLError(socket.gaierror("private-detail")), "域名解析失败"),
            (URLError(TimeoutError("private-detail")), "连接超时"),
            (TimeoutError("private-detail"), "连接超时"),
            (URLError("private-detail"), "暂时无法连接平台账号服务"),
        ]
        for error, message in failures:
            with (self.subTest(error=repr(error)),
                  patch.dict(os.environ, {"LAWVERIFY_ACCOUNT_URL": "https://example.invalid"}),
                  patch("desktop_backend.account.build_opener") as opener):
                opener.return_value.open.side_effect = error
                with self.assertRaisesRegex(RequestError, message) as caught:
                    run_account(io.BytesIO(b'{"action":"profile"}'))
                self.assertNotIn("private-detail", str(caught.exception))
                opener.return_value.open.assert_called_once()
