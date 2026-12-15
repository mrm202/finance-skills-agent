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
