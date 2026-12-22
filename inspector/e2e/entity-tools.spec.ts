import { expect, test } from "@playwright/test";

import { shot, signIn } from "./helpers";

test.describe.configure({ mode: "serial" });

test("an entity can be renamed and given and cleared of other names", async ({ page }) => {
  await signIn(page);
  await page.goto("/?user=hareesh");
  await page.getByRole("link", { name: "timeline of Bengaluru" }).first().click();
  await page.getByLabel("Entity name").fill("Bangalore");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("status").getByText("Saved.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Bangalore" })).toBeVisible();
  const names = page.getByRole("list", { name: "Also called" });
  await expect(names.getByText("Bengaluru")).toBeVisible();
  await page.getByLabel("New alias").fill("BLR");
  await page.getByRole("button", { name: "Add name" }).click();
  await expect(names.getByText("BLR")).toBeVisible();
  await shot(page, "entity-names");
  await names.getByRole("listitem").filter({ hasText: "BLR" }).getByRole("button", { name: "Remove" }).click();
  await page.getByRole("button", { name: "Remove BLR" }).click();
  await expect(page.getByRole("status").getByText("Name removed.")).toBeVisible();
  await expect(names.getByText("BLR")).toHaveCount(0);
});

test("an entity page lists the facts that mention it", async ({ page }) => {
  await signIn(page);
  await page.goto("/?user=hareesh");
  await page.getByRole("link", { name: "timeline of Ravi Kumar" }).first().click();
  const details = page.getByRole("region", { name: "Entity details" });
  await expect(details.getByText("Asha Rao reports to Ravi Kumar")).toBeVisible();
});

test("a look-alike pair can be kept apart", async ({ page }) => {
  await signIn(page);
  await page.goto("/review?user=hareesh");
  await expect(page.getByText("Priyanka")).toBeVisible();
  await page.getByRole("button", { name: "Keep apart" }).first().click();
  await page.getByRole("button", { name: "They are different" }).click();
  await expect(page.getByRole("status").getByText("apart", { exact: false })).toBeVisible();
  await expect(page.getByText("No possible duplicates in this scope.")).toBeVisible();
  await shot(page, "review-kept-apart");
});
