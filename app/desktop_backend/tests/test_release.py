import json
import os
import subprocess
import sys
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from desktop_backend.files import RequestError
from desktop_backend.release import latest_release_version


class ReleaseCheckTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.payload = {"success": True, "data": None}
        self.status = 200
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.requests.append((self.path, self.headers.get("Authorization")))
                self.send_response(fixture.status)
                self.end_headers()
                self.wfile.write(json.dumps(fixture.payload).encode())

            def log_message(self, *_):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.enterContext(patch.dict(os.environ, {"LAWVERIFY_ACCOUNT_URL": f"http://127.0.0.1:{server.server_port}"}))

    def test_matches_platform_arch_and_stable_channel_without_credentials(self):
        for platform, arch in [("win32", "x64"), ("darwin", "x64"), ("darwin", "arm64")]:
            self.payload["data"] = {"platform": platform, "arch": arch, "channel": "stable", "version": "0.3.10"}
            self.assertEqual(latest_release_version(platform, arch), "0.3.10")
            self.assertEqual(self.requests[-1], (f"/api/web/releases/latest?platform={platform}&arch={arch}&channel=stable", None))

    def test_no_match_or_test_release_is_hidden(self):
        self.assertIsNone(latest_release_version("win32", "x64"))
        self.payload["data"] = {"platform": "darwin", "arch": "x64", "channel": "test", "version": "1.0.0"}
        self.assertIsNone(latest_release_version("darwin", "x64"))
        self.payload["data"]["channel"] = "stable"
        self.assertIsNone(latest_release_version("darwin", "arm64"))
        self.assertIsNone(latest_release_version("win32", "x64"))
        before = len(self.requests)
        self.assertIsNone(latest_release_version("linux", "x64"))
        self.assertEqual(len(self.requests), before)

    def test_version_query_waits_up_to_five_minutes(self):
        with patch("desktop_backend.release.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.return_value = b'{"success":true,"data":null}'
            self.assertIsNone(latest_release_version("win32", "x64"))
            self.assertEqual(opener.return_value.open.call_args.kwargs["timeout"], 300)

    def test_service_failure_and_malformed_envelope(self):
        self.payload = {"success": True}
        with self.assertRaises(RequestError):
            latest_release_version("win32", "x64")
        self.status = 503
        with self.assertRaises(RequestError):
            latest_release_version("win32", "x64")

    def test_one_shot_desktop_entrypoint(self):
        self.payload["data"] = {"platform": "win32", "arch": "x64", "channel": "stable", "version": "0.3.10"}
        result = subprocess.run([
            sys.executable, "-I", "-B", "-X", "utf8", "-u", "-c",
            "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module('desktop_backend', run_name='__main__')",
            "check-release", "win32", "x64",
        ], cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=20, check=True)
        self.assertEqual(json.loads(result.stdout), "0.3.10")
