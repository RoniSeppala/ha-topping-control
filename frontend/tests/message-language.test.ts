// @vitest-environment happy-dom
/** Messages that are on a card while the language changes. */

import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { BaseCard } from "../src/base-card";
import { useLanguage } from "../src/text";
import "../src/topping-control-card";
import type { ConfigForm } from "../src/types";
import { DEVICE, type FakeHass, createFullHass, find, mount, settle, textOf, update } from "./helpers";

const PEQ = "topping-control-peq-card";
const FLAT = { enabled: false, type: "peaking", gain: 0, frequency: 1000, q: 0.71 };
const CHANNEL = {
    preamp: { enabled: true, gain: 0 },
    filters: Array.from({ length: 10 }, () => FLAT),
};
const SENSOR = {
    state: "0",
    attributes: {
        slot: "EQ2",
        left: CHANNEL,
        right: CHANNEL,
        channels: "together",
        limits: {
            gain: { min: -12, max: 12, step: 0.1 },
            frequency: { min: 20, max: 20000, step: 1 },
            q: { min: 0.1, max: 15, step: 0.01 },
            types: ["peaking"],
            maximum_boost: 6,
            profiles: 10,
            name_length: 14,
        },
        profiles: 7,
        names: { EQ2: "Bright" },
    },
};
const FINNISH = {
    muted: "Mykistetty",
    peqNames: "Nimet",
    peqEditor: { refused: "Enintään {maximum}", invalid: "{lowest} – {highest}", failed: "Ei onnistunut" },
    peqProfiles: {
        added: "Lisätty",
        renamed: "Nimetty",
        noAnswer: "Ei vastausta",
        copied: "Kopioitu",
        copyFailed: "Ei kopioitu",
        exportFailed: "Ei viety",
        fileFailed: "Ei kelpaa",
    },
};

beforeEach(() => {
    vi.stubGlobal("fetch", async ({ pathname }: URL) =>
        pathname.endsWith("/fi.json")
            ? new Response(JSON.stringify(FINNISH))
            : new Response("", { status: 404 }),
    );
});

afterEach(async () => {
    document.body.replaceChildren();
    useLanguage("en");
    await vi.waitFor(() => expect(formTitle()).toBe("Names of the PEQ slots"));
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

function form(): ConfigForm {
    return (customElements.get(PEQ) as unknown as { getConfigForm(): ConfigForm }).getConfigForm();
}

function formTitle(of = form()): unknown {
    return of.schema.find(({ name }) => name === "peq_names")?.["title" as never];
}

async function start(type = PEQ, options: object = {}): Promise<[BaseCard, FakeHass]> {
    const hass = createFullHass({ "sensor.peq_boost": SENSOR });
    return [await mount(hass, { device_id: DEVICE, ...options }, type), hass];
}

async function speakFinnish(card: BaseCard, more: object = {}): Promise<void> {
    card.hass = { ...(card.hass as FakeHass), locale: { language: "fi" }, ...more };
    await vi.waitFor(() => expect(formTitle()).toBe("Nimet"));
    await settle(card);
}

async function click(card: BaseCard, selector: string): Promise<void> {
    find(card, selector).click();
    await settle(card);
}

async function write(card: BaseCard, selector: string, value: string): Promise<void> {
    const field = find<HTMLInputElement>(card, selector);
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    await card.updateComplete;
}

async function writeGain(card: BaseCard, value: string): Promise<void> {
    await write(card, ".gain .exact", value);
    find(card, ".gain .exact").dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await settle(card);
}

/** An error of the integration, whose own message is always English. */
const ERROR = {
    code: "home_assistant_error",
    message: "English",
    translation_domain: "topping_control",
    translation_key: "peq_name",
};
const speaks = (words: string) => vi.fn(() => Promise.resolve(() => words));

it.each([
    ["new", "was added", "Lisätty"],
    ["rename", "new name", "Nimetty"],
])("follows the language after a success: %s", async (kind, before, after) => {
    const [card] = await start();
    await click(card, `.profile-${kind}`);
    await write(card, ".profile-name", "Studio");
    await click(card, ".profile-confirm");
    expect(textOf(card, ".profile-status")).toContain(before);
    await speakFinnish(card);
    expect(textOf(card, ".profile-status")).toBe(after);
});

it("follows the language without an answer, and stays uncertain", async () => {
    const [card, hass] = await start();
    hass.callService.mockRejectedValue(new Error("lost"));
    await click(card, ".profile-new");
    await write(card, ".profile-name", "Studio");
    await click(card, ".profile-confirm");
    await speakFinnish(card);
    expect(textOf(card, ".profile-status")).toContain("Ei vastausta");
    expect(find(card, ".profile-dismiss")).toBeTruthy();
});

it("follows the language after a failed export", async () => {
    const [card] = await start();
    await click(card, ".profile-export");
    expect(textOf(card, ".profile-status")).toBe("The profile could not be exported.");
    await speakFinnish(card);
    expect(textOf(card, ".profile-status")).toBe("Ei viety");
});

it.each([
    [true, "The text was copied.", "Kopioitu"],
    [false, "could not be copied", "Ei kopioitu"],
])("follows the language after a copy that worked: %s", async (works, before, after) => {
    vi.stubGlobal("navigator", {});
    document.execCommand = vi.fn(() => works);
    const [card, hass] = await start();
    const id = Object.keys(hass.states).find((id) => hass.states[id]?.attributes["profiles"] === 7);
    hass.callService.mockResolvedValue({
        response: { [id as string]: { slot: "EQ2", name: "Bright", text: "Preamp: 0 dB" } },
    });
    await click(card, ".profile-export");
    await click(card, ".profile-copy");
    expect(textOf(card, ".profile-status")).toContain(before);
    await speakFinnish(card);
    expect(textOf(card, ".profile-status")).toBe(after);
});

it("follows the language in why a number was not sent, after a slider was pressed", async () => {
    const [card, hass] = await start();
    await writeGain(card, "99");
    const slider = find(card, ".gain .track");
    slider.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, pointerId: 1 }));
    await settle(card);
    const said = () => textOf(card, ".editor-status").replace(/\u00a0/g, " ");
    expect(said()).toContain("12.0 dB");
    await speakFinnish(card);
    expect(said()).toBe("−12,0 dB – 12,0 dB");
    expect(hass.callService).not.toHaveBeenCalled();
    window.dispatchEvent(new PointerEvent("pointerup", { pointerId: 1 }));
});

it("shows the English message if the new translation cannot be loaded", async () => {
    const [card, hass] = await start();
    hass.loadBackendTranslation = speaks("Auf Deutsch");
    hass.callService.mockRejectedValue(ERROR);
    await writeGain(card, "3");
    const fails = vi.fn(() => Promise.reject(new Error("offline")));
    await speakFinnish(card, { loadBackendTranslation: fails });
    expect(textOf(card, ".editor-status")).toBe("English");
    await update(card, { "sensor.sampling_rate": { state: "44.1" } });
    expect(fails).toHaveBeenCalledTimes(1);
});

it("follows the language after a file that cannot be used", async () => {
    const [card] = await start();
    await click(card, ".profile-load");
    const input = find<HTMLInputElement>(card, ".profile-file");
    Object.defineProperty(input, "files", { value: [{ size: 100_001 }] });
    input.dispatchEvent(new Event("change"));
    await settle(card);
    expect(textOf(card, ".profile-status")).toContain("cannot be used");
    await speakFinnish(card);
    expect(textOf(card, ".profile-status")).toBe("Ei kelpaa");
});

it("follows the language and the number format in a refusal of the editor", async () => {
    const [card, hass] = await start();
    await writeGain(card, "3");
    expect(hass.callService).toHaveBeenCalledTimes(1);
    find(card, ".filter-switch").click();
    await settle(card);
    hass.callService.mockClear();
    await update(card, {
        "sensor.peq_boost": {
            ...SENSOR,
            attributes: {
                ...SENSOR.attributes,
                left: { ...CHANNEL, filters: CHANNEL.filters.map((one) => ({ ...one, enabled: true })) },
                right: { ...CHANNEL, filters: CHANNEL.filters.map((one) => ({ ...one, enabled: true })) },
            },
        },
    });
    await writeGain(card, "12");
    expect(hass.callService).not.toHaveBeenCalled();
    expect(textOf(card, ".editor-status")).toContain("6.0 dB");
    await speakFinnish(card);
    expect(textOf(card, ".editor-status").replace(/\u00a0/g, " ")).toBe("Enintään 6,0 dB");
});

it("asks for an error of the integration again in the new language", async () => {
    const [card, hass] = await start();
    hass.loadBackendTranslation = speaks("Auf Deutsch");
    hass.callService.mockRejectedValue(ERROR);
    await writeGain(card, "3");
    expect(textOf(card, ".editor-status")).toBe("Auf Deutsch");
    await click(card, ".profile-new");
    await write(card, ".profile-name", "Studio");
    await click(card, ".profile-confirm");
    expect(textOf(card, ".profile-status")).toBe("Auf Deutsch");
    const suomeksi = speaks("Suomeksi");
    await speakFinnish(card, { loadBackendTranslation: suomeksi });
    expect(textOf(card, ".editor-status")).toBe("Suomeksi");
    expect(textOf(card, ".profile-status")).toBe("Suomeksi");
    // Once for each message, and not again with each update.
    await update(card, { "sensor.sampling_rate": { state: "44.1" } });
    expect(suomeksi).toHaveBeenCalledTimes(2);
});

it("asks again when the texts of Home Assistant arrive after the language", async () => {
    const [card, hass] = await start();
    hass.loadBackendTranslation = speaks("Auf Deutsch");
    hass.callService.mockRejectedValue(ERROR);
    await writeGain(card, "3");
    // Home Assistant knows the new language, but still answers with the old texts.
    await speakFinnish(card);
    expect(textOf(card, ".editor-status")).toBe("Auf Deutsch");
    card.hass = {
        ...(card.hass as FakeHass),
        localize: () => undefined,
        formatEntityState: (entity, state = entity.state) => state,
        loadBackendTranslation: speaks("Suomeksi"),
    };
    await settle(card);
    expect(textOf(card, ".editor-status")).toBe("Suomeksi");
});

it("ignores an earlier language that arrives late", async () => {
    const [card, hass] = await start();
    let arrive = (_: () => string) => {};
    hass.loadBackendTranslation = vi.fn(() => new Promise<() => string>((resolve) => (arrive = resolve)));
    hass.callService.mockRejectedValue(ERROR);
    await writeGain(card, "3");
    expect(textOf(card, ".editor-status")).toBe("English");
    await speakFinnish(card, { loadBackendTranslation: speaks("Suomeksi") });
    arrive(() => "Auf Deutsch");
    await settle(card);
    expect(textOf(card, ".editor-status")).toBe("Suomeksi");
});

it("follows the language on the settings card, also without a message of the error", async () => {
    const [card, hass] = await start("topping-control-settings-card", { tab: "output" });
    hass.callService.mockRejectedValue({ code: "unknown" });
    await card["_call"]("gainControl", "select_option", { option: "High" });
    await settle(card);
    expect(card.renderRoot.textContent).toContain("was not confirmed");
    await speakFinnish(card);
    expect(card.renderRoot.textContent).toContain("Ei onnistunut");
    hass.callService.mockRejectedValue(ERROR);
    await card["_call"]("gainControl", "select_option", { option: "High" });
    await settle(card);
    expect(card.renderRoot.textContent).toContain("English");
    card.hass = {
        ...(card.hass as FakeHass),
        locale: { language: "sv" },
        loadBackendTranslation: speaks("På svenska"),
    };
    await settle(card);
    expect(card.renderRoot.textContent).toContain("På svenska");
});

it("follows the language in what a screen reader is told", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const [card] = await start("topping-control-small-card");
    await update(card, { "switch.mute_control": { state: "on" } });
    vi.advanceTimersByTime(0);
    await card.updateComplete;
    const said = () => textOf(card, ".announcement").replace(/\u00a0/g, " ");
    expect(said()).toBe("Muted −35.5 dB");
    card.hass = { ...(card.hass as FakeHass), locale: { language: "fi" } };
    vi.useRealTimers();
    await vi.waitFor(() => expect(formTitle()).toBe("Nimet"));
    await card.updateComplete;
    expect(said()).toBe("Mykistetty −35,5 dB");
});

it("follows the language in the editor of the card, which reads its form once", async () => {
    const opened = form();
    expect(formTitle(opened)).toBe("Names of the PEQ slots");
    useLanguage("fi");
    await vi.waitFor(() => expect(formTitle(opened)).toBe("Nimet"));
});
