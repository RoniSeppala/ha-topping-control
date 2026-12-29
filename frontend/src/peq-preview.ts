/**
 * A preview of the PEQ, which the device plays instead of the stored profile. The
 * integration decides about it, and ends it if this card is not heard of any more.
 */

import type { HomeAssistant } from "./types";

/** The integration waits for 30 s. A browser slows this down for a page in the background. */
const SIGN_MS = 10_000;

/** Why a preview has ended without its own buttons. */
export type PreviewEnd = "connection" | "check" | "other";

interface Running {
    phase: "starting" | "playing" | "ending";
    connection: NonNullable<HomeAssistant["connection"]>;
    entityId: string;
    token?: string;
    heard?: Record<string, unknown>;
    /** How to end the subscription, and with it the preview. */
    stop?: () => unknown;
    timer?: ReturnType<typeof setInterval>;
    lost: () => void;
    /** Whether the integration has said that it is over. */
    over: boolean;
}

function asObject(value: unknown): Record<string, unknown> {
    return typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
}

/** The two channels, in the same form as in the attributes of the sensor. */
function readHeard(value: unknown): Record<string, unknown> | undefined {
    const { left, right } = asObject(value);
    return left && right ? { left, right } : undefined;
}

export class PeqPreview {
    private _running: Running | undefined;
    private readonly _changed: () => void;
    private readonly _ended: (end: PreviewEnd) => void;

    constructor(changed: () => void, ended: (end: PreviewEnd) => void) {
        this._changed = changed;
        this._ended = ended;
    }

    get phase(): Running["phase"] | undefined {
        return this._running?.phase;
    }

    /** The filters that are heard now, or nothing while the stored ones are. */
    get heard(): Record<string, unknown> | undefined {
        return this._running?.heard;
    }

    async start(hass: HomeAssistant, entityId: string): Promise<void> {
        const { connection } = hass;
        if (!connection || this._running) {
            return;
        }
        const running: Running = {
            phase: "starting",
            connection,
            entityId,
            // Home Assistant has ended the preview with the old connection.
            lost: () => this._end(running, "connection"),
            over: false,
        };
        this._running = running;
        connection.addEventListener("ready", running.lost);
        this._changed();
        try {
            const stop = await connection.subscribeMessage(
                (event) => this._receive(running, hass, event),
                { type: "topping_control/preview_peq", entity_id: entityId },
                { resubscribe: false },
            );
            if (this._running === running) {
                running.stop = stop;
            } else {
                // It was no longer wanted before it had begun.
                void Promise.resolve(stop()).catch(() => undefined);
            }
        } catch (error) {
            if (this._running === running) {
                this._clear(running);
                throw error;
            }
        }
    }

    /** Change what is heard. Nothing is stored. */
    async change(hass: HomeAssistant, changes: Record<string, unknown>): Promise<void> {
        const running = this._running;
        const { type, ...values } = changes;
        const result = await this._call(hass, running, "change_peq_preview", {
            ...values,
            // Its own name, because the command has a type already.
            ...(type !== undefined && { filter_type: type }),
        });
        const heard = readHeard(result);
        if (running && heard) {
            running.heard = heard;
        }
    }

    /** Store what is heard, or play the stored profile again. */
    async finish(hass: HomeAssistant, action: "save" | "cancel"): Promise<void> {
        const running = this._running;
        if (running?.phase !== "playing") {
            return;
        }
        running.phase = "ending";
        this._changed();
        try {
            await this._call(hass, running, "peq_preview", { action });
            running.over = true;
        } finally {
            if (this._running === running) {
                if (running.over) {
                    this._clear(running);
                } else {
                    // It was refused, so the preview goes on.
                    running.phase = "playing";
                    this._changed();
                }
            }
        }
    }

    /** End it without a word, because nobody looks at it any more. */
    close(): void {
        if (this._running) {
            this._clear(this._running);
        }
    }

    private _call(
        hass: HomeAssistant,
        running: Running | undefined,
        command: string,
        data: Record<string, unknown>,
    ): Promise<unknown> {
        return hass.callWS({
            type: `topping_control/${command}`,
            entity_id: running?.entityId,
            token: running?.token,
            ...data,
        });
    }

    private _receive(running: Running, hass: HomeAssistant, event: unknown): void {
        if (this._running !== running) {
            return;
        }
        const { type, token, reason } = asObject(event);
        const heard = readHeard(event);
        if (type === "playing" && typeof token === "string" && heard) {
            running.phase = "playing";
            running.token = token;
            running.heard = heard;
            clearInterval(running.timer);
            running.timer = setInterval(() => {
                // If it has ended, the integration says so in an event.
                this._call(hass, running, "peq_preview", { action: "keep" }).catch(() => undefined);
            }, SIGN_MS);
            this._changed();
        } else if (type === "ended") {
            running.over = true;
            // This warning also counts if the user has just ended it.
            if (running.phase !== "ending" || reason === "check") {
                this._end(running, reason === "connection" || reason === "check" ? reason : "other");
            }
        }
    }

    private _end(running: Running, end: PreviewEnd): void {
        if (this._running === running) {
            this._clear(running);
            this._ended(end);
        }
    }

    private _clear(running: Running): void {
        this._running = undefined;
        clearInterval(running.timer);
        running.connection.removeEventListener("ready", running.lost);
        if (running.stop) {
            // The connection can be gone, and then the integration ends it by itself.
            void Promise.resolve()
                .then(running.stop)
                .catch(() => undefined);
        }
        this._changed();
    }
}
