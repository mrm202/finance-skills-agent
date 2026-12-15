# ADR-001: Local SHA-256-Pinned Agent Skills vs. Remote Marketplace / SEP-2640

- **Status:** Accepted (Phase 1 / Track A MVP)
- **Context:** Public skill registries exhibit high supply-chain vulnerability rates, and remote MCP skill extension (SEP-2640) introduces network latency and client-harness incompatibilities.
- **Decision:** Package all four finance skills locally under `backend/skills/`, verify SHA-256 hashes at boot and activation via `backend/skills.lock.json`, and intersect declarative YAML `include_tools` with static host RBAC allowlists (`HOST_BRANCH_RBAC`).
- **Deferred Trigger:** Revisit SEP-2640 once cross-team skill distribution is required across multiple independent repositories.
