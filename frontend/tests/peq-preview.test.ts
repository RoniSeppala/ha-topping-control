// @vitest-environment happy-dom
/** The preview of the PEQ in the editor: what is heard, but not stored. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import "../src/topping-control-card";
import type { BaseCard } from "../src/base-card";
import {
    type Changes,
    DEVICE,
    type FakeHass,
    createFullHass,
    entityId,
    find,
    has,
    mount,
    settle,
    textOf,
    update,
} from "./helpers";

const PEQ = "topping-control-peq-card";
const LARGE = "topping-control-large-card";
const WIDE = "topping-control-wide-card";
const SENSOR = "sensor.peq_boost";
const LIMITS = {
    gain: { min: -12, max: 12, step: 0.1 },
    frequency: { min: 20, max: 20000, step: 1 },
    q: { min: 0.1, max: 15, step: 0.01 },
    types: ["peaking", "low_pass", "high_pass", "low_shelf", "high_shelf"],
    maximum_boost: 6,
};
const TOKEN = "an invented token";

function channel(gain: number): object {
    return {
        preamp: { enabled: true, gain: 0 },
        filters: Array.from({ length: 10 }, (_, i) => ({
            enabled: i === 0,
            type: "peaking",
            gain: i === 0 ? gain : 0,
            frequency: 1000,
            q: 1,
        })),
    };
}

function slot(preview: unknown = "off", gain = 3): Changes {
    const side = channel(gain);
    const attributes = {
        ...{ slot: "EQ2", left: side, right: side, channels: "separate", limits: LIMITS },
        ...(preview !== "missing" && { preview }),
    };
    return { [SENSOR]: { state: "0", attributes } };
}

interface Sent {
    message: Record<string, unknown>;
    answer(result?: unknown): void;
    refuse(error: object): void;
}

/** Home Assistant, as far as a preview needs it. Nothing is answered by itself. */
function connect(hass: FakeHass) {
    const stop = vi.fn(() => Promise.resolve());
    const subscriptions: {
        message: object;
        options: object | undefined;
        send(event: unknown): void;
        accept(): void;
        refuse(error: object): void;
    }[] = [];
    const ready = new Set<() => void>();
    hass.connection = {
        subscribeMessage: (send, message, options) =>
            new Promise((resolve, reject) =>
                subscriptions.push({ message, options, send, accept: () => resolve(stop), refuse: reject }),
            ),
        addEventListener: (_type, listener) => void ready.add(listener),
        removeEventListener: (_type, listener) => void ready.delete(listener),
    };
    const sent: Sent[] = [];
    hass.callWS.mockImplementation(
        (message: Record<string, unknown>) =>
            new Promise((answer, refuse) => sent.push({ message, answer, refuse })),
    );
    return { stop, subscriptions, sent, ready };
}

async function open(type = PEQ, changes: Changes = slot()) {
    const hass = createFullHass(changes);
    const line = connect(hass);
    const card = await mount(hass, { device_id: DEVICE }, type);
    if (type !== PEQ) {
        find(card, ".open-editor").click();
        await settle(card);
    }
    return { hass, card, ...line };
}

async function play(type = PEQ) {
    const all = await open(type);
    await click(all.card, ".preview-toggle");
    all.subscriptions[0]?.accept();
    all.subscriptions[0]?.send({ type: "playing", token: TOKEN, left: channel(3), right: channel(3) });
    await settle(all.card);
    return all;
}

async function click(card: BaseCard, selector: string): Promise<void> {
    find(card, selector).click();
    await settle(card);
}

async function enter(card: BaseCard, field: string, value: string): Promise<void> {
    const input = find<HTMLInputElement>(card, `.${field} .exact`);
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await settle(card);
}

const gain = (card: BaseCard) => find<HTMLInputElement>(card, ".gain .exact").value;
const command = (type: string, more: object) => ({
    type: `topping_control/${type}`,
    entity_id: entityId(SENSOR),
    token: TOKEN,
    ...more,
});

beforeEach(() => {
    vi.spyOn(document, "hasFocus").mockReturnValue(true);
});

afterEach(() => {
    document.body.replaceChildren();
    vi.useRealTimers();
    vi.restoreAllMocks();
});

describe.each([PEQ, LARGE, WIDE])("the preview of %s", (type) => {
    it("starts, changes what is heard, and stores it", async () => {
        const { card, hass, subscriptions, sent, stop } = await open(type);
        expect(textOf(card, ".preview .subtitle")).toContain("muted for a moment");
        expect(has(card, ".preview-save")).toBe(false);
        await click(card, ".preview-toggle");
        expect(subscriptions.map(({ message, options }) => [message, options])).toEqual([
            [{ type: "topping_control/preview_peq", entity_id: entityId(SENSOR) }, { resubscribe: false }],
        ]);
        expect(textOf(card, ".editor-status")).toContain("is starting");
        expect(find<HTMLInputElement>(card, ".gain .exact").disabled).toBe(true);
        subscriptions[0]?.accept();
        subscriptions[0]?.send({ type: "playing", token: TOKEN, left: channel(3), right: channel(3) });
        await settle(card);
        expect(textOf(card, ".preview-state")).toContain("not stored");
        expect(textOf(card, ".editor-status")).toBe("");
        // The sensor says it too, which is no surprise for this card.
        await update(card, slot("own"));
        expect(find<HTMLInputElement>(card, ".gain .exact").disabled).toBe(false);

        await enter(card, "gain", "-2");
        expect(hass.callService).not.toHaveBeenCalled();
        expect(sent.map(({ message }) => message)).toEqual([
            command("change_peq_preview", { channel: "left", filter: 1, gain: -2 }),
        ]);
        expect(gain(card)).toBe("−2.0");
        // Neither button may overtake it.
        await click(card, ".preview-save");
        expect(sent).toHaveLength(1);
        sent[0]?.answer({ left: channel(-2), right: channel(3) });
        await settle(card);
        expect(gain(card)).toBe("−2.0");

        await click(card, ".preview-save");
        expect(sent[1]?.message).toEqual(command("peq_preview", { action: "save" }));
        subscriptions[0]?.send({ type: "ended", reason: "saved" });
        await settle(card);
        expect(textOf(card, ".editor-status")).toContain("is ending");
        sent[1]?.answer();
        await update(card, slot("off", -2));
        await settle(card);
        expect(textOf(card, ".editor-status")).toBe("The changes were saved in the profile.");
        expect(has(card, ".preview-save")).toBe(false);
        expect(gain(card)).toBe("−2.0");
        expect(stop).toHaveBeenCalledTimes(1);
        expect(hass.callService).not.toHaveBeenCalled();
    });

    it("cancels, and shows the stored filters again", async () => {
        const { card, sent, hass } = await play(type);
        await enter(card, "gain", "-2");
        sent[0]?.answer({ left: channel(-2), right: channel(3) });
        await settle(card);
        await click(card, ".preview-toggle");
        expect(sent[1]?.message).toEqual(command("peq_preview", { action: "cancel" }));
        sent[1]?.answer();
        await settle(card);
        expect(gain(card)).toBe("3.0");
        // The next change is stored again.
        await enter(card, "gain", "1");
        expect(hass.callService.mock.calls[0]?.slice(0, 2)).toEqual(["topping_control", "set_peq_filter"]);
    });
});

describe("the preview", () => {
    it.each([["missing"], [null], ["unknown"]])("is not offered if the sensor says %s", async (preview) => {
        const { card } = await open(PEQ, slot(preview));
        expect(has(card, ".preview")).toBe(false);
        expect(textOf(card, ".editor-status")).toBe("");
        expect(find<HTMLInputElement>(card, ".gain .exact").disabled).toBe(false);
    });

    it("tells that the stored profile has changed, also after the end", async () => {
        const { card, sent, subscriptions } = await play(PEQ);
        await enter(card, "gain", "-2");
        subscriptions[0]?.send({ type: "ended", reason: "failed" });
        await settle(card);
        const message = "The preview ended while it was being changed, and the stored profile has changed too.";
        sent[0]?.refuse({ code: "home_assistant_error", message });
        await settle(card);
        expect(textOf(card, ".editor-status")).toBe(message);
        expect(has(card, ".preview-save")).toBe(false);
    });

    it("is not offered while the PEQ is off", async () => {
        const { card } = await open(PEQ, { ...slot(), "switch.peq_control": { state: "off" } });
        expect(has(card, ".preview")).toBe(false);
    });

    it.each([
        ["other", "Another program"],
        ["own", "still playing"],
    ])("allows no change during one that is not of this card: %s", async (preview, words) => {
        const { card } = await open(PEQ, slot(preview));
        expect(textOf(card, ".editor-status")).toContain(words);
        expect(has(card, ".preview")).toBe(false);
        for (const selector of [".gain .exact", ".filter-switch", ".profile-new", ".profile-rename"]) {
            expect(find<HTMLInputElement>(card, selector).disabled).toBe(true);
        }
        expect(find<HTMLButtonElement>(card, ".profile-export").disabled).toBe(false);
        await update(card, slot("off"));
        expect(find<HTMLInputElement>(card, ".gain .exact").disabled).toBe(false);
    });

    it("leaves the profiles alone while it plays", async () => {
        const { card } = await play();
        expect(find<HTMLButtonElement>(card, ".profile-new").disabled).toBe(true);
    });

    it("says why it did not start", async () => {
        const { card, subscriptions } = await open();
        await click(card, ".preview-toggle");
        subscriptions[0]?.refuse({ message: "The device stays muted: a reason" });
        await settle(card);
        expect(textOf(card, ".editor-status")).toBe("The device stays muted: a reason");
        expect(textOf(card, ".preview-toggle")).toBe("Preview changes");
    });

    it("sends nothing above the limit", async () => {
        const { card, sent } = await play();
        await enter(card, "gain", "7");
        expect(sent).toHaveLength(0);
        expect(textOf(card, ".editor-status")).toContain("not sent");
        expect(has(card, ".preview-save")).toBe(true);
    });

    it.each([
        ["standby", "The preview has ended"],
        ["expired", "The preview has ended"],
        ["connection", "The connection was lost"],
        ["check", "the stored profile may have changed too"],
    ])("says that it has ended: %s", async (reason, words) => {
        const { card, subscriptions, stop } = await play();
        subscriptions[0]?.send({ type: "ended", reason });
        await settle(card);
        expect(textOf(card, ".editor-status")).toContain(words);
        expect(has(card, ".preview-save")).toBe(false);
        expect(stop).toHaveBeenCalledTimes(1);
    });

    it.each([".preview-toggle", ".preview-save"])(
        "keeps the warning about the stored profile after %s",
        async (button) => {
            const { card, sent, subscriptions } = await play();
            await click(card, button);
            subscriptions[0]?.send({ type: "ended", reason: "check" });
            await settle(card);
            sent[0]?.refuse({ message: "The preview has ended" });
            await settle(card);
            expect(textOf(card, ".editor-status")).toContain("may have changed too");
        },
    );

    it("keeps the warning about the stored profile after a change that was refused", async () => {
        const { card, sent, subscriptions } = await play(PEQ);
        await enter(card, "gain", "-2");
        subscriptions[0]?.send({ type: "ended", reason: "check" });
        await settle(card);
        sent[0]?.refuse({ message: "The preview has ended" });
        await settle(card);
        expect(textOf(card, ".editor-status")).toContain("may have changed too");
    });

    it("ends if the page has lost its connection", async () => {
        const { card, ready } = await play();
        expect(ready.size).toBe(1);
        [...ready].forEach((tell) => tell());
        await settle(card);
        expect(textOf(card, ".editor-status")).toContain("The connection was lost");
        expect(ready.size).toBe(0);
    });

    it("goes on if saving was refused, and ends if it failed afterwards", async () => {
        const { card, sent, subscriptions } = await play();
        await click(card, ".preview-save");
        sent[0]?.refuse({ message: "Not now" });
        await settle(card);
        expect(textOf(card, ".editor-status")).toBe("Not now");
        expect(has(card, ".preview-state")).toBe(true);
        await click(card, ".preview-save");
        subscriptions[0]?.send({ type: "ended", reason: "saved" });
        sent[1]?.refuse({ message: "The profile has changed" });
        await settle(card);
        expect(textOf(card, ".editor-status")).toBe("The profile has changed");
        expect(has(card, ".preview-state")).toBe(false);
    });

    it("gives a sign while it plays, and none afterwards", async () => {
        vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
        const { card, sent, subscriptions } = await play();
        vi.advanceTimersByTime(25_000);
        expect(sent.map(({ message }) => message)).toEqual([
            command("peq_preview", { action: "keep" }),
            command("peq_preview", { action: "keep" }),
        ]);
        // A failed sign is no error of its own.
        sent[0]?.refuse({ message: "Lost" });
        subscriptions[0]?.send({ type: "ended", reason: "device" });
        await settle(card);
        vi.advanceTimersByTime(60_000);
        expect(sent).toHaveLength(2);
    });

    it.each([PEQ, LARGE])("ends when %s is taken away", async (type) => {
        const { card, stop, ready } = await play(type);
        card.remove();
        await settle(card);
        expect(stop).toHaveBeenCalledTimes(1);
        expect(ready.size).toBe(0);
    });

    it("ends when the window of the editor is closed", async () => {
        const { card, stop } = await play(WIDE);
        find<HTMLDialogElement>(card, "dialog").close();
        await settle(card);
        expect(stop).toHaveBeenCalledTimes(1);
    });

    it("ends as soon as it has begun if nobody wants it any more", async () => {
        const { card, stop, subscriptions } = await open();
        await click(card, ".preview-toggle");
        card.remove();
        expect(stop).not.toHaveBeenCalled();
        subscriptions[0]?.accept();
        await settle(card);
        expect(stop).toHaveBeenCalledTimes(1);
    });

    it("keeps the focus on a button", async () => {
        const { card, subscriptions, sent } = await open();
        find(card, ".preview-toggle").focus();
        await click(card, ".preview-toggle");
        const focused = () => card.shadowRoot?.activeElement;
        expect(focused()).toBe(find(card, ".preview-toggle"));
        subscriptions[0]?.accept();
        subscriptions[0]?.send({ type: "playing", token: TOKEN, left: channel(3), right: channel(3) });
        await settle(card);
        expect(focused()).toBe(find(card, ".preview-toggle"));
        expect(textOf(card, ".preview-toggle")).toBe("Cancel");
        find(card, ".preview-save").focus();
        await click(card, ".preview-save");
        sent[0]?.answer();
        await settle(card);
        expect(focused()).toBe(find(card, ".preview-toggle"));
    });
});
