Import("env")
import ctypes
import os

if os.name == "nt":
    _GetShortPathNameW = ctypes.windll.kernel32.GetShortPathNameW
    _GetShortPathNameW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    _GetShortPathNameW.restype = ctypes.c_uint32

    def to_short(path):
        if not isinstance(path, str) or not path:
            return path
        try:
            path.encode("cp1252")
            return path
        except UnicodeEncodeError:
            pass
        buf = ctypes.create_unicode_buffer(1024)
        res = _GetShortPathNameW(path, buf, len(buf))
        if res > 0 and buf.value:
            return buf.value
        return path

    def rewrite_value(val):
        if isinstance(val, str):
            return to_short(val)
        if isinstance(val, list):
            return [rewrite_value(x) for x in val]
        return val

    for key in ("PROJECT_DIR", "BUILD_DIR", "PROJECT_BUILD_DIR", "PROJECT_SRC_DIR",
                "PROJECT_INCLUDE_DIR", "PROJECT_LIBDEPS_DIR", "CPPPATH", "LIBPATH"):
        if key in env:
            env[key] = rewrite_value(env[key])
    try:
        os.chdir(to_short(os.getcwd()))
    except OSError:
        pass
