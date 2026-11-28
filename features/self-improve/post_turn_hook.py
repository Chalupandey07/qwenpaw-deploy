#!/usr/bin/env python3
"""post_turn_hook.py — Safe non-blocking post-turn learning hook for QwenPaw.

Can be invoked standalone via CLI (`python3 post_turn_hook.py ...`) or imported
into the console/agent runtime after a finished turn:

    from post_turn_hook import reflect_after_turn
    reflect_after_turn(messages, skills_root=..., memory_db=...)

Fail-safe: telemetry/reflection failures NEVER raise out of the hook or break chat.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import learning_loop as _loop  # noqa: E402


def messages_to_transcript(messages: list[dict] | str) -> str:
    """Convert structured QwenPaw/OpenAI message dicts or raw text into turn transcript lines."""
    if isinstance(messages, str):
        return messages
    lines: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").capitalize()
        content = m.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    parts.append(item["text"])
            txt = " ".join(parts)
        else:
            txt = str(content or "")
        txt = txt.strip()
        if txt:
            lines.append(f"{role}: {txt}")
    return "\n".join(lines)


def reflect_after_turn(
    messages_or_text: list[dict] | str,
    *,
    skills_root: str | Path = "/app/working/workspaces/default/skills",
    memory_db: str | Path = "/app/working/workspaces/default/memory.db",
    user_model_md: str | Path | None = "/app/working/workspaces/default/USER_MODEL.md",
    session_id: str | None = None,
    matched_skill: str | None = None,
    task_succeeded: bool = True,
) -> dict:
    """Execute closed-loop reflection safely after an agent turn completes."""
    try:
        transcript = messages_to_transcript(messages_or_text)
        return _loop.reflect_turn(
            transcript,
            skills_root=Path(skills_root),
            memory_db=Path(memory_db),
            session_id=session_id,
            matched_skill=matched_skill,
            task_succeeded=task_succeeded,
            user_model_md=Path(user_model_md) if user_model_md else None,
        )
    except Exception as exc:  # fail-open for live chat path
        return {"skipped": True, "error": str(exc)[:200]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--input", required=True, help="JSON message list file or plain transcript text")
    ap.add_argument("--skills-root", default="/app/working/workspaces/default/skills")
    ap.add_argument("--memory-db", default="/app/working/workspaces/default/memory.db")
    ap.add_argument("--user-model-md", default="/app/working/workspaces/default/USER_MODEL.md")
    ap.add_argument("--session")
    ap.add_argument("--matched-skill")
    ap.add_argument("--failed", action="store_true")
    args = ap.parse_args(argv)

    raw = Path(args.input).read_text(encoding="utf-8")
    try:
        parsed = json.loads(raw)
        data = parsed if isinstance(parsed, list) else raw
    except json.JSONDecodeError:
        data = raw

    out = reflect_after_turn(
        data,
        skills_root=args.skills_root,
        memory_db=args.memory_db,
        user_model_md=args.user_model_md,
        session_id=args.session,
        matched_skill=args.matched_skill,
        task_succeeded=not args.failed,
    )
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
