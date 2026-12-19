# SPDX-License-Identifier: MIT
"""只加载随此 SDK 交付并经过内容核验的本机文件。"""

import sys
from hashlib import sha256
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_LUT = "96b5285aaea5758181173d2a13ce2624f848c9d41a621bcd3914c282e3fe9780"
_HASHES = {
    "detect.onnx": "49abbed4a47f7a3c5d449ee2288e1a9a38e63a1f1a28d0759168860a57961399",
    "front.dll": "22f8c15256742e3c06faea5610eeb4a47667959135323b13bdeeeaa5715b24e2",
    "layout.dll": "bb6c5d4019bbcc21efaa1b3e07f175eef1e8821b09e4be6f4458f6859624b212",
    "packed.dll": "36da9ae4388bc8937131c408ec8d5419bcbe84fc696511454d2396b3d1363ebc",
    "point.dll": "3a810b3ffaaac15e2ccc897d7965b2c87d1e994eabf981887709a7ceb3bd734c",
    "rec.dll": "c0d3f7e12aa1011e490a6a9897cdfa54ac731fc9c5687034e5d3ee5a92c1ec95",
    "recognize.onnx": "c74405bd9e475d284bbbd129e20428f2e4433f9e353249ca047ab805f15d2999",
    "config.json": "fdea30805ce2f5666b147fca941dcdd27ad468e27d6ed21902207d3da056a97d",
    "model.safetensors": "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c",
    "preprocessor_config.json": "cd38cd59999e7a95d68e487fbe5132df3d4e5c32a0836add57e6126ba0c4eaf1",
}


def supported(threads: int) -> bool:
    if threads != 4 or sys.platform != "win32":
        return False
    try:
        from numpy._core._multiarray_umath import __cpu_features__
    except ImportError:
        return False
    return all(__cpu_features__.get(key, False) for key in ("AVX2", "FMA3"))


def checked(name: str) -> Path:
    path = _ROOT / "assets" / name
    if sha256(path.read_bytes()).hexdigest() != _HASHES[name]:
        raise ValueError("CPU 资源摘要不匹配")
    return path


def bundled(subpath: str) -> Path | None:
    folder = _ROOT.parents[1] / "models"
    return (
        folder
        if (folder / "cpu20-bundle.txt").is_file() and (folder / subpath).is_file()
        else None
    )


def is_heron(folder: Path) -> bool:
    for name in ("config.json", "preprocessor_config.json", "model.safetensors"):
        with (folder / name).open("rb") as file:
            h = sha256()
            for chunk in iter(lambda: file.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != _HASHES[name]:
            return False
    return True
