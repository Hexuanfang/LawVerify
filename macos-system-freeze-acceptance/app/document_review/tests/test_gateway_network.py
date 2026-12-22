import json
import unittest
from http.client import HTTPConnection, HTTPSConnection
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

from document_review import paragraph_marker
from evidence_harness.adapters import qwen
from evidence_harness.adapters.http import PreSendHTTPSConnection


class GatewayNetworkTests(unittest.TestCase):
    def test_marker_only_enables_recovery_for_online_https(self):
        with (patch.dict('os.environ', {'LAWVERIFY_DESKTOP_GATEWAY': '1'}),
              patch('desktop_backend.gateway.gateway_origin', return_value='https://example.com'),
              patch('desktop_backend.gateway.gateway_token', return_value='test-token')):
            for enabled, connection in ((False, HTTPSConnection), (True, PreSendHTTPSConnection)):
                with patch.object(paragraph_marker, '_ENABLE_GATEWAY_PRE_SEND_RECONNECT', enabled):
                    self.assertIs(paragraph_marker.QwenParagraphMarker('https://example.com').connection, connection)
        with (patch.dict('os.environ', {'LAWVERIFY_DESKTOP_GATEWAY': '0'}),
              patch.object(paragraph_marker, '_ENABLE_GATEWAY_PRE_SEND_RECONNECT', True)):
            self.assertIs(paragraph_marker.QwenParagraphMarker('http://127.0.0.1').connection, HTTPConnection)
            self.assertIs(paragraph_marker.QwenParagraphMarker('https://127.0.0.1').connection, HTTPSConnection)

    def test_marker_recovery_sends_only_original_post(self):
        socket = Mock()
        socket.makefile.return_value = BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}')
        attempts = []

        def connect(connection):
            attempts.append(connection.timeout)
            if len(attempts) == 1:
                raise TimeoutError('first connection')
            connection.sock = socket

        with (patch.dict('os.environ', {'LAWVERIFY_DESKTOP_GATEWAY': '1'}),
              patch('desktop_backend.gateway.gateway_origin', return_value='https://example.com'),
              patch('desktop_backend.gateway.gateway_token', return_value='test-token'),
              patch.object(paragraph_marker, '_ENABLE_GATEWAY_PRE_SEND_RECONNECT', True),
              patch.object(HTTPSConnection, 'connect', new=connect),
              patch.object(paragraph_marker, 'uuid4', return_value='original-id')):
            marker = paragraph_marker.QwenParagraphMarker('https://example.com')
            result = marker.request({'max_completion_tokens': 8, 'messages': []}, timeout=120, enforce_deadline=True)
        wire = b''.join(call.args[0] for call in socket.sendall.call_args_list)
        self.assertEqual(result, b'{}')
        self.assertEqual(attempts, [8, 8])
        self.assertEqual(wire.count(b'POST /api/ai/chat/completions'), 1)
        self.assertEqual(wire.count(b'X-Ai-Request-Id: original-id'), 1)
        self.assertEqual(json.loads(wire.split(b'\r\n\r\n')[1]), {'max_tokens': 8, 'messages': []})

    def test_qwen_recovery_scope_keeps_existing_transport_contract(self):
        cases = [(False, 'https://example.com', 'LAWVERIFY_CLOUD_TOKEN', '1', False),
                 (True, 'https://example.com', 'LAWVERIFY_CLOUD_TOKEN', '1', True),
                 (True, 'http://127.0.0.1', 'LAWVERIFY_CLOUD_TOKEN', '1', False),
                 (True, 'https://example.com', 'DASHSCOPE_API_KEY', '0', False)]
        for enabled, url, key_env, gateway, expected in cases:
            with self.subTest(enabled=enabled, url=url, key_env=key_env):
                endpoint = SimpleNamespace(url=url, key_env=key_env)
                settings = SimpleNamespace(model=endpoint, model_id='qwen3.8-flash')
                transport = Mock(return_value={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]})
                with (patch.dict('os.environ', {'LAWVERIFY_DESKTOP_GATEWAY': gateway}),
                      patch.object(qwen, '_ENABLE_GATEWAY_PRE_SEND_RECONNECT', enabled),
                      patch.object(qwen, 'post_json', transport)):
                    self.assertEqual(qwen.Qwen(settings, transport=transport).call('assess', {'evidence': []}, 60), {})
                self.assertEqual(transport.call_args.kwargs.get('reconnect', False), expected)

    def test_custom_qwen_transport_does_not_require_gateway_endpoint_fields(self):
        settings = SimpleNamespace(model=SimpleNamespace(timeout=30), model_id='qwen3.8-flash')
        transport = Mock(return_value={'choices': [{'finish_reason': 'stop', 'message': {'content': '{}'}}]})
        with (patch.dict('os.environ', {'LAWVERIFY_DESKTOP_GATEWAY': '1'}),
              patch.object(qwen, '_ENABLE_GATEWAY_PRE_SEND_RECONNECT', True)):
            self.assertEqual(qwen.Qwen(settings, transport=transport).call('assess', {'evidence': []}, 60), {})
        self.assertEqual(transport.call_args.kwargs, {})


if __name__ == '__main__':
    unittest.main()
