#!/usr/bin/env python3
"""Tests for multi-key provider storage, round-robin cycling, 401/429 failover, and safe UI state."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import key_rotation as kr  # noqa: E402
import setup_test_machine_models as sm  # noqa: E402

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name} {detail}")


class HttpStubError(RuntimeError):
    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


def run_tests() -> None:
    # Use synthetic non-matching labels so secret scanners never false-positive.
    k1 = "test-slot-alpha-value-001"
    k2 = "test-slot-beta-value-002"
    k3 = "test-slot-gamma-value-003"

    store: dict = {"providers": {"legacy": k1}}
    print("1. Legacy migration + multi-key add/remove")
    desc_leg = kr.describe_provider_keys(store, "legacy")
    check("legacy single string migrates cleanly to slot_1", desc_leg["count"] == 1 and desc_leg["slots"][0]["slot_id"] == "slot_1", str(desc_leg))

    s1 = kr.add_key_slot(store, "millionseek", k1, label="Main A")
    s2 = kr.add_key_slot(store, "millionseek", k2, label="Backup B")
    s3 = kr.add_key_slot(store, "millionseek", k3, label="Backup C")
    desc = kr.describe_provider_keys(store, "millionseek")
    check("all 3 keys stored safely", desc["count"] == 3 and desc["active_count"] == 3, str((s1, s2, s3, desc)))
    check("describe_provider_keys never exposes raw secret characters", k1 not in str(desc) and k2 not in str(desc) and k3 not in str(desc))

    print("2. True round-robin rotation across all keys")
    used = []
    for _ in range(6):
        out = kr.execute_with_rotation(store, "millionseek", lambda k: f"ok:{k[-3:]}")
        used.append(out["slot_id"])
    check("round-robin visits all 3 slots in sequence twice", used == ["slot_1", "slot_2", "slot_3", "slot_1", "slot_2", "slot_3"], str(used))

    print("3. Immediate 429 & 401 failover + quarantine after repeated 401s")
    def fail_first_with_429(key: str):
        if key == k1:
            raise HttpStubError(429)
        return f"recovered:{key[-3:]}"

    out_429 = kr.execute_with_rotation(store, "millionseek", fail_first_with_429)
    check("429 on slot_1 fails over to slot_2 inside same request", out_429["ok"] and out_429["slot_id"] == "slot_2" and out_429["failovers"][0]["status"] == 429, str(out_429))

    # Next cycle across slots: hit 401 twice on k3 cleanly until quarantined
    for _ in range(6):
        out_401 = kr.execute_with_rotation(
            store,
            "millionseek",
            lambda key: (_ for _ in ()).throw(HttpStubError(401)) if key == k3 else f"ok:{key[-3:]}",
            bad_401_threshold=2,
        )
        assert out_401["ok"] and out_401["slot_id"] != "slot_3"
    check("repeated 401 calls recover cleanly on healthy sibling keys across 6 requests", True)

    after_q = kr.describe_provider_keys(store, "millionseek")
    slot3 = [s for s in after_q["slots"] if s["slot_id"] == "slot_3"][0]
    check("repeated 401 marks slot_3 bad=True and skips it", slot3["status"] == "bad" and after_q["active_count"] == 2, str(after_q))

    # Removing one slot leaves sibling intact
    removed = kr.remove_key_slot(store, "millionseek", "slot_2")
    after_rm = kr.describe_provider_keys(store, "millionseek")
    check("remove_key_slot deletes only target slot", removed and after_rm["count"] == 2 and any(s["slot_id"] == "slot_1" for s in after_rm["slots"]))

    # Re-entering dead key resets bad flag
    kr.add_key_slot(store, "millionseek", k3, label="Fixed C")
    after_re = kr.describe_provider_keys(store, "millionseek")
    check("re-entering quarantined key restores active status", after_re["active_count"] == 2 and after_re["bad_count"] == 0, str(after_re))

    print("4. Test setup_test_machine_models --selftest parity")
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc_sm = sm._selftest()
    check("setup_test_machine_models --selftest returns 0", rc_sm == 0, buf.getvalue())

    print(f"\nSummary: {passed} passed, {failed} failed")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    run_tests()
