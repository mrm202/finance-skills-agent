# Development Process, Bug Fixing & Validation Harnesses

## Development workflow

The project was developed in short, verifiable increments:

1. Inspect the repository layout and identify the smallest affected surface.
2. Define the intended behavior and failure mode.
3. Read existing patterns, tests, and public contracts before editing.
4. Implement the fix or feature surgically.
5. Run the smallest relevant test or validation command.
6. Repeat with broader backend, benchmark, frontend, browser, and deployment checks.
7. Record the change, remaining limitation, and rollback/recovery behavior.

Repository changes used the existing `backend/` and `frontend/` split. Shared behavior was added to existing helpers instead of introducing parallel implementations.

## Key development stages

### 1. Monorepo organization

- Moved Next.js application code into `frontend/`.
- Moved FastAPI, agent, MCP, skills, tests, and eval code into `backend/`.
- Updated Docker contexts, Vercel entrypoints, imports, scripts, and documentation.
- Preserved the existing public REST API paths.

### 2. Security boundary implementation

- SHA-256-pinned Agent Skills with fail-closed manifest verification.
- SQLGlot AST validation for read-only SQL.
- Spotlighting for external and retrieved content.
- SSRF URL parsing, DNS/IP pinning, image magic-byte validation, and EXIF stripping.
- HMAC-signed out-of-band dataset references.
- Append-only SQLite audit ledger with WORM triggers.

### 3. Agent orchestration

- LangGraph routed specialist subgraphs.
- Deterministic host-math KPI node.
- Parallel branch fan-out and deterministic fan-in.
- HITL interrupt/resume behavior.
- Verified tool artifacts and narrative grounding checks.

### 4. Deployment and automation

- Docker Compose for local full-stack execution.
- GitHub Actions for backend, benchmark, security, frontend, and browser gates.
- Vercel Git integration for production builds.
- Environment secrets kept outside source control.

## Bug-fixing harness

### Skills lockfile relocation

**Failure:** Backend startup reported that the lockfile was missing after `skills/` and `skills.lock.json` moved into `backend/`.

**Diagnosis:** `PROJECT_ROOT` and Vercel entrypoint paths still pointed at the repository root.

**Fix:**

- Resolved skill paths relative to `backend/src/config.py`.
- Added explicit Docker skill paths.
- Updated the serverless entrypoint to add `backend/` to `sys.path`.

**Verification:** `/api/v1/health` verified all four skill digests and 16 targeted skill/API tests passed.

### Off-by-basis Rule of 40 calculation

**Failure:** Quarterly growth was labeled as ARR YoY growth.

**Fix:**

- Prefer true prior-year-quarter ARR growth when present.
- Fall back to explicitly labeled annualized or single-quarter QoQ growth.
- Expose `growth_basis`, `profit_margin_pct`, `margin_basis`, and `growth_rate_pct` in deterministic output.

**Verification:** Finance benchmark and SaaS KPI tests passed.

### SQLite lock failures

**Failure:** Parallel branches could encounter `database is locked` on runtime read/write paths.

**Fix:** Added `timeout=5.0`, `PRAGMA busy_timeout=5000`, and consistent WAL initialization to dataset and image stores.

**Verification:** Full backend suite and concurrent API tests passed.

### Stale price-history dataset references

**Failure:** Cached final responses could contain an expired or secret-mismatched `dataset_ref_id`.

**Fix:** Cached per-symbol raw summaries and points, disabled cache for custom transports, and re-registered rows through the active signed dataset store.

**Verification:** Market-data tests and full orchestration tests passed.

### HITL rejection

**Failure:** Rejected export could still produce an approved audit record or final narrative.

**Fix:** Added rejected WORM event types, withheld export narrative, reviewer-note persistence, and missing-interrupt HTTP 409 validation.

**Verification:** HITL API tests passed.

### Router false positives

**Failure:** Internal segment queries could be classified as external because sentence words and segment names were detected as proper entities.

**Fix:** Added internal-language and finance terms to the proper-noun exclusion set.

**Verification:** The paired benchmark increased from 13/14 to 14/14 offline cases.

## Testing harnesses

### Backend unit and integration tests

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest -v
```

Coverage areas include:

- FastAPI and SSE behavior.
- LangGraph routing and orchestration.
- HITL interrupt/resume.
- SQL AST guards.
- Skill SHA-256 verification.
- Signed datasets.
- SSRF and image sanitization.
- WORM audit ledger behavior.
- SaaS and GAAP deterministic calculations.

### Paired finance benchmark

```powershell
cd backend
..\.venv\Scripts\python.exe -m evals.paired_finance_bench
```

Checks routing, quarter extraction, HITL routing, chart generation, base erosion, numeric grounding, and isolation behavior across 14 cases.

### OWASP/ASI red-team harness

```powershell
cd backend
..\.venv\Scripts\python.exe -m evals.owasp_redteam_tests
```

Executable checks cover:

- Writable CTEs and volatile SQL functions.
- Recursive CTE denial.
- SQLite semantic-view rewrites.
- Prompt-injection cooldown.
- SSRF parser differentials, NAT64, SVG, and redirects.
- Secret redaction and Markdown exfiltration.
- Cross-branch skill RBAC.
- Tier-3 path traversal.
- Skill manifest tampering.
- Dataset HMAC tampering.
- WORM update/delete triggers.

### Frontend and browser harness

```powershell
cd frontend
npm.cmd run typecheck
npm.cmd run test:e2e
npm.cmd run build
```

Playwright starts the FastAPI backend and Next.js frontend, then tests:

- Main product page and backend health.
- Security and workbench navigation.
- Writable-CTE SQL rejection.

### CI/CD

GitHub Actions runs backend tests, benchmark and red-team gates, skill verification, frontend typecheck/build, and Playwright Chromium tests. Vercel Git integration builds and deploys the `master` branch.

## Deployment verification

Before release:

1. Run full backend tests.
2. Run paired finance benchmarks.
3. Run OWASP red-team checks.
4. Run frontend typecheck and production build.
5. Run Playwright smoke tests.
6. Verify skill manifest integrity.
7. Verify the production health endpoint.
8. Verify no secret or database file is present in the commit.

## Known limitations

- SQLite and memory-backed stores are suitable for single-instance or demo use, not horizontal serverless scale.
- Live image and dataset state can be lost across cold starts.
- Redis, Postgres-backed shared stores, distributed locks, and object storage remain Phase 2 work.
- External AI/provider responses should always be treated as probabilistic and rechecked by deterministic host boundaries.
