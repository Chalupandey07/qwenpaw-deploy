---
name: self-improve
description: Hermes-style closed self-improving loop for skills, compressed memory, and user modeling.
when_to_use: After multi-step tasks, recoveries, corrections, or periodic skill curation and memory hygiene.
allowed_tools: [shell, file_read, file_write]
---

# Self-Improve Loop

Run the closed feedback loop after non-trivial tasks so QwenPaw drafts new skills, refines existing skills on edge cases, saves durable compressed knowledge, and keeps noisy memories out.

## Steps

1. Save a short task transcript and run post-task reflection using `python3 /app/working/workspaces/default/skills/self-improve/learning_loop.py reflect --transcript /tmp/turn.txt --skills-root /app/working/workspaces/default/skills --memory-db /app/working/workspaces/default/memory.db` (or the repo path if running from git).
2. When an existing skill fails and recovers, refine its Edge cases section using `python3 /app/working/workspaces/default/skills/self-improve/learning_loop.py improve-skill`.
3. Periodically run `curate` on your skills folder so unused agent drafts rotate cleanly to `.archive`.
4. Keep memory fast and clean with `compact.py` and `cleaner.py` without deleting protected lessons or decisions.

## Checks

- Inspect `cleaner.py` output before passing `--apply` so protected knowledge stays intact.
- Confirm every created or patched skill passes the security scanner with zero high or critical findings.
