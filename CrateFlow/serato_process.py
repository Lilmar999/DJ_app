from __future__ import annotations

import ctypes
import time

import config


_CACHE = (float("-inf"), False)


def is_serato_running() -> bool:
    """Detect the configured Serato app without depending on pgrep output."""
    global _CACHE
    now = time.monotonic()
    if now - _CACHE[0] < 2.0:
        return _CACHE[1]
    result = False
    try:
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        libproc.proc_listpids.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        libproc.proc_listpids.restype = ctypes.c_int
        libproc.proc_pidpath.argtypes = [
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        libproc.proc_pidpath.restype = ctypes.c_int
        capacity = 4096
        pids = (ctypes.c_int * capacity)()
        byte_count = libproc.proc_listpids(1, 0, pids, ctypes.sizeof(pids))
        count = max(0, int(byte_count) // ctypes.sizeof(ctypes.c_int))
        configured = str(config.SERATO_APP_PATH.expanduser().resolve())
        configured_prefix = configured.rstrip("/") + "/Contents/MacOS/"
        fallback = "Serato DJ Pro.app/Contents/MacOS/Serato DJ Pro"
        buffer = ctypes.create_string_buffer(4096)
        for pid in pids[:count]:
            if pid <= 0:
                continue
            length = libproc.proc_pidpath(pid, buffer, len(buffer))
            if length <= 0:
                continue
            path = buffer.value.decode("utf-8", "ignore")
            if path.startswith(configured_prefix) or fallback in path:
                result = True
                break
    except Exception:
        result = False
    _CACHE = (now, result)
    return result
