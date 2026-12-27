/** The keys for the player, which exist only while their option is on. */

import { type Page, expect, test } from "@playwright/test";

import { AWAKE, openCard, setStates, waitForHass, watch } from "./helpers";

const KEYS = ["Previous track", "Play/Pause", "Next track"];
const STATES: typeof AWAKE = {
    "button.media_previous_track": ["unknown"],
    "button.media_play_pause": ["unknown"],
    "button.media_next_track": ["unknown"],
};

/** Change the option as its form does, and wait until the page knows the entities. */
async function choose(page: Page, choice: string): Promise<void> {
    await page.goto("/profile");
    await waitForHass(page);
    const result = await page.evaluate(async (choice) => {
        const { hass } = document.querySelector("home-assistant") as unknown as {
            hass: {
                callApi(method: string, path: string, data: object): Promise<{
                    flow_id: string;
                    type: string;
                    data_schema: { name: string; default?: unknown }[];
                }>;
            };
        };
        const path = "config/config_entries/options/flow";
        const form = await hass.callApi("POST", path, { handler: "01TESTENTRY000000000000000" });
        const present = form.data_schema.filter((field) => field.default !== undefined);
        const done = await hass.callApi("POST", `${path}/${form.flow_id}`, {
            ...Object.fromEntries(present.map((field) => [field.name, field.default])),
            media_button: choice,
        });
        return done.type;
    }, choice);
    expect(result).toBe("create_entry");
    await expect
        .poll(() =>
            page.evaluate(() => {
                const { hass } = document.querySelector("home-assistant") as unknown as {
                    hass: { entities: Record<string, { translation_key: string }> };
                };
                return Object.values(hass.entities).filter((entity) =>
                    entity.translation_key?.startsWith("media_"),
                ).length;
            }),
        )
        .toBe(choice === "off" ? 0 : 3);
}

test("shows the keys for the player only while the option is on", async ({ page }) => {
    test.setTimeout(90_000);
    const seen = watch(page);
    try {
        await choose(page, "button_a");
        for (const name of ["buttons", "large", "wide"]) {
            const card = await openCard(page, `topping-control-${name}-card`);
            await setStates(page, STATES);
            const group = card.getByRole("group", { name: "Media control", exact: true });
            for (const width of [1280, 320]) {
                await page.setViewportSize({ width, height: 1600 });
                for (const key of KEYS) {
                    const button = group.getByRole("button", { name: key, exact: true });
                    await expect(button).toBeEnabled();
                    await expect(button).toHaveAttribute("title", key);
                    await expect(button.locator("ha-icon")).toBeVisible();
                }
                // Together, because the card can still move after the change of the width.
                const boxes = await group.getByRole("button").evaluateAll((buttons) =>
                    buttons.map((button) => {
                        const { x, y, height } = button.getBoundingClientRect();
                        return { x, y, height };
                    }),
                );
                expect(boxes).toHaveLength(KEYS.length);
                // Always one row, also where A, B, C1 and C2 have two.
                expect(new Set(boxes.map(({ y }) => Math.round(y))).size).toBe(1);
                expect(boxes.map(({ x }) => x)).toEqual(boxes.map(({ x }) => x).sort((a, b) => a - b));
                expect(Math.min(...boxes.map(({ height }) => height))).toBeGreaterThanOrEqual(44);
                const extra = await card
                    .locator("ha-card > .content")
                    .evaluate((content) => content.scrollWidth - content.clientWidth);
                expect(extra).toBeLessThanOrEqual(0);
                await page.mouse.move(0, 0);
                await card.screenshot({
                    path: `screenshots/media-${name}-${width}.png`,
                    animations: "disabled",
                });
            }
            // Quick presses all count, and the keyboard works too.
            seen.calls.length = 0;
            const next = group.getByRole("button", { name: "Next track", exact: true });
            await next.click();
            await next.click();
            await next.press("Enter");
            await expect.poll(() => seen.calls.length).toBe(3);
            expect(seen.calls.every(({ domain, service }) => domain === "button" && service === "press")).toBe(true);

            await setStates(page, {
                "button.media_previous_track": ["unavailable"],
                "button.media_play_pause": ["unavailable"],
                "button.media_next_track": ["unavailable"],
            });
            await expect(next).toBeDisabled();
            await expect(card.locator("#actions-note")).toContainText("only with the USB input");
            await page.setViewportSize({ width: 1280, height: 1600 });
        }
    } finally {
        await choose(page, "off");
    }
    const card = await openCard(page, "topping-control-buttons-card");
    await expect(card.locator(".keys")).toBeVisible();
    await expect(card.locator(".media-keys")).toHaveCount(0);
    expect(seen.errors).toEqual([]);
});
