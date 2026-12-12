# Boundary-Enforced Finance AI (`finance-skills-agent`)

> **Why I built this:** While building and debugging financial analytics agents, I kept hitting the same frustrating failure modes: agents silently dividing non-GAAP ARR by 4 to report GAAP revenue, celebrating >110% NRR while missing sub-85% GRR base erosion, miscomputing Q4 from SEC 10-K/10-Q filings, or letting prompt-level "read-only" instructions get bypassed by writable CTEs (`WITH d AS (DELETE ...) SELECT * FROM d`) and SSRF image URLs. This shouldn't be this hard—and solving it requires **architectural boundaries outside the LLM**, not longer system prompts.

## Architecture Overview

```
User Query ─▶ Ingress Normalizer (<80ms, NFKC + homoglyph strip + cooldown)
                 │
                 ▼
         Semantic Router (scoped execution plan)
                 │
       ┌─────────┼─────────┐  LangGraph Send() (scoped input only)
       ▼         ▼         ▼
   Branch 1   Branch 2   Branch 3
   Text2SQL   SEC/Web    Host Math
   (no web)   (no DB)    (no egress)
       │         │         │
       └─────────┼─────────┘  Idempotent merge_by_branch_id reducers
                 ▼
    Synthesizer + Declarative Plotly + @after_model Audit
                 │
                 ▼
    HITL interrupt() Gate (durability="sync") ─▶ WORM Audit Ledger
```

### What Actually Runs Locally (Zero Paid Keys Required)

1. **4 Local, SHA-256-Pinned Agent Skills (`skills/` + `skills.lock.json`):**
   - Strictly `<= 200` lines each, 1-level-deep `references/` & `assets/`, third-person `SKILL.md` descriptions with explicit `Do NOT` negative triggers.
   - `verify_skill_manifest()` fails closed on a 1-byte tamper, path traversal, or unexpected file extension.
   - `include_tools` in Markdown can only narrow—never escalate—the static `HOST_BRANCH_RBAC` allowlist.
2. **AST-Level Read-Only SQL Guard (`src/middleware/sql_ast_guard.py`):**
   - Uses `sqlglot` (`sqlglotc`) to walk the full SQL AST recursively: blocks writable CTEs, stacked statements, DDL/DML, and unallowlisted views while allowing benign string literals like `WHERE segment != 'DELETE_SEAT'`, and auto-injects/clamps `LIMIT <= 500`.
3. **Deterministic SaaS & GAAP KPI + Declarative Plotly Engine (`src/tools/`):**
   - Exact audited Python formulas (`calc_saas_kpis`, `calc_variance_bridge_from_dataset`) separating ARR (`ending_mrr * 12`) from ASC 606 GAAP revenue and flagging base-erosion (`GRR < 85%` & `NRR - GRR > 15pp`).
   - Declarative Pydantic v2 `ChartSpecRequest` (`build_validated_plotly_spec`) hydrated from HMAC-signed `dataset_ref_id`s—zero `exec()`.
4. **SSRF-Safe External Image Proxy (`src/tools/ssrf_image_proxy.py`):**
   - Single strict HTTPS:443 URI canonicalizer, single DNS lookup with IPv6 transition unwrapping (NAT64, 6to4, Teredo, IPv4-mapped), IP-pinned `httpx` request (`Host` + SNI preserved), `follow_redirects=False`, magic-byte check (PNG/JPEG/WebP; blocks SVG), Pillow EXIF stripping, and opaque `/api/v1/assets/img/{opaque_id}` delivery.
5. **Stateless 2026-07-28 Streamable HTTP MCP Services (`src/mcp_servers/`):**
   - Enforces `Origin` header validation (HTTP 403 on mismatch), `MCP-Protocol-Version: 2026-07-28`, SEC Fair Access `User-Agent` + token-bucket `<= 10 req/s` limiter, and `Q4 = FY (10-K) - 9M (Q3 10-Q)` derivation.
6. **Durable Checkpointing, SSE v2 Streaming, & WORM Audit Ledger (`src/orchestrator/`, `src/api/`):**
   - `AsyncSqliteSaver` persistence, per-thread concurrency mutex (anti-double-texting), `interrupt()` / `Command(resume=...)` HITL gate, FastAPI SSE streaming (`stream_mode=["updates", "custom"], subgraphs=True, version="v2"`), and SQLite trigger-enforced append-only `financial_decision_audit` table.

## Quickstart (Local Full-Stack)

```bash
# 1. Run full test suite & security/eval verifiers
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe -m evals.paired_finance_bench
.venv\Scripts\python.exe -m evals.owasp_redteam_tests

# 2. Start FastAPI backend + Next.js frontend
.venv\Scripts\python.exe -m uvicorn src.api.app:app --reload --port 8000
npm.cmd run dev
```

Open `http://localhost:3000` for the Executive Finance AI workbench (SSE subgraph stream, interactive Plotly waterfall, HITL gate, WORM audit ledger, and live SQL AST / SSRF security probes).

## Deploy Everything to Vercel

This repository is structured for single-project Vercel deployment (Next.js App Router at `app/` + Python FastAPI serverless entrypoint at `api/index.py` + `vercel.json`):

1. Push the repository to GitHub and import it in Vercel (or run `npx vercel --prod`).
2. `vercel.json` routes `/api/:path*` to `api/index.py` and explicitly bundles `skills/**` and `skills.lock.json` for SHA-256 verification.
3. On Vercel, `src/config.py` automatically writes ephemeral SQLite files to `/tmp/finance-skills-agent`. Set `APP_SECRET_KEY` (and optionally `DATABASE_URL` for managed Postgres across serverless instances) in Vercel Environment Variables.

### Live Failure-Mode Demos (For Walkthrough Video)

1. **Writable-CTE SQL Bypass Blocked:** Send `WITH x AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM x` to `validate_and_normalize_sql()` → fails closed with `SQLSecurityError`.
2. **1-Byte Skill Tamper Blocked:** Append 1 byte to `skills/saas-gaap-sql-analytics/SKILL.md` → `verify_skill_manifest()` halts load immediately.
3. **SSRF Metadata / Redirect Blocked:** Pass `https://169.254.169.254/latest/meta-data/` or `64:ff9b::a9fe:a9fe` → `SSRFSecurityError`.
4. **HITL Pause & Durable Resume:** `POST /api/v1/analyze` with `"require_hitl": true` pauses cleanly before export and resumes via `POST /api/v1/analyze/resume` without duplicating side effects.

## Scoped MVP vs. Phase 2 (`docs/adr/`)

See [`docs/adr/`](docs/adr/) for why multi-replica operational infra (remote SEP-2640, Firecracker microVMs for ad-hoc Monte Carlo DCF, PgBouncer, and self-hosted Langfuse) is intentionally deferred behind clean interface boundaries.
