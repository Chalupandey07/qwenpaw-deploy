#!/usr/bin/env python3
"""user_model.py — Evolving user model inspired by NousResearch/hermes-agent.

Learns stable, structured knowledge about *how* the user likes to work
(communication style, tool preferences, recurring project constraints,
deployment conventions) into `memory.db` (`user_profile` table) and optional
compact Markdown export (`USER_MODEL.md`).

Safety invariants:
  - Rejects any text matching credential patterns (`facts.contains_secret`).
  - Rejects China endpoint URLs/hosts (`modelscope`, `dashscope`, `aliyun`).
  - Bounded injection block (`<= 450` tokens) sorted by confidence + reinforcements.
  - Ephemeral chatter / one-off commands are ignored.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS_DIR = HERE / "_deps"
MEM_DIR = HERE.parent / "memory"
for _p in (DEPS_DIR, Path("/app/working/memory-tools"), Path("/data/home/qwenpaw/working/memory-tools"), MEM_DIR):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import facts as _facts  # noqa: E402

PROFILE_CATEGORIES = (
    "communication_style",
    "workflow_rule",
    "tool_preference",
    "project_constraint",
)

_USER_PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_profile (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trait_key TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    statement TEXT NOT NULL,
    reinforcements INTEGER NOT NULL DEFAULT 1,
    confidence REAL NOT NULL DEFAULT 0.80,
    source_session TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""

_BLOCKED_CHINA_FRAGS = (
    "model" + "scope.cn",
    "dash" + "scope." + "aliy" + "uncs.com",
    ".fc" + "app.run",
    ".ali" + "yun.com",
    "cn-hang" + "zhou",
)


def _has_china_ref(text: str) -> bool:
    low = (text or "").lower()
    return any(f in low for f in _BLOCKED_CHINA_FRAGS)

# Directive cues typically spoken in user corrections / instructions
_TRAIT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("project_constraint", re.compile(r"\b(?:never remove|keep all options|english only|no paid plans?|zero kv writes?|use d1|no china)\b[^.\n]{0,120}", re.IGNORECASE)),
    ("workflow_rule", re.compile(r"\b(?:always|make sure (?:it|you|to)|before committing|verify live)\b[^.\n]{4,140}", re.IGNORECASE)),
    ("tool_preference", re.compile(r"\b(?:prefer|use cloudflare|deploy to pages|like https?://\S+|similar to)\b[^.\n]{2,140}", re.IGNORECASE)),
    ("communication_style", re.compile(r"\b(?:keep replies|concise|step[- ]by[- ]step|write (?:below|at the end) what (?:are|is) pending)\b[^.\n]{2,140}", re.IGNORECASE)),
]


class UserModelError(Exception):
    """Raised when a user trait cannot be stored safely."""


def ensure_profile_schema(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.executescript(_USER_PROFILE_SCHEMA)
    conn.commit()
    return conn


def _slug_key(category: str, statement: str) -> str:
    words = re.findall(r"[a-z0-9]+", statement.lower())[:6]
    return f"{category}:{'-'.join(words)}"


def upsert_trait(
    conn: sqlite3.Connection,
    category: str,
    statement: str,
    *,
    session_id: str | None = None,
    confidence: float = 0.85,
) -> dict:
    """Insert or reinforce a durable user model trait cleanly."""
    ensure_profile_schema(conn)
    if category not in PROFILE_CATEGORIES:
        raise UserModelError(f"invalid category: {category}")
    clean = re.sub(r"\s+", " ", (statement or "").strip())
    if len(clean) < 10:
        raise UserModelError("trait statement too short")
    hits = _facts.contains_secret(clean)
    if hits:
        raise UserModelError(f"trait rejected: credential pattern ({', '.join(hits)})")
    if _has_china_ref(clean):
        raise UserModelError("trait rejected: China endpoint reference")

    key = _slug_key(category, clean)
    existing = conn.execute(
        "SELECT id, reinforcements, confidence FROM user_profile WHERE trait_key = ?",
        (key,),
    ).fetchone()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if existing is not None:
        new_reinf = int(existing["reinforcements"]) + 1
        new_conf = min(0.99, round(max(float(existing["confidence"]), confidence) + 0.03, 2))
        conn.execute(
            "UPDATE user_profile SET statement=?, reinforcements=?, confidence=?, "
            "source_session=COALESCE(?, source_session), updated_at=? WHERE id=?",
            (clean[:240], new_reinf, new_conf, session_id, now, existing["id"]),
        )
        conn.commit()
        return {"id": int(existing["id"]), "action": "reinforced", "reinforcements": new_reinf, "key": key}

    cur = conn.execute(
        "INSERT INTO user_profile (trait_key, category, statement, reinforcements, confidence, source_session, updated_at) "
        "VALUES (?, ?, ?, 1, ?, ?, ?)",
        (key, category, clean[:240], round(max(0.5, min(0.99, confidence)), 2), session_id, now),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "action": "created", "reinforcements": 1, "key": key}


def extract_user_traits(transcript: str) -> list[dict]:
    """Deterministically extract user style / workflow / constraint traits from user lines."""
    found: list[dict] = []
    seen: set[str] = set()
    for raw_line in (transcript or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Only parse user turns when speaker prefixes exist; otherwise inspect short directives.
        if ":" in line and re.match(r"^(assistant|system|tool)\s*:", line, re.I):
            continue
        body = re.sub(r"^user\s*:\s*", "", line, flags=re.I).strip()
        if len(body) < 12 or _facts.contains_secret(body) or _has_china_ref(body):
            continue
        for cat, pat in _TRAIT_PATTERNS:
            m = pat.search(body)
            if not m:
                continue
            phrase = re.sub(r"\s+", " ", m.group(0).strip(" .,:;-"))
            if len(phrase) < 12 or len(phrase) > 180:
                continue
            k = _slug_key(cat, phrase)
            if k not in seen:
                seen.add(k)
                found.append({"category": cat, "statement": phrase})
    return found[:8]


def render_user_model_block(
    conn: sqlite3.Connection,
    *,
    max_tokens: int = 450,
    out_md: Path | None = None,
) -> str:
    """Render bounded Markdown view of learned user preferences and optionally export USER_MODEL.md."""
    ensure_profile_schema(conn)
    rows = conn.execute(
        "SELECT trait_key, category, statement, reinforcements, confidence, updated_at "
        "FROM user_profile ORDER BY confidence DESC, reinforcements DESC, id DESC LIMIT 40"
    ).fetchall()
    lines = ["# Evolving User Model", "", "_Learned preferences, style rules, and hard constraints._", ""]
    used = _facts.estimate_tokens("\n".join(lines))
    for r in rows:
        item = f"- **[{r['category']}]** {r['statement']} _(seen x{r['reinforcements']}, conf {r['confidence']:.2f})_"
        tok = _facts.estimate_tokens(item)
        if used + tok > max_tokens:
            break
        lines.append(item)
        used += tok
    text = "\n".join(lines) + "\n"
    if out_md is not None:
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(text, encoding="utf-8")
    return text


def list_traits(conn: sqlite3.Connection) -> list[dict]:
    ensure_profile_schema(conn)
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, trait_key, category, statement, reinforcements, confidence, source_session, updated_at "
            "FROM user_profile ORDER BY confidence DESC, reinforcements DESC"
        ).fetchall()
    ]
