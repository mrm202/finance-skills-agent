# ADR-003: Scoped Track A MVP vs. Phase 2 Enterprise Infrastructure

- **Status:** Accepted (Build at Damco Track A Scoping)
- **Context:** Damco evaluates **Scoping** and **Self-Awareness**—shipping a clean, verifiable system rather than bloated boilerplate.
- **Decision:** Implement every trust boundary and failure mode in runnable Python (`sqlglot` AST guard, SSRF IP-pinning proxy, SHA-256 skill pinning, LangGraph `Send` + `AsyncSqliteSaver` + `interrupt()`, WORM SQLite audit ledger, stateless HTTP MCP apps), while keeping multi-replica operational infra (PgBouncer, Redis distributed locks, LiteLLM gateway, self-hosted Langfuse) documented for Phase 2 scale.
- **Serverless Limitation:** Vercel `/tmp` SQLite storage for datasets, proxied image assets, and audit ledgers is instance-local and ephemeral. It is suitable for the Track A MVP but is not shared durable storage across cold starts or replicas. Phase 2 will migrate these stores to PostgreSQL and object storage (for example, S3 Object Lock).
