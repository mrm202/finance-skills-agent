# AI Session History — Key Build Decisions

This is a sanitized export of the key prompts, assistant actions, failures, and corrections used during the build. It does not contain credentials or secret values.

## 1. Repository organization

**Prompt:** Organize frontend and backend code into two directories.

**Action:** Moved Next.js assets into `frontend/` and FastAPI, skills, tests, evals, and Python configuration into `backend/`. Updated Docker, Vercel, README, and CI paths.

**Verification:** Targeted backend tests and frontend typecheck passed.

## 2. Skills lockfile failure

**Prompt:** Resolve `Missing skills lockfile: .../skills.lock.json`.

**Action:** Corrected `PROJECT_ROOT` resolution, moved the lockfile with the backend, added explicit Docker environment paths, and restarted the backend.

**Verification:** `/api/v1/health` returned four verified skill digests.

## 3. Frontend startup

**Prompt:** Run the frontend.

**Action:** Started Next.js on port 3000 and verified a successful HTTP response.

## 4. Engineering improvement report

**Prompt:** Implement the engineering improvement report.

**Action:** Applied P0/P1 fixes and P2 improvements including SQLite busy timeouts, synth data gating, MCP bearer auth, production sandbox gating, price-history cache/retries, and ungrounded-claim display.

**Verification:** 44 backend tests passed and frontend typecheck passed.

## 5. Priority #1 patches

**Prompt:** Apply the six Priority #1 patches from the attached report.

**Action:** Implemented exact Rule of 40 growth bases, raw price-history caching, SQLite view rewriting, HITL rejection handling, isolated KPI host-math routing, and expanded OWASP red-team checks.

**Correction:** One benchmark false positive treated `Mid-Market` as an external entity. The router allowlist was corrected, after which all 14 benchmark cases passed.

**Verification:** 44 backend tests, 14/14 benchmarks, 17/17 red-team checks, and frontend typecheck passed.

## 6. GitHub and private deployment

**Prompt:** Push only required submission files to GitHub and replace the existing `buildin` Vercel deployment.

**Action:** Created a private repository, staged only source/config/test/documentation files, excluded secrets and generated artifacts, and pushed the commit history.

**Correction:** Vercel required a root Python entrypoint, monorepo package manifest, framework-setting adjustment, public deployment protection change, and Python dependency installation fix.

## 7. CI/CD and browser tests

**Prompt:** Set up CI/CD, GitHub deployment, and Playwright test cases.

**Action:** Updated GitHub Actions for master/PR backend and frontend gates, added Playwright Chromium smoke tests, connected Vercel Git deployment, and added Playwright failure artifacts.

**Correction:** A fragile audit-panel Playwright assertion was replaced with stable security/workbench navigation checks.

**Verification:** 3 Playwright smoke tests passed locally.
