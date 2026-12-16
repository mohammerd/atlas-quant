import { expect, test } from "@playwright/test";

test.describe("mobile navigation accessibility", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test.beforeEach(async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Research overview" })).toBeVisible();
  });

  test("opens as a modal drawer and closes with Escape while restoring focus", async ({ page }) => {
    const menuButton = page.locator(".mobile-menu-button");
    await menuButton.click();

    const dialog = page.getByRole("dialog", { name: "ATLAS" });
    await expect(dialog).toBeVisible();
    await expect(dialog).toHaveAttribute("aria-modal", "true");
    await expect(dialog.getByRole("button", { name: "Close navigation menu" })).toBeFocused();
    await expect(page.locator(".main-column")).toHaveAttribute("inert", "");
    await expect(page.locator("body")).toHaveCSS("overflow", "hidden");

    await page.keyboard.press("Escape");

    await expect(dialog).toBeHidden();
    await expect(menuButton).toBeFocused();
    await expect(page.locator(".main-column")).not.toHaveAttribute("inert");
    await expect(page.locator("body")).not.toHaveCSS("overflow", "hidden");
  });

  test("contains keyboard focus inside the open navigation drawer", async ({ page }) => {
    await page.locator(".mobile-menu-button").click();

    const dialog = page.getByRole("dialog", { name: "ATLAS" });
    const firstLink = dialog.getByRole("link", { name: /ATLAS QUANTITATIVE RESEARCH/ });
    const lastLink = dialog.getByRole("link", { name: "Audit trail" });

    await firstLink.focus();
    await page.keyboard.press("Shift+Tab");
    await expect(lastLink).toBeFocused();

    await page.keyboard.press("Tab");
    await expect(firstLink).toBeFocused();
  });

  test("closes after selecting a destination", async ({ page }) => {
    await page.locator(".mobile-menu-button").click();
    const dialog = page.getByRole("dialog", { name: "ATLAS" });
    await dialog.getByRole("link", { name: "Experiments" }).click();

    await expect(page).toHaveURL(/\/experiments$/);
    await expect(page.getByRole("heading", { name: "Experiments", exact: true })).toBeVisible();
    await expect(dialog).toBeHidden();
    await expect(page.locator(".mobile-menu-button")).toHaveAttribute("aria-expanded", "false");
  });

  test("exposes a visible skip link to keyboard users", async ({ page }) => {
    await page.keyboard.press("Tab");

    const skipLink = page.getByRole("link", { name: "Skip to main content" });
    await expect(skipLink).toBeFocused();
    await expect(skipLink).toBeInViewport();

    await page.keyboard.press("Enter");
    await expect(page.locator("#main-content")).toBeFocused();
  });

  test("keeps primary routes within a narrow mobile viewport", async ({ page }) => {
    const routes = ["/", "/datasets", "/experiments", "/paper", "/compliance", "/audit"];

    for (const route of routes) {
      await page.goto(route);
      await expect(page.locator("#main-content")).toBeVisible();

      const widths = await page.evaluate(() => ({
        viewport: document.documentElement.clientWidth,
        document: document.documentElement.scrollWidth
      }));

      expect(widths.document, `Unexpected horizontal overflow on ${route}`).toBeLessThanOrEqual(widths.viewport);
    }
  });
  test("keeps the paper workspace explicitly local and simulation-only", async ({ page }) => {
    await page.goto("/paper");

    await expect(page.getByRole("heading", { name: "Paper portfolio", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Local run store disabled" })).toBeVisible();
    await expect(page.getByText("Paper only · no live orders")).toBeVisible();
    await expect(page.getByText(/each saved row is a separate replay/i)).toBeVisible();
  });
});
