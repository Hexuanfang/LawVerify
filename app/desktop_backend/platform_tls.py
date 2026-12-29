import os
import ssl
import sys
from pathlib import Path


def configure_bundled_ca():
    if sys.platform != "darwin" or any(key in os.environ for key in ("SSL_CERT_FILE", "SSL_CERT_DIR")):
        return
    paths = ssl.get_default_verify_paths()
    if paths.cafile or paths.capath:
        return
    # Conda 的 OpenSSL 默认路径可能仍指向构建目录，随包 CA 与解释器一同移动。
    bundled_ca = Path(sys.prefix) / "ssl" / "cacert.pem"
    if bundled_ca.is_file():
        os.environ["SSL_CERT_FILE"] = str(bundled_ca)
