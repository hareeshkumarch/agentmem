import { expect, test, type Page } from "@playwright/test";

const password = process.env.E2E_PASSWORD ?? "";
const shots = process.env.E2E_SCREENSHOTS ?? "test-results/screens";

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.waitForURL((url) => !url.pathname.startsWith("/login"));
}

async function shot(page: Page, name: string) {
  await page.screenshot({ path: `${shots}/${name}.png`, fullPage: true });
}

test.describe.configure({ mode: "serial" });

test("why did it say I live in Pune", async ({ page }) => {
  await signIn(page);
  await page.goto("/runs");
  await page.getByRole("link", { name: "demo-chat" }).click();
  await page.goto(`${new URL(page.url()).pathname}?step=2&user=hareesh`);
  await expect(page.getByText("What the agent read at this step")).toBeVisible();
  await expect(page.getByText("Hareesh lives in Pune").first()).toBeVisible();
  await shot(page, "flow1-run-step-read-pune");
  await page.getByRole("link", { name: "timeline of Hareesh" }).first().click();
  await expect(page.getByText("Hareesh lives in Hyderabad").first()).toBeVisible();
  await shot(page, "flow1-timeline");
});

test("what did the agent know on 1 November", async ({ page }) => {
  await signIn(page);
  await page.goto("/?user=hareesh");
  await expect(page.getByText("Hareesh lives in Hyderabad").first()).toBeVisible();
  await shot(page, "flow2-memory-now");
  await page.goto("/?user=hareesh&as_of=2025-11-01");
  await expect(page.getByText("Hareesh lives in Pune").first()).toBeVisible();
  await page.goto("/?user=hareesh&compare=2025-11-01");
  await expect(page.getByTestId("change-count")).toBeVisible();
  await shot(page, "flow2-compare-with-1-november");
});

test("forget my address", async ({ page }) => {
  await signIn(page);
  await page.goto("/erase?user=hareesh");
  await page.getByLabel("Target").selectOption("text");
  await page.getByLabel("Identifier").fill("Hyderabad");
  await page.getByLabel("Reason").fill("the user asked to forget their address");
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByTestId("erase-plan")).toBeVisible();
  await shot(page, "flow3-erase-preview");
  await page.getByLabel("Confirm erase").fill("erase");
  await page.getByRole("button", { name: "Erase now" }).click();
  await expect(page.getByTestId("erase-report")).toBeVisible();
  await shot(page, "flow3-erase-report");
});

test("other screens render", async ({ page }) => {
  await signIn(page);
  const screens: { path: string; name: string }[] = [
    { path: "/log", name: "log" },
    { path: "/review?user=hareesh", name: "duplicates" },
    { path: "/jobs", name: "jobs" },
    { path: "/policy", name: "policy" },
  ];
  for (const { path, name } of screens) {
    await page.goto(path);
    await expect(page.getByRole("alert")).toHaveCount(0);
    await shot(page, `screen-${name}`);
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/?user=hareesh");
  await shot(page, "narrow-memory");
});
