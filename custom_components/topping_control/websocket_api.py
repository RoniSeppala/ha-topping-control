"""The input level, the dragged volume and the PEQ preview for the dashboard cards."""

from collections.abc import Mapping
from typing import Any

import probatio
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .coordinator import ToppingConfigEntry
from .input_level import LevelEvent, unavailable
from .peq_edit import CHANNELS, TYPES
from .peq_preview import PeqPreview, Playing
from .sensor import channel_attributes, edit_from

# Frames that a client may have to catch up on. A slower one misses some.
MAX_QUEUED = 8


@callback
def async_setup_websocket(hass: HomeAssistant) -> None:
    """Register the commands once, independently of the configuration entries."""
    websocket_api.async_register_command(hass, _subscribe_input_level)
    websocket_api.async_register_command(hass, _move_volume)
    websocket_api.async_register_command(hass, _preview_peq)
    websocket_api.async_register_command(hass, _change_peq_preview)
    websocket_api.async_register_command(hass, _handle_peq_preview)


def _entry_of(
    hass: HomeAssistant, entity_id: str, domain: str, key: str
) -> ToppingConfigEntry | None:
    """Return the entry of one of our entities, or None for any other."""
    registered = er.async_get(hass).async_get(entity_id)
    if (
        registered is None
        or (registered.domain, registered.platform) != (domain, DOMAIN)
        or registered.translation_key != key
        or registered.config_entry_id is None
    ):
        return None
    return hass.config_entries.async_get_entry(registered.config_entry_id)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/move_volume",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("from"): probatio.Coerce(float),
        probatio.Required("to"): probatio.Coerce(float),
    }
)
@websocket_api.async_response
async def _move_volume(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change the volume by one step while its control is dragged."""
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(entity_id=entity_id)
    entry = _entry_of(hass, entity_id, NUMBER_DOMAIN, "volume_control")
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Not the volume of a device"
        )
        return
    await entry.runtime_data.async_move_volume(msg["from"], msg["to"])
    connection.send_result(msg["id"])


def _preview_of(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> PeqPreview | None:
    """Return the preview of a device, or answer that there is none."""
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        raise Unauthorized(entity_id=entity_id)
    entry = _entry_of(hass, entity_id, SENSOR_DOMAIN, "peq_boost")
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Not the PEQ of a device"
        )
        return None
    return entry.runtime_data.preview


def _heard(playing: Playing) -> dict[str, object]:
    """Describe what is heard, like the attributes of the sensor."""
    heard = playing.heard
    assert heard is not None
    return {
        "left": channel_attributes(heard.left),
        "right": channel_attributes(heard.right),
    }


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/preview_peq",
        probatio.Required("entity_id"): cv.entity_id,
    }
)
@websocket_api.async_response
async def _preview_peq(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Play a preview until the client saves or cancels it, unsubscribes or is gone."""
    if (preview := _preview_of(hass, connection, msg)) is None:
        return
    # What happens before the answer is part of it.
    early: list[Mapping[str, Any]] = []
    answered = False

    @callback
    def notify(event: Mapping[str, Any]) -> None:
        if not answered:
            early.append(event)
        elif msg["id"] in connection.subscriptions:
            connection.send_event(msg["id"], event)

    playing = Playing(notify)
    # First, because the client can be gone before the preview has begun.
    connection.subscriptions[msg["id"]] = lambda: preview.close(playing)
    try:
        await preview.async_start(playing)
    except BaseException:
        # The start goes on if only this command was cancelled.
        preview.close(playing)
        connection.subscriptions.pop(msg["id"], None)
        raise
    connection.send_result(msg["id"])
    answered = True
    notify({"type": "playing", "token": playing.token, **_heard(playing)})
    for event in early:
        notify(event)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/change_peq_preview",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("token"): str,
        probatio.Required("channel"): probatio.In(CHANNELS),
        # Without it, the preamp is changed.
        probatio.Optional("filter"): int,
        probatio.Optional("enabled"): bool,
        probatio.Optional("filter_type"): probatio.In(TYPES),
        probatio.Optional("frequency"): probatio.Any(int, float),
        probatio.Optional("gain"): probatio.Any(int, float),
        probatio.Optional("q"): probatio.Any(int, float),
    }
)
@websocket_api.async_response
async def _change_peq_preview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Change what is heard, but not what is stored."""
    if (preview := _preview_of(hass, connection, msg)) is None:
        return
    playing = preview.get(msg["token"])
    values = {key: value for key, value in msg.items() if key not in ("type", "id")}
    if "filter_type" in values:
        # "type" names the command.
        values["type"] = values.pop("filter_type")
    edit = edit_from(playing.heard, values, preamp="filter" not in values)
    await preview.async_change(playing, edit)
    connection.send_result(msg["id"], _heard(playing))


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/peq_preview",
        probatio.Required("entity_id"): cv.entity_id,
        probatio.Required("token"): str,
        probatio.Required("action"): probatio.In(("keep", "save", "cancel")),
    }
)
@websocket_api.async_response
async def _handle_peq_preview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Keep a preview for some more time, store what is heard, or play the old again."""
    if (preview := _preview_of(hass, connection, msg)) is None:
        return
    playing = preview.get(msg["token"])
    if msg["action"] == "keep":
        preview.keep_alive(playing)
    elif msg["action"] == "save":
        await preview.async_save(playing)
    else:
        await preview.async_end(playing, "cancelled")
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/subscribe_input_level",
        probatio.Required("entity_id"): cv.entity_id,
    }
)
@callback
def _subscribe_input_level(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the level at the input of one device until the client unsubscribes."""
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_READ):
        raise Unauthorized(entity_id=entity_id)
    entry = _entry_of(hass, entity_id, SENSOR_DOMAIN, "input")
    if entry is None:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Not the input sensor of a device"
        )
        return
    subscription = _Subscription(connection, msg["id"], entry)
    connection.subscriptions[msg["id"]] = subscription.end
    connection.send_result(msg["id"])
    subscription.start()


class _Subscription:
    """One client, which stays subscribed while the entry is reloaded."""

    def __init__(
        self,
        connection: websocket_api.ActiveConnection,
        message_id: int,
        entry: ToppingConfigEntry,
    ) -> None:
        self._connection = connection
        self._id = message_id
        self._entry = entry
        self._leave: CALLBACK_TYPE | None = None
        self._last: LevelEvent | None = None
        self._unwatch = entry.async_on_state_change(self.start)

    @callback
    def start(self) -> None:
        """Follow the present coordinator of the entry, if it has one."""
        loaded = self._entry.state is ConfigEntryState.LOADED
        if loaded and self._leave is None:
            self._leave = self._entry.runtime_data.levels.subscribe(self._send)
        elif not loaded:
            self._stop()
            self._send(unavailable("no_connection"))

    @callback
    def end(self) -> None:
        """Release everything when the client unsubscribes or disconnects."""
        self._unwatch()
        self._stop()

    def _stop(self) -> None:
        if self._leave is not None:
            self._leave()
            self._leave = None

    @callback
    def _send(self, event: LevelEvent) -> None:
        running = event["state"] == "running"
        if running and self._is_behind():
            return
        if running or event != self._last:
            self._connection.send_event(self._id, event)
        self._last = event

    def _is_behind(self) -> bool:
        """Whether the client has not received the frames before this one.

        Home Assistant has no public way to ask. Without this one, every frame is sent,
        and Home Assistant ends a connection which cannot follow.
        """
        send = getattr(self._connection, "_send_message", None)
        handler = getattr(send, "__self__", None)
        queue = getattr(handler, "_message_queue", None)
        return queue is not None and len(queue) >= MAX_QUEUED
