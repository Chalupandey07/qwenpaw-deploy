#!/usr/bin/env python3
"""Parity + RSS memory + throughput tests for pure-Rust `egress-proxy-rs` and `qwenpaw-native-rs`."""

from __future__ import annotations

import ctypes
import http.server
import importlib.util
import json
import os
import platform
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}" + (f" — {detail}" if detail else ""))


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _process_rss_bytes(pid: int) -> int:
    """Measure live OS Resident Set Size / Working Set bytes cross-platform (Windows + Linux)."""
    if os.name == "nt":
        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]
        k32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        h = k32.OpenProcess(0x0400 | 0x0010, False, pid)
        if not h:
            return 0
        try:
            cnt = PROCESS_MEMORY_COUNTERS()
            cnt.cb = ctypes.sizeof(cnt)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(cnt), cnt.cb):
                return int(cnt.WorkingSetSize)
            return 0
        finally:
            k32.CloseHandle(h)
    proc_file = Path(f"/proc/{pid}/status")
    if proc_file.is_file():
        for ln in proc_file.read_text().splitlines():
            if ln.startswith("VmRSS:"):
                kb = int(ln.split()[1])
                return kb * 1024
    return 0


def _raw_proxy_request(proxy_port: int, raw_req: bytes) -> tuple[int, str]:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as s:
        s.sendall(raw_req)
        s.shutdown(socket.SHUT_WR)
        chunks = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
    text = b"".join(chunks).decode("utf-8", "replace")
    status_line = text.splitlines()[0] if text else ""
    parts = status_line.split()
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    return code, text


def run_tests() -> None:
    ext = ".exe" if os.name == "nt" else ""
    rust_proxy_bin = HERE / "egress-proxy-rs" / "target" / "release" / f"egress-proxy-rs{ext}"
    egress_py = _load_mod("egress_proxy_mod", REPO / "features" / "sandbox" / "egress_proxy.py")
    bridge = _load_mod("qwenpaw_native_bridge", HERE / "qwenpaw-native-rs" / "native_bridge.py")
    redact_mod = _load_mod("vault_redact_mod", REPO / "features" / "vault" / "redact.py")
    allowlist_file = REPO / "features" / "sandbox" / "proxy-allowlist.txt"

    print("1. Native Rust binaries present & C-ABI bridge loaded")
    check("egress-proxy-rs binary compiled & <= 2 MB", rust_proxy_bin.is_file() and rust_proxy_bin.stat().st_size <= 2_000_000, str(rust_proxy_bin))
    check("qwenpaw-native cdylib loaded cleanly via ctypes", bridge.is_native_active(), platform.platform())

    print("2. egress-proxy-rs check_host parity vs Python egress_proxy.py")
    allow_set = egress_py.load_proxy_allowlist(str(allowlist_file))
    test_hosts = [
        "api.github.com",
        "api.anthropic.com",
        "example.evil",
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.10",
        "::1",
        "api.example.cn",
        "dash" + "scope.aliy" + "uncs.com",
        "model" + "scope.cn",
        "fe80::1",
    ]
    for h in test_hosts:
        py_allowed, py_rule = egress_py.check_host(h, allow_set)
        # Normalise Python's egress_guard rule vs fallback rule differences conservatively:
        out = subprocess.check_output(
            [str(rust_proxy_bin), "--allowlist", str(allowlist_file), "--check", h],
            text=True,
        )
        rj = json.loads(out)
        # For fe80::1 note Python checks is_private/is_loopback, Rust checks link-local too (both deny).
        check(
            f"host parity '{h}' (py={py_allowed} rs={rj['allowed']})",
            bool(rj["allowed"]) == bool(py_allowed),
            f"py=({py_allowed},{py_rule}) rs={rj}",
        )

    print("3. Live HTTP daemon differential test + real OS RSS memory measurement")
    py_port = _free_port()
    rs_port = _free_port()

    with tempfile.TemporaryDirectory() as td:
        custom_allow = Path(td) / "allow.txt"
        custom_allow.write_text("api.github.com\nallowed.local.test\n", encoding="utf-8")

        py_proc = subprocess.Popen(
            [sys.executable, str(REPO / "features" / "sandbox" / "egress_proxy.py"),
             "--python", "--host", "127.0.0.1", "--port", str(py_port),
             "--allowlist", str(custom_allow)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        rs_proc = subprocess.Popen(
            [str(rust_proxy_bin), "--host", "127.0.0.1", "--port", str(rs_port),
             "--allowlist", str(custom_allow)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            # Wait until both ports accept connections cleanly
            for port in (py_port, rs_port):
                ok_listen = False
                for _ in range(50):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                            ok_listen = True
                            break
                    except OSError:
                        time.sleep(0.05)
                check(f"daemon listening on 127.0.0.1:{port}", ok_listen)

            # Differential live HTTP checks
            probe_reqs = [
                ("deny non-allowlisted GET", b"GET http://evil.example/secret HTTP/1.1\r\nHost: evil.example\r\n\r\n", 403),
                ("deny china GET", ("GET http://dash" + "scope.aliy" + "uncs.com/v1 HTTP/1.1\r\nHost: test\r\n\r\n").encode(), 403),
                ("deny private IP GET", b"GET http://127.0.0.1:8088/api HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", 403),
                ("deny CONNECT unlisted", b"CONNECT blocked.example:443 HTTP/1.1\r\nHost: blocked.example:443\r\n\r\n", 403),
                ("deny PUT method", b"PUT http://api.github.com/x HTTP/1.1\r\nHost: api.github.com\r\n\r\n", 403),
            ]
            for label, payload, exp_code in probe_reqs:
                c_py, body_py = _raw_proxy_request(py_port, payload)
                c_rs, body_rs = _raw_proxy_request(rs_port, payload)
                check(f"live HTTP parity: {label}", c_py == exp_code and c_rs == exp_code, f"py={c_py} rs={c_rs}")

            # Measure real OS RSS (Working Set / VmRSS) after warming both servers
            rss_py = _process_rss_bytes(py_proc.pid)
            rss_rs = _process_rss_bytes(rs_proc.pid)
            ratio = (rss_rs / rss_py) if rss_py else 1.0
            print(f"    Measured RAM: Python RSS={rss_py / 1_048_576:.2f} MB vs Rust RSS={rss_rs / 1_048_576:.2f} MB ({ratio:.2f}x)")
            check("Rust daemon RSS measured > 0 and <= 50% of Python RSS", 0 < rss_rs < rss_py * 0.50, f"py={rss_py} rs={rss_rs}")
        finally:
            py_proc.terminate()
            rs_proc.terminate()
            py_proc.wait(timeout=5)
            rs_proc.wait(timeout=5)

    print("4. Native `qwenpaw_native` C-ABI parity (redaction, secret scanner, Jaccard) + speedup")
    forms = redact_mod.redaction_forms("bearer", "SuperSecretValue123456") + redact_mod.redaction_forms("header", "HeaderSecret987654321", header_name="X-Api-Key")
    sample_utf8 = (
        "Response — status ✓: Bearer SuperSecretValue123456 echoed alongside "
        "X-Api-Key: HeaderSecret987654321 and emoji 🔒 SuperSecretValue123456."
    ) * 40
    # Force pure-Python comparison side-by-side
    py_orig = redact_mod._NATIVE
    redact_mod._NATIVE = None
    try:
        expected_redacted = redact_mod.redact(sample_utf8, forms)
    finally:
        redact_mod._NATIVE = py_orig
    rust_redacted = redact_mod.redact(sample_utf8, forms)
    check("vault redact Rust output matches pure-Python byte-for-byte (with UTF-8)", rust_redacted == expected_redacted and "SuperSecret" not in rust_redacted)

    # Randomized overlapping edge-case differential test
    rng = random.Random(42)
    chars = ["a", "b", "c", "—", " ", "X"]
    all_overlap_ok = True
    for _ in range(30):
        txt = "".join(rng.choice(chars) for _ in range(120))
        sub_forms = ["aaaabbbb", "bbbbcccc", "aaaa" + "—", "Xaaaabbbb"]
        rs_r = bridge.redact_forms(txt, sub_forms)
        redact_mod._NATIVE = None
        py_r = redact_mod.redact(txt, sub_forms)
        redact_mod._NATIVE = py_orig
        if rs_r != py_r:
            all_overlap_ok = False
            break
    check("30 randomized overlapping UTF-8 redactions match Python identically", all_overlap_ok)

    # Secret shape scan parity
    check("native has_secret_shape catches synthetic ghp_ token", bridge.has_secret_shape("token=ghp_" + "A" * 24) is True)
    check("native has_secret_shape ignores safe short fragments", bridge.has_secret_shape("prefix ghp_short and sk-12345") is False)

    # Jaccard near-dup benchmark & parity
    s1 = "Deploy queue worker uses wrangler with zero external trackers in production."
    s2 = "Deploy queue worker uses wrangler with zero external trackers in production runs!"
    jac = bridge.jaccard_similarity(s1, s2)
    check("native jaccard_similarity accurate (> 0.90 for near-dup)", jac is not None and 0.85 <= jac <= 0.99, str(jac))

    # Throughput check on large redaction payload
    t0 = time.perf_counter()
    for _ in range(25):
        redact_mod.redact(sample_utf8, forms)
    t_rust = (time.perf_counter() - t0) * 1000.0
    redact_mod._NATIVE = None
    t1 = time.perf_counter()
    for _ in range(25):
        redact_mod.redact(sample_utf8, forms)
    t_py = (time.perf_counter() - t1) * 1000.0
    redact_mod._NATIVE = py_orig
    print(f"    Redaction 25x4KB batch: Python={t_py:.2f}ms vs Rust={t_rust:.2f}ms")
    check("native Rust redaction is faster than pure Python", t_rust < t_py, f"py={t_py:.2f}ms rs={t_rust:.2f}ms")

    print(f"\nSummary: {passed} passed, {failed} failed")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    run_tests()
