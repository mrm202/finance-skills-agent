# Build at Damco — Track A Submission Guide (`#how-submit`)

This checklist aligns directly with `https://www.damcogroup.com/build-at-damco#how-submit`.

---

## 1. Exact Email Submission Template

- **To:** `hiring@damcogroup.com`
- **Subject:** `Builder Challenge - [Your Name] - Track A`
- **Body:**

```text
Hi Damco Engineering Team,

Here is my Track A submission for the Build at Damco Builder Challenge:

- (link) YouTube (Unlisted): https://youtu.be/<YOUR_UNLISTED_VIDEO_ID>
- (source) GitHub Repository: https://github.com/mrm202/finance-skills-agent
- (live demo): https://buildin-mrm202s-projects.vercel.app
- (bio):
  I build production AI systems with deterministic security and data boundaries—turning brittle LLM prototypes into auditable software. Most recently, I engineered this boundary-enforced financial AI orchestrator separating probabilistic Agent Skills from AST-guarded SQL, deterministic GAAP/SaaS math, and SSRF-safe asset delivery.

Looking forward to the code review and discussion.

Best,
[Your Name]
```

---

## 2. Recommended 9-Minute Unlisted YouTube Video Outline (Strictly < 10 Min)

1. **0:00 – 2:00 | The Real Problem I Hit:** Why naive finance agents fail (conflating ARR vs. ASC 606 GAAP revenue, missing GRR < 85% base erosion behind high NRR, misderiving Q4 from SEC 10-Ks, and prompt-only "read-only" SQL/SSRF holes).
2. **2:00 – 5:00 | Live Demo + Failure Modes:**
   - Run `pytest` + `evals.paired_finance_bench` + `evals.owasp_redteam_tests`.
   - Hit `POST /api/v1/analyze` on a blended Q3 internal ARR + Datadog 10-K/10-Q + Waterfall + Verified Visual query, then show HITL pause/resume (`require_hitl=true` -> `/api/v1/analyze/resume`) and the WORM audit ledger (`/api/v1/audit/...`).
   - Trigger live failure cases: writable-CTE SQL deletion blocked by `sqlglot`, 1-byte `SKILL.md` tamper blocked by `skills.lock.json`, and `169.254.169.254` / NAT64 SSRF blocked.
3. **5:00 – 8:00 | Architecture & Code Choices:**
   - Walk through `backend/skills/` + `backend/src/middleware/skill_loader.py` (SHA-256 + host RBAC intersection).
   - Walk through `backend/src/orchestrator/state.py` + `backend/src/orchestrator/graph.py` (LangGraph `Send()` isolation + `merge_by_branch_id` reducers + `durability="sync"`).
   - Walk through `backend/src/tools/plotly_builder.py` (declarative Pydantic JSON vs. `exec()`).
4. **8:00 – 9:00 | What's Broken / Intentionally Deferred:**
   - Trade-offs: progressive disclosure adds discovery turns; probabilistic skill adherence still requires deterministic host checks (`@after_model` + `sql_ast_guard`); and Phase 2 scale infra (`PgBouncer`, Redis distributed locks, Firecracker microVMs for ad-hoc DCF, remote SEP-2640) is intentionally deferred per `docs/adr/`.

---

## 3. Prep for the 20-Minute Live Discussion (Track A Prompts)

Damco's Track A sample questions:
- **"Can you add a small feature while sharing your screen?"**
  - *Be ready to:* Add a new deterministic metric to `backend/src/tools/saas_kpis.py` (e.g., LTV:CAC), add a new allowlisted semantic view to `backend/src/middleware/sql_ast_guard.py`, or add a new chart type (`line` / `grouped_bar` test) and immediately verify via `pytest`.
- **"Why did you use X here instead of Y?"**
  - *Local SHA-256 skills vs. SEP-2640 / marketplace:* Zero supply-chain/network risk, atomic CI lockfile verification, and host RBAC intersection (`ADR-001`).
  - *Declarative Plotly JSON vs. `exec()` sandbox:* Eliminates arbitrary code execution (OWASP ASI05) and keeps values 100% bound to `dataset_ref_id` (`ADR-002`).
  - *AST SQL guard + read-only DB vs. keyword regex:* Regex breaks on `WHERE segment = 'DELETE_SEAT'` while missing `WITH x AS (DELETE FROM ...) SELECT * FROM x`.

---

## 4. Repository & AI Transparency Evidence

- GitHub repository: `https://github.com/mrm202/finance-skills-agent`
- Repository instructions: [`AGENTS.md`](./AGENTS.md)
- Copilot workspace instructions: [`.github/copilot-instructions.md`](./.github/copilot-instructions.md)
- Agent/configuration disclosure: [`.agents/README.md`](./.agents/README.md)
- AI tools, models, workflow, and human corrections: [`AI_USAGE.md`](./AI_USAGE.md)
- Sanitized key-session history: [`docs/ai-session-history.md`](./docs/ai-session-history.md)
- Development workflow and bug-fix/testing harnesses: [`docs/development-process.md`](./docs/development-process.md)
- MCP/server/tool disclosure: [`AI_USAGE.md`](./AI_USAGE.md)
- Unsquashed commit history: kept as individual commits with Copilot co-author trailers.
- CI/CD: [`.github/workflows/ci.yml`](./.github/workflows/ci.yml)
- Browser smoke tests: [`frontend/e2e/demo.spec.ts`](./frontend/e2e/demo.spec.ts)

Before submission, export and attach any additional Copilot session transcript or prompt history that shows a meaningful architecture, bug-fix, or refactor decision. Remove credentials, tokens, `.env` values, personal identifiers, and private tool output.

---

## 5. Final Verification Gate

Run these commands from the repository root:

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

Current verified results:

- Backend: **44 pytest tests passed**
- Finance benchmark: **14/14 cases passed**
- OWASP red-team suite: **17/17 executable checks passed**
- Frontend: **TypeScript typecheck passed**
- Playwright: **3 Chromium smoke tests passed**

If code changes after this checklist, rerun all gates and update these numbers rather than preserving stale evidence.

---

## 6. Security & Privacy Before Submission

- Repository visibility: private/private-submission repository; make public if the evaluator requires public source access.
- Do not commit [`.env`](./backend/.env), database files, virtual environments, `node_modules`, `.next`, cache directories, or Vercel credentials.
- Rotate any API key, bearer token, or model credential ever pasted into source, chat, logs, screenshots, or environment snapshots.
- Confirm the skills lockfile matches [`backend/skills.lock.json`](./backend/skills.lock.json).
- Confirm no `.env`, `*.db`, API-key-shaped strings, bearer tokens, or private URLs appear in committed files.
- Confirm the deployed demo does not expose security-probe abuse paths, and set `ENABLE_SECURITY_SANDBOX=false` in production.

---

## 7. Last-Hour Submission Checklist

- [ ] Replace `<YOUR_UNLISTED_VIDEO_ID>` with the final unlisted YouTube URL.
- [ ] Replace `[Your Name]` with the submitter's real name.
- [ ] Replace `[builder@damco]` or placeholder handles in the email if applicable.
- [ ] Confirm the live demo URL is publicly accessible.
- [ ] Confirm the GitHub repository is accessible to Damco evaluators.
- [ ] Record a 5–10 minute walkthrough covering problem, live demo, architecture, tradeoffs, failure modes, and future work.
- [ ] Show at least one blocked attack, one HITL pause/rejection, and the WORM audit ledger in the video.
- [ ] Include the repository instructions, AI usage disclosure, session history, and MCP/tool disclosure in the final commit.
- [ ] Keep the commit history unsquashed and preserve AI co-author trailers.
- [ ] Verify no secrets appear in commit diffs, screenshots, terminal logs, or the walkthrough video.
- [ ] Send the GitHub URL and unlisted video URL to `hiring@damcogroup.com`.
