/** The volume that follows a slider or dial while it is dragged, over USB. */

import { type Locator, type Page, expect, test } from "@playwright/test";

import { fakeDrag, openCard, pointOf, setUsbVolume, watch } from "./helpers";

type Point = { x: number; y: number };
type Steps = [from: number, to: number][];

/** Open a card of a device at -40 dB with a maximum of -20 dB. */
async function openUsbCard(page: Page, type: string): Promise<Locator> {
    const card = await openCard(page, type);
    await setUsbVolume(page, -40);
    return card;
}

/** A point on the dial, whose arc covers 270 degrees from the lower left. */
async function dialPoint(card: Locator, level: number): Promise<Point> {
    const box = (await card.locator(".dial svg").boundingBox())!;
    const angle = ((135 + ((level + 99) / 79) * 270) * Math.PI) / 180;
    const radius = (92 / 240) * box.width;
    return {
        x: box.x + box.width / 2 + radius * Math.cos(angle),
        y: box.y + box.height / 2 + radius * Math.sin(angle),
    };
}

/** Every step starts where the last one ended, and is louder by at most one decibel. */
function expectSteps(steps: Steps): void {
    let level = -40;
    for (const [from, to] of steps) {
        expect(from).toBe(level);
        expect(to - from).toBeLessThanOrEqual(1);
        expect(to).toBeLessThanOrEqual(-20);
        level = to;
    }
}

const CARDS = [
    ["topping-control-small-card", "slider"],
    ["topping-control-medium-card", "slider"],
    ["topping-control-dial-card", "dial"],
    ["topping-control-large-card", "dial"],
    ["topping-control-wide-card", "dial"],
] as const;

for (const [type, control] of CARDS) {
    test(`moves the volume with the mouse: ${type}`, async ({ page }) => {
        const seen = watch(page);
        const steps = await fakeDrag(page);
        const card = await openUsbCard(page, type);
        const at = (level: number) =>
            control === "dial" ? dialPoint(card, level) : pointOf(card.locator("input"), level);
        const move = async (level: number) => {
            const { x, y } = await at(level);
            await page.mouse.move(x, y);
        };
        await move(-40);
        await page.mouse.down();
        for (const level of [-42, -45, -50, -55]) {
            await move(level);
        }
        const last = () => steps.at(-1)?.[1] ?? 0;
        await expect.poll(last).toBeLessThanOrEqual(-54);
        const quiet = last();
        // Louder, and past the end of the range.
        for (const level of [-45, -30, -20]) {
            await move(level);
        }
        await expect.poll(last).toBeGreaterThanOrEqual(quiet + 3);
        expect(seen.calls).toEqual([]);
        expectSteps(steps);
        await page.mouse.up();
        // The rest goes in one step, as with a tap.
        await expect.poll(() => seen.calls.length).toBe(1);
        const value = seen.calls[0]?.service_data["value"] as number;
        expect(Math.abs(value + 20)).toBeLessThanOrEqual(1);
        const count = steps.length;
        await page.waitForTimeout(300);
        expect(steps).toHaveLength(count);
        expect(seen.calls).toHaveLength(1);
        expect(seen.errors).toEqual([]);
    });

    test(`moves the volume with a finger: ${type}`, async ({ page, browserName }) => {
        test.skip(browserName !== "chromium", "Only Chromium offers a finger that moves");
        const seen = watch(page);
        const steps = await fakeDrag(page);
        await page.setViewportSize({ width: 884, height: 460 });
        const card = await openUsbCard(page, type);
        const client = await page.context().newCDPSession(page);
        await client.send("Emulation.setTouchEmulationEnabled", { enabled: true });
        const touch = (kind: string, touchPoints: object[]) =>
            client.send("Input.dispatchTouchEvent", { type: kind, touchPoints } as never);
        const at = (level: number) =>
            control === "dial" ? dialPoint(card, level) : pointOf(card.locator("input"), level);
        await card
            .locator(control === "dial" ? ".dial" : "input")
            .evaluate((element) => element.scrollIntoView({ block: "center" }));
        await touch("touchStart", [await at(-40)]);
        for (let level = -41; level >= -60; level--) {
            await touch("touchMove", [await at(level)]);
        }
        // The browser hands on the last movement with the next frame.
        await page.evaluate(
            () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
        );
        // The card shows where the finger is, and the last step has to reach it.
        await expect(async () => {
            const level = await card.locator(".level").innerText();
            const shown = parseFloat(level.replace("−", "-"));
            expect(Math.abs(shown + 60)).toBeLessThanOrEqual(control === "dial" ? 0 : 1);
            expect(steps.at(-1)?.[1]).toBe(shown);
        }).toPass({ timeout: 5000 });
        expect(seen.calls).toEqual([]);
        await touch("touchEnd", []);
        await page.waitForTimeout(300);
        expectSteps(steps);
        // It is there already, so the release had nothing left to send.
        expect(seen.calls).toEqual([]);
        expect(seen.errors).toEqual([]);
    });
}

test("returns to the start with the slider", async ({ page }) => {
    const seen = watch(page);
    const steps = await fakeDrag(page);
    const card = await openUsbCard(page, "topping-control-small-card");
    const from = await pointOf(card.locator("input"), -40);
    const to = await pointOf(card.locator("input"), -60);
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(to.x, to.y, { steps: 5 });
    await expect.poll(() => steps.at(-1)?.[1] ?? 0).toBeLessThanOrEqual(-59);
    // The browser reports no change then.
    await page.mouse.move(from.x, from.y, { steps: 5 });
    await page.mouse.up();
    await expect.poll(() => seen.calls.map((call) => call.service_data)).toEqual([{ value: -40 }]);
});

test("sends nothing when a swipe over the slider scrolls the page", async ({ page, browserName }) => {
    test.skip(browserName !== "chromium", "Only Chromium offers a finger that moves");
    const seen = watch(page);
    const steps = await fakeDrag(page);
    await page.setViewportSize({ width: 884, height: 300 });
    const card = await openUsbCard(page, "topping-control-medium-card");
    const client = await page.context().newCDPSession(page);
    await client.send("Emulation.setTouchEmulationEnabled", { enabled: true });
    const touch = (kind: string, touchPoints: object[]) =>
        client.send("Input.dispatchTouchEvent", { type: kind, touchPoints } as never);
    const slider = card.locator("input");
    await slider.evaluate((element) => element.scrollIntoView({ block: "center" }));
    const scrolled = () => page.evaluate(() => document.scrollingElement?.scrollTop ?? 0);
    const before = await scrolled();
    // Not at the present level, where the browser would move the thumb.
    const start = await pointOf(slider, -70);
    await touch("touchStart", [start]);
    for (let i = 1; i <= 15; i++) {
        await touch("touchMove", [{ x: start.x + i, y: start.y - 5 * i }]);
    }
    await touch("touchEnd", []);
    await expect.poll(scrolled).not.toBe(before);
    await page.waitForTimeout(300);
    expect(steps).toEqual([]);
    expect(seen.calls).toEqual([]);
});

test("lets go of the slider when the knob is turned", async ({ page }) => {
    const seen = watch(page);
    const steps = await fakeDrag(page);
    const card = await openUsbCard(page, "topping-control-small-card");
    const slider = card.locator("input");
    const move = async (level: number) => {
        const { x, y } = await pointOf(slider, level);
        await page.mouse.move(x, y);
    };
    await move(-40);
    await page.mouse.down();
    await move(-45);
    await move(-50);
    await expect.poll(() => steps.length).toBeGreaterThan(0);
    await page.waitForTimeout(500);
    const count = steps.length;
    await setUsbVolume(page, -80);
    await expect(card.locator(".level")).toHaveText("−80.0 dB");
    await move(-30);
    await page.mouse.up();
    await page.waitForTimeout(500);
    expect(steps).toHaveLength(count);
    expect(seen.calls).toEqual([]);
    await expect(card.locator(".level")).toHaveText("−80.0 dB");
});
