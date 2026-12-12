# ADR-002: Declarative Pydantic Plotly Specs vs. LLM-Generated `exec()` Code

- **Status:** Accepted (Phase 1 / Track A MVP)
- **Context:** Executing LLM-emitted Python plotting code via `exec()` or `RestrictedPython` creates an arbitrary code execution surface (OWASP ASI05) and fragile syntax-retry loops.
- **Decision:** Require `executive-plotly-viz` to emit a strict Pydantic v2 `ChartSpecRequest` bound to an out-of-band `dataset_ref_id`, hydrated in deterministic Python against `assets/plotly_theme.json`.
- **Deferred Trigger:** If ad-hoc Monte Carlo DCF scripting is introduced in Phase 2, execute exclusively inside Firecracker microVMs or gVisor user-space sandboxes with deny-by-default egress.
