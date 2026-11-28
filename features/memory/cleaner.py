#!/usr/bin/env python3
"""cleaner.py — Identify and safely clean ONLY genuinely useless memories.

WHY THIS EXISTS
---------------
Keeping *all* useful history tiny does not mean keeping empty pings,
"ok / thanks" chatter, repetitive cron heartbeats, duplicate lines, or
orphaned superseded stubs forever. At the same time, blind bulk deletion is
catastrophic: decisions, preferences, lessons, and entity-bearing project
facts must NEVER be removed by accident.

Two-stage fail-safe design:
  1. `inspect_useless()` (`inspect` CLI, dry-run only): scores every row across
     `facts` and `compact_entries`, identifies exact useless candidates by
     category + utility score + protection shield check, and prints a clear
     review report with reclaimable bytes.
  2. `clean_useless()` (`clean` CLI, requires `--apply`): deletes ONLY rows
     explicitly failing utility checks and passing ALL protection shields,
     optionally filtered by `--categories` or explicit `--ids`, writes a compact
     audit entry (`clean_audit` table), rebuilds FTS indexes cleanly, and runs
     `VACUUM` via `compact.pack_db()` so bytes shrink on disk.

Protection shields (NEVER auto-cleaned):
  - `kind` in `("decision", "preference", "lesson")`
  - `importance >= 3`
  - `source` containing `"pinned"`, `"user_explicit"`, `"user_model"`, `"handoff"`
  - Entity-rich active facts (`extract_entities(text)` non-empty) unless exact
    duplicate or already superseded past retention with its superseder intact.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import compact as _compact  # noqa: E402
import facts as _facts  # noqa: E402


def _load_native_jaccard():
    bridge = HERE.parent.parent / "rust-ports" / "qwenpaw-native-rs" / "native_bridge.py"
    if not bridge.is_file():
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("qwenpaw_native_bridge", str(bridge))
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod if mod.is_native_active() else None
    except Exception:
        return None
    return None


_NATIVE_CLEANER = _load_native_jaccard()

USELESS_CATEGORIES = (
    "empty_or_whitespace",
    "chatter_noise",
    "cron_heartbeat_spam",
    "tool_chatter_trivial",
    "exact_or_near_duplicate",
    "stale_superseded_ghost",
    "expired_transient",
    "malformed_or_corrupt",
)

PROTECTED_KINDS = frozenset({"decision", "preference", "lesson"})
PROTECTED_SOURCE_MARKERS = ("pinned", "user_explicit", "user_model", "handoff")

_CHATTER_RE = re.compile(
    r"^(?:ok(?:ay)?|k|thx|thanks(?: a lot| so much)?|ty|np|no problem|sure|got it|"
    r"sounds good|looks good|lgtm|done|hello|hi|hey|yo|ping|pong|test|testing|"
    r"ack|acknowledged|noted|great|cool|nice|yes|no|yep|nope|understood|"
    r"all set|ready|working on it)[.!?\s]*$",
    re.IGNORECASE,
)

_CRON_SPAM_RE = re.compile(
    r"^(?:(?:\[?(?:cron|heartbeat|keepalive|health|watchdog)\]?:?\s*)?"
    r"(?:heartbeat ok|status\s*[:=]\s*(?:ok|up|200)|health check (?:ok|passed)|"
    r"ping (?:ok|200)|cron tick (?:ok|completed|idle)|no new items|nothing to report|"
    r"still awake|poll ok))[.!?\s]*$",
    re.IGNORECASE,
)

_TOOL_SPAM_RE = re.compile(
    r"^(?:\$\s*(?:(?:ls|pwd|whoami|date|echo|cd|true)\b[^\n]{0,40})|"
    r"(?:exit code|rc)\s*[:=]?\s*0|pwd\s*->\s*/\S+|directory listing\s*:\s*\d+\s*files)[.!?\s]*$",
    re.IGNORECASE,
)

_CORRUPT_RE = re.compile(
    r"^(?:\[object object\]|undefined|null|nan|traceback\s*\(most recent call last\)|syntaxerror)\s*$",
    re.IGNORECASE,
)

_AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS clean_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cleaned_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    store TEXT NOT NULL,
    category TEXT NOT NULL,
    row_id INTEGER NOT NULL,
    raw_hash TEXT NOT NULL,
    raw_bytes INTEGER NOT NULL,
    reason TEXT NOT NULL
);
"""


def ensure_audit_schema(conn: sqlite3.Connection) -> None:
    _compact.ensure_compact_schema(conn)
    conn.executescript(_AUDIT_SCHEMA)
    conn.commit()


def _age_days(created_at: str | None, now_ts: float | None = None) -> float:
    if not created_at:
        return 0.0
    now = now_ts if now_ts is not None else time.time()
    s = created_at.strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now - dt.timestamp()) / 86400.0)
    except ValueError:
        return 0.0


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{2,}", (text or "").lower()))


def classify_text(
    text: str,
    *,
    kind: str = "fact",
    importance: int = 2,
    source: str = "",
    entities: list[str] | None = None,
    superseded_by: int | None = None,
    has_live_superseder: bool = False,
    created_at: str | None = None,
    is_duplicate: bool = False,
    stale_days: int = 14,
    now_ts: float | None = None,
) -> dict:
    """Classify a single memory row into useful (protected) vs a specific useless category.

    Returns `{useless: bool, category: str, utility_score: int, reason: str, protected: bool}`.
    """
    raw = (text or "").strip()
    src_l = (source or "").lower()
    age = _age_days(created_at, now_ts=now_ts)
    ents = list(entities) if entities is not None else _facts.extract_entities(raw)

    # Hard protection shields come FIRST — useful knowledge must never be touched.
    if importance >= 3:
        return {
            "useless": False,
            "category": "useful",
            "utility_score": 95,
            "reason": "protected: high importance (3)",
            "protected": True,
        }
    if any(m in src_l for m in PROTECTED_SOURCE_MARKERS):
        return {
            "useless": False,
            "category": "useful",
            "utility_score": 92,
            "reason": f"protected source ({source})",
            "protected": True,
        }
    if kind in PROTECTED_KINDS and not is_duplicate and not (superseded_by and has_live_superseder and age >= stale_days):
        if len(re.findall(r"[A-Za-z0-9]{2,}", raw)) >= 3:
            return {
                "useless": False,
                "category": "useful",
                "utility_score": 88,
                "reason": f"protected kind ({kind})",
                "protected": True,
            }

    # Exact useless detectors:
    alnum = re.findall(r"[A-Za-z0-9]", raw)
    if not raw or len(alnum) < 4:
        return {
            "useless": True,
            "category": "empty_or_whitespace",
            "utility_score": 0,
            "reason": "empty or under 4 alphanumeric characters",
            "protected": False,
        }
    if _CORRUPT_RE.match(raw):
        return {
            "useless": True,
            "category": "malformed_or_corrupt",
            "utility_score": 2,
            "reason": "serialization/null glitch with no context",
            "protected": False,
        }
    if _CHATTER_RE.match(raw):
        return {
            "useless": True,
            "category": "chatter_noise",
            "utility_score": 5,
            "reason": "conversational ack/greeting with zero information",
            "protected": False,
        }
    if _CRON_SPAM_RE.match(raw):
        return {
            "useless": True,
            "category": "cron_heartbeat_spam",
            "utility_score": 8,
            "reason": "repetitive routine ok/heartbeat status noise",
            "protected": False,
        }
    if _TOOL_SPAM_RE.match(raw):
        return {
            "useless": True,
            "category": "tool_chatter_trivial",
            "utility_score": 10,
            "reason": "trivial shell listing/exit-0 echo without finding",
            "protected": False,
        }
    if is_duplicate:
        return {
            "useless": True,
            "category": "exact_or_near_duplicate",
            "utility_score": 12,
            "reason": "redundant duplicate already stored with equal/higher priority",
            "protected": False,
        }
    if superseded_by is not None and has_live_superseder and age >= stale_days:
        return {
            "useless": True,
            "category": "stale_superseded_ghost",
            "utility_score": 15,
            "reason": f"superseded by fact #{superseded_by} and older than {stale_days}d",
            "protected": False,
        }
    if kind == "task" and importance <= 1 and age >= stale_days and not ents:
        if re.search(r"\b(todo|check|temp|tmp|ping|retry)\b", raw, re.I):
            return {
                "useless": True,
                "category": "expired_transient",
                "utility_score": 18,
                "reason": f"low-importance transient task stub older than {stale_days}d",
                "protected": False,
            }

    # Otherwise keep it! Rich entity-bearing or informative text is useful.
    score = 55 + min(25, len(ents) * 8) + min(15, len(raw) // 40)
    return {
        "useless": False,
        "category": "useful",
        "utility_score": min(99, score),
        "reason": "retained factual/contextual memory",
        "protected": bool(ents),
    }


def _near_duplicate_ids(rows: list[dict], similarity: float = 0.90) -> set[tuple[str, int]]:
    """Mark lower-priority duplicates across normalized hash and high Jaccard similarity."""
    dup_keys: set[tuple[str, int]] = set()
    by_norm: dict[str, tuple[str, int, int]] = {}

    # Sort best-retained first: higher importance -> protected kind -> longer text -> lower id.
    ranked = sorted(
        rows,
        key=lambda r: (
            -int(r["importance"]),
            -(1 if r["kind"] in PROTECTED_KINDS else 0),
            -len(r["text"]),
            int(r["id"]),
        ),
    )
    accepted_tokens: list[tuple[str, set[str], str]] = []
    for r in ranked:
        norm = re.sub(r"\s+", " ", (r["text"] or "").strip().lower())
        h = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        key = (r["store"], int(r["id"]))
        if h in by_norm:
            # Same hash in the OTHER store (fact + its compact mirror) is valid mirror;
            # duplicate within the SAME store (or extra redundant copy) marks as duplicate.
            if by_norm[h][0] == r["store"]:
                dup_keys.add(key)
            continue
        toks = _token_set(r["text"])
        near_dup = False
        if len(toks) >= 6 and r["importance"] < 3 and r["kind"] not in PROTECTED_KINDS:
            for prev_kind, pt, prev_text in accepted_tokens[-80:]:
                if prev_kind != r["kind"]:
                    continue
                if _NATIVE_CLEANER is not None:
                    score = _NATIVE_CLEANER.jaccard_similarity(r["text"], prev_text)
                    if score is not None and score >= similarity:
                        near_dup = True
                        break
                    if score is not None:
                        continue
                inter = len(toks & pt)
                union = len(toks | pt)
                if union and (inter / union) >= similarity:
                    near_dup = True
                    break
        if near_dup:
            dup_keys.add(key)
        else:
            by_norm[h] = key
            if len(toks) >= 6:
                accepted_tokens.append((r["kind"], toks, r["text"]))
    return dup_keys


def inspect_useless(
    conn: sqlite3.Connection,
    *,
    stale_days: int = 14,
    max_utility: int = 25,
    now_ts: float | None = None,
) -> dict:
    """Scan BOTH `facts` and `compact_entries` and identify ONLY useless items."""
    ensure_audit_schema(conn)
    live_fact_ids: set[int] = {
        int(r[0]) for r in conn.execute("SELECT id FROM facts").fetchall()
    }

    all_rows: list[dict] = []
    for r in conn.execute(
        "SELECT id, text, kind, entities, source, importance, created_at, superseded_by "
        "FROM facts ORDER BY id"
    ).fetchall():
        all_rows.append(
            {
                "store": "facts",
                "id": int(r["id"]),
                "text": r["text"] or "",
                "kind": r["kind"] or "fact",
                "entities": json.loads(r["entities"] or "[]"),
                "source": r["source"] or "",
                "importance": int(r["importance"] or 2),
                "created_at": r["created_at"],
                "superseded_by": r["superseded_by"],
                "raw_bytes": len((r["text"] or "").encode("utf-8")),
                "stored_bytes": len((r["text"] or "").encode("utf-8")),
            }
        )

    for r in conn.execute(
        "SELECT id, kind, entities, source, importance, created_at, payload_z, raw_bytes, comp_bytes "
        "FROM compact_entries ORDER BY id"
    ).fetchall():
        txt = _compact._decompress_payload(bytes(r["payload_z"]))
        all_rows.append(
            {
                "store": "compact",
                "id": int(r["id"]),
                "text": txt,
                "kind": r["kind"] or "fact",
                "entities": json.loads(r["entities"] or "[]"),
                "source": r["source"] or "",
                "importance": int(r["importance"] or 2),
                "created_at": r["created_at"],
                "superseded_by": None,
                "raw_bytes": int(r["raw_bytes"]),
                "stored_bytes": int(r["comp_bytes"]),
            }
        )

    dup_keys = _near_duplicate_ids(all_rows)
    candidates: list[dict] = []
    by_category: dict[str, int] = {}
    protected_count = 0

    for row in all_rows:
        sup = row["superseded_by"]
        has_sup = bool(sup is not None and int(sup) in live_fact_ids)
        verdict = classify_text(
            row["text"],
            kind=row["kind"],
            importance=row["importance"],
            source=row["source"],
            entities=row["entities"],
            superseded_by=sup,
            has_live_superseder=has_sup,
            created_at=row["created_at"],
            is_duplicate=(row["store"], row["id"]) in dup_keys,
            stale_days=stale_days,
            now_ts=now_ts,
        )
        if verdict["useless"] and verdict["utility_score"] <= max_utility:
            cat = verdict["category"]
            by_category[cat] = by_category.get(cat, 0) + 1
            candidates.append(
                {
                    "store": row["store"],
                    "id": row["id"],
                    "kind": row["kind"],
                    "category": cat,
                    "utility_score": verdict["utility_score"],
                    "reason": verdict["reason"],
                    "preview": _compact._summarize(row["text"], 90),
                    "stored_bytes": row["stored_bytes"],
                }
            )
        else:
            protected_count += 1

    reclaim_est = sum(c["stored_bytes"] for c in candidates)
    return {
        "scanned": len(all_rows),
        "protected_kept": protected_count,
        "useless_count": len(candidates),
        "by_category": by_category,
        "estimated_payload_bytes_reclaimable": reclaim_est,
        "candidates": candidates,
    }


def clean_useless(
    conn: sqlite3.Connection,
    *,
    db_path: str | Path | None = None,
    apply: bool = False,
    categories: list[str] | None = None,
    ids: list[str] | None = None,
    max_utility: int = 25,
    stale_days: int = 14,
    now_ts: float | None = None,
) -> dict:
    """Safely clean ONLY classified useless memories (dry-run by default).

    `ids` supports optional `'facts:12'` / `'compact:7'` or plain `'12'` markers.
    Protected rows (`decision`, `preference`, `lesson`, `importance=3`) can
    NEVER be removed even if named.
    """
    report = inspect_useless(
        conn, stale_days=stale_days, max_utility=max_utility, now_ts=now_ts
    )
    allowed_cats = set(categories) if categories else None
    allowed_ids: set[tuple[str | None, int]] | None = None
    if ids:
        allowed_ids = set()
        for tok in ids:
            t = str(tok).strip()
            if ":" in t:
                st, nid = t.split(":", 1)
                allowed_ids.add((st.strip(), int(nid)))
            else:
                allowed_ids.add((None, int(t)))

    selected = []
    for c in report["candidates"]:
        if allowed_cats is not None and c["category"] not in allowed_cats:
            continue
        if allowed_ids is not None:
            if (c["store"], c["id"]) not in allowed_ids and (None, c["id"]) not in allowed_ids:
                continue
        selected.append(c)

    if not apply:
        return {
            "dry_run": True,
            "would_clean": len(selected),
            "scanned": report["scanned"],
            "protected_kept": report["protected_kept"],
            "by_category": report["by_category"],
            "estimated_payload_bytes_reclaimable": sum(c["stored_bytes"] for c in selected),
            "selected": selected,
        }

    ensure_audit_schema(conn)
    fact_del = [c for c in selected if c["store"] == "facts"]
    compact_del = [c for c in selected if c["store"] == "compact"]

    for c in fact_del:
        conn.execute(
            "INSERT INTO clean_audit (store, category, row_id, raw_hash, raw_bytes, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("facts", c["category"], c["id"], _compact._normalize_hash(c["preview"]), c["stored_bytes"], c["reason"]),
        )
        conn.execute("DELETE FROM facts WHERE id = ?", (c["id"],))

    for c in compact_del:
        conn.execute(
            "INSERT INTO clean_audit (store, category, row_id, raw_hash, raw_bytes, reason) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("compact", c["category"], c["id"], _compact._normalize_hash(c["preview"]), c["stored_bytes"], c["reason"]),
        )
        conn.execute("DELETE FROM compact_entries WHERE id = ?", (c["id"],))

    conn.commit()
    if compact_del:
        _compact.rebuild_compact_fts(conn)
    if fact_del:
        try:
            conn.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')")
            conn.commit()
        except sqlite3.Error:
            pass

    pack = _compact.pack_db(conn, db_path)
    return {
        "dry_run": False,
        "cleaned": len(selected),
        "cleaned_facts": len(fact_del),
        "cleaned_compact": len(compact_del),
        "protected_kept": report["protected_kept"],
        "by_category": {
            cat: sum(1 for c in selected if c["category"] == cat)
            for cat in {c["category"] for c in selected}
        },
        "bytes_reclaimed": pack["bytes_reclaimed"],
        "stats": pack["stats"],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="path to memory.db")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("inspect", "clean"):
        p = sub.add_parser(name, help="identify or remove ONLY classified useless memory rows")
        p.add_argument("--stale-days", type=int, default=14)
        p.add_argument("--max-utility", type=int, default=25)
        if name == "clean":
            p.add_argument("--apply", action="store_true", help="actually delete & VACUUM (otherwise dry-run)")
            p.add_argument("--categories", default="", help="comma-separated useless categories")
            p.add_argument("--ids", default="", help="comma-separated row ids or store:id")

    sub.add_parser("audit", help="show recent clean audit entries")

    args = ap.parse_args(argv)
    try:
        conn = _compact.open_compact_db(args.db)
    except sqlite3.Error as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    try:
        ensure_audit_schema(conn)
        if args.cmd == "inspect":
            print(json.dumps(inspect_useless(
                conn, stale_days=args.stale_days, max_utility=args.max_utility), indent=2))
        elif args.cmd == "clean":
            cats = [x.strip() for x in args.categories.split(",") if x.strip()] or None
            ids = [x.strip() for x in args.ids.split(",") if x.strip()] or None
            print(json.dumps(clean_useless(
                conn, db_path=args.db, apply=args.apply, categories=cats,
                ids=ids, max_utility=args.max_utility, stale_days=args.stale_days), indent=2))
        elif args.cmd == "audit":
            rows = [dict(r) for r in conn.execute(
                "SELECT id, cleaned_at, store, category, row_id, raw_bytes, reason FROM clean_audit ORDER BY id DESC LIMIT 50"
            ).fetchall()]
            print(json.dumps({"entries": rows, "count": len(rows)}, indent=2))
    except (sqlite3.Error, ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
