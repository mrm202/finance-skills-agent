---
name: pre-push-review
description: >-
  Review local git diffs, check for secrets or duplicate/deleted artifacts, and
  run full backend, benchmark, OWASP, frontend, and Playwright verification gates
  before pushing to GitHub. Use before any git commit or git push.
license: Apache-2.0
---

# Pre-Push Code Review & Debug Skill

Run this deterministic review and verification sequence before committing or pushing changes to GitHub.

## 1. Diff, Artifact, & Secret Review

1. Inspect `git status -s` and `git diff --stat` to catch unintended deletions, duplicate directories (such as old root files vs `backend/`/`frontend/`), build outputs, or SQLite `.db` files.
2. Scan tracked and staged diffs for credentials (`AQ.Ab8`, `AIza`, `sk-`, bearer tokens, `.env`, `.env.local`).
3. Verify documentation (`AGENTS.md`, `AI_USAGE.md`, `SUBMISSION_GUIDE.md`, `docs/development-process.md`) matches the current repo layout and visibility.

## 2. Backend Security & Eval Gates

Run from `backend/`:

```powershell
..\.venv\Scripts\python.exe -c "from pathlib import Path; from src.middleware.skill_loader import verify_skill_manifest; verify_skill_manifest(Path('skills'), Path('skills.lock.json')); print('Manifest OK')"
..\.venv\Scripts\python.exe -m pytest -v
..\.venv\Scripts\python.exe -m evals.paired_finance_bench
..\.venv\Scripts\python.exe -m evals.owasp_redteam_tests
```

If any test fails:
- Reproduce with the smallest failing test (`pytest -k <name> -vv`).
- Fix the root cause in `backend/src/` without relaxing assertions.
- Re-run all backend gates.

## 3. Frontend & E2E Browser Gate

Run from `frontend/`:

```powershell
npm.cmd run typecheck
npm.cmd run build
$env:PATH = (Resolve-Path "..\.venv\Scripts").Path + ";" + $env:PATH
npm.cmd run test:e2e
```

Do not push to GitHub until all 3 stages pass cleanly.
