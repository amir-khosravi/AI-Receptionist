import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

const phoneLayout = (page: Page) => page.viewportSize()!.width < 1100;

/** On small screens the three views are behind buttons. */
async function show(page: Page, view: "Customer" | "Technician" | "Calendar") {
  if (phoneLayout(page)) await page.getByRole("group", { name: "Choose a view" }).getByRole("button", { name: view }).click();
}

const chip = (page: Page, name: string) =>
  page.getByRole("group", { name: "Suggested answers" }).getByRole("button", { name, exact: true });

async function submitRequest(page: Page) {
  await page.goto("/");
  await chip(page, "My water heater is dripping").click();
  await chip(page, "None of those").click();
  await chip(page, "Use sample details").click();
  await page.getByRole("button", { name: /after 4 PM/ }).click();
  await chip(page, "Yes, text me").click();
  await expect(page.getByText(/^Reference NX-/)).toBeVisible();
}

async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(", ")}`)).toEqual([]);
}

test("a visitor books a repair and answers as the technician", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await submitRequest(page);
  await expectAccessible(page);

  await show(page, "Technician");
  await expect(page.getByRole("log", { name: "Texts with Michael" })).toContainText("Water heaters in M1B");
  await expectAccessible(page);
  await page.getByRole("button", { name: "5:30 PM", exact: true }).click();

  // The offered time brings the visitor back to the chat, where their own text is waiting.
  const chat = page.getByRole("log", { name: "Conversation" });
  await expect(chat).toContainText("Michael can come on");
  await chip(page, "Any update?").click();
  await chip(page, "Yes, book it").click();
  await expect(chat).toContainText("it is in the calendar");

  await show(page, "Calendar");
  await expect(page.getByRole("status")).toHaveText("Booked");
  await expect(page.locator(".event.booked")).toHaveCount(1);
  await expectAccessible(page);
  expect(errors).toEqual([]);
});

test("a declined job goes to the next technician", async ({ page }) => {
  await submitRequest(page);
  await show(page, "Technician");
  await page.getByRole("button", { name: "NO", exact: true }).click();
  await expect(page.getByRole("log", { name: "Texts with John" })).toContainText("Reply YES");
});

test("says that the replies are scripted, and fits the screen", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Simulation.")).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test("with the live agent, asks for consent and shows no simulation", async ({ page }) => {
  await page.route("**/api/v1/info", (route) => route.fulfill({ json: { agent: "live" } }));
  await page.route("**/api/v1/chat/stream", (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body:
        'event: session\ndata: {"session_id": "s"}\n\n' +
        'event: delta\ndata: {"text": "Your reference is **NX-QWL6A99EPNOR**. <img src=x>"}\n\n' +
        'event: done\ndata: {"status": "ok"}\n\n',
    }),
  );
  await page.goto("/");
  await expect(page.getByText("Live AI agent.")).toBeVisible();
  await expect(page.getByText("Simulation.")).toHaveCount(0);
  await expect(page.getByLabel("Your message")).toHaveCount(0);

  await page.getByRole("button", { name: "Start the chat" }).click();
  await page.getByLabel("Your message").fill("My tap drips");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("log")).toContainText("<img src=x>"); // model output is text, never markup
  await expect(page.getByText(/^Reference NX-QWL6A99EPNOR/)).toBeVisible();
  await expectAccessible(page);
});

test("a failed message can be sent again", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Simulation.")).toBeVisible();
  await page.route("**/api/v1/chat/stream", (route) =>
    route.fulfill({ status: 503, json: { status: "unavailable", reply: "Having trouble." } }),
  );
  await chip(page, "A pipe has burst").click();
  await expect(page.getByText("Having trouble.")).toBeVisible();
  await page.unroute("**/api/v1/chat/stream");
  await page.getByRole("button", { name: "Send again" }).click();
  await expect(page.getByRole("log", { name: "Conversation" })).toContainText("main water valve");
});
