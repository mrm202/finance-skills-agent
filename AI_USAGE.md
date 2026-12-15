# AI Usage Disclosure

## Tools and models

- Primary assistant: GitHub Copilot using the Copilot SDK in VS Code.
- Development environment: Windows, PowerShell, Git, npm, Python 3.12 virtual environment.
- AI-assisted areas: repository organization, backend debugging, frontend changes, test creation, deployment automation, documentation, and GitHub/Vercel operations.
- No proprietary model name or API key is committed to this repository.

## MCP and integrations

- Available MCP integrations were used for workspace/Python tooling and repository operations where appropriate.
- The application does not require an MCP integration service in the repository for normal local execution.
- No MCP credentials or access tokens are stored in source control.

## AI-generated versus hand-written work

- AI assisted with drafting and editing source code, tests, CI/CD configuration, deployment configuration, and documentation.
- Human review directed architecture, priorities, and deployment decisions.
- Deterministic security, financial, and routing behavior was verified through executable tests rather than accepted solely from generated code.

## Workflow

1. Identify a concrete bug or improvement.
2. Inspect the relevant source and test files.
3. Make a surgical implementation change.
4. Run the smallest relevant test suite.
5. Expand to full backend, benchmark, frontend, and browser gates.
6. Record failures, correct root causes, and repeat verification.

## Key corrections and checks

- Split frontend and backend code while preserving imports and Docker/Vercel paths.
- Corrected relocated skills-lock and serverless entrypoint paths.
- Fixed SQLite runtime locking and deterministic KPI basis handling.
- Added isolated host-math routing and HITL rejection behavior.
- Added SQLite prefix rewriting and expanded OWASP red-team coverage.
- Added Playwright smoke tests and GitHub Actions quality gates.
- Rotated or avoided exposing local API credentials in source control.
- Documented development workflow, bug-fix evidence, testing harnesses, and deployment gates in [`docs/development-process.md`](./docs/development-process.md).

## Verification evidence

- Full backend pytest suite.
- Paired finance benchmark suite.
- OWASP/ASI red-team regression suite.
- Frontend TypeScript typecheck.
- Frontend production build.
- Playwright Chromium smoke tests.
- Live local backend health check.
- GitHub private repository push and Vercel Git deployment integration.
