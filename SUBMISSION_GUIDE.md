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
- (source) GitHub Repository: https://github.com/<YOUR_HANDLE>/finance-skills-agent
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
