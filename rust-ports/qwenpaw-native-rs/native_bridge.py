#!/usr/bin/env python3
"""native_bridge.py — Transparent ctypes bridge to `qwenpaw-native-rs` (Rust cdylib).

Falls back cleanly to `None` when native compilation has not run on the current
host OS/arch or when `QWENPAW_DISABLE_NATIVE=1` is set, preserving 100% API parity.
"""

from __future__ import annotations

import ctypes
import os
import platform
from pathlib import Path

_LIB = None
_TRIED = False


def _candidate_paths() -> list[Path]:
    env_p = os.environ.get("QWENPAW_NATIVE_LIB", "").strip()
    cands: list[Path] = []
    if env_p:
        cands.append(Path(env_p))
    here = Path(__file__).resolve().parent
    rel = here / "target" / "release"
    sys_name = platform.system().lower()
    if "windows" in sys_name:
        names = ("qwenpaw_native.dll",)
    elif "darwin" in sys_name:
        names = ("libqwenpaw_native.dylib",)
    else:
        names = ("libqwenpaw_native.so",)
    for nm in names:
        cands.append(rel / nm)
        cands.append(here / nm)
    return cands


def _load_lib():
    global _LIB, _TRIED
    if os.environ.get("QWENPAW_DISABLE_NATIVE") == "1":
        return None
    if _TRIED:
        return _LIB
    _TRIED = True
    for p in _candidate_paths():
        if not p.is_file():
            continue
        try:
            lib = ctypes.CDLL(str(p))
            lib.qp_free_string.argtypes = [ctypes.c_void_p]
            lib.qp_free_string.restype = None

            lib.qp_redact_forms.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.qp_redact_forms.restype = ctypes.c_void_p

            lib.qp_has_secret_shape.argtypes = [ctypes.c_char_p]
            lib.qp_has_secret_shape.restype = ctypes.c_int

            lib.qp_jaccard_similarity.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.qp_jaccard_similarity.restype = ctypes.c_double

            lib.qp_estimate_tokens.argtypes = [ctypes.c_char_p]
            lib.qp_estimate_tokens.restype = ctypes.c_longlong

            _LIB = lib
            return lib
        except OSError:
            continue
    return None


def is_native_active() -> bool:
    return _load_lib() is not None


def redact_forms(text: str, forms: list[str]) -> str | None:
    lib = _load_lib()
    if lib is None or not isinstance(text, str) or not forms:
        return None
    if "\x00" in text or any("\x00" in f or "\x1e" in f for f in forms):
        return None
    packed = "\x1e".join(f for f in forms if f)
    if not packed:
        return text
    ptr = lib.qp_redact_forms(text.encode("utf-8"), packed.encode("utf-8"))
    if not ptr:
        return None
    try:
        raw = ctypes.cast(ptr, ctypes.c_char_p).value
        return raw.decode("utf-8") if raw is not None else text
    finally:
        lib.qp_free_string(ptr)


def has_secret_shape(text: str) -> bool | None:
    lib = _load_lib()
    if lib is None or not isinstance(text, str) or "\x00" in text:
        return None
    return bool(lib.qp_has_secret_shape(text.encode("utf-8")))


def jaccard_similarity(a: str, b: str) -> float | None:
    lib = _load_lib()
    if lib is None or "\x00" in a or "\x00" in b:
        return None
    return float(lib.qp_jaccard_similarity(a.encode("utf-8"), b.encode("utf-8")))
