import type { Page } from "@playwright/test";

const password = process.env.E2E_PASSWORD ?? "";
const shots = process.env.E2E_SCREENSHOTS ?? "test-results/screens";

export async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/login"));
}

export async function shot(page: Page, name: string) {
  await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
}
