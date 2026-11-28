#!/usr/bin/env python3
"""key_rotation.py — Multi-key per provider storage + round-robin & 401/429 failover.

Implements §1.3 for QwenPaw provider API keys cleanly inside Settings / `envs.json`:
  - Allows multiple keys per provider (`slot_1`, `slot_2`, ...) with backward-compatible
    single-key support.
  - Cycles through healthy keys round-robin across requests so every key is used.
  - Fails over immediately in-request on HTTP 401 (invalid) or 429 (rate limit).
  - Quarantines keys after consecutive 401 failures (`bad=True`) so dead keys are skipped
    until replaced/re-enabled by the user.
  - Never returns or logs raw secret values in UI metadata (`describe_provider_keys`).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable


class RotationExhaustedError(RuntimeError):
    """Raised when every configured key slot failed or is marked bad."""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _mask_preview(raw_key: str) -> str:
    s = str(raw_key or "")
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def _ensure_provider_record(store: dict, provider_id: str) -> dict:
    providers = store.setdefault("providers", {})
    rec = providers.get(provider_id)
    if rec is None:
        rec = {"rr_cursor": 0, "next_seq": 1, "last_used_slot": None, "slots": []}
        providers[provider_id] = rec
    elif isinstance(rec, str):
        # Legacy single-key migration without data loss.
        rec = {
            "rr_cursor": 0,
            "next_seq": 2,
            "last_used_slot": "slot_1",
            "slots": [
                {
                    "slot_id": "slot_1",
                    "label": "Primary key",
                    "value": rec,
                    "bad": False,
                    "consecutive_401": 0,
                    "uses": 0,
                    "last_used_at": None,
                }
            ],
        }
        providers[provider_id] = rec
    return rec


def add_key_slot(store: dict, provider_id: str, secret_value: str, *, label: str = "") -> dict:
    """Add or update a key slot for `provider_id`. Re-entering resets `bad` status cleanly."""
    val = str(secret_value or "").strip()
    if not val:
        raise ValueError("secret_value must be non-empty")
    rec = _ensure_provider_record(store, provider_id)
    for slot in rec["slots"]:
        if slot["value"] == val:
            slot["bad"] = False
            slot["consecutive_401"] = 0
            if label:
                slot["label"] = label.strip()[:48]
            return {"slot_id": slot["slot_id"], "action": "reset"}

    seq = int(rec.get("next_seq", len(rec["slots"]) + 1))
    rec["next_seq"] = seq + 1
    slot_id = f"slot_{seq}"
    rec["slots"].append(
        {
            "slot_id": slot_id,
            "label": (label or f"Key {seq}").strip()[:48],
            "value": val,
            "bad": False,
            "consecutive_401": 0,
            "uses": 0,
            "last_used_at": None,
        }
    )
    return {"slot_id": slot_id, "action": "added"}


def remove_key_slot(store: dict, provider_id: str, slot_id: str) -> bool:
    """Remove one key slot without touching any sibling keys for the provider."""
    rec = _ensure_provider_record(store, provider_id)
    before = len(rec["slots"])
    rec["slots"] = [s for s in rec["slots"] if s["slot_id"] != slot_id]
    if len(rec["slots"]) == before:
        return False
    if rec["rr_cursor"] >= max(1, len(rec["slots"])):
        rec["rr_cursor"] = 0
    if rec.get("last_used_slot") == slot_id:
        rec["last_used_slot"] = rec["slots"][0]["slot_id"] if rec["slots"] else None
    return True


def next_key_order(store: dict, provider_id: str, *, advance_cursor: bool = True) -> list[dict]:
    """Return healthy slots ordered round-robin from `rr_cursor`."""
    rec = _ensure_provider_record(store, provider_id)
    healthy = [s for s in rec["slots"] if not s.get("bad")]
    if not healthy:
        return []
    n = len(healthy)
    start = int(rec.get("rr_cursor", 0)) % n
    ordered = healthy[start:] + healthy[:start]
    if advance_cursor:
        rec["rr_cursor"] = (start + 1) % n
    return ordered


def describe_provider_keys(store: dict, provider_id: str) -> dict:
    """UI-safe key rotation state: counts, last-used slot, and masked previews only."""
    rec = _ensure_provider_record(store, provider_id)
    slots_out = []
    for s in rec["slots"]:
        slots_out.append(
            {
                "slot_id": s["slot_id"],
                "label": s["label"],
                "preview": _mask_preview(s["value"]),
                "status": "bad" if s.get("bad") else "active",
                "uses": int(s.get("uses", 0)),
                "consecutive_401": int(s.get("consecutive_401", 0)),
                "last_used_at": s.get("last_used_at"),
            }
        )
    return {
        "provider_id": provider_id,
        "count": len(slots_out),
        "active_count": sum(1 for s in slots_out if s["status"] == "active"),
        "bad_count": sum(1 for s in slots_out if s["status"] == "bad"),
        "last_used_slot": rec.get("last_used_slot"),
        "slots": slots_out,
    }


def _extract_http_status(exc: BaseException) -> int | None:
    for attr in ("code", "status", "status_code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    msg = str(exc)
    if "401" in msg:
        return 401
    if "429" in msg:
        return 429
    return None


def execute_with_rotation(
    store: dict,
    provider_id: str,
    call_fn: Callable[[str], Any],
    *,
    bad_401_threshold: int = 2,
) -> dict:
    """Call `call_fn(api_key)` round-robin with immediate 401/429 failover across all slots."""
    candidates = next_key_order(store, provider_id, advance_cursor=True)
    if not candidates:
        raise RotationExhaustedError(f"no healthy API keys available for provider '{provider_id}'")

    rec = _ensure_provider_record(store, provider_id)
    attempts = []
    last_err: BaseException | None = None

    for slot in candidates:
        slot["uses"] = int(slot.get("uses", 0)) + 1
        slot["last_used_at"] = _now_iso()
        rec["last_used_slot"] = slot["slot_id"]
        try:
            result = call_fn(slot["value"])
            # Support HTTP status return tuples like (429, body) cleanly as well as exceptions.
            if isinstance(result, tuple) and len(result) >= 1 and result[0] in (401, 429):
                status = int(result[0])
                attempts.append({"slot_id": slot["slot_id"], "status": status})
                if status == 401:
                    slot["consecutive_401"] = int(slot.get("consecutive_401", 0)) + 1
                    if slot["consecutive_401"] >= bad_401_threshold:
                        slot["bad"] = True
                continue
            slot["consecutive_401"] = 0
            return {
                "ok": True,
                "slot_id": slot["slot_id"],
                "result": result,
                "failovers": attempts,
            }
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            status = _extract_http_status(exc)
            attempts.append({"slot_id": slot["slot_id"], "status": status or "error"})
            if status == 401:
                slot["consecutive_401"] = int(slot.get("consecutive_401", 0)) + 1
                if slot["consecutive_401"] >= bad_401_threshold:
                    slot["bad"] = True
                continue
            if status == 429:
                continue
            raise

    raise RotationExhaustedError(
        f"all {len(candidates)} healthy key(s) failed for '{provider_id}' ({attempts})"
    ) from last_err
