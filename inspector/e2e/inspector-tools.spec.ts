import { expect, test } from "@playwright/test";

import { shot, signIn } from "./helpers";

test.describe.configure({ mode: "serial" });

test("ask memory shows what search and context return", async ({ page }) => {
  await signIn(page);
  await page.goto("/ask?user=hareesh");
  await page.getByLabel("Question").fill("who does Asha Rao report to");
  await page.getByRole("button", { name: "Ask" }).click();
  const results = page.getByTestId("search-results");
  await expect(results.getByText("Asha Rao reports to Ravi Kumar")).toBeVisible();
  await expect(results.getByText("found by", { exact: false }).first()).toBeVisible();
  await shot(page, "ask-search");
  await page.getByLabel("context").check();
  await page.getByLabel("Token budget").fill("300");
  await page.getByRole("button", { name: "Ask" }).click();
  await expect(page.getByTestId("context-result")).toContainText("Ravi Kumar");
  await shot(page, "ask-context");
});

test("disputed facts can be singled out and followed to the other entity", async ({ page }) => {
  await signIn(page);
  await page.goto("/?user=hareesh");
  await page.getByLabel("Only disputed", { exact: false }).check();
  await expect(page.getByText("Hareesh prefers editor Neovim")).toBeVisible();
  await expect(page.getByText("Hareesh works at Express Analytics")).toHaveCount(0);
  await shot(page, "memory-disputed-only");
  await page.getByLabel("Only disputed", { exact: false }).uncheck();
  await page.getByRole("link", { name: "timeline of Ravi Kumar" }).first().click();
  await expect(page.getByText("Asha Rao reports to Ravi Kumar").first()).toBeVisible();
});

test("a fact can be sent to the erase console without copying its id", async ({ page }) => {
  await signIn(page);
  await page.goto("/?user=hareesh");
  await page.getByRole("link", { name: "Hareesh works at Express Analytics" }).click();
  await page.getByRole("link", { name: "erase this fact" }).click();
  await expect(page.getByLabel("Target")).toHaveValue("fact");
  await expect(page.getByLabel("Identifier")).not.toHaveValue("");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("erase-plan")).toBeVisible();
  await shot(page, "erase-prefilled-from-fact");
});
