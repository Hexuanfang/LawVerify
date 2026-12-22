import os
import ssl
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_backend import platform_tls


class BundledCertificateTest(unittest.TestCase):
    def setUp(self):
        prefix = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ca = prefix / "ssl" / "cacert.pem"
        self.ca.parent.mkdir()
        self.ca.write_text("certificate fixture", encoding="utf-8")
        self.enterContext(patch.object(sys, "prefix", str(prefix)))

    def test_uses_relocated_ca_when_macos_default_paths_are_missing(self):
        missing = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/build/ssl/cert.pem",
                                         "SSL_CERT_DIR", "/build/ssl/certs")
        with (patch.object(sys, "platform", "darwin"), patch.dict(os.environ, {}, clear=True),
              patch("desktop_backend.platform_tls.ssl.get_default_verify_paths", return_value=missing) as paths):
            platform_tls.configure_bundled_ca()
            platform_tls.configure_bundled_ca()
            self.assertEqual(os.environ["SSL_CERT_FILE"], str(self.ca))
            paths.assert_called_once()

    def test_preserves_explicit_ca_and_default_trust_paths(self):
        for environment, cafile, capath in (
            ({"SSL_CERT_FILE": "/custom/cert.pem"}, None, None),
            ({"SSL_CERT_DIR": "/custom/certs"}, None, None),
            ({}, "/system/cert.pem", None),
            ({}, None, "/system/certs"),
        ):
            paths = ssl.DefaultVerifyPaths(cafile, capath, "SSL_CERT_FILE", "/build/ssl/cert.pem",
                                           "SSL_CERT_DIR", "/build/ssl/certs")
            with (self.subTest(environment=environment, cafile=cafile, capath=capath),
                  patch.object(sys, "platform", "darwin"), patch.dict(os.environ, environment, clear=True),
                  patch("desktop_backend.platform_tls.ssl.get_default_verify_paths", return_value=paths)):
                platform_tls.configure_bundled_ca()
                self.assertEqual(dict(os.environ), environment)

    def test_does_not_configure_missing_bundle_or_windows(self):
        missing = ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/build/ssl/cert.pem",
                                         "SSL_CERT_DIR", "/build/ssl/certs")
        with (patch.object(sys, "platform", "win32"), patch.dict(os.environ, {}, clear=True),
              patch("desktop_backend.platform_tls.ssl.get_default_verify_paths", return_value=missing) as paths):
            platform_tls.configure_bundled_ca()
            self.assertNotIn("SSL_CERT_FILE", os.environ)
            paths.assert_not_called()

        self.ca.unlink()
        with (patch.object(sys, "platform", "darwin"), patch.dict(os.environ, {}, clear=True),
              patch("desktop_backend.platform_tls.ssl.get_default_verify_paths", return_value=missing)):
            platform_tls.configure_bundled_ca()
            self.assertNotIn("SSL_CERT_FILE", os.environ)
