import struct
import zlib
from pathlib import Path

def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

header = struct.pack(">IIBBBBB", 256, 256, 8, 6, 0, 0, 0)
pixels = (b"\x00" + bytes((36, 93, 133, 255)) * 256) * 256
Path("probe.png").write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                              + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
