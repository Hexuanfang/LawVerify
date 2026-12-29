"""自动登录凭据仅由桌面后端读写，按账号服务地址隔离。"""
import ctypes as c
import sys


def _windows(target, data):
    from ctypes import wintypes as w

    class Credential(c.Structure):
        _fields_ = [
            ("flags", w.DWORD), ("type", w.DWORD), ("target", w.LPWSTR),
            ("comment", w.LPWSTR), ("modified", w.FILETIME), ("size", w.DWORD),
            ("blob", c.c_void_p), ("persist", w.DWORD), ("count", w.DWORD),
            ("attributes", c.c_void_p), ("alias", w.LPWSTR), ("user", w.LPWSTR),
        ]

    api = c.WinDLL("advapi32", use_last_error=True)
    if data is None:
        item = c.POINTER(Credential)()
        if api.CredReadW(target, 1, 0, c.byref(item)):
            try:
                return c.string_at(item.contents.blob, item.contents.size)
            finally:
                api.CredFree(item)
    elif data:
        blob = c.create_string_buffer(data)
        item = Credential(type=1, target=target, size=len(data), blob=c.addressof(blob), persist=2)
        if api.CredWriteW(c.byref(item), 0):
            return
    elif api.CredDeleteW(target, 1, 0):
        return
    if c.get_last_error() != 1168 or data:
        raise OSError("Credential Manager")


def _macos(target, data):
    api = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    service = b"fun.zhijing.lawverify"
    account = target.encode()
    key = (len(service), service, len(account), account)
    item = c.c_void_p()
    size = c.c_uint32()
    blob = c.c_void_p()
    read = data is None
    status = api.SecKeychainFindGenericPassword(
        None, *key, c.byref(size) if read else None, c.byref(blob) if read else None, c.byref(item)
    )
    if status == -25300:  # errSecItemNotFound
        if not data:
            return
        status = api.SecKeychainAddGenericPassword(None, *key, len(data), data, None)
    elif status == 0:
        try:
            if read:
                try:
                    return c.string_at(blob, size.value)
                finally:
                    api.SecKeychainItemFreeContent(None, blob)
            if data:
                status = api.SecKeychainItemModifyAttributesAndData(item, None, len(data), data)
            else:
                status = api.SecKeychainItemDelete(item)
        finally:
            core.CFRelease(item)
    if status:
        raise OSError("Keychain")


def credential(origin, data=None):
    """读取、写入或用空字节串删除当前服务的凭据。"""
    target = f"LawVerify/desktop/{origin}"
    if sys.platform == "win32":
        return _windows(target, data)
    if sys.platform == "darwin":
        return _macos(target, data)
    raise OSError("Unsupported credential store")
