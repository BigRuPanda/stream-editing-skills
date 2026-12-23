"""Identify a local revision input without decoding a long source."""
import hashlib
import os


def file_identity(path):
    with path.open('rb') as file:
        stat = os.fstat(file.fileno())
        changed = windows_change_time(file) if os.name == 'nt' else stat.st_ctime_ns
        if changed and stat.st_ino:
            return ['file', stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, changed]
        return ['sha256', hashlib.file_digest(file, 'sha256').hexdigest()]


def windows_change_time(file):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class FileBasicInfo(ctypes.Structure):
        _fields_ = [('creation', ctypes.c_int64), ('access', ctypes.c_int64),
                    ('write', ctypes.c_int64), ('change', ctypes.c_int64),
                    ('attributes', wintypes.DWORD)]

    query = ctypes.WinDLL('kernel32', use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(file.fileno())
    info = FileBasicInfo()
    if query(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):  # FileBasicInfo
        return info.change
    return None
