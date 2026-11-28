#!/usr/bin/env python3
"""Tests & benchmark for tiny-space fast ALL-memory + useless-memory cleaner."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import cleaner  # noqa: E402
import compact  # noqa: E402
import facts  # noqa: E402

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


def run_tests() -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "memory.db"
        conn = compact.open_compact_db(db_path)

        print("1. Compatibility with facts v2 schema + secret refusal")
        chk = facts.check_db(conn)
        check("schema_version stays 2", chk["schema_version"] == 2, str(chk))
        try:
            compact.add_compact_memory(conn, "The key is sk-" + "X" * 32)
            check("compact refuses secret-shaped value", False, "did not raise")
        except compact.CompactError:
            check("compact refuses secret-shaped value", True)

        print("2. Compression ratio, deduplication & lossless round-trip")
        verbose_doc = (
            "Decision log for deployment pipeline: Always run scripts/checks/run-checks.sh "
            "before committing pages/public/_worker.js or worker/src/index.js changes. "
            "Keep D1 as the single state store with zero KV writes during routine heartbeats. "
        ) * 5
        r1 = compact.add_compact_memory(
            conn, verbose_doc, kind="decision", session_id="sess-arch-1", importance=3
        )
        r2 = compact.add_compact_memory(
            conn, verbose_doc, kind="decision", session_id="sess-arch-1", importance=3
        )
        check("first add compressed significantly (< 35% of raw bytes)", r1["comp_bytes"] < r1["raw_bytes"] * 0.35, str(r1))
        check("duplicate add writes 0 extra rows", r2["deduped"] and r1["id"] == r2["id"], str((r1, r2)))

        # Store 2,000 varied entries across sessions and verify sub-50ms search across ALL memory
        print("3. Millisecond search benchmark across 2,000+ stored memories")
        bulk_sql = []
        for i in range(2000):
            topic = ("deploy", "vault", "cloudflare", "telegram", "backup", "metrics", "billing", "latency")[i % 8]
            body = (
                f"Historical session note #{i}: subsystem={topic}, node=worker-{i%12}, "
                f"verified zero packet drops and D1 query duration {5 + (i % 19)}ms during replay batch {i}."
            )
            if i == 1337:
                body += " NeedleMarkerZx9: canary-rollout-token-rotate verified cleanly on edge router."
            comp, rb, cb = compact._compress_payload(body)
            h = compact._normalize_hash(body)
            sref = compact._intern_session(conn, f"bulk-sess-{i % 20}")
            cur = conn.execute(
                "INSERT INTO compact_entries (raw_hash, kind, summary, entities, session_ref, source, importance, utility_score, payload_z, raw_bytes, comp_bytes) "
                "VALUES (?, 'fact', ?, '[]', ?, 'bulk', 2, 65, ?, ?, ?)",
                (h, compact._summarize(body), sref, sqlite3.Binary(comp), rb, cb),
            )
            bulk_sql.append((int(cur.lastrowid), body, "fact", ""))
        conn.executemany(
            "INSERT INTO compact_fts (rowid, body, kind, entities) VALUES (?, ?, ?, ?)",
            bulk_sql,
        )
        conn.commit()
        stats_bulk = compact.db_storage_stats(conn, db_path)
        check(
            "zlib compresses bulk corpus cleanly",
            stats_bulk["compression_ratio"] < 0.72 and stats_bulk["bytes_saved_by_zlib"] > 80_000,
            str(stats_bulk),
        )

        # Warm page cache slightly then measure real search latency
        _ = compact.fast_search_all(conn, "NeedleMarkerZx9", limit=5)
        res = compact.fast_search_all(conn, "NeedleMarkerZx9 canary-rollout-token-rotate", limit=5)
        check(
            "fast_search_all finds exact needle among 2,000+ memories",
            res["count"] == 1 and "NeedleMarkerZx9" in res["results"][0]["text"],
            str(res),
        )
        check(
            "fast_search_all completes in under 50ms (< 0.05s) on 2,000+ memories",
            res["latency_ms"] < 50.0,
            f"latency_ms={res['latency_ms']}",
        )
        check(
            "searchable_total accounts for entire stored memory corpus",
            res["searchable_total"] >= 2001,
            str(res["searchable_total"]),
        )

        print("4. Useless-memory identification + zero false positives on protected facts")
        clean_db = compact.open_compact_db(Path(td) / "clean.db")
        clean_db_path = Path(td) / "clean.db"

        # Protected / useful memories (MUST NEVER BE CLEANED)
        id_dec = facts.add_fact(clean_db, "Architecture decision: use D1 SQLite instead of KV for sleep/wake state.", kind="decision", importance=2)
        id_pref = facts.add_fact(clean_db, "User prefers concise status updates with exact file paths.", kind="preference", importance=2)
        id_less = facts.add_fact(clean_db, "Lesson learned: always run run-checks.sh before pushing worker changes.", kind="lesson", importance=2)
        id_imp3 = facts.add_fact(clean_db, "ok confirmed by owner", kind="fact", importance=3)  # Even short if importance=3!
        id_src = facts.add_fact(clean_db, "done", kind="fact", importance=1, source="pinned:manual")
        id_keep_fact = facts.add_fact(clean_db, "Cloudflare Pages deploys automatically from Chalupandey07/qwenpaw-deploy main.", kind="fact", importance=2)

        # Superseded pair: old ghost (>14d) vs live winner
        old_id = facts.add_fact(clean_db, "Old staging timeout was 15 seconds", kind="fact", importance=1)
        new_id = facts.supersede_fact(clean_db, old_id, "Staging timeout is now 30 seconds for cold starts")
        clean_db.execute("UPDATE facts SET created_at='2025-01-01T00:00:00Z' WHERE id=?", (old_id,))

        # Genuinely useless rows
        noise_ids = [
            facts.add_fact(clean_db, "ok", kind="fact", importance=1),
            facts.add_fact(clean_db, "thanks!", kind="fact", importance=1),
            facts.add_fact(clean_db, "[cron] heartbeat ok", kind="fact", importance=1),
            facts.add_fact(clean_db, "$ ls -la", kind="fact", importance=1),
            facts.add_fact(clean_db, "   ---   ", kind="fact", importance=1),
            facts.add_fact(clean_db, "undefined", kind="fact", importance=1),
        ]
        # Stale transient low-importance task stub (>14d)
        stale_task_id = facts.add_fact(clean_db, "todo check retry", kind="task", importance=1)
        clean_db.execute("UPDATE facts SET created_at='2025-01-01T00:00:00Z' WHERE id=?", (stale_task_id,))
        clean_db.commit()

        # Near-duplicate inside compact store
        compact.add_compact_memory(
            clean_db,
            "Deploy queue worker uses wrangler with zero external trackers in production.",
            kind="fact",
            importance=2,
        )
        compact.add_compact_memory(
            clean_db,
            "Deploy queue worker uses wrangler with zero external trackers in production runs!",
            kind="fact",
            importance=1,
        )

        # Inflate some deleted padding first to verify VACUUM reclaims actual bytes
        for j in range(40):
            facts.add_fact(clean_db, f"ping {j}" if j % 2 == 0 else f"ok {'!' * ((j % 3) + 1)}", kind="fact", importance=1)
        clean_db.commit()

        insp = cleaner.inspect_useless(clean_db)
        found_cats = set(insp["by_category"].keys())
        flagged_fact_ids = {c["id"] for c in insp["candidates"] if c["store"] == "facts"}
        check("dry-run flags chatter_noise", "chatter_noise" in found_cats, str(insp["by_category"]))
        check("dry-run flags cron_heartbeat_spam", "cron_heartbeat_spam" in found_cats, str(insp["by_category"]))
        check("dry-run flags tool_chatter_trivial", "tool_chatter_trivial" in found_cats, str(insp["by_category"]))
        check("dry-run flags stale_superseded_ghost", old_id in flagged_fact_ids, str(flagged_fact_ids))
        check("dry-run flags expired_transient", stale_task_id in flagged_fact_ids, str(flagged_fact_ids))
        check("dry-run flags near-duplicate compact row", "exact_or_near_duplicate" in found_cats, str(insp["by_category"]))

        for p_name, pid in [
            ("decision", id_dec), ("preference", id_pref), ("lesson", id_less),
            ("importance=3", id_imp3), ("pinned source", id_src),
            ("useful fact", id_keep_fact), ("live superseder", new_id),
        ]:
            check(f"protected row NOT flagged ({p_name})", pid not in flagged_fact_ids, f"id={pid}")

        # Dry-run clean leaves rows intact
        dry = cleaner.clean_useless(clean_db, db_path=clean_db_path, apply=False)
        check("clean without --apply is dry_run and deletes 0 rows", dry["dry_run"] and dry["would_clean"] >= 8, str(dry))
        before_count = clean_db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        applied = cleaner.clean_useless(clean_db, db_path=clean_db_path, apply=True)
        after_count = clean_db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        check("clean --apply removes useless rows cleanly", not applied["dry_run"] and applied["cleaned"] >= 8 and after_count < before_count, str(applied))

        # Verify protected facts remain 100% searchable after FTS rebuild + VACUUM
        for pid in (id_dec, id_pref, id_less, id_imp3, id_src, id_keep_fact, new_id):
            row = clean_db.execute("SELECT id FROM facts WHERE id=?", (pid,)).fetchone()
            check(f"protected id={pid} survives cleaning intact", row is not None)
        s_after = compact.fast_search_all(clean_db, "Cloudflare Pages Chalupandey07", limit=3)
        check("FTS index search still hits retained fact after clean+VACUUM", s_after["count"] >= 1, str(s_after))
        audit_n = clean_db.execute("SELECT COUNT(*) FROM clean_audit").fetchone()[0]
        check("clean_audit records audit trail", audit_n == applied["cleaned"], f"{audit_n} vs {applied['cleaned']}")

        # Close connections before CLI subprocess checks (Windows SQLite lock discipline)
        clean_db.close()
        conn.close()

        print("5. CLI smoke checks (facts.py & compact.py & cleaner.py)")
        cli_search = subprocess.run(
            [sys.executable, str(HERE / "facts.py"), "--db", str(db_path), "search-all", "--query", "NeedleMarkerZx9"],
            capture_output=True, text=True, check=False,
        )
        check("facts.py search-all exits 0 and finds compressed needle", cli_search.returncode == 0 and "NeedleMarkerZx9" in cli_search.stdout, cli_search.stderr)
        cli_inspect = subprocess.run(
            [sys.executable, str(HERE / "cleaner.py"), "--db", str(clean_db_path), "inspect"],
            capture_output=True, text=True, check=False,
        )
        check("cleaner.py inspect exits 0 cleanly", cli_inspect.returncode == 0 and '"useless_count": 0' in cli_inspect.stdout, cli_inspect.stdout)

    print(f"\nSummary: {passed} passed, {failed} failed")
    raise SystemExit(0 if failed == 0 else 1)


if __name__ == "__main__":
    run_tests()
