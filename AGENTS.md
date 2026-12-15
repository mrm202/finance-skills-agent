# Agent Instructions

## Repository layout

- `backend/` contains FastAPI, LangGraph, MCP services, middleware, tools, evals, tests, and pinned Agent Skills.
- `frontend/` contains the Next.js App Router application and Playwright tests.
- `api/index.py` is the Vercel Python serverless entrypoint.
- `vercel.json`, `docker-compose.yml`, and `Dockerfile` files describe deployment.

## Engineering rules

- Keep financial calculations deterministic and outside the LLM where possible.
- Preserve the skill SHA-256 manifest and fail closed on skill tampering.
- Keep SQL read-only and routed through `validate_and_normalize_sql`.
- Preserve Spotlighting boundaries around external and retrieved content.
- Do not commit `.env`, API keys, database files, virtual environments, or build output.
- Run focused tests before broad suites, and report failures without retrying or hiding them.

## Validation

```powershell
cd backend
..\.venv\Scripts\python.exe -m pytest -v
..\.venv\Scripts\python.exe -m evals.paired_finance_bench
..\.venv\Scripts\python.exe -m evals.owasp_redteam_tests

cd ..\frontend
npm.cmd run typecheck
npm.cmd run test:e2e
npm.cmd run build
```
