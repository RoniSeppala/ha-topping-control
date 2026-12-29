// @vitest-environment happy-dom
/** The volume that follows a slider or dial while it is dragged, over USB. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import "../src/topping-control-card";
import type { BaseCard } from "../src/base-card";
import type { HomeAssistant } from "../src/types";
import { followTarget, readVolume } from "../src/volume";
import {
    type Changes,
    DEVICE,
    type Deferred,
    type FakeHass,
    createFullHass,
    drag,
    entityId,
    find,
    fire,
    mount,
    sentLevels,
    textOf,
    update,
} from "./helpers";

const VOLUME = "number.volume_control";

function volume(state: number, attributes: object = {}): Changes {
    return { [VOLUME]: { state: String(state), attributes } };
}

/** A device at -60 dB that is connected over USB, with a maximum of -20 dB. */
function createUsbHass(attributes: object = {}): FakeHass {
    return createFullHass(volume(-60, { follows_drag: true, ...attributes }));
}

/** The steps that the card asked for, as pairs of levels. */
function steps(hass: FakeHass): unknown[] {
    return hass.callWS.mock.calls.map(([message]) => {
        const { type, entity_id, from, to, ...others } = message;
        expect([type, entity_id, others]).toEqual([
            "topping_control/move_volume",
            entityId(VOLUME),
            {},
        ]);
        return [from, to];
    });
}

/** Steps that stay open until the test settles them. */
function holdSteps(hass: FakeHass): Deferred[] {
    const held: Deferred[] = [];
    hass.callWS.mockImplementation(() => {
        const call = {} as Deferred;
        call.promise = new Promise<void>((resolve, reject) => {
            call.resolve = resolve;
            call.reject = reject;
        });
        held.push(call);
        return call.promise;
    });
    return held;
}

/** Let the pause between two steps pass. */
async function pass(card: BaseCard, time = 100): Promise<void> {
    await vi.advanceTimersByTimeAsync(time);
    await card.updateComplete;
}

async function press(card: BaseCard): Promise<void> {
    await fire(card, "input", "pointerdown");
}

/** Let go. Browsers leave out the change event if the slider is back where it started. */
async function release(card: BaseCard, moved = true): Promise<void> {
    window.dispatchEvent(new Event("pointerup"));
    if (!moved) {
        await card.updateComplete;
        return;
    }
    await fire(card, "input", "change");
}

/** Hold the slider and move it, first by one step as a tap also does. */
async function hold(card: BaseCard, level: number): Promise<void> {
    await press(card);
    await drag(card, -60.5);
    await drag(card, level);
}

beforeEach(() => {
    vi.useFakeTimers();
});

afterEach(() => {
    document.body.replaceChildren();
    vi.useRealTimers();
});

describe("the next step", () => {
    const range = (level: number, attributes: object = {}) =>
        readVolume({
            entity_id: "number.a",
            state: String(level),
            attributes: { min: -99, max: -20, step: 0.5, effective_maximum_db: -20, ...attributes },
        })!;

    it.each([
        ["down at once", -60, -90, -90],
        ["up by one decibel", -60, -30, -59],
        ["up by less", -60, -59.5, -59.5],
        ["nowhere", -60, -60, undefined],
        ["not above the maximum", -20, -10, undefined],
        ["only to the maximum", -20.5, 0, -20],
        ["down to the maximum", -15, -10, undefined],
        ["not below the minimum", -98.5, -120, -99],
        ["not up to a level between two steps", -60, -59.8, undefined],
    ])("goes %s", (_name, from, to, expected) => {
        expect(followTarget(range(from), from, to)).toBe(expected);
    });

    it("keeps to steps of one decibel", () => {
        expect(followTarget(range(-60, { step: 1 }), -60, -30)).toBe(-59);
    });
});

describe("the slider", () => {
    it.each(["small", "medium"])("moves the volume of the %s card", async (name) => {
        const hass = createUsbHass();
        const card = await mount(hass, { device_id: DEVICE }, `topping-control-${name}-card`);
        await hold(card, -65);
        expect(steps(hass)).toEqual([[-60, -65]]);
        await update(card, volume(-65));
        // Not before the pause is over, and then only the latest level.
        await drag(card, -66);
        await drag(card, -70);
        expect(steps(hass)).toHaveLength(1);
        await pass(card);
        expect(steps(hass)).toEqual([[-60, -65], [-65, -70]]);
        expect(textOf(card, ".level")).toBe("−70.0 dB");
        await update(card, volume(-70));
        await pass(card);
        await release(card);
        await pass(card, 1000);
        // It is there already.
        expect(steps(hass)).toHaveLength(2);
        expect(sentLevels(hass)).toEqual([]);
    });

    it("gets louder in small steps, and by the rest on release", async () => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await hold(card, -50);
        await pass(card);
        await pass(card);
        expect(steps(hass)).toEqual([[-60, -59], [-59, -58], [-58, -57]]);
        await release(card);
        await pass(card, 1000);
        expect(steps(hass)).toHaveLength(3);
        expect(sentLevels(hass)).toEqual([-50]);
    });

    it("never asks for more than the maximum", async () => {
        const hass = createUsbHass({ max: -20, effective_maximum_db: -58.5 });
        const card = await mount(hass);
        await hold(card, -10);
        await pass(card, 1000);
        await release(card);
        expect(steps(hass)).toEqual([[-60, -59], [-59, -58.5]]);
        expect(sentLevels(hass)).toEqual([]);
    });

    it("sends one step at a time", async () => {
        const hass = createUsbHass();
        const held = holdSteps(hass);
        const card = await mount(hass);
        await hold(card, -65);
        await drag(card, -70);
        await pass(card, 1000);
        expect(steps(hass)).toEqual([[-60, -65]]);
        held[0]?.resolve();
        await pass(card, 0);
        expect(steps(hass)).toEqual([[-60, -65], [-65, -70]]);
    });

    it("sends a tap once, on release", async () => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await press(card);
        await drag(card, -30);
        await pass(card, 1000);
        expect(steps(hass)).toEqual([]);
        await release(card);
        expect(steps(hass)).toEqual([]);
        expect(sentLevels(hass)).toEqual([-30]);
    });

    it("sends nothing more after the browser took the pointer", async () => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await hold(card, -65);
        await fire(card, "input", "pointercancel");
        await drag(card, -80);
        await release(card);
        await pass(card, 1000);
        expect(steps(hass)).toEqual([[-60, -65]]);
        expect(sentLevels(hass)).toEqual([]);
    });

    it.each([
        ["Bluetooth", { follows_drag: false }],
        ["an older integration", { follows_drag: undefined }],
        ["no maximum", { effective_maximum_db: null }],
    ])("waits for the release with %s", async (_name, attributes) => {
        const hass = createUsbHass(attributes);
        const card = await mount(hass);
        await hold(card, -70);
        await pass(card, 1000);
        await release(card);
        expect(steps(hass)).toEqual([]);
        expect(sentLevels(hass)).toEqual([-70]);
    });

    it("waits for the release with the keyboard and with assistive technology", async () => {
        const hass = createUsbHass();
        const card = await mount(hass);
        find(card, "input").dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft" }));
        await drag(card, -60.5);
        await drag(card, -61);
        await fire(card, "input", "change");
        find(card, "input").dispatchEvent(new KeyboardEvent("keyup", { key: "ArrowLeft" }));
        await pass(card, 1000);
        await update(card, volume(-61));
        await drag(card, -62);
        await drag(card, -63);
        await fire(card, "input", "change");
        expect(steps(hass)).toEqual([]);
        expect(sentLevels(hass)).toEqual([-61, -63]);
    });

    it("does not start while an earlier change is on its way", async () => {
        const hass = createUsbHass();
        hass.callService.mockImplementation(() => new Promise(() => undefined));
        const card = await mount(hass);
        await drag(card, -62);
        await fire(card, "input", "change");
        await hold(card, -70);
        await pass(card, 1000);
        await release(card);
        expect(steps(hass)).toEqual([]);
        expect(sentLevels(hass)).toEqual([-62, -70]);
    });
});

describe("a drag back to the start", () => {
    it("returns there", async () => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await hold(card, -60.5);
        await update(card, volume(-60.5));
        await drag(card, -60);
        await release(card, false);
        // The pause was not over, so the release sends it.
        expect(steps(hass)).toEqual([[-60, -60.5]]);
        expect(sentLevels(hass)).toEqual([-60]);
    });

    it.each([
        ["after getting louder", -50, [-60, -59]],
        ["after getting quieter", -80, [-60, -80]],
    ])("returns there while a step is on its way, %s", async (_name, level, step) => {
        const hass = createUsbHass();
        const held = holdSteps(hass);
        const card = await mount(hass);
        await hold(card, level);
        await drag(card, -60);
        await release(card, false);
        held[0]?.resolve();
        await update(card, volume(step[1]!));
        await pass(card, 1000);
        expect(steps(hass)).toEqual([step]);
        expect(sentLevels(hass)).toEqual([-60]);
        // The card follows the device again.
        await update(card, volume(-60));
        await update(card, volume(-75));
        expect(textOf(card, ".level")).toBe("−75.0 dB");
    });
});

describe("letting go", () => {
    it.each([
        ["the knob is turned", volume(-75)],
        ["the output changes", { "select.output_control": { state: "LO SE" } }],
        ["it is connected over Bluetooth", volume(-65, { follows_drag: false })],
        ["the maximum drops", volume(-65, { max: -62, effective_maximum_db: -62 })],
    ])("happens if %s", async (_name, change) => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await hold(card, -65);
        await update(card, change);
        await drag(card, -50);
        await pass(card, 1000);
        await release(card);
        await pass(card, 1000);
        expect(steps(hass)).toEqual([[-60, -65]]);
        expect(sentLevels(hass)).toEqual([]);
    });

    it("happens if the integration refuses a step", async () => {
        const hass = createUsbHass();
        const held = holdSteps(hass);
        const card = await mount(hass);
        await hold(card, -65);
        held[0]?.reject(new Error("The device was changed"));
        await pass(card);
        expect(textOf(card, ".level")).toBe("−60.0 dB");
        await drag(card, -70);
        await pass(card, 1000);
        await release(card);
        expect(steps(hass)).toHaveLength(1);
        expect(sentLevels(hass)).toEqual([]);
    });

    it.each([
        "the connection is lost",
        "the card is removed",
        // For example because it was muted.
        "the volume becomes unavailable",
    ])("happens if %s", async (name) => {
        const hass = createUsbHass();
        const card = await mount(hass);
        await hold(card, -65);
        if (name === "the card is removed") {
            card.remove();
        } else if (name === "the volume becomes unavailable") {
            await update(card, { [VOLUME]: { state: "unavailable" } });
        } else {
            card.hass = { ...(card.hass as HomeAssistant), connected: false };
        }
        await pass(card, 1000);
        window.dispatchEvent(new Event("pointerup"));
        await pass(card, 1000);
        expect(steps(hass)).toHaveLength(1);
        expect(sentLevels(hass)).toEqual([]);
    });
});

describe("the release while a step is on its way", () => {
    async function releaseDuringStep(level = -70) {
        const hass = createUsbHass();
        const held = holdSteps(hass);
        const card = await mount(hass);
        await hold(card, -65);
        await drag(card, level);
        await release(card);
        await pass(card);
        expect(sentLevels(hass)).toEqual([]);
        // The card shows where it goes.
        expect(textOf(card, ".level")).toBe(`−${-level}.0 dB`);
        return { hass, card, step: held[0]! };
    }

    it("sends the last level after it", async () => {
        const { hass, card, step } = await releaseDuringStep();
        await update(card, volume(-65));
        expect(textOf(card, ".level")).toBe("−70.0 dB");
        step.resolve();
        await pass(card, 1000);
        expect(steps(hass)).toHaveLength(1);
        expect(sentLevels(hass)).toEqual([-70]);
    });

    it("sends nothing if the step was the last level", async () => {
        const { hass, card, step } = await releaseDuringStep(-65);
        step.resolve();
        await update(card, volume(-65));
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([]);
        expect(textOf(card, ".level")).toBe("−65.0 dB");
    });

    it("sends nothing if the step is refused", async () => {
        const { hass, card, step } = await releaseDuringStep();
        step.reject(new Error("The device was changed"));
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([]);
        expect(textOf(card, ".level")).toBe("−60.0 dB");
    });

    it.each([
        ["the knob is turned", volume(-80)],
        ["the output changes", { "select.output_control": { state: "LO SE" } }],
        ["the volume becomes unavailable", { [VOLUME]: { state: "unavailable" } }],
    ])("sends nothing if %s", async (_name, change) => {
        const { hass, card, step } = await releaseDuringStep();
        await update(card, change);
        step.resolve();
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([]);
    });

    it("keeps to a maximum that has dropped meanwhile", async () => {
        const { hass, card, step } = await releaseDuringStep(-50);
        await update(card, volume(-65, { max: -55, effective_maximum_db: -55 }));
        step.resolve();
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([-55]);
    });

    it("sends nothing after the card was removed", async () => {
        const { hass, card, step } = await releaseDuringStep();
        card.remove();
        step.resolve();
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([]);
    });
});

describe("the dial", () => {
    /** Straight to the right of the middle is 0 degrees. The arc starts at 135. */
    function at(level: number): PointerEventInit {
        const angle = ((135 + ((level + 99) / 79) * 270) * Math.PI) / 180;
        return { clientX: 100 + 80 * Math.cos(angle), clientY: 100 + 80 * Math.sin(angle) };
    }

    function point(target: EventTarget, type: string, level: number): void {
        target.dispatchEvent(
            new PointerEvent(type, { pointerId: 1, buttons: 1, bubbles: true, ...at(level) }),
        );
    }

    async function openDial(hass: FakeHass, name: string): Promise<BaseCard> {
        const card = await mount(hass, { device_id: DEVICE }, `topping-control-${name}-card`);
        find(card, ".dial svg").getBoundingClientRect = () => new DOMRect(0, 0, 200, 200);
        return card;
    }

    it.each(["dial", "large", "wide"])("moves the volume of the %s card", async (name) => {
        const hass = createUsbHass();
        const card = await openDial(hass, name);
        point(find(card, ".grip"), "pointerdown", -60);
        expect(steps(hass)).toEqual([]);
        point(window, "pointermove", -65);
        expect(steps(hass)).toEqual([[-60, -65]]);
        await update(card, volume(-65));
        point(window, "pointermove", -62);
        await pass(card);
        await pass(card);
        expect(steps(hass)).toEqual([[-60, -65], [-65, -64], [-64, -63]]);
        await pass(card, 0);
        point(window, "pointerup", -62);
        await pass(card, 1000);
        expect(sentLevels(hass)).toEqual([-62]);
    });

    it("lets go if the knob is turned", async () => {
        const hass = createUsbHass();
        const card = await openDial(hass, "dial");
        point(find(card, ".grip"), "pointerdown", -60);
        point(window, "pointermove", -65);
        await update(card, volume(-80));
        await pass(card);
        point(window, "pointermove", -64);
        point(window, "pointerup", -64);
        await pass(card, 1000);
        expect(steps(hass)).toHaveLength(1);
        expect(sentLevels(hass)).toEqual([]);
        expect(textOf(card, ".level")).toBe("−80.0 dB");
    });

    it("waits for the release with the keys", async () => {
        const hass = createUsbHass();
        const card = await openDial(hass, "dial");
        const key = (type: string) =>
            find(card, ".slider").dispatchEvent(
                new KeyboardEvent(type, { key: "ArrowUp", bubbles: true }),
            );
        key("keydown");
        await pass(card, 1000);
        expect(steps(hass)).toEqual([]);
        key("keyup");
        expect(steps(hass)).toEqual([]);
        expect(sentLevels(hass)).toEqual([-59.5]);
    });
});
