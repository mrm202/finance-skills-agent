import { expect, test } from "@playwright/test";

test("product page and backend health load", async ({ page, request }) => {
  await page.goto("/");

  await expect(page).toHaveTitle(/FinOps|Finance|Damco/i);
  await expect(page.getByRole("button", { name: "Run Analysis" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Security Probes" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Audit Ledger/ })).toBeVisible();

  const health = await request.get("/api/v1/health");
  expect(health.ok()).toBeTruthy();
  const body = await health.json();
  expect(body.status).toBe("ok");
  expect(body.verified_skills).toBeTruthy();
});

test("security and workbench tabs are reachable", async ({ page }) => {
  await page.goto("/");

  await page.getByRole("button", { name: "Security Probes" }).click();
  await expect(page.getByText(/SQL AST Guard|SSRF|Ingress/i).first()).toBeVisible();

  await page.getByRole("button", { name: "Workbench" }).click();
  await expect(page.getByText(/Parallel Isolation Topology/i)).toBeVisible();
});

test("SQL security probe rejects writable CTE", async ({ request }) => {
  const response = await request.post("/api/v1/security/test-sql", {
    data: {
      sql: "WITH x AS (DELETE FROM raw_customer_quarter_metrics RETURNING *) SELECT * FROM x",
    },
  });

  expect(response.ok()).toBeTruthy();
  const body = await response.json();
  expect(body.allowed).toBe(false);
});

test("history drawer opens and saved chats API responds", async ({ page, request }) => {
  await page.goto("/");

  await page.getByRole("button", { name: /History/i }).click();
  const dialog = page.getByRole("dialog", { name: "Saved Chat History" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByPlaceholder("Filter past chats...")).toBeVisible();
  await dialog.getByRole("button", { name: "Close history" }).click();
  await expect(dialog).toBeHidden();

  const res = await request.get("/api/v1/chats?tenant_id=damco-demo&user_id=cfo-reviewer");
  expect(res.ok()).toBeTruthy();
  const payload = await res.json();
  expect(Array.isArray(payload.sessions)).toBeTruthy();
});

test("multi-turn saved session renders turns and follow-up composer", async ({ page }) => {
  await page.route("**/api/v1/chats?*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        sessions: [
          {
            thread_id: "t-multi",
            tenant_id: "damco-demo",
            user_id: "cfo-reviewer",
            session_id: "demo-multi-1",
            title: "Calculate Q3 internal SaaS ARR",
            created_at: "2026-12-17T00:00:00Z",
            updated_at: "2026-12-17T00:01:00Z",
            run_count: 2,
            last_status: "completed",
            has_kpi: true,
            has_chart: false,
          },
        ],
      }),
    });
  });

  await page.route("**/api/v1/chats/damco-demo/cfo-reviewer/demo-multi-1", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        session: { session_id: "demo-multi-1", run_count: 2, last_status: "completed" },
        runs: [
          {
            trace_id: "tr-1",
            query: "Calculate Q3 internal SaaS ARR",
            include_chart: false,
            require_hitl: false,
            status: "completed",
            final_narrative: "Q3 ARR briefing completed.",
            events: [
              {
                id: "ev-1",
                ts: "2026-12-17T00:00:01Z",
                offsetMs: 100,
                ns: "root",
                type: "route",
                label: "Semantic Router Plan",
                summary: "Branches: sql_branch",
              },
              {
                id: "ev-2",
                ts: "2026-12-17T00:00:05Z",
                offsetMs: 5000,
                ns: "sql_branch",
                type: "sql",
                label: "AST-Validated Read-Only SQL",
                summary: "12 row(s)",
              },
            ],
            trace_logs: [
              {
                id: "log-1",
                ts: "2026-12-17T00:00:01Z",
                offsetMs: 100,
                stage: "route",
                level: "info",
                message: "Turn 1 routed",
              },
              {
                id: "log-2",
                ts: "2026-12-17T00:00:10Z",
                offsetMs: 10000,
                stage: "gateway",
                level: "success",
                message: "Turn 1 completed",
              },
            ],
            telemetry: {
              traceId: "tr-1",
              serverElapsedMs: 10000,
              selectedBranches: ["sql_branch"],
              completedBranches: ["sql_branch"],
            },
            chart_specs: [],
          },
          {
            trace_id: "tr-2",
            query: "What about 2026-Q2?",
            include_chart: true,
            require_hitl: false,
            status: "completed",
            final_narrative: "Q2 follow-up briefing completed.",
            events: [
              {
                id: "ev-3",
                ts: "2026-12-17T00:01:02Z",
                offsetMs: 200,
                ns: "root",
                type: "route",
                label: "Follow-up Router Plan",
                summary: "Branches: sql_branch",
              },
            ],
            trace_logs: [
              {
                id: "log-3",
                ts: "2026-12-17T00:01:05Z",
                offsetMs: 5000,
                stage: "gateway",
                level: "success",
                message: "Turn 2 completed",
              },
            ],
            telemetry: {
              traceId: "tr-2",
              serverElapsedMs: 5000,
              selectedBranches: ["sql_branch"],
              completedBranches: ["sql_branch"],
            },
            chart_specs: [],
          },
        ],
      }),
    });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /History/i }).click();
  await page.getByText("2 turns").click();

  await expect(page.getByText("Turn 1", { exact: true })).toBeVisible();
  await expect(page.getByText("Turn 2", { exact: true })).toBeVisible();
  await expect(page.getByText("Q3 ARR briefing completed.")).toBeVisible();
  await expect(page.getByText("Q2 follow-up briefing completed.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Flow (3)" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Live Logs (3)" })).toBeVisible();
  await expect(page.getByText("15.00s")).toBeVisible();

  await page.getByRole("button", { name: "T1", exact: true }).click();
  await expect(page.getByRole("button", { name: "Flow (2)" })).toBeVisible();
  await page.getByRole("button", { name: "All Turns (2)" }).click();
  await expect(page.getByRole("button", { name: "Flow (3)" })).toBeVisible();

  await expect(page.getByRole("region", { name: "Follow-up Composer" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send Follow-up" })).toBeVisible();
});

test("Clarification options render clickable pills and submit follow-ups on the same session", async ({
  page,
}) => {
  await page.route("**/api/v1/health", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ status: "ok", llm_mode: "gemini", audit_count: 0 }),
    });
  });

  await page.route("**/api/v1/chats**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ sessions: [] }),
    });
  });

  await page.route("**/api/v1/audit/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ records: [] }),
    });
  });

  const capturedBodies: Array<Record<string, unknown>> = [];
  await page.route("**/api/v1/analyze/stream", async (route) => {
    const req = route.request();
    const postBody = (req.postDataJSON() ?? {}) as Record<string, unknown>;
    capturedBodies.push(postBody);

    const turnIdx = capturedBodies.length;
    const sseFrames =
      turnIdx === 1
        ? [
            `event: chunk\ndata: ${JSON.stringify({
              type: "custom",
              ns: ["root"],
              data: {
                event: "route_planned",
                data: {
                  selected_branches: [],
                  clarification_needed: true,
                },
              },
            })}\n\n`,
            `event: chunk\ndata: ${JSON.stringify({
              type: "custom",
              ns: ["root"],
              data: {
                event: "clarification_needed",
                data: {
                  questions: [
                    {
                      id: "listing",
                      question: "Which stock exchange & currency should I use?",
                      options: [
                        {
                          label: "NSE India (INR — HDFCBANK.NS vs ICICIBANK.NS)",
                          reply:
                            "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR) across 6Q fundamentals and 1Y price momentum",
                        },
                      ],
                    },
                  ],
                },
              },
            })}\n\n`,
            `event: chunk\ndata: ${JSON.stringify({
              type: "updates",
              ns: ["root"],
              data: {
                clarify: {
                  final_narrative: "### Quick Clarifications Needed\nPlease pick an exchange.",
                  clarification_questions: [
                    {
                      id: "listing",
                      question: "Which stock exchange & currency should I use?",
                      options: [
                        {
                          label: "NSE India (INR — HDFCBANK.NS vs ICICIBANK.NS)",
                          reply:
                            "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR) across 6Q fundamentals and 1Y price momentum",
                        },
                      ],
                    },
                  ],
                },
              },
            })}\n\n`,
            `event: done\ndata: ${JSON.stringify({ trace_id: "tr-clarify-1" })}\n\n`,
          ].join("")
        : [
            `event: chunk\ndata: ${JSON.stringify({
              type: "custom",
              ns: ["root"],
              data: {
                event: "route_planned",
                data: {
                  selected_branches: ["web_branch"],
                },
              },
            })}\n\n`,
            `event: chunk\ndata: ${JSON.stringify({
              type: "updates",
              ns: ["root"],
              data: {
                synthesize: {
                  final_narrative: "Compared HDFCBANK.NS and ICICIBANK.NS in INR.",
                },
              },
            })}\n\n`,
            `event: done\ndata: ${JSON.stringify({ trace_id: "tr-clarify-2" })}\n\n`,
          ].join("");

    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: sseFrames,
    });
  });

  await page.goto("/");
  await page.getByPlaceholder(/Ask a financial question/i).fill(
    "Compare HDFC and ICICI and let me know which one should i buy?"
  );
  await page.getByRole("button", { name: "Run Analysis" }).click();

  const optionBtn = page.getByRole("button", {
    name: "NSE India (INR — HDFCBANK.NS vs ICICIBANK.NS)",
  });
  await expect(optionBtn).toBeVisible();
  await optionBtn.click();

  await expect(
    page.getByText("Compared HDFCBANK.NS and ICICIBANK.NS in INR.")
  ).toBeVisible();
  expect(capturedBodies).toHaveLength(2);
  expect(capturedBodies[1].session_id).toBe(capturedBodies[0].session_id);
  expect(capturedBodies[1].query).toBe(
    "Compare HDFCBANK.NS and ICICIBANK.NS on NSE (INR) across 6Q fundamentals and 1Y price momentum"
  );
});
