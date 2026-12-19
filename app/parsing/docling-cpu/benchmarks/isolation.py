"""在项目目录外运行。禁止 Python 网络连接和读取指定目录。检查实际加载路径。"""

import ctypes
import os
import runpy
import sys
import time
from pathlib import Path

start = time.perf_counter()
root = Path(__file__).resolve().parents[1]
forbidden = [os.path.normcase(os.path.abspath(p)) for p in sys.argv[1:]]
blocked = []


def guard(event, args):
    if event == "socket.connect":
        blocked.append(event)
        raise PermissionError(event)
    if event in {"open", "os.listdir", "os.scandir", "ctypes.dlopen"} and args:
        path = args[0]
        if isinstance(path, (str, bytes)):
            file = os.path.normcase(os.path.abspath(os.fsdecode(path)))
            if any(file == d or file.startswith(d + os.sep) for d in forbidden):
                blocked.append(event)
                raise PermissionError(event)


if not __debug__ or Path.cwd().is_relative_to(root):
    raise RuntimeError("请在项目外使用普通模式启动")
sys.addaudithook(guard)
assert sys.flags.isolated
assert Path(sys.executable).resolve() == root / "runtime/python.exe"
data = runpy.run_path(str(root / "benchmarks/smoke.py"), run_name="__main__")
print("smoke_seconds", round(time.perf_counter() - start, 3))
foreign = []
for name, module in list(sys.modules.items()):
    path = getattr(module, "__file__", None)
    if (
        path
        and Path(path).is_absolute()
        and not Path(path).resolve().is_relative_to(root)
    ):
        foreign.append(name)
assert not foreign, foreign
print("python_modules", len(sys.modules), "foreign", len(foreign))
library = ctypes.windll.kernel32
library.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
library.GetModuleHandleW.restype = ctypes.c_void_p
library.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
for name in ("packed.dll", "front.dll", "rec.dll", "layout.dll", "point.dll"):
    handle = library.GetModuleHandleW(name)
    assert handle, name
    path = ctypes.create_unicode_buffer(32768)
    assert library.GetModuleFileNameW(handle, path, len(path))
    assert Path(path.value).resolve() == root / "docling/_cpu20/assets" / name
    print(name, "OK")
assert not blocked, blocked
print("blocked", len(blocked))
