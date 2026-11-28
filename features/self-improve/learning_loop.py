#!/usr/bin/env python3
"""learning_loop.py — Hermes-style closed self-improving agent loop for QwenPaw.

Mirrors the architecture of `NousResearch/hermes-agent`:
  1. Skill Usage Telemetry (`.usage.json` sidecars per skill): invocations,
     successes, failures, consecutive failures, `created_by`, `pinned`, notes.
  2. Lifecycle Curator (`active` -> `stale` -> `.archive/`): inactive or
     failing agent-created skills rotate cleanly into `.archive/<name>/` (never
     hard-deleted), while `pinned` and `user`-created skills stay untouched.
  3. Surgical Skill Refinement (`improve_skill`): updates an existing skill's
     `## Edge cases & learned fixes` and `## Checks` atomically through a temp
     staging folder scanned by `features/skills/scan.py --fail-on high` +
     credential/China refusals BEFORE touching the live skill.
  4. Post-Task Closed-Loop Reflection (`reflect_turn`):
       - Complex completed workflow (>= 4 steps or recovery after error)
         nudges creation of a new reviewed draft skill (`write_skill.write_draft`)
         when no existing skill handles it.
       - Existing skill hit an edge case -> patches that skill via `improve_skill`.
       - Extracts durable facts/decisions/lessons, discards noisy chatter/cron
         spam via `cleaner.classify_text`, stores useful entries in
         `compact.add_compact_memory()` (tiny-space FTS5 searchable in ms).
       - Updates `user_model` (`user_profile` table + `USER_MODEL.md`).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FEATURES = HERE.parent
DEPS_DIR = HERE / "_deps"
MEM_DIR = FEATURES / "memory"
SKILLS_DIR = FEATURES / "skills"
SELF_WRITTEN_DIR = SKILLS_DIR / "self-written"

# Support both in-repo layout (features/*) AND standalone container install
# (e.g. /app/working/workspaces/default/skills/self-improve/_deps + /app/working/memory-tools).
_SEARCH_PATHS = [
    HERE,
    DEPS_DIR,
    Path("/app/working/memory-tools"),
    Path("/data/home/qwenpaw/working/memory-tools"),
    MEM_DIR,
    SKILLS_DIR,
    SELF_WRITTEN_DIR,
]
for _p in _SEARCH_PATHS:
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cleaner as _cleaner  # noqa: E402
import compact as _compact  # noqa: E402
import facts as _facts  # noqa: E402
import scan as _scan  # noqa: E402
import user_model as _user_model  # noqa: E402
import write_skill as _write_skill  # noqa: E402

DEFAULT_STALE_DAYS = 30
DEFAULT_ARCHIVE_DAYS = 60
USAGE_FILENAME = ".usage.json"

_ACTION_STEP_RE = re.compile(
    r"^\s*(?:\d+\.|[-*])\s+\S+|"
    r"\b(?:ran|executed|created|updated|patched|edited|deployed|verified|tested|"
    r"built|checked|configured|installed|fixed|resolved)\b",
    re.IGNORECASE,
)

_RECOVERY_RE = re.compile(
    r"\b(?:fixed|resolved|workaround|instead of|root cause|failed with|retried with|edge case)\b",
    re.IGNORECASE,
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _parse_iso(ts: str | None) -> float:
    if not ts:
        return 0.0
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def _usage_path(skill_dir: Path) -> Path:
    return skill_dir / USAGE_FILENAME


def load_usage(skill_dir: Path) -> dict:
    p = _usage_path(skill_dir)
    base = {
        "skill": skill_dir.name,
        "created_by": "user",
        "pinned": False,
        "invocations": 0,
        "successes": 0,
        "failures": 0,
        "consecutive_failures": 0,
        "created_at": _now_iso(),
        "last_used_at": None,
        "revisions": [],
        "notes": [],
    }
    if not p.is_file():
        return base
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            base.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    return base


def save_usage(skill_dir: Path, data: dict) -> Path:
    p = _usage_path(skill_dir)
    data["notes"] = list(data.get("notes", []))[-15:]
    data["revisions"] = list(data.get("revisions", []))[-15:]
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return p


def _locate_skill_dir(skills_root: Path, skill_name: str) -> Path | None:
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,62}", skill_name or ""):
        return None
    for candidate in (skills_root / skill_name, skills_root / "drafts" / skill_name):
        if (candidate / "SKILL.md").is_file():
            return candidate
    return None


def record_skill_outcome(
    skills_root: Path,
    skill_name: str,
    *,
    success: bool,
    note: str = "",
    created_by: str | None = None,
    pinned: bool | None = None,
) -> dict:
    """Update `.usage.json` telemetry sidecar for a skill invocation."""
    sdir = _locate_skill_dir(skills_root, skill_name)
    if sdir is None:
        raise FileNotFoundError(f"skill not found: {skill_name}")
    data = load_usage(sdir)
    if created_by in ("agent", "user"):
        data["created_by"] = created_by
    if pinned is not None:
        data["pinned"] = bool(pinned)
    data["invocations"] = int(data.get("invocations", 0)) + 1
    if success:
        data["successes"] = int(data.get("successes", 0)) + 1
        data["consecutive_failures"] = 0
    else:
        data["failures"] = int(data.get("failures", 0)) + 1
        data["consecutive_failures"] = int(data.get("consecutive_failures", 0)) + 1
    data["last_used_at"] = _now_iso()
    clean_note = _clean_line(note)
    if clean_note and not _facts.contains_secret(clean_note):
        data.setdefault("notes", []).append({"at": data["last_used_at"], "ok": success, "note": clean_note[:160]})
    save_usage(sdir, data)
    return data


def _clean_line(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def skill_lifecycle_state(
    skill_dir: Path,
    *,
    now_ts: float | None = None,
    stale_days: int = DEFAULT_STALE_DAYS,
    archive_days: int = DEFAULT_ARCHIVE_DAYS,
) -> dict:
    """Evaluate active / stale / archive_candidate / pinned state for one skill."""
    now = now_ts if now_ts is not None else time.time()
    usage = load_usage(skill_dir)
    ref_iso = usage.get("last_used_at") or usage.get("created_at")
    ref_ts = _parse_iso(ref_iso)
    idle_days = max(0.0, (now - ref_ts) / 86400.0) if ref_ts else 0.0
    is_agent = usage.get("created_by") == "agent"
    is_pinned = bool(usage.get("pinned"))
    consec_fail = int(usage.get("consecutive_failures", 0))

    if is_pinned:
        state = "pinned"
    elif is_agent and (idle_days >= archive_days or (consec_fail >= 4 and int(usage.get("successes", 0)) == 0)):
        state = "archive_candidate"
    elif idle_days >= stale_days or consec_fail >= 2:
        state = "stale"
    else:
        state = "active"

    return {
        "skill": skill_dir.name,
        "path": str(skill_dir),
        "state": state,
        "created_by": usage.get("created_by", "user"),
        "pinned": is_pinned,
        "invocations": int(usage.get("invocations", 0)),
        "successes": int(usage.get("successes", 0)),
        "failures": int(usage.get("failures", 0)),
        "idle_days": round(idle_days, 1),
    }


def curate_skills(
    skills_root: Path,
    *,
    stale_days: int = DEFAULT_STALE_DAYS,
    archive_days: int = DEFAULT_ARCHIVE_DAYS,
    apply: bool = False,
    now_ts: float | None = None,
) -> dict:
    """Audit skill lifecycles; optionally archive stale agent-created skills safely into `.archive/`."""
    skills_root = Path(skills_root)
    if not skills_root.exists():
        return {"skills": [], "stale": [], "archived": [], "apply": apply}
    candidates: list[Path] = []
    for base in (skills_root, skills_root / "drafts"):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if child.name in ("drafts", ".archive") or not child.is_dir():
                continue
            if (child / "SKILL.md").is_file():
                candidates.append(child)

    report = []
    stale = []
    archived = []
    archive_dir = skills_root / ".archive"

    for sdir in candidates:
        st = skill_lifecycle_state(
            sdir, now_ts=now_ts, stale_days=stale_days, archive_days=archive_days
        )
        report.append(st)
        if st["state"] == "stale":
            stale.append(st["skill"])
        elif st["state"] == "archive_candidate":
            if apply:
                archive_dir.mkdir(parents=True, exist_ok=True)
                dest = archive_dir / sdir.name
                if dest.exists():
                    dest = archive_dir / f"{sdir.name}-{int(time.time())}"
                shutil.move(str(sdir), str(dest))
                st["archived_to"] = str(dest)
            archived.append(st["skill"])

    return {
        "apply": apply,
        "total": len(report),
        "active": sum(1 for r in report if r["state"] in ("active", "pinned")),
        "stale": stale,
        "archived": archived,
        "items": report,
    }


def restore_skill(skills_root: Path, skill_name: str, *, to_drafts: bool = False) -> Path:
    """Recover an archived skill back out of `.archive/`."""
    src = Path(skills_root) / ".archive" / skill_name
    if not (src / "SKILL.md").is_file():
        raise FileNotFoundError(f"archived skill not found: {skill_name}")
    dest_parent = Path(skills_root) / "drafts" if to_drafts else Path(skills_root)
    dest_parent.mkdir(parents=True, exist_ok=True)
    dest = dest_parent / skill_name
    if dest.exists():
        raise FileExistsError(f"destination already exists: {dest}")
    shutil.move(str(src), str(dest))
    return dest


def improve_skill(
    skills_root: Path,
    skill_name: str,
    *,
    fix_note: str,
    check_line: str | None = None,
    dry_run: bool = False,
) -> tuple[int, str]:
    """Surgically patch an existing skill with a learned fix, gated by security scan."""
    sdir = _locate_skill_dir(Path(skills_root), skill_name)
    if sdir is None:
        return 2, f"NOT_FOUND: no skill '{skill_name}' in {skills_root}"

    clean_fix = _clean_line(fix_note)
    if len(clean_fix) < 8:
        return 2, "REFUSED: fix note is too short to be actionable"

    candidate_input = clean_fix + ("\n" + _clean_line(check_line) if check_line else "")
    reason = _write_skill.refusal_reason(candidate_input)
    if reason:
        return 2, "REFUSED: " + reason

    orig = (sdir / "SKILL.md").read_text(encoding="utf-8")
    if clean_fix.lower() in orig.lower():
        return 0, f"NOOP: skill '{skill_name}' already documents this edge case"

    # Append fix cleanly under ## Edge cases & learned fixes
    section = "## Edge cases & learned fixes"
    stamp = datetime.now(timezone.utc).date().isoformat()
    bullet = f"- ({stamp}) {clean_fix}"
    if check_line:
        clean_chk = _clean_line(check_line)
        bullet += f" Check: {clean_chk}."

    if section in orig:
        updated = orig.rstrip() + "\n" + bullet + "\n"
    else:
        updated = orig.rstrip() + f"\n\n{section}\n\n{bullet}\n"

    reason2 = _write_skill.refusal_reason(updated, updated)
    if reason2:
        return 2, "REFUSED: " + reason2

    # Security scan in temp copy BEFORE touching installed skill
    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td) / sdir.name
        tmp_dir.mkdir(parents=True)
        (tmp_dir / "SKILL.md").write_text(updated, encoding="utf-8")
        report = _scan.scan_skill(tmp_dir)
        bad = [
            (f.severity, f.rule, f.excerpt)
            for f in report.findings
            if f.severity in ("high", "critical")
        ]
        if not report.frontmatter_ok or bad:
            return 1, "REJECTED: refined SKILL.md failed security scanner: " + "; ".join(
                f"{s}/{r}: {e}" for s, r, e in bad
            )

    if dry_run:
        return 0, f"DRY_RUN_OK: patch validated for {sdir / 'SKILL.md'}"

    (sdir / "SKILL.md").write_text(updated, encoding="utf-8")
    usage = load_usage(sdir)
    usage.setdefault("revisions", []).append(
        {"at": _now_iso(), "note": clean_fix[:160]}
    )
    save_usage(sdir, usage)
    return 0, f"UPDATED: refined {sdir / 'SKILL.md'} cleanly"


def _derive_skill_slug(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", (title or "").lower())[:4]
    slug = "-".join(words)
    if not slug or not slug[0].isalpha():
        slug = "workflow-" + (slug or "skill")
    return slug[:48]


def _extract_fix_note(transcript: str) -> str:
    for ln in transcript.splitlines():
        s = ln.strip()
        if _RECOVERY_RE.search(s) and len(s) >= 16 and not _facts.contains_secret(s):
            return _clean_line(re.sub(r"^(?:assistant|user|fix|note)\s*:\s*", "", s, flags=re.I))[:180]
    return ""


def reflect_turn(
    transcript: str,
    *,
    skills_root: Path,
    memory_db: Path,
    session_id: str | None = None,
    title: str | None = None,
    matched_skill: str | None = None,
    task_succeeded: bool = True,
    min_steps_for_new_skill: int = 4,
    user_model_md: Path | None = None,
) -> dict:
    """Hermes-style closed-loop reflection on a completed turn/task.

    Evaluates all four feedback channels safely:
      1. Suppresses cron/chatter noise cleanly before touching memory/skills.
      2. Refines `matched_skill` if an edge case/recovery occurred, OR drafts a
         new skill when a complex workflow (`>= min_steps_for_new_skill` steps)
         succeeded without an existing skill.
      3. Extracts valuable facts/decisions/lessons into compressed fast memory.
      4. Updates the Evolving User Model (`user_profile` + optional Markdown).
    """
    skills_root = Path(skills_root)
    skills_root.mkdir(parents=True, exist_ok=True)
    text = (transcript or "").strip()
    if not text:
        return {"skipped": True, "reason": "empty transcript"}

    cls = _cleaner.classify_text(text)
    if cls["useless"] and cls["category"] in ("empty_or_whitespace", "chatter_noise", "cron_heartbeat_spam"):
        return {
            "skipped": True,
            "reason": f"suppressed noise ({cls['category']})",
            "memory_written": 0,
            "traits_updated": 0,
            "skill_action": "none",
        }

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    action_steps = sum(1 for ln in lines if _ACTION_STEP_RE.search(ln))
    has_recovery = bool(_RECOVERY_RE.search(text))
    derived_title = title or lines[0][:90]

    skill_action = "none"
    skill_detail = ""
    if matched_skill and _locate_skill_dir(skills_root, matched_skill) is not None:
        record_skill_outcome(
            skills_root,
            matched_skill,
            success=task_succeeded,
            note=derived_title,
        )
        skill_action = "telemetry_recorded"
        if task_succeeded and has_recovery:
            fix = _extract_fix_note(text)
            if fix:
                rc, msg = improve_skill(skills_root, matched_skill, fix_note=fix)
                if rc == 0:
                    skill_action = "refined"
                else:
                    skill_action = "refinement_refused"
                skill_detail = msg
    elif task_succeeded and (action_steps >= min_steps_for_new_skill or (action_steps >= 2 and has_recovery)):
        slug = _derive_skill_slug(derived_title)
        rc, msg = _write_skill.write_draft(slug, text, derived_title, skills_root)
        if rc == 0:
            draft_dir = skills_root / "drafts" / slug
            usage = load_usage(draft_dir)
            usage["created_by"] = "agent"
            save_usage(draft_dir, usage)
            record_skill_outcome(skills_root, slug, success=True, note="initial draft from task", created_by="agent")
            skill_action = "drafted"
        else:
            skill_action = "draft_refused"
        skill_detail = msg

    # Persist useful extracted knowledge to compressed fast memory + evolving user model
    conn = _compact.open_compact_db(memory_db)
    mem_written = 0
    mem_skipped_noise = 0
    traits_updated = 0
    try:
        cands = _facts.extract_candidates(text, session_id=session_id)
        for c in cands:
            if _facts.contains_secret(c["text"]):
                continue
            imp = int(c.get("importance", 3 if c.get("kind") in ("decision", "lesson") else 2))
            verdict = _cleaner.classify_text(c["text"], kind=c["kind"], importance=imp)
            if verdict["useless"]:
                mem_skipped_noise += 1
                continue
            res = _compact.add_compact_memory(
                conn,
                c["text"],
                kind=c["kind"],
                entities=c.get("entities") or [],
                session_id=session_id,
                source="self-improve:reflect",
                importance=imp,
                utility_score=verdict["utility_score"],
            )
            if not res["deduped"]:
                mem_written += 1

        traits = _user_model.extract_user_traits(text)
        for tr in traits:
            try:
                _user_model.upsert_trait(
                    conn, tr["category"], tr["statement"], session_id=session_id
                )
                traits_updated += 1
            except _user_model.UserModelError:
                pass

        if user_model_md is not None:
            _user_model.render_user_model_block(conn, out_md=user_model_md)
    finally:
        conn.close()

    return {
        "skipped": False,
        "action_steps": action_steps,
        "has_recovery": has_recovery,
        "skill_action": skill_action,
        "skill_detail": skill_detail,
        "memory_written": mem_written,
        "memory_noise_skipped": mem_skipped_noise,
        "traits_updated": traits_updated,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("reflect", help="run closed-loop post-turn reflection")
    p.add_argument("--transcript", required=True)
    p.add_argument("--skills-root", required=True)
    p.add_argument("--memory-db", required=True)
    p.add_argument("--session")
    p.add_argument("--title")
    p.add_argument("--matched-skill")
    p.add_argument("--failed", action="store_true")
    p.add_argument("--user-model-md")

    p = sub.add_parser("improve-skill", help="surgically refine an existing skill")
    p.add_argument("--skills-root", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--fix-note", required=True)
    p.add_argument("--check-line")
    p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("curate", help="audit or archive stale agent-created skills")
    p.add_argument("--skills-root", required=True)
    p.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS)
    p.add_argument("--archive-days", type=int, default=DEFAULT_ARCHIVE_DAYS)
    p.add_argument("--apply", action="store_true")

    p = sub.add_parser("user-model", help="print compact Evolving User Model block")
    p.add_argument("--memory-db", required=True)
    p.add_argument("--out-md")

    args = ap.parse_args(argv)
    if args.cmd == "reflect":
        raw = Path(args.transcript).read_text(encoding="utf-8")
        out = reflect_turn(
            raw,
            skills_root=Path(args.skills_root),
            memory_db=Path(args.memory_db),
            session_id=args.session,
            title=args.title,
            matched_skill=args.matched_skill,
            task_succeeded=not args.failed,
            user_model_md=Path(args.user_model_md) if args.user_model_md else None,
        )
        print(json.dumps(out, indent=2))
        return 0
    if args.cmd == "improve-skill":
        rc, msg = improve_skill(
            Path(args.skills_root),
            args.name,
            fix_note=args.fix_note,
            check_line=args.check_line,
            dry_run=args.dry_run,
        )
        print(msg)
        return rc
    if args.cmd == "curate":
        print(json.dumps(curate_skills(
            Path(args.skills_root),
            stale_days=args.stale_days,
            archive_days=args.archive_days,
            apply=args.apply,
        ), indent=2))
        return 0
    if args.cmd == "user-model":
        conn = _compact.open_compact_db(args.memory_db)
        try:
            txt = _user_model.render_user_model_block(
                conn, out_md=Path(args.out_md) if args.out_md else None
            )
            print(txt)
        finally:
            conn.close()
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
