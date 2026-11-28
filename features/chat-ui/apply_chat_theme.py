#!/usr/bin/env python3
"""apply_chat_theme.py — Non-destructively install `rakazo-chat.css` into QwenPaw console source.

Usage:
  python3 features/chat-ui/apply_chat_theme.py --source /path/to/qwenpaw-source --dry-run
  python3 features/chat-ui/apply_chat_theme.py --source /path/to/qwenpaw-source --apply
  python3 features/chat-ui/apply_chat_theme.py --source /path/to/qwenpaw-source --check
  python3 features/chat-ui/apply_chat_theme.py --source /path/to/qwenpaw-source --revert

Never modifies JSX/TSX buttons, selects, or controls — ONLY imports `rakazo-chat.css`
inside the console's global CSS entry point so 100% of existing options remain intact.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
THEME_CSS = HERE / "rakazo-chat.css"
IMPORT_LINE = '@import "./rakazo-chat.css"; /* AgentX-Rakazo-Chat-UI */'
MARKER = "AgentX-Rakazo-Chat-UI"


def find_css_entry(source_root: Path) -> Path | None:
    """Locate the primary global stylesheet in a React/Vite QwenPaw console source tree."""
    candidates = [
        source_root / "src" / "index.css",
        source_root / "src" / "App.css",
        source_root / "src" / "styles" / "index.css",
        source_root / "console" / "src" / "index.css",
        source_root / "frontend" / "src" / "index.css",
    ]
    for c in candidates:
        if c.is_file():
            return c
    for found in sorted(source_root.rglob("index.css")):
        if "node_modules" not in found.parts:
            return found
    return None


def apply_theme(source_root: Path, *, mode: str = "apply") -> tuple[int, str]:
    entry = find_css_entry(source_root)
    if entry is None:
        return 2, f"NOT_FOUND: no global CSS entry found under {source_root}"

    dest_css = entry.parent / "rakazo-chat.css"
    orig_text = entry.read_text(encoding="utf-8")
    installed = MARKER in orig_text and dest_css.is_file()

    if mode == "check":
        return (0 if installed else 1), (
            f"INSTALLED: {dest_css} + {entry}" if installed else f"NOT_INSTALLED: {entry}"
        )

    if mode == "revert":
        new_lines = [ln for ln in orig_text.splitlines() if MARKER not in ln]
        entry.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
        if dest_css.exists():
            dest_css.unlink()
        return 0, f"REVERTED: removed Rakazo chat theme from {entry}"

    if mode == "dry-run":
        return 0, f"DRY_RUN: would copy {THEME_CSS.name} -> {dest_css} and append import to {entry}"

    shutil.copy2(THEME_CSS, dest_css)
    if MARKER not in orig_text:
        updated = orig_text.rstrip() + "\n" + IMPORT_LINE + "\n"
        entry.write_text(updated, encoding="utf-8")
    return 0, f"APPLIED: {dest_css} imported by {entry} (0 options removed)"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", required=True, help="path to QwenPaw console source directory")
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--apply", action="store_true")
    grp.add_argument("--dry-run", action="store_true")
    grp.add_argument("--check", action="store_true")
    grp.add_argument("--revert", action="store_true")
    args = ap.parse_args(argv)

    mode = "check" if args.check else "dry-run" if args.dry_run else "revert" if args.revert else "apply"
    rc, msg = apply_theme(Path(args.source), mode=mode)
    print(msg)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
