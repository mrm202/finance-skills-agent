import { expect, test } from "@playwright/test";

test.describe("Live 2-conversation multi-turn Playwright verification", () => {
  test.skip(
    process.env.RUN_LIVE_MULTITURN !== "1",
    "Set RUN_LIVE_MULTITURN=1 to execute live Gemini + market data multi-turn suite"
  );

  test("Runs 2 real conversations with 4 follow-ups each (5 turns each) + persistence switching", async ({
    page,
    request,
  }) => {
    test.setTimeout(420_000);

    const sessionIds: string[] = [];
    page.on("request", (req) => {
      if (req.url().includes("/api/v1/analyze/stream") && req.method() === "POST") {
        try {
          const body = req.postDataJSON() as { session_id?: string };
          if (body?.session_id && !sessionIds.includes(body.session_id)) {
            sessionIds.push(body.session_id);
          }
        } catch {
          // ignore non-JSON
        }
      }
    });

    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    const waitForTurnIdle = async (turnNum: number) => {
      await expect(page.getByText(`Turn ${turnNum}`, { exact: true })).toBeVisible({
        timeout: 90_000,
      });
      await expect(page.getByRole("button", { name: "Run Analysis" })).toBeEnabled({
        timeout: 120_000,
      });
      await expect(page.getByRole("region", { name: "Follow-up Composer" })).toBeVisible({
        timeout: 30_000,
      });
    };

    try {
      await page.goto("/");
      await expect(page.getByText(/^live:/i)).toBeVisible({ timeout: 20_000 });

      // =========================================================================
      // CONVERSATION 1: Equities Clarification -> Repeat Unclarified -> NSE INR ->
      //                 Share Price Continuity -> 6Q Profit & Debt (5 turns)
      // =========================================================================

      // Turn 1: Ambiguous HDFC vs ICICI + buy advice -> must ask clarifying questions
      await page
        .getByPlaceholder(/Ask a financial question/i)
        .fill("Compare HDFC and ICICI and let me know which one should i buy?");
      await page.getByRole("button", { name: "Run Analysis" }).click();
      await waitForTurnIdle(1);
      await expect(page.getByText(/Quick Clarification Needed/i).first()).toBeVisible();
      await expect(
        page.getByRole("button", {
          name: /HDFC Bank & ICICI Bank — NSE India/i,
        })
      ).toBeVisible();

      // Turn 2 (Follow-up 1): Repeat unclarified question -> must re-ask, NOT guess HDB/IBN
      const followUpInput = page.getByPlaceholder(/Ask a follow-up in this thread/i);
      await followUpInput.fill("which one should i buy?");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(2);
      await expect(page.getByText(/Quick Clarification Needed/i)).toHaveCount(2);

      // Turn 3 (Follow-up 2): Click NSE India clarification option pill!
      await page
        .getByRole("button", { name: /HDFC Bank & ICICI Bank — NSE India/i })
        .last()
        .click();
      await waitForTurnIdle(3);

      const turn3Text = await page.locator("main > section").nth(2).innerText();
      expect(turn3Text).toMatch(/HDFCBANK\.NS|HDFC Bank/i);
      expect(turn3Text).toMatch(/ICICIBANK\.NS|ICICI Bank/i);
      expect(turn3Text).toMatch(/₹|INR/i);
      expect(turn3Text).not.toContain("$28.48");
      await expect(page.locator(".js-plotly-plot").first()).toBeVisible({ timeout: 15_000 });

      // Turn 4 (Follow-up 3): Ask about share prices & momentum -> stays NSE INR (never HDB/IBN USD)
      await followUpInput.fill("Why didn't you compare share prices and momentum?");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(4);
      const turn4Text = await page.locator("main > section").nth(3).innerText();
      expect(turn4Text).toMatch(/HDFCBANK\.NS|HDFC Bank/i);
      expect(turn4Text).toMatch(/ICICIBANK\.NS|ICICI Bank/i);
      expect(turn4Text).toMatch(/₹|INR/i);
      expect(turn4Text).not.toMatch(/\bHDB\b|\bIBN\b|\$28|\$36/);

      // Turn 5 (Follow-up 4): 6-quarter net profit and debt follow-up
      await followUpInput.fill("Compare their quarterly net profit and total debt over the last 6 quarters");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(5);
      const turn5Text = await page.locator("main > section").nth(4).innerText();
      expect(turn5Text).toMatch(/HDFC/i);
      expect(turn5Text).toMatch(/ICICI/i);
      expect(turn5Text).toMatch(/₹|INR/i);

      await expect(page.getByRole("button", { name: "All Turns (5)" })).toBeVisible();
      const conv1SessionId = sessionIds[0];
      expect(conv1SessionId).toBeTruthy();

      // =========================================================================
      // CONVERSATION 2: New Chat -> Internal SaaS Q3 -> Q2 -> Segment Churn ->
      //                 Blended Snowflake 10-K -> Datadog Switch (5 turns)
      // =========================================================================
      await page.getByRole("button", { name: /New Chat/i }).first().click();
      await expect(page.getByText("Turn 1", { exact: true })).toHaveCount(0);

      // Turn 1: Internal SaaS ARR, NRR, GRR + waterfall
      await page
        .getByPlaceholder(/Ask a financial question/i)
        .fill("Analyze our 2026-Q3 internal SaaS ARR, NRR, and GRR with an ARR waterfall chart");
      await page.getByRole("button", { name: "Run Analysis" }).click();
      await waitForTurnIdle(1);
      await expect(page.getByText(/NRR/i).first()).toBeVisible();

      // Turn 2 (Follow-up 1): Elliptical quarter switch
      const followUpInput2 = page.getByPlaceholder(/Ask a follow-up in this thread/i);
      await followUpInput2.fill("What about 2026-Q2?");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(2);
      await expect(page.getByText(/2026-Q2/i).first()).toBeVisible();

      // Turn 3 (Follow-up 2): Segment churn drilldown
      await followUpInput2.fill("Break down churn by segment");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(3);
      await expect(page.getByText(/Enterprise|Mid-Market/i).first()).toBeVisible();

      // Turn 4 (Follow-up 3): Blended Snowflake 10-K benchmark
      await followUpInput2.fill("Compare our Q3 internal SaaS ARR against Snowflake 10-K revenue");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(4);
      await expect(page.getByText(/Snowflake/i).first()).toBeVisible();

      // Turn 5 (Follow-up 4): Elliptical peer switch to Datadog
      await followUpInput2.fill("What about Datadog?");
      await page.getByRole("button", { name: "Send Follow-up" }).click();
      await waitForTurnIdle(5);
      await expect(page.getByText(/Datadog/i).first()).toBeVisible();
      await expect(page.getByRole("button", { name: "All Turns (5)" })).toBeVisible();

      const conv2SessionId = sessionIds.find((id) => id !== conv1SessionId);
      expect(conv2SessionId).toBeTruthy();

      // =========================================================================
      // CROSS-CONVERSATION PERSISTENCE & HISTORY SWITCHING + RELOAD CHECK
      // =========================================================================
      await page.getByRole("button", { name: /History/i }).click();
      const historyDialog = page.getByRole("dialog", { name: "Saved Chat History" });
      await expect(
        historyDialog
          .locator("div")
          .filter({ hasText: "Compare HDFC and ICICI" })
          .filter({ hasText: "5 turns" })
          .first()
      ).toBeVisible({ timeout: 10_000 });
      await expect(
        historyDialog
          .locator("div")
          .filter({ hasText: "Analyze our 2026-Q3 internal SaaS ARR" })
          .filter({ hasText: "5 turns" })
          .first()
      ).toBeVisible({ timeout: 10_000 });

      // Load Conversation 1 from History drawer (has HDFC/ICICI)
      await historyDialog
        .getByRole("button", { name: /Compare HDFC and ICICI/i })
        .first()
        .click();
      await expect(page.getByRole("button", { name: "All Turns (5)" })).toBeVisible({
        timeout: 10_000,
      });
      await expect(page.getByText("Turn 5", { exact: true })).toBeVisible();

      // Reload page cleanly -> URL ?session= preserves Conversation 1 across reload
      await page.reload();
      await expect(page.getByRole("button", { name: "All Turns (5)" })).toBeVisible({
        timeout: 15_000,
      });

      // Switch back to Conversation 2 in History
      await page.getByRole("button", { name: /History/i }).click();
      await historyDialog
        .getByRole("button", { name: /Analyze our 2026-Q3 internal SaaS ARR/i })
        .first()
        .click();
      await expect(page.getByRole("button", { name: "All Turns (5)" })).toBeVisible({
        timeout: 10_000,
      });
      await expect(page.getByText(/Datadog/i).first()).toBeVisible();

      // Also verify trace turn filter works without errors
      await page.getByRole("button", { name: "T2", exact: true }).click();
      await page.getByRole("button", { name: "All Turns (5)" }).click();

      expect(pageErrors).toEqual([]);
    } finally {
      for (const sid of sessionIds) {
        await request.delete(
          `http://127.0.0.1:8000/api/v1/chats/damco-demo/cfo-reviewer/${sid}`
        );
      }
    }
  });
});
