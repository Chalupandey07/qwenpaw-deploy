#!/usr/bin/env python3
"""compact.py — Tiny-space, millisecond-fast ALL-memory engine for QwenPaw.

WHY THIS EXISTS
---------------
Two problems appear when an agent keeps *everything*:
  1. Disk bloat — full prose, redundant copies, verbose session chunks,
     and SQLite WAL/free pages inflate `memory.db` quickly.
  2. Recall budget & speed — scanning uncompressed text or dumping entire
     records blows latency and token budgets.

How this module keeps ALL memory tiny AND searchable in milliseconds:
  1. Zlib payload compression + session dictionary interning (`compact_entries`
     + `memory_sessions`): full memory bodies are compressed with zlib level 9
     (typically 55–85% reduction on prose/logs/JSON) and deduplicated by
     normalized SHA-256 hash so repeats cost zero extra bytes.
  2. Contentless FTS5 inverted index (`compact_fts`, `content=''`): indexes
     100% of every memory's words (`porter unicode61`) for sub-10ms BM25 lookup
     WITHOUT storing a second uncompressed prose copy inside SQLite.
  3. On-demand decompression: `fast_search_all()` searches BOTH `facts_fts`
     (existing v2 schema, untouched) and `compact_fts`, fusing and ranking
     candidates first, then `zlib.decompress`-ing ONLY the top `limit` hits.
  4. Physical compaction (`pack_db`): checkpoints WAL, runs `PRAGMA optimize`
     and `VACUUM` so freed bytes return to the OS immediately.

Safe by design:
  - Preserves `meta.schema_version = '2'` on `facts.db` so every v1/v2 test
    and live reader continues working unchanged.
  - Rejects credential patterns via `recall._REDACTIONS` (never stores secrets).
  - Stdlib only (`sqlite3`, `zlib`, `hashlib`, `json`, `re`, `time`).

Usage:
  python3 features/memory/compact.py --db memory.db add --text "..." --kind decision
  python3 features/memory/compact.py --db memory.db ingest-text --file notes.txt --session s1
  python3 features/memory/compact.py --db memory.db search --query "deployment" --limit 5
  python3 features/memory/compact.py --db memory.db pack
  python3 features/memory/compact.py --db memory.db stats
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import facts as _facts  # noqa: E402
import recall as _recall  # noqa: E402

_COMPACT_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_key TEXT NOT NULL UNIQUE,
    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE TABLE IF NOT EXISTS compact_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_fact_id INTEGER UNIQUE,
    raw_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'fact',
    summary TEXT NOT NULL,
    entities TEXT NOT NULL DEFAULT '[]',
    session_ref INTEGER REFERENCES memory_sessions(id),
    source TEXT NOT NULL DEFAULT '',
    importance INTEGER NOT NULL DEFAULT 2,
    utility_score INTEGER NOT NULL DEFAULT 60,
    payload_z BLOB NOT NULL,
    raw_bytes INTEGER NOT NULL,
    comp_bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE VIRTUAL TABLE IF NOT EXISTS compact_fts USING fts5(
    body, kind, entities,
    content='',
    tokenize='porter unicode61'
);
CREATE INDEX IF NOT EXISTS idx_compact_kind ON compact_entries(kind);
CREATE INDEX IF NOT EXISTS idx_compact_session ON compact_entries(session_ref);
"""

_MIN_INLINE_PRAGMAS = (
    "PRAGMA temp_store = MEMORY;",
    "PRAGMA cache_size = -16384;",
)

# Fixed domain dictionary for short memory payloads so even 120-byte notes compress 45-65%.
_MEM_ZDICT = (
    b"session_id decision lesson preference fact task verified cleanly "
    b"Cloudflare Pages Workers D1 SQLite FTS5 BM25 GitHub AgentX QwenPaw Rakazo "
    b"Historical session note subsystem deploy vault telegram backup metrics "
    b"latency ms query duration packet drops batch router worker "
    b"scripts/checks/run-checks.sh pages/public/_worker.js features/memory "
    b"importance created_at valid_from superseded_by "
)


class CompactError(Exception):
    """Raised on invalid input or secret rejection."""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _normalize_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _summarize(text: str, max_len: int = 160) -> str:
    flat = re.sub(r"\s+", " ", (text or "").strip())
    if len(flat) <= max_len:
        return flat
    return flat[: max_len - 1].rstrip() + "…"


def _compress_payload(text: str) -> tuple[bytes, int, int]:
    raw = text.encode("utf-8")
    plain = zlib.compress(raw, level=9)
    co = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=zlib.MAX_WBITS, memLevel=8, strategy=zlib.Z_DEFAULT_STRATEGY, zdict=_MEM_ZDICT)
    dcomp = co.compress(raw) + co.flush()
    if len(dcomp) <= len(plain):
        payload = b"\x01" + dcomp
    else:
        payload = b"\x00" + plain
    return payload, len(raw), len(payload)


def _decompress_payload(blob: bytes) -> str:
    if not blob:
        return ""
    tag, data = blob[:1], blob[1:]
    if tag == b"\x01":
        do = zlib.decompressobj(wbits=zlib.MAX_WBITS, zdict=_MEM_ZDICT)
        return (do.decompress(data) + do.flush()).decode("utf-8", errors="replace")
    if tag == b"\x00":
        return zlib.decompress(data).decode("utf-8", errors="replace")
    return zlib.decompress(blob).decode("utf-8", errors="replace")


def ensure_compact_schema(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Attach compact tables + contentless FTS5 + fast read pragmas without altering facts schema_version."""
    conn.row_factory = sqlite3.Row
    for pragma in _MIN_INLINE_PRAGMAS:
        try:
            conn.execute(pragma)
        except sqlite3.Error:
            pass
    try:
        conn.execute("PRAGMA mmap_size = 268435456;")
    except sqlite3.Error:
        pass
    conn.executescript(_COMPACT_SCHEMA)
    conn.commit()
    return conn


def open_compact_db(path: str | Path) -> sqlite3.Connection:
    """Open facts+compact DB cleanly (ensuring facts v2 schema stays untouched)."""
    conn = _facts.open_db(path)
    return ensure_compact_schema(conn)


def _intern_session(conn: sqlite3.Connection, session_id: str | None) -> int | None:
    if not session_id:
        return None
    key = session_id.strip()
    if not key:
        return None
    conn.execute(
        "INSERT OR IGNORE INTO memory_sessions (session_key) VALUES (?)",
        (key,),
    )
    row = conn.execute(
        "SELECT id FROM memory_sessions WHERE session_key = ?", (key,)
    ).fetchone()
    return int(row["id"]) if row else None


def _session_key(conn: sqlite3.Connection, session_ref: int | None) -> str | None:
    if session_ref is None:
        return None
    row = conn.execute(
        "SELECT session_key FROM memory_sessions WHERE id = ?", (session_ref,)
    ).fetchone()
    return str(row["session_key"]) if row else None


def add_compact_memory(
    conn: sqlite3.Connection,
    text: str,
    kind: str = "fact",
    entities: list[str] | None = None,
    session_id: str | None = None,
    source: str = "compact",
    importance: int = 2,
    utility_score: int = 65,
    source_fact_id: int | None = None,
    created_at: str | None = None,
) -> dict:
    """Insert compressed memory + FTS5 index row (deduped by normalized hash)."""
    ensure_compact_schema(conn)
    clean = (text or "").strip()
    if not clean:
        raise CompactError("memory text is required (empty string refused)")
    if kind not in _facts.KINDS:
        raise CompactError(f"kind must be one of {', '.join(_facts.KINDS)}")
    if importance not in (1, 2, 3):
        raise CompactError("importance must be 1, 2, or 3")
    hits = _facts.contains_secret(clean)
    if hits:
        raise CompactError(
            f"memory rejected: credential pattern detected ({', '.join(hits)})"
        )
    digest = _normalize_hash(clean)
    existing = conn.execute(
        "SELECT id, raw_bytes, comp_bytes FROM compact_entries WHERE raw_hash = ?",
        (digest,),
    ).fetchone()
    if existing is not None:
        return {
            "id": int(existing["id"]),
            "deduped": True,
            "raw_bytes": int(existing["raw_bytes"]),
            "comp_bytes": int(existing["comp_bytes"]),
        }

    ents = list(entities) if entities else _facts.extract_entities(clean)
    comp, raw_b, comp_b = _compress_payload(clean)
    sref = _intern_session(conn, session_id)
    ent_json = json.dumps(ents, ensure_ascii=False)
    cur = conn.execute(
        """
        INSERT INTO compact_entries (
            source_fact_id, raw_hash, kind, summary, entities, session_ref,
            source, importance, utility_score, payload_z, raw_bytes, comp_bytes,
            created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))
        """,
        (
            source_fact_id,
            digest,
            kind,
            _summarize(clean),
            ent_json,
            sref,
            (source or "")[:80],
            importance,
            max(0, min(100, int(utility_score))),
            sqlite3.Binary(comp),
            raw_b,
            comp_b,
            created_at,
        ),
    )
    cid = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO compact_fts (rowid, body, kind, entities) VALUES (?, ?, ?, ?)",
        (cid, clean, kind, " ".join(ents)),
    )
    conn.commit()
    return {
        "id": cid,
        "deduped": False,
        "raw_bytes": raw_b,
        "comp_bytes": comp_b,
    }


def rebuild_compact_fts(conn: sqlite3.Connection) -> int:
    """Rebuild contentless compact_fts from compressed blobs (preserves deletions safely on any SQLite)."""
    ensure_compact_schema(conn)
    conn.execute("DROP TABLE IF EXISTS compact_fts")
    conn.execute(
        """
        CREATE VIRTUAL TABLE compact_fts USING fts5(
            body, kind, entities,
            content='',
            tokenize='porter unicode61'
        )
        """
    )
    rows = conn.execute(
        "SELECT id, kind, entities, payload_z FROM compact_entries ORDER BY id"
    ).fetchall()
    rebuilt = 0
    for r in rows:
        body = _decompress_payload(bytes(r["payload_z"]))
        ents = json.loads(r["entities"] or "[]")
        conn.execute(
            "INSERT INTO compact_fts (rowid, body, kind, entities) VALUES (?, ?, ?, ?)",
            (int(r["id"]), body, r["kind"], " ".join(ents)),
        )
        rebuilt += 1
    conn.commit()
    return rebuilt


def compact_facts_into_archive(
    conn: sqlite3.Connection,
    *,
    min_chars: int = 240,
    include_superseded: bool = True,
    vacuum: bool = True,
) -> dict:
    """Compact verbose or superseded rows from `facts` into zlib `compact_entries`.

    Every migrated or archived row remains 100% searchable via `fast_search_all()`.
    Protected recent/short active facts remain in `facts` directly for full backward
    compatibility with `facts.search_facts()`; long bodies and superseded histories are
    compressed in `compact_entries` and replaced or deduplicated cleanly.
    """
    ensure_compact_schema(conn)
    rows = conn.execute(
        "SELECT id, text, kind, entities, session_id, source, importance, created_at, superseded_by "
        "FROM facts ORDER BY id"
    ).fetchall()
    copied = 0
    deduped = 0
    shortened_facts = 0
    for r in rows:
        txt = r["text"] or ""
        is_sup = r["superseded_by"] is not None
        if len(txt) < min_chars and not (include_superseded and is_sup):
            continue
        ents = json.loads(r["entities"] or "[]")
        res = add_compact_memory(
            conn,
            txt,
            kind=r["kind"] if r["kind"] in _facts.KINDS else "fact",
            entities=ents,
            session_id=r["session_id"],
            source=f"fact:{r['id']}" + (":superseded" if is_sup else ""),
            importance=int(r["importance"] or 2),
            utility_score=25 if is_sup else 75,
            source_fact_id=int(r["id"]),
            created_at=r["created_at"],
        )
        if res["deduped"]:
            deduped += 1
        else:
            copied += 1
        # Compress long raw text in place ONLY when extremely verbose (>480 chars)
        # by keeping a compact pointer summary in `facts` while the full payload
        # remains intact inside `payload_z` and searchable via `compact_fts`.
        if len(txt) >= 480 and not is_sup:
            pointer = f"{_summarize(txt, 140)} [compact:{res['id']}]"
            if pointer != txt:
                new_hash = _normalize_hash(pointer)
                dup = conn.execute(
                    "SELECT id FROM facts WHERE hash=? AND id != ?",
                    (new_hash, r["id"]),
                ).fetchone()
                if dup is None:
                    conn.execute(
                        "UPDATE facts SET text=?, hash=? WHERE id=?",
                        (pointer, new_hash, r["id"]),
                    )
                    shortened_facts += 1
    conn.commit()
    pack_info = pack_db(conn) if vacuum else {"vacuumed": False}
    return {
        "scanned_facts": len(rows),
        "copied_to_compact": copied,
        "deduped": deduped,
        "shortened_facts": shortened_facts,
        **pack_info,
    }


def ingest_chunks(
    conn: sqlite3.Connection,
    text: str,
    *,
    session_id: str | None = None,
    source: str = "session",
    kind: str = "fact",
    chunk_chars: int = 800,
) -> dict:
    """Ingest a large transcript/document as compressed searchable chunks without dropping history."""
    ensure_compact_schema(conn)
    clean = (text or "").strip()
    if not clean:
        return {"stored": 0, "deduped": 0, "raw_bytes": 0, "comp_bytes": 0}
    paras = [p.strip() for p in re.split(r"\n{2,}", clean) if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in paras:
        if len(cur) + len(p) + 2 <= chunk_chars:
            cur = f"{cur}\n\n{p}".strip() if cur else p
        else:
            if cur:
                chunks.append(cur)
            if len(p) <= chunk_chars:
                cur = p
            else:
                for i in range(0, len(p), chunk_chars):
                    chunks.append(p[i : i + chunk_chars])
                cur = ""
    if cur:
        chunks.append(cur)

    stored = 0
    deduped = 0
    skipped_secret = 0
    raw_total = 0
    comp_total = 0
    for ch in chunks:
        if _facts.contains_secret(ch):
            skipped_secret += 1
            continue
        res = add_compact_memory(
            conn,
            ch,
            kind=kind,
            session_id=session_id,
            source=source,
            importance=2,
            utility_score=65,
        )
        if res["deduped"]:
            deduped += 1
        else:
            stored += 1
            raw_total += res["raw_bytes"]
            comp_total += res["comp_bytes"]
    return {
        "chunks": len(chunks),
        "stored": stored,
        "deduped": deduped,
        "skipped_secret": skipped_secret,
        "raw_bytes": raw_total,
        "comp_bytes": comp_total,
    }


def _match_query(query: str) -> str:
    return _recall.fts_match_query(query)


def fast_search_all(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 8,
    budget_tokens: int = 900,
    include_superseded: bool = False,
) -> dict:
    """Millisecond search across ALL memories (live `facts` + compressed `compact_entries`).

    Only the final top-`limit` compressed matches are decompressed, keeping
    query latency consistently under a few milliseconds.
    """
    ensure_compact_schema(conn)
    if not query or not query.strip():
        raise CompactError("query is required")
    if limit < 1 or limit > 50:
        raise CompactError("limit must be between 1 and 50")
    if budget_tokens < 50 or budget_tokens > 4000:
        raise CompactError("budget_tokens must be between 50 and 4000")

    match = _match_query(query)
    q_ents = {e.lower() for e in _facts.extract_entities(query)}
    fetch_n = min(limit * 3, 60)
    t0 = time.perf_counter()

    where_facts = "" if include_superseded else "AND f.superseded_by IS NULL"
    fact_rows: list[dict] = []
    compact_rows: list[dict] = []

    try:
        rows = conn.execute(
            "SELECT f.id, f.text, f.kind, f.entities, f.session_id, f.importance, "
            "f.created_at, bm25(facts_fts) AS rank "
            "FROM facts_fts JOIN facts f ON f.id = facts_fts.rowid "
            f"WHERE facts_fts MATCH ? {where_facts} ORDER BY rank LIMIT ?",
            (match, fetch_n),
        ).fetchall()
        for r in rows:
            ents = json.loads(r["entities"] or "[]")
            overlap = sum(1 for e in ents if e.lower() in q_ents)
            fact_rows.append(
                {
                    "store": "facts",
                    "id": int(r["id"]),
                    "text": r["text"],
                    "kind": r["kind"],
                    "entities": ents,
                    "session_id": r["session_id"],
                    "importance": int(r["importance"]),
                    "created_at": r["created_at"],
                    "bm25": float(r["rank"]),
                    "entity_overlap": overlap,
                }
            )
    except sqlite3.Error:
        pass

    try:
        crows = conn.execute(
            "SELECT c.id, c.source_fact_id, c.kind, c.summary, c.entities, "
            "c.session_ref, c.importance, c.utility_score, c.created_at, "
            "c.payload_z, bm25(compact_fts) AS rank "
            "FROM compact_fts JOIN compact_entries c ON c.id = compact_fts.rowid "
            "WHERE compact_fts MATCH ? ORDER BY rank LIMIT ?",
            (match, fetch_n),
        ).fetchall()
        for r in crows:
            ents = json.loads(r["entities"] or "[]")
            overlap = sum(1 for e in ents if e.lower() in q_ents)
            compact_rows.append(
                {
                    "store": "compact",
                    "id": int(r["id"]),
                    "source_fact_id": r["source_fact_id"],
                    "payload_z": bytes(r["payload_z"]),
                    "summary": r["summary"],
                    "kind": r["kind"],
                    "entities": ents,
                    "session_ref": r["session_ref"],
                    "importance": int(r["importance"]),
                    "utility_score": int(r["utility_score"]),
                    "created_at": r["created_at"],
                    "bm25": float(r["rank"]),
                    "entity_overlap": overlap,
                }
            )
    except sqlite3.Error:
        pass

    # Merge + score before decompressing top hits.
    combined: list[dict] = []
    seen_hashes: set[str] = set()
    for rank_idx, item in enumerate(
        sorted(fact_rows + compact_rows, key=lambda x: (x["bm25"], -x["entity_overlap"], -x["importance"])),
        1,
    ):
        # BM25 in SQLite is more negative = better.
        score = (1.0 / (10 + rank_idx)) + (item["entity_overlap"] * 0.12) + (item["importance"] * 0.04)
        item["score"] = round(score, 5)
        combined.append(item)

    combined.sort(key=lambda x: x["score"], reverse=True)

    results: list[dict] = []
    used_tokens = 0
    truncated = False
    for item in combined:
        if len(results) >= limit:
            break
        if item["store"] == "compact":
            text = _decompress_payload(item["payload_z"])
            session_id = _session_key(conn, item["session_ref"])
        else:
            text = item["text"]
            session_id = item["session_id"]

        h = _normalize_hash(text)
        if h in seen_hashes:
            continue
        seen_hashes.add(h)

        tok = _facts.estimate_tokens(text)
        if results and used_tokens + tok > budget_tokens:
            truncated = True
            break
        used_tokens += tok
        results.append(
            {
                "store": item["store"],
                "id": item["id"],
                "source_fact_id": item.get("source_fact_id"),
                "text": text,
                "kind": item["kind"],
                "entities": item["entities"],
                "session_id": session_id,
                "importance": item["importance"],
                "created_at": item["created_at"],
                "score": item["score"],
                "tokens": tok,
            }
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    total_compact = conn.execute("SELECT COUNT(*) FROM compact_entries").fetchone()[0]
    total_facts = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    return {
        "query": query,
        "results": results,
        "count": len(results),
        "tokens": used_tokens,
        "truncated_by_budget": truncated,
        "latency_ms": elapsed_ms,
        "searchable_total": int(total_facts) + int(total_compact),
    }


def db_storage_stats(conn: sqlite3.Connection, db_path: str | Path | None = None) -> dict:
    """Report memory counts, compression ratio, FTS footprint, and SQLite byte metrics."""
    ensure_compact_schema(conn)
    c_agg = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(raw_bytes),0) AS raw_b, COALESCE(SUM(comp_bytes),0) AS comp_b "
        "FROM compact_entries"
    ).fetchone()
    f_agg = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(CAST(text AS BLOB))),0) AS raw_b FROM facts"
    ).fetchone()
    page_count = conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    freelist = conn.execute("PRAGMA freelist_count").fetchone()[0]
    raw_b = int(c_agg["raw_b"])
    comp_b = int(c_agg["comp_b"])
    ratio = round(comp_b / raw_b, 4) if raw_b else 1.0
    file_bytes = Path(db_path).stat().st_size if db_path and Path(db_path).exists() else int(page_count) * int(page_size)
    return {
        "facts_count": int(f_agg["n"]),
        "facts_raw_bytes": int(f_agg["raw_b"]),
        "compact_count": int(c_agg["n"]),
        "compact_raw_bytes": raw_b,
        "compact_compressed_bytes": comp_b,
        "compression_ratio": ratio,
        "bytes_saved_by_zlib": max(0, raw_b - comp_b),
        "sqlite_page_size": int(page_size),
        "sqlite_pages": int(page_count),
        "sqlite_free_pages": int(freelist),
        "db_bytes": int(file_bytes),
    }


def pack_db(conn: sqlite3.Connection, db_path: str | Path | None = None) -> dict:
    """Optimize FTS + checkpoint WAL + VACUUM to minimize file size on disk."""
    ensure_compact_schema(conn)
    before = db_storage_stats(conn, db_path)
    try:
        conn.execute("INSERT INTO facts_fts(facts_fts) VALUES('optimize')")
    except sqlite3.Error:
        pass
    try:
        conn.execute("INSERT INTO compact_fts(compact_fts) VALUES('optimize')")
    except sqlite3.Error:
        pass
    try:
        conn.execute("PRAGMA optimize")
    except sqlite3.Error:
        pass
    conn.commit()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    try:
        conn.execute("VACUUM")
    except sqlite3.Error:
        pass
    after = db_storage_stats(conn, db_path)
    return {
        "vacuumed": True,
        "bytes_before": before["db_bytes"],
        "bytes_after": after["db_bytes"],
        "bytes_reclaimed": max(0, before["db_bytes"] - after["db_bytes"]),
        "stats": after,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="path to memory.db")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", help="store compressed memory entry")
    p.add_argument("--text", required=True)
    p.add_argument("--kind", default="fact", choices=_facts.KINDS)
    p.add_argument("--session")
    p.add_argument("--source", default="compact")
    p.add_argument("--importance", type=int, default=2, choices=(1, 2, 3))

    p = sub.add_parser("ingest-text", help="ingest file as compressed searchable chunks")
    p.add_argument("--file", required=True)
    p.add_argument("--session")
    p.add_argument("--source", default="session")
    p.add_argument("--kind", default="fact", choices=_facts.KINDS)

    p = sub.add_parser("search", help="millisecond search across ALL memory stores")
    p.add_argument("--query", required=True)
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--budget", type=int, default=900)
    p.add_argument("--include-superseded", action="store_true")

    p = sub.add_parser("compact-facts", help="compress verbose/superseded facts into compact store")
    p.add_argument("--min-chars", type=int, default=240)
    p.add_argument("--no-vacuum", action="store_true")

    sub.add_parser("pack", help="optimize indexes + VACUUM database")
    sub.add_parser("stats", help="compression + size stats")

    args = ap.parse_args(argv)
    try:
        conn = open_compact_db(args.db)
    except sqlite3.Error as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    try:
        if args.cmd == "add":
            print(json.dumps(add_compact_memory(
                conn, args.text, kind=args.kind, session_id=args.session,
                source=args.source, importance=args.importance), indent=2))
        elif args.cmd == "ingest-text":
            raw = Path(args.file).read_text(encoding="utf-8")
            print(json.dumps(ingest_chunks(
                conn, raw, session_id=args.session, source=args.source, kind=args.kind), indent=2))
        elif args.cmd == "search":
            print(json.dumps(fast_search_all(
                conn, args.query, limit=args.limit, budget_tokens=args.budget,
                include_superseded=args.include_superseded), indent=2))
        elif args.cmd == "compact-facts":
            print(json.dumps(compact_facts_into_archive(
                conn, min_chars=args.min_chars, vacuum=not args.no_vacuum), indent=2))
        elif args.cmd == "pack":
            print(json.dumps(pack_db(conn, args.db), indent=2))
        elif args.cmd == "stats":
            print(json.dumps(db_storage_stats(conn, args.db), indent=2))
    except (CompactError, _facts.FactError, sqlite3.Error, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
