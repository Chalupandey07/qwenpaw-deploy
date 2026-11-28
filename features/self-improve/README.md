# Self-Improving Learning Loop (`features/self-improve/`)

Implements a Hermes-style closed learning loop (`NousResearch/hermes-agent`) built natively on QwenPaw's security, memory, and skill guardrails.

## Architecture

1. **Post-Task Reflection (`features/self-improve/learning_loop.py`)**:
   - Evaluates finished task transcripts automatically:
     - **Complex workflow succeeded (>= 4 steps or error+recovery, no existing skill)** -> calls `features/skills/self-written/write_skill.py` to stage a vetted draft skill tagged `created_by: "agent"` in `.usage.json`.
     - **Existing skill hit an edge case & recovered** -> surgically patches its `## Edge cases & learned fixes` via `improve_skill()`, scanned in a temp directory by `features/skills/scan.py` before overwriting.
     - **Durable knowledge extraction** -> extracts decisions, lessons, and facts via `features/memory/facts.py`, filters chatter/cron noise with `features/memory/cleaner.py`, and writes into tiny compressed FTS5 memory via `features/memory/compact.py`.
2. **Skill Usage Telemetry & Lifecycle Curator (`curate_skills`)**:
   - `.usage.json` sidecar per skill tracks `invocations`, `successes`, `failures`, `consecutive_failures`, `created_by`, and `pinned`.
   - Inactive (`>= 60` days unused) or repeatedly failing agent-created skills rotate cleanly into `.archive/<name>/` (never hard-deleted; recoverable with `restore_skill`). Pinned and user-authored skills are protected.
3. **Evolving User Model (`features/self-improve/user_model.py`)**:
   - Captures recurring communication style, tool preferences, workflow rules, and project constraints into `user_profile` inside `memory.db` and exports a token-capped `USER_MODEL.md`.

## CLI Usage

```bash
python3 features/self-improve/learning_loop.py reflect \
  --transcript turn.txt --skills-root skills --memory-db memory.db --user-model-md USER_MODEL.md

python3 features/self-improve/learning_loop.py improve-skill \
  --skills-root skills --name deploy-check --fix-note "Wait for D1 lease unlock on 409"

python3 features/self-improve/learning_loop.py curate --skills-root skills
python3 features/self-improve/learning_loop.py user-model --memory-db memory.db
```
