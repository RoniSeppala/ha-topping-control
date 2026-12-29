/**
 * Roles, names, states, focus and announcements of the cards, as the browser reports them.
 * This does not replace a test with a real screen reader.
 */

import { type Locator, type Page, expect, test } from "@playwright/test";

import { AWAKE, SOUND, fakeEditor, openCard, setStates, setVolume, watch } from "./helpers";

const CARDS = ["small", "dial", "medium", "large", "wide", "peq", "level", "buttons", "settings"];
const LARGE = "topping-control-large-card";
const PEQ = "topping-control-peq-card";
const SETTINGS_CARD = "topping-control-settings-card";
const CONTROLS = "button|textbox|slider|switch|combobox|tab|checkbox|spinbutton|link";

function options(short: string): object {
    return /^(wide|peq)$/.test(short) ? { input_level: true } : {};
}

/** The controls in the accessibility tree, as "group > role name [states]". */
async function controlsIn(part: Locator): Promise<string[]> {
    const lines = (await part.ariaSnapshot()).split("\n");
    const groups: { indent: number; name: string }[] = [];
    const found: string[] = [];
    for (const line of lines) {
        const indent = line.search(/\S/);
        while ((groups.at(-1)?.indent ?? -1) >= indent) {
            groups.pop();
        }
        const text = line.trim().replace(/^- '?/, "");
        const group = /^group "(.*?)"/.exec(text);
        if (group) {
            groups.push({ indent, name: group[1] as string });
        } else if (new RegExp(`^(${CONTROLS})\\b`).test(text)) {
            found.push([...groups.map(({ name }) => name), text].join(" > "));
        }
    }
    return found;
}

/** The same without the states and the value: the names of one group must differ. */
function namesOf(controls: string[]): string[] {
    return controls.map((control) => {
        const [, groups = "", name = ""] = /^(.* > )?\S+(?: "(.*?)")?/.exec(control) ?? [];
        return groups + name;
    });
}

function expectNames(controls: string[]): void {
    const names = namesOf(controls);
    expect(names.filter((name) => name === "" || name.endsWith("> "))).toEqual([]);
    expect(names.filter((name, i) => names.indexOf(name) !== i)).toEqual([]);
}

/** Go through a part with the Tab key. Return each stop, and whether its focus can be seen. */
async function tabThrough(page: Page, part: Locator, most = 80) {
    const stops: { name: string; visible: boolean; x: number; y: number }[] = [];
    for (let i = 0; i < most; i++) {
        await page.keyboard.press("Tab");
        const stop = await part.evaluate((element) => {
            const root = element.getRootNode() as ShadowRoot;
            const active = (element.shadowRoot ?? root).activeElement as HTMLElement | null;
            if (!active || (!element.shadowRoot && !element.contains(active))) {
                return undefined;
            }
            const outlined = (item: Element | null) => {
                const { outlineStyle, outlineWidth } = getComputedStyle(item as Element);
                return outlineStyle !== "none" && parseFloat(outlineWidth) >= 2;
            };
            const bar = active.closest(".bar");
            const { x, y } = active.getBoundingClientRect();
            return {
                name: `${active.localName}#${active.id}.${active.className} ${active.getAttribute("aria-label") ?? active.textContent?.trim()}`,
                visible: outlined(active) || (bar !== null && outlined(bar)),
                x,
                y: y + window.scrollY,
            };
        });
        if (!stop) {
            if (stops.length > 0) {
                break;
            }
            continue;
        }
        stops.push(stop);
    }
    return stops;
}

/** Collect what the live regions of the card get to say from now on. */
async function listen(card: Locator): Promise<() => Promise<string[]>> {
    await card.evaluate((element) => {
        const said: string[] = [];
        (window as unknown as { said: string[] }).said = said;
        const root = element.shadowRoot as ShadowRoot;
        new MutationObserver((changes) => {
            const regions = new Set(
                changes.map(({ target }) => {
                    const parent = target instanceof Element ? target : target.parentElement;
                    return parent?.closest("[aria-live], [role=status], [role=alert]");
                }),
            );
            for (const region of regions) {
                const words = region?.textContent?.trim().replace(/\s+/g, " ");
                const live = region?.getAttribute("aria-live") !== "off";
                if (words && live && said.at(-1) !== words) {
                    said.push(words);
                }
            }
        }).observe(root, { subtree: true, childList: true, characterData: true });
    });
    return () => card.evaluate(() => (window as unknown as { said: string[] }).said);
}

for (const short of CARDS) {
    test(`names every control: ${short}`, async ({ page }) => {
        await fakeEditor(page);
        const seen = watch(page);
        const card = await openCard(page, `topping-control-${short}-card`, options(short));
        if (short === "settings") {
            for (const tab of ["input", "output", "display", "advanced"]) {
                await card.locator(`#tab-${tab}`).click();
                expectNames(await controlsIn(card));
            }
        } else {
            const controls = await controlsIn(card);
            expect(controls.length > 0).toBe(short !== "level");
            expectNames(controls);
        }
        expect(seen).toEqual({ errors: [], calls: [] });
    });

    test(`shows where the focus is, in the order of the card: ${short}`, async ({
        page,
        browserName,
    }) => {
        test.skip(browserName === "webkit", "Safari leaves out buttons, unless the user changes a setting");
        test.skip(short === "level", "It has no control");
        await fakeEditor(page);
        const seen = watch(page);
        const card = await openCard(page, `topping-control-${short}-card`, options(short));
        const stops = await tabThrough(page, card);
        expect(stops.filter(({ visible }) => !visible)).toEqual([]);
        const count = await card.evaluate(
            (element) =>
                [
                    ...(element.shadowRoot as ShadowRoot).querySelectorAll<HTMLButtonElement>(
                        "button, input, select, textarea, [tabindex='0']",
                    ),
                ].filter((item) => !item.disabled && item.tabIndex >= 0 && item.checkVisibility()).length,
        );
        expect(stops).toHaveLength(count);
        if (short !== "wide") {
            // One column: the next stop is never far above the last one.
            const jumps = stops.filter(({ y }, i) => i > 0 && y < (stops[i - 1]?.y ?? 0) - 60);
            expect(jumps).toEqual([]);
        }
        // Moving the focus changes nothing.
        expect(seen).toEqual({ errors: [], calls: [] });
    });
}

test("names every control of the editor window, and keeps the focus there", async ({
    page,
    browserName,
}) => {
    const fake = await fakeEditor(page);
    const card = await openCard(page, LARGE);
    const opener = card.locator(".open-editor");
    await opener.focus();
    await page.keyboard.press("Enter");
    const dialog = card.getByRole("dialog", { name: "Edit filters" });
    await expect(dialog).toBeVisible();
    expectNames(await controlsIn(dialog));
    if (browserName !== "webkit") {
        for (let i = 0; i < 40; i++) {
            await page.keyboard.press("Tab");
            // Between the last and the first control, a browser can go to its own buttons.
            const outside = await card.evaluate((element) => {
                const active = element.shadowRoot?.activeElement;
                const page = document.activeElement;
                return active
                    ? active.closest("dialog") === null
                    : page !== document.body && page?.contains(element) === false;
            });
            expect(outside).toBe(false);
        }
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(opener).toBeFocused();
    // The button of the window gives the focus back as well.
    await page.keyboard.press("Enter");
    await dialog.getByRole("button", { name: "Close" }).focus();
    await page.keyboard.press("Enter");
    await expect(opener).toBeFocused();
    expect(fake.calls).toEqual([]);
});

test("shows the editor again if it is opened just after it was closed", async ({ page }) => {
    await fakeEditor(page);
    const card = await openCard(page, LARGE);
    await card.locator(".open-editor").click();
    const dialog = card.getByRole("dialog", { name: "Edit filters" });
    const close = dialog.getByRole("button", { name: "Close" });
    await expect(close).toBeVisible();
    // The browser reports the end of the first window when the second one is open.
    await card.evaluate(async (element) => {
        const window = element.shadowRoot?.querySelector("dialog");
        const reported = new Promise((resolve) =>
            window?.addEventListener("close", resolve, { once: true }),
        );
        window?.close();
        element.shadowRoot?.querySelector<HTMLElement>(".open-editor")?.click();
        await reported;
    });
    await expect(dialog).toBeVisible();
    await expect(close).toBeVisible();
    await close.click();
    await expect(dialog).toHaveCount(0);
});

test("tells the states of the controls", async ({ page }) => {
    const card = await openCard(page, LARGE);
    await expect(card.getByRole("button", { name: "Mute", exact: true })).toHaveAttribute(
        "aria-pressed",
        "false",
    );
    await expect(card.getByRole("button", { name: "USB", pressed: true })).toBeVisible();
    await setStates(page, {
        "switch.mute_control": ["on"],
        "binary_sensor.mute": ["on"],
        "number.volume_control": ["unavailable"],
        "select.output_control": ["HPA SE", { options: ["HPA SE", "HPA BAL"], pending: true }],
        "select.filter_control": ["unavailable"],
    });
    await expect(card.getByRole("button", { name: "Mute", exact: true, pressed: true })).toBeVisible();
    await expect(card.getByRole("button", { name: "Increase volume" })).toBeDisabled();
    await expect(card.getByRole("combobox", { name: "PCM filter" })).toBeDisabled();
    const output = card.getByRole("button", { name: "HPA SE", pressed: true });
    await expect(output).toHaveAccessibleDescription("Waiting for confirmation");
});

test("tells that a volume is not confirmed yet", async ({ page }) => {
    const [level, attributes] = AWAKE["number.volume_control"] as [string, object];
    for (const type of ["small", "large"]) {
        const card = await openCard(page, `topping-control-${type}-card`);
        await setStates(page, { "number.volume_control": [level, { ...attributes, pending: true }] });
        await expect(card.getByRole("slider", { name: "Volume" })).toHaveAccessibleDescription(
            "Waiting for confirmation",
        );
    }
});

for (const type of ["small", "dial"]) {
    test(`announces the volume once it has settled: ${type}`, async ({ page }) => {
        const card = await openCard(page, `topping-control-${type}-card`);
        const said = await listen(card);
        for (const level of ["-39.5", "-39", "-38.5", "-38"]) {
            await setVolume(page, level);
        }
        await expect.poll(said, { timeout: 5000 }).toEqual(["−38.0 dB"]);
        await setStates(page, { "switch.mute_control": ["on"], "binary_sensor.mute": ["on"] });
        await expect.poll(async () => (await said()).at(-1)).toContain("Muted");
    });
}

test("announces refusals and reasons in the PEQ card", async ({ page }) => {
    const fake = await fakeEditor(page);
    const card = await openCard(page, PEQ);
    const said = await listen(card);
    const gain = card.locator(".gain .exact");
    await gain.fill("99");
    await gain.press("Enter");
    await expect(gain).toHaveAccessibleDescription(/12\.0/);
    await expect(gain).toHaveAttribute("aria-invalid", "true");
    await gain.press("Escape");
    await expect(gain).toHaveAccessibleDescription("");
    fake.refuse = true;
    await gain.fill("-1");
    await gain.press("Enter");
    await expect.poll(said).toContain("Invented refusal");
    // While a name is typed, somebody else renames the profile.
    await card.locator(".profile-rename").click();
    const [boost, attributes] = SOUND["sensor.peq_boost"] as [string, object];
    await setStates(page, { "sensor.peq_boost": [boost, { ...attributes, names: { EQ2: "Other" } }] });
    const reason = card.locator(".profile-reason");
    await expect(reason).toBeVisible();
    const words = ((await reason.textContent()) ?? "").trim().replace(/\s+/g, " ");
    expect(await said()).toContain(words);
});

test("names every control of the PEQ forms", async ({ page }) => {
    const fake = await fakeEditor(page);
    const card = await openCard(page, PEQ);
    for (const kind of ["new", "load", "rename"]) {
        await card.locator(`.profile-${kind}`).click();
        expectNames(await controlsIn(card));
        await card.locator(".profile-close").focus();
        await page.keyboard.press("Enter");
        await expect(card.locator(`.profile-${kind}`)).toBeFocused();
    }
    expect(fake.calls).toEqual([]);
});

test("changes everything with the keyboard, but only what the user confirms", async ({ page }) => {
    const seen = watch(page);
    const card = await openCard(page, LARGE);
    const slider = card.getByRole("slider", { name: "Volume" });
    await slider.focus();
    await page.keyboard.down("ArrowDown");
    await page.keyboard.down("ArrowDown");
    await expect(slider).toHaveAttribute("aria-valuetext", "−41.0\u00a0dB");
    expect(seen.calls).toEqual([]);
    // Leaving the dial with the key held drops the level.
    await page.keyboard.press("Tab");
    await page.keyboard.up("ArrowDown");
    await page.waitForTimeout(300);
    expect(seen.calls).toEqual([]);
    await expect(slider).toHaveAttribute("aria-valuetext", "−40.0\u00a0dB");
    await slider.focus();
    await page.keyboard.press("ArrowDown");
    await expect.poll(() => seen.calls.length).toBe(1);
    expect(seen.calls[0]?.service_data).toMatchObject({ value: -40.5 });
});

test("announces the refusal of a setting", async ({ page }) => {
    // The paused integration would answer nothing useful.
    await page.routeWebSocket(/\/api\/websocket/, (socket) => {
        const server = socket.connectToServer();
        socket.onMessage((data) => {
            const messages = [JSON.parse(String(data))].flat();
            const others = messages.filter(({ id, type, service }) => {
                const isChange = type === "call_service" && service === "select_option";
                if (isChange) {
                    const error = { code: "home_assistant_error", message: "Invented refusal" };
                    socket.send(JSON.stringify({ id, type: "result", success: false, error }));
                }
                return !isChange;
            });
            if (others.length > 0) {
                server.send(JSON.stringify(others.length === 1 ? others[0] : others));
            }
        });
    });
    const card = await openCard(page, SETTINGS_CARD);
    await expect(card.getByRole("tab", { selected: true })).toHaveCount(1);
    await expect(card.getByRole("tabpanel")).toHaveAccessibleName("Input");
    await card.locator("#tab-output").click();
    const said = await listen(card);
    await card.locator("#polarityControl").selectOption("inverted");
    await expect.poll(async () => (await said()).join("\n")).toContain(": Invented refusal");
});

test("keeps the region of the notice on the page while it is empty", async ({ page }) => {
    const card = await openCard(page, "topping-control-small-card");
    const notice = card.locator(".notice");
    await expect(notice).toHaveText("");
    // Browsers do not report a region that appears together with its text as a change.
    await expect(notice).not.toHaveCSS("display", "none");
    const heights = await card.locator(".content").evaluate((content) => {
        const lists = content.querySelector(".routes") as HTMLElement;
        return content.getBoundingClientRect().bottom - lists.getBoundingClientRect().bottom;
    });
    // It takes no room: below the lists is only the edge of the card.
    expect(Math.round(heights)).toBe(16);
});
