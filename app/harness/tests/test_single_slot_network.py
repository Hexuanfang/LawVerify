import json
import os
import ssl
import unittest
from http.client import HTTPSConnection, RemoteDisconnected
from types import SimpleNamespace
from urllib.error import URLError
from unittest.mock import Mock, patch

from evidence_harness.adapters.http import PreSendHTTPSConnection, post_json
from evidence_harness.core.contracts import HarnessError


class SingleSlotNetworkTests(unittest.TestCase):
    def test_pre_send_reconnect_after_tls_eof_uses_remaining_timeout(self):
        diagnostics = {}
        connection = PreSendHTTPSConnection('example.com', timeout=3, diagnostics=diagnostics)
        with patch.object(HTTPSConnection, 'connect', side_effect=[ssl.SSLEOFError('closed'), None]) as connect:
            connection.connect()
        self.assertEqual(connect.call_count, 2)
        self.assertEqual(diagnostics['pre_send_reconnects'], 1)
        self.assertTrue(diagnostics['connected'])
        self.assertLessEqual(connection.timeout, 3)

    def test_certificate_failure_and_second_failure_are_not_retried(self):
        for errors, count in (([ssl.SSLCertVerificationError('bad')], 1),
                              ([ConnectionResetError('one'), ConnectionResetError('two')], 2)):
            connection = PreSendHTTPSConnection('example.com', timeout=3)
            with patch.object(HTTPSConnection, 'connect', side_effect=errors) as connect:
                with self.assertRaises(OSError) as error:
                    connection.connect()
                self.assertTrue(error.exception.before_send)
            self.assertEqual(connect.call_count, count)

    def test_expired_connect_budget_does_not_reconnect(self):
        connection = PreSendHTTPSConnection('example.com', timeout=1)
        with patch('evidence_harness.adapters.http.monotonic', side_effect=[0, 2]), \
                patch.object(HTTPSConnection, 'connect', side_effect=TimeoutError('late')) as connect:
            with self.assertRaises(TimeoutError):
                connection.connect()
        self.assertEqual(connect.call_count, 1)

    def test_connect_attempt_budget_preserves_remaining_response_timeout(self):
        connection = PreSendHTTPSConnection('example.com', timeout=30)
        observed = []
        def fake_connect():
            observed.append(connection.timeout)
            if len(observed) == 1:
                raise TimeoutError('first connection')
        with patch('evidence_harness.adapters.http.monotonic', side_effect=[0, 8, 9]), \
                patch.object(HTTPSConnection, 'connect', side_effect=fake_connect):
            connection.connect()
        self.assertEqual(observed, [8, 8])
        self.assertEqual(connection.timeout, 21)

    def test_connect_recovery_writes_one_post_and_one_original_request_id(self):
        connection = PreSendHTTPSConnection('example.com', timeout=30)
        socket = Mock()
        attempts = []
        def fake_connect():
            attempts.append(connection.timeout)
            if len(attempts) == 1:
                raise ConnectionResetError('before sending')
            connection.sock = socket
        with patch.object(HTTPSConnection, 'connect', side_effect=fake_connect):
            connection.request('POST', '/api/ai/chat/completions', body=b'{}',
                               headers={'X-Ai-Request-Id': 'original-uuid'})
        wire = b''.join(call.args[0] for call in socket.sendall.call_args_list)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(wire.count(b'POST /api/ai/chat/completions'), 1)
        self.assertEqual(wire.count(b'X-Ai-Request-Id: original-uuid'), 1)

    def test_only_refused_connection_is_known_not_sent(self):
        endpoint = SimpleNamespace(url='https://example.com/api/ai/chat/completions',
                                   key_env='LAWVERIFY_CLOUD_TOKEN', key=lambda: 'test-token')
        with patch.dict(os.environ, {'LAWVERIFY_DESKTOP_GATEWAY': '1'}), \
                patch('evidence_harness.adapters.http.build_opener') as opener:
            for error, expected in ((URLError(ConnectionRefusedError()), True), (URLError(ConnectionResetError()), False)):
                opener.return_value.open.side_effect = error
                with self.assertRaises(HarnessError) as failure:
                    post_json(endpoint, {'messages': []}, 2)
                self.assertEqual(failure.exception.before_send, expected)

    def test_post_send_disconnect_sends_one_request_and_is_not_retryable_on_gateway(self):
        endpoint = SimpleNamespace(url='https://example.com/api/ai/chat/completions',
                                   key_env='LAWVERIFY_CLOUD_TOKEN', key=lambda: 'test-token')
        diagnostic = {}
        with patch.dict(os.environ, {'LAWVERIFY_DESKTOP_GATEWAY': '1'}), \
                patch('evidence_harness.adapters.http.build_opener') as opener:
            opener.return_value.open.side_effect = RemoteDisconnected('after request write')
            with self.assertRaises(HarnessError) as failure:
                post_json(endpoint, {'messages': []}, 2, reconnect=True, diagnostics=diagnostic)
        self.assertEqual(failure.exception.code, 'NETWORK_ERROR')
        self.assertFalse(failure.exception.retryable)
        self.assertFalse(failure.exception.before_send)
        self.assertEqual(opener.return_value.open.call_count, 1)
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.header_items()[-1][1], diagnostic['request_id'])
        self.assertEqual(json.loads(request.data), {'messages': []})
        self.assertEqual(diagnostic['network_exception'], 'RemoteDisconnected')


if __name__ == '__main__':
    unittest.main()
