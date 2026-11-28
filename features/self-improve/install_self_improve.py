#!/usr/bin/env python3
"""install_self_improve.py — Build a standalone self-improve bundle & install into QwenPaw skill pools.

Syncs `self-improve` into BOTH `<working>/workspaces/default/skills/self-improve/`
AND `<working>/skill_pool/self-improve/`, bundling dependency modules
(`facts.py`, `compact.py`, `cleaner.py`, `recall.py`, `scan.py`, `write_skill.py`)
into `_deps/` so installed skills run standalone inside `/app/working/`.

Usage:
  python3 install_self_improve.py --working-dir /data/home/qwenpaw/working
  python3 install_self_improve.py --bundle-out /tmp/self-improve-bundle
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
FEATURES = HERE.parent

CORE_FILES = (
    "SKILL.md",
    "README.md",
    "learning_loop.py",
    "user_model.py",
    "post_turn_hook.py",
)

DEP_FILES = (
    FEATURES / "memory" / "facts.py",
    FEATURES / "memory" / "compact.py",
    FEATURES / "memory" / "cleaner.py",
    FEATURES / "memory" / "recall.py",
    FEATURES / "skills" / "scan.py",
    FEATURES / "skills" / "self-written" / "write_skill.py",
)


def build_bundle(dest_dir: Path) -> Path:
    """Create a self-contained runnable `self-improve` skill bundle at `dest_dir`."""
    dest_dir = Path(dest_dir)
    deps_dir = dest_dir / "_deps"
    dest_dir.mkdir(parents=True, exist_ok=True)
    deps_dir.mkdir(parents=True, exist_ok=True)

    for rel in CORE_FILES:
        src = HERE / rel
        if not src.is_file():
            raise FileNotFoundError(f"missing core file: {src}")
        shutil.copy2(src, dest_dir / rel)

    for dep in DEP_FILES:
        if not dep.is_file():
            raise FileNotFoundError(f"missing dependency file: {dep}")
        shutil.copy2(dep, deps_dir / dep.name)

    return dest_dir


def install_to_working(working_dir: Path, *, dry_run: bool = False) -> dict:
    """Install standalone `self-improve` bundle into workspaces/default/skills and skill_pool."""
    working_dir = Path(working_dir)
    targets = [
        working_dir / "workspaces" / "default" / "skills" / "self-improve",
        working_dir / "skill_pool" / "self-improve",
    ]
    if dry_run:
        return {"dry_run": True, "targets": [str(t) for t in targets]}

    installed: list[str] = []
    for t in targets:
        build_bundle(t)
        installed.append(str(t))

    mem_tools = working_dir / "memory-tools"
    if mem_tools.is_dir():
        for fn in ("facts.py", "compact.py", "cleaner.py", "recall.py"):
            shutil.copy2(FEATURES / "memory" / fn, mem_tools / fn)

    return {"dry_run": False, "installed": installed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--working-dir", help="root directory containing workspaces/ and skill_pool/")
    ap.add_argument("--bundle-out", help="build standalone bundle directory only")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.bundle_out:
        out = build_bundle(Path(args.bundle_out))
        print(json.dumps({"bundle": str(out)}, indent=2))
        return 0
    if args.working_dir:
        print(json.dumps(install_to_working(Path(args.working_dir), dry_run=args.dry_run), indent=2))
        return 0
    ap.error("provide --working-dir or --bundle-out")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
