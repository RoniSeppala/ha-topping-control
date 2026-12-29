"""Exercise the media keys with a device that loses commands like the real one."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import patch

import pytest
from bleak.exc import BleakError
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry
from homeassistant.helpers.storage import Store

from custom_components.topping_control import media, transport
from custom_components.topping_control.const import (
    CONF_CONNECTION_MODE,
    CONF_CONTROL_ENABLED,
    CONF_MEDIA_BUTTON,
)
from custom_components.topping_control.coordinator import ToppingCoordinator
from custom_components.topping_control.persistent import PersistentMonitor

from .conftest import (
    SetupControl,
    SimulatedGatt,
    Simulation,
    advertise,
    create_entry,
    decode_request,
    entity_ids,
    event_frame,
    reached,
    response_frame,
    settle,
    wait_until,
)
from .test_control import select
from .test_queue import failures, later
from .test_recall import RecallDevice, press
from .test_requests import short_waits, shown

__all__ = ["short_waits"]

PLAY, PREVIOUS, NEXT = 13, 14, 15
KEYS = {
    "media_play_pause": PLAY,
    "media_previous_track": PREVIOUS,
    "media_next_track": NEXT,
}
# Option, command that assigns, command that presses, field, key of the selector and
# the original function in RecallDevice.
A = ("button_a", 380, 384, "remote_a_key_function", "remote_a_key_function_control", 6)
B = ("button_b", 382, 386, "remote_b_key_function", "remote_b_key_function_control", 4)
EACH_BUTTON = pytest.mark.parametrize("button", [A, B], ids=["A", "B"])
FIELDS = {380: A[3], 382: B[3]}
PRESSES = {384: A[3], 386: B[3]}
ASSIGN, PUT_BACK = 0, 2
SAFE = ("volume", "headphone_gain", "input_type", "output_type", "mode")


class MediaDevice(RecallDevice):
    """Lose every command that arrives before the reply to the previous one.

    Recorded: a press sends one key if the button has a media function. With another
    one, it runs that function, which must never happen here.
    """

    def __init__(self) -> None:
        super().__init__()
        self.settings["headphone_gain"] = 1
        self.keys: list[int] = []
        # Functions other than media keys that a press has run.
        self.other_functions: list[object] = []
        self.lost: list[int] = []
        self.delay = 0.002
        self.unfinished: SimulatedGatt | None = None
        # What goes wrong with a media command, by its position among them.
        self.faults: dict[int, str] = {}
        self.media: list[tuple[int, int]] = []
        # Runs when a media command arrives, by its position.
        self.on_command: dict[int, Any] = {}
        self.written_at: list[float] = []
        self.replied_at: list[float] = []

    def configure(self, gatt: SimulatedGatt) -> None:
        super().configure(gatt)
        base = gatt.client.write_gatt_char.side_effect

        async def transmit(
            characteristic: Any, payload: bytes, *, response: bool
        ) -> None:
            request = decode_request(payload)
            command, data = request["cmd"], request["data"]
            if self.unfinished is gatt:
                self.lost.append(command)
                return
            if command not in FIELDS and command not in PRESSES:
                await base(characteristic, payload, response=response)
                return
            loop = asyncio.get_running_loop()
            step = (command, next(iter(data.values()), 0))
            index = len(self.media)
            self.media.append(step)
            self.sent.append(step)
            self.written_at.append(loop.time())
            gatt.expected_setters.append(step)
            fault = self.faults.get(index)
            if fault != "lost":
                self.run(command, step[1])
            if action := self.on_command.get(index):
                action()
            if step == self.held:
                self.reached_step.set()
                await self.release.wait()
            if fault == "disconnect":
                await gatt.disconnect()
                return
            if fault in ("lost", "no_reply"):
                return
            self.unfinished = gatt

            def reply() -> None:
                self.unfinished = None
                self.replied_at.append(loop.time())
                gatt.emit(response_frame({**request, "type": 1, "data": data}))

            gatt.timers.append(loop.call_later(self.delay, reply))

        gatt.client.write_gatt_char.side_effect = transmit

    def run(self, command: int, value: int) -> None:
        if command in FIELDS:
            self.settings[FIELDS[command]] = value
            return
        function = self.settings[PRESSES[command]]
        if function in KEYS.values() and self.settings["input_type"] == 0:
            self.keys.append(function)  # type: ignore[arg-type]
        elif function not in KEYS.values():
            self.other_functions.append(function)


@pytest.fixture
def device() -> Iterator[MediaDevice]:
    """Check after every test what must hold in every case."""
    device = MediaDevice()
    yield device
    assert device.other_functions == [], "A press ran the original function"
    assert device.lost == [], "A command was sent before the reply to the previous one"


@pytest.fixture
async def setup_media(
    device: MediaDevice, setup_control: SetupControl
) -> AsyncIterator[Any]:
    async def setup(option: str = "button_a", **options: object) -> ConfigEntry:
        options = {CONF_CONNECTION_MODE: "persistent", **options}
        mode = str(options.pop(CONF_CONNECTION_MODE))
        return await setup_control(
            device.configure, mode, **{CONF_MEDIA_BUTTON: option, **options}
        )

    safe = {name: device.settings.get(name) for name in SAFE}
    yield setup
    assert {name: device.settings.get(name) for name in SAFE} == safe


def record(hass_storage: dict[str, Any], entry: ConfigEntry) -> dict[str, Any] | None:
    stored = hass_storage.get(f"topping_control.{entry.entry_id}.media")
    return None if stored is None else stored["data"]


async def idle(entry: ConfigEntry) -> None:
    """Wait until the function is back and nothing else is running."""
    runtime = entry.runtime_data
    await wait_until(lambda: not runtime.media._running and runtime.control_available)


def reconnect(simulation: Simulation, *, possible: bool) -> None:
    simulation.connect.side_effect = (
        simulation.establish if possible else BleakError("synthetic")
    )


@EACH_BUTTON
@pytest.mark.parametrize("key,function", KEYS.items())
async def test_a_press_sends_one_key_and_puts_the_function_back(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
    button: Any,
    key: str,
    function: int,
) -> None:
    option, assign, push, _, selector, original = button
    entry = await setup_media(option)
    entities = entity_ids(hass, entry)
    before = shown(hass, entities[selector])
    seen = set()

    def watch() -> None:
        seen.add(shown(hass, entities[selector]))
        # Written before the first command.
        assert record(hass_storage, entry) == {
            "button": push,
            "original": original,
            "assigned": [function],
        }

    device.on_command = dict.fromkeys(range(3), watch)
    await press(hass, entities[key])
    await idle(entry)
    assert device.media == [(assign, function), (push, 0), (assign, original)]
    assert device.keys == [function]
    assert record(hass_storage, entry) is None
    # A status in the middle, or after it, never shows the borrowed function.
    assert seen == {before} == {shown(hass, entities[selector])}
    state = hass.states.get(entities[key])
    assert state is not None and state.state not in ("unknown", "unavailable")


@pytest.mark.parametrize("count", [1, 5, 10])
async def test_quick_presses_share_one_assignment(
    hass: HomeAssistant, device: MediaDevice, setup_media: Any, count: int
) -> None:
    entry = await setup_media()
    entity = entity_ids(hass, entry)["media_next_track"]
    await asyncio.gather(*(press(hass, entity) for _ in range(count)))
    await idle(entry)
    assert device.keys == [NEXT] * count
    assert device.media == [(380, NEXT), *[(384, 0)] * count, (380, 6)]


async def test_more_presses_than_the_bound_are_refused(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    control = entry.runtime_data.media
    device.held = (380, NEXT)
    tasks = await later(
        *(control.async_press(NEXT) for _ in range(media.MAX_PRESSES + 2))
    )
    device.release.set()
    results = failures(await asyncio.gather(*tasks, return_exceptions=True))
    assert results[: media.MAX_PRESSES] == [None] * media.MAX_PRESSES
    assert all(item is not None for item in results[media.MAX_PRESSES :])
    await idle(entry)
    assert device.keys == [NEXT] * media.MAX_PRESSES


async def test_mixed_presses_keep_their_order(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    order = [NEXT, NEXT, PLAY, PREVIOUS, PREVIOUS, NEXT, PLAY]
    tasks = await later(*(entry.runtime_data.media.async_press(key) for key in order))
    await asyncio.gather(*tasks)
    await idle(entry)
    assert device.keys == order
    # The original function is put back once, at the end.
    assert device.media.count((380, 6)) == 1 and device.media[-1] == (380, 6)


async def test_a_press_while_the_function_is_put_back_is_sent_too(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    control = entry.runtime_data.media
    presses: list[asyncio.Task[None]] = []
    device.on_command[PUT_BACK] = lambda: presses.append(
        asyncio.create_task(control.async_press(PREVIOUS))
    )
    await control.async_press(NEXT)
    await wait_until(lambda: presses)
    await presses[0]
    await idle(entry)
    assert device.keys == [NEXT, PREVIOUS]
    assert device.settings[A[3]] == 6


@pytest.mark.parametrize("original", [*range(10), 11, PLAY, PREVIOUS, NEXT])
@pytest.mark.parametrize("function", KEYS.values())
async def test_every_original_function(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
    original: int,
    function: int,
) -> None:
    device.settings[A[3]] = original
    entry = await setup_media()
    await entry.runtime_data.media.async_press(function)
    await idle(entry)
    assert device.keys == [function]
    assert device.settings[A[3]] == original
    if original == function:
        # Assigned all the same, because the status may be older than a change.
        assert device.media == [(380, function), (384, 0)]
    else:
        assert device.media == [(380, function), (384, 0), (380, original)]
    assert record(hass_storage, entry) is None


@pytest.mark.parametrize("count", [1, 5])
@pytest.mark.parametrize("earlier", [False, True])
async def test_a_silent_change_of_a_permanent_media_function(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
    count: int,
    earlier: bool,
) -> None:
    """A change in the menu without an event must not make a press run gain."""
    device.settings[A[3]] = PLAY
    entry = await setup_media()
    control = entry.runtime_data.media
    if earlier:
        # What one run has confirmed does not count in the next one.
        await control.async_press(PLAY)
        await idle(entry)
        device.media.clear()
        device.keys.clear()
    device.settings[A[3]] = 9
    tasks = await later(*(control.async_press(PLAY) for _ in range(count)))
    await asyncio.gather(*tasks)
    await idle(entry)
    assert device.other_functions == []
    assert device.keys == [PLAY] * count
    assert device.media == [(380, PLAY), *[(384, 0)] * count]
    assert device.settings["headphone_gain"] == 1
    assert record(hass_storage, entry) is None


async def test_a_function_that_the_status_shows_unsupported_is_not_borrowed(
    hass: HomeAssistant, device: MediaDevice, setup_media: Any
) -> None:
    """It could not be put back."""
    device.settings[A[3]] = 12
    entry = await setup_media()
    entities = entity_ids(hass, entry)
    assert hass.states.is_state(entities["media_play_pause"], "unavailable")
    with pytest.raises(HomeAssistantError, match="control is unavailable"):
        await entry.runtime_data.media.async_press(PLAY)
    assert device.media == []


@pytest.mark.parametrize("fault", ["lost", "no_reply", "disconnect"])
@pytest.mark.parametrize("step", [0, 1, 2])
async def test_a_failure_at_each_step_is_never_repeated_and_the_function_returns(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
    fault: str,
    step: int,
) -> None:
    entry = await setup_media()
    entities = entity_ids(hass, entry)
    before = shown(hass, entities[A[4]])[0]
    device.faults[step] = fault
    request = press(hass, entities["media_next_track"])
    if step == 2:
        # The key itself was confirmed.
        await request
    else:
        with pytest.raises(HomeAssistantError) as error:
            await request
        assert ("may or may not" in str(error.value)) == (step == 1)
    await wait_until(lambda: len(simulation.clients) == 2)
    await idle(entry)
    await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.settings[A[3]] == 6
    assert device.media.count((384, 0)) == (step > 0)
    assert len(device.keys) == (step > 0 and not (step == 1 and fault == "lost"))
    assert shown(hass, entities[A[4]])[0] == before
    # A device that did not get the assignment needs nothing.
    assert (device.media[-1] == (380, 6)) == (step > 0 or fault != "lost")
    # And everything works again.
    device.faults.clear()
    device.keys.clear()
    await press(hass, entities["media_next_track"])
    await idle(entry)
    assert device.keys == [NEXT]


async def test_presses_that_wait_are_dropped_with_the_connection(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    device.faults[1] = "disconnect"
    control = entry.runtime_data.media
    tasks = await later(*(control.async_press(NEXT) for _ in range(4)))
    results = failures(await asyncio.gather(*tasks, return_exceptions=True))
    assert results[0] is not None and "may or may not" in results[0]
    assert all(item and "may or may not" not in item for item in results[1:])
    await wait_until(lambda: device.settings[A[3]] == 6)
    await idle(entry)
    assert device.keys == [NEXT]


async def interrupt(
    entry: ConfigEntry, simulation: Simulation, device: MediaDevice
) -> None:
    """End the connection for good while the button has the media function."""
    reconnect(simulation, possible=False)
    device.faults[1] = "disconnect"
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.media.async_press(NEXT)
    await wait_until(lambda: not entry.runtime_data.last_update_success)
    device.faults.clear()
    device.keys.clear()
    assert device.settings[A[3]] == NEXT


async def restart(
    hass: HomeAssistant, entry: ConfigEntry, simulation: Simulation, **options: object
) -> None:
    """Load the entry again, which only has the stored record then."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    if options:
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, **options}
        )
    reconnect(simulation, possible=True)
    advertise(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)


@pytest.mark.parametrize(
    "options",
    [
        {},
        {CONF_MEDIA_BUTTON: "off"},
        {CONF_MEDIA_BUTTON: "button_b"},
        {CONF_CONNECTION_MODE: "fresh"},
        {CONF_CONNECTION_MODE: "fresh", CONF_MEDIA_BUTTON: "off"},
    ],
)
async def test_a_stored_function_is_put_back_after_a_restart(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
    options: dict[str, object],
) -> None:
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    stored = record(hass_storage, entry)
    assert stored == {"button": 384, "original": 6, "assigned": [NEXT]}
    sent = len(device.media)
    await restart(hass, entry, simulation, **options)
    await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media[sent:] == [(380, 6)]
    assert device.settings[A[3]] == 6
    assert device.keys == []
    assert shown(hass, entity_ids(hass, entry)[A[4]])[0] != "next_track"


@pytest.mark.parametrize("changed", [2, 6, 9])
async def test_a_function_that_was_changed_meanwhile_is_left_alone(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
    changed: int,
) -> None:
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    device.settings[A[3]] = changed
    sent = len(device.media)
    await restart(hass, entry, simulation)
    await wait_until(lambda: record(hass_storage, entry) is None)
    await idle(entry)
    assert device.media[sent:] == []
    assert device.settings[A[3]] == changed


async def test_without_device_control_nothing_is_sent_and_the_record_stays(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    sent = len(device.media)
    await restart(hass, entry, simulation, **{CONF_CONTROL_ENABLED: False})
    await settle()
    assert device.media[sent:] == []
    assert record(hass_storage, entry) is not None
    # The real function is shown, because nothing is going to change it.
    assert shown(hass, entity_ids(hass, entry)["remote_a_key_function_control"])[0] in (
        "unavailable",
        "next_track",
    )
    await restart(hass, entry, simulation, **{CONF_CONTROL_ENABLED: True})
    await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media[sent:] == [(380, 6)]


async def test_the_record_is_removed_with_the_entry(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    key = f"topping_control.{entry.entry_id}.media"
    assert key in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    assert key not in hass_storage
    reconnect(simulation, possible=True)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"button": 384},
        {"button": 385, "original": 6, "assigned": [13]},
        {"button": 384, "original": 12, "assigned": [13]},
        {"button": 384, "original": True, "assigned": [13]},
        {"button": 384, "original": 6, "assigned": []},
        {"button": 384, "original": 6, "assigned": [6]},
        {"button": 384, "original": 6, "assigned": 13},
    ],
)
async def test_an_invalid_record_is_ignored(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    data: object,
) -> None:
    device.settings[A[3]] = PLAY
    simulation.configure = device.configure
    advertise(hass)
    entry = create_entry(
        hass, options={CONF_CONTROL_ENABLED: True, CONF_CONNECTION_MODE: "persistent"}
    )
    key = f"topping_control.{entry.entry_id}.media"
    hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle()
    assert device.media == []
    assert key not in hass_storage
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_nothing_is_sent_if_the_original_function_cannot_be_stored(
    hass: HomeAssistant, device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    with (
        patch("custom_components.topping_control.media.Store.async_save"),
        pytest.raises(HomeAssistantError, match="control is unavailable"),
    ):
        await entry.runtime_data.media.async_press(PLAY)
    await idle(entry)
    assert device.media == []


async def test_the_function_returns_if_a_second_one_cannot_be_stored(
    hass_storage: dict[str, Any], device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    save = Store.async_save
    writes: list[object] = []

    async def fail_later(store: Any, data: Any) -> None:
        writes.append(data)
        if len(writes) == 1:
            await save(store, data)

    with patch(
        "custom_components.topping_control.media.Store.async_save",
        autospec=True,
        side_effect=fail_later,
    ):
        tasks = await later(
            entry.runtime_data.media.async_press(NEXT),
            entry.runtime_data.media.async_press(PLAY),
        )
        results = failures(await asyncio.gather(*tasks, return_exceptions=True))
        await idle(entry)
    assert len(writes) == 2
    assert results[0] is None and results[1] is not None
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]
    assert record(hass_storage, entry) is None


async def leave_borrowed(entry: ConfigEntry, device: MediaDevice) -> None:
    """End the work with the media function, although the connection stays."""
    with patch.object(ToppingCoordinator, "may_restore", return_value=False):
        await entry.runtime_data.media.async_press(NEXT)
        await idle(entry)
    assert device.settings[A[3]] == NEXT


async def test_a_function_that_stayed_behind_returns_without_a_new_status(
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    contradicted = False

    def contradict() -> None:
        nonlocal contradicted
        contradicted = True

    device.on_command[1] = contradict
    with (
        patch.object(media, "RETRY", 0.05),
        patch.object(
            PersistentMonitor,
            "settled",
            property(lambda monitor: not contradicted and monitor._baseline_fresh()),
        ),
    ):
        await entry.runtime_data.media.async_press(NEXT)
        await wait_until(lambda: not entry.runtime_data.media._running)
        assert device.settings[A[3]] == NEXT
        assert record(hass_storage, entry) is not None
        contradicted = False
        await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]
    assert len(simulation.clients) == 1


async def test_choosing_the_shown_function_does_not_forget_the_borrowed_one(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    """The choice needs no command, so the button still has the media function."""
    entry = await setup_media()
    entity = entity_ids(hass, entry)[A[4]]
    await leave_borrowed(entry, device)
    await select(hass, entity, str(shown(hass, entity)[0]))
    entry.runtime_data.media.check()
    await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.settings[A[3]] == 6
    assert device.media[-1] == (380, 6)


async def test_a_media_function_that_the_user_chooses_stays(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    """The button still has it from a press, so the choice needs no command."""
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    sent = len(device.media)
    with patch.object(ToppingCoordinator, "may_put_back", False):
        await restart(hass, entry, simulation, **{CONF_CONNECTION_MODE: "fresh"})
        entity = entity_ids(hass, entry)[A[4]]
        assert not hass.states.is_state(entity, "next_track")
        await select(hass, entity, "next_track")
    entry.runtime_data.media.check()
    await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media[sent:] == []
    assert device.settings[A[3]] == NEXT
    assert hass.states.is_state(entity, "next_track")


async def test_unloading_puts_back_a_function_that_stayed_behind(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    await leave_borrowed(entry, device)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]
    assert record(hass_storage, entry) is None


async def test_a_fresh_connection_tries_again_later(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    sent = len(device.media)
    device.faults[sent] = "lost"
    with patch.object(media, "RETRY", 0.3):
        await restart(hass, entry, simulation, **{CONF_CONNECTION_MODE: "fresh"})
        await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media[sent:] == [(380, 6), (380, 6)]
    assert device.settings[A[3]] == 6


async def test_a_press_after_a_request_for_standby_is_refused(
    device: MediaDevice, setup_media: Any
) -> None:
    device.settings["is_on"] = 1
    entry = await setup_media()
    runtime = entry.runtime_data
    device.held = (274, 2)
    tasks = await later(runtime.async_set_setting(274, 2), runtime.async_set_power(0))
    await reached(device.reached_step)
    with pytest.raises(HomeAssistantError, match="standby was requested"):
        await runtime.media.async_press(NEXT)
    device.release.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert device.sent == [(274, 2), (256, 0)]


async def test_steady_presses_do_not_hold_back_other_changes(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    runtime = entry.runtime_data
    tasks: list[asyncio.Task[None]] = []

    def tap() -> None:
        tasks.append(asyncio.create_task(runtime.media.async_press(NEXT)))

    # Every command that arrives is followed by one more tap.
    device.on_command = dict.fromkeys(range(40), tap)
    with patch.object(media, "MAX_PRESSES", 3):
        tap()
        await wait_until(lambda: device.media)
        await runtime.async_set_setting(274, 2)
        device.on_command.clear()
        results = failures(await asyncio.gather(*tasks, return_exceptions=True))
        await idle(entry)
    before = device.sent[: device.sent.index((274, 2))]
    assert before[-1] == (380, 6)
    assert before.count((384, 0)) <= 6
    assert any(item is not None for item in results)
    assert len(device.keys) == results.count(None)
    assert device.settings[A[3]] == 6


@pytest.mark.parametrize("held", [(380, NEXT), (384, 0), (380, 6)])
async def test_mute_overtakes_and_the_function_still_returns(
    device: MediaDevice, setup_media: Any, held: tuple[int, int]
) -> None:
    entry = await setup_media()
    runtime = entry.runtime_data
    device.held = held
    presses = await later(
        runtime.media.async_press(NEXT), runtime.media.async_press(NEXT)
    )
    await reached(device.reached_step)
    mute = asyncio.create_task(runtime.async_set_mute(1))
    await settle()
    device.held = None
    position = len(device.sent)
    device.release.set()
    await mute
    assert device.sent[position] == (260, 1)
    await asyncio.gather(*presses)
    await idle(entry)
    assert device.keys == [NEXT, NEXT]
    assert device.settings[A[3]] == 6
    assert device.mute == 1


async def test_other_changes_wait_until_the_function_is_back(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    runtime = entry.runtime_data
    device.held = (384, 0)
    first = (await later(runtime.media.async_press(NEXT)))[0]
    await reached(device.reached_step)
    others = await later(
        runtime.async_set_setting(274, 2), runtime.async_set_setting(346, 8)
    )
    device.release.set()
    await asyncio.gather(first, *others)
    await idle(entry)
    assert device.sent == [(380, NEXT), (384, 0), (380, 6), (274, 2), (346, 8)]


async def test_a_press_waits_for_a_running_change(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    runtime = entry.runtime_data
    device.held = (274, 2)
    change = asyncio.create_task(runtime.async_set_setting(274, 2))
    await reached(device.reached_step)
    task = (await later(runtime.media.async_press(PLAY)))[0]
    await settle()
    assert device.sent == [(274, 2)]
    device.release.set()
    await asyncio.gather(change, task)
    await idle(entry)
    assert device.keys == [PLAY]


async def test_a_new_choice_of_the_function_follows_the_put_back(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    entity = entity_ids(hass, entry)[A[4]]
    device.held = (384, 0)
    first = (await later(entry.runtime_data.media.async_press(NEXT)))[0]
    await reached(device.reached_step)
    choice = asyncio.create_task(select(hass, entity, "home"))
    await settle()
    device.release.set()
    await asyncio.gather(first, choice)
    await idle(entry)
    assert device.media == [(380, NEXT), (384, 0), (380, 6), (380, 2)]
    assert hass.states.is_state(entity, "home")
    assert record(hass_storage, entry) is None


async def test_a_fresh_connection_keeps_a_function_that_was_just_changed(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    """Somebody chooses another function after the last status."""
    entry = await setup_media()
    await interrupt(entry, simulation, device)
    sent = len(device.media)
    put_back = ToppingCoordinator.async_put_back

    async def changed_before(runtime: Any, command: int, value: int) -> None:
        device.settings[A[3]] = 2
        await put_back(runtime, command, value)

    with (
        patch.object(media, "RETRY", 0.05),
        patch.object(ToppingCoordinator, "async_put_back", changed_before),
    ):
        await restart(hass, entry, simulation, **{CONF_CONNECTION_MODE: "fresh"})
        await wait_until(lambda: record(hass_storage, entry) is None)
    assert device.media[sent:] == []
    assert device.settings[A[3]] == 2


async def test_a_change_at_the_device_during_a_press_is_kept(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    simulation: Simulation,
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()

    def change() -> None:
        device.settings[A[3]] = 2
        simulation.clients[-1].emit(event_frame(380, remote_a_key_function=2))

    device.on_command[1] = change
    tasks = await later(*(entry.runtime_data.media.async_press(NEXT) for _ in range(2)))
    await asyncio.gather(*tasks)
    await idle(entry)
    # The second press borrows the button again, and the new function returns.
    assert device.keys == [NEXT, NEXT]
    assert device.settings[A[3]] == 2
    assert record(hass_storage, entry) is None


async def test_no_time_is_added_between_the_steps(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    device.delay = 0.1
    tasks = await later(*(entry.runtime_data.media.async_press(NEXT) for _ in range(3)))
    await asyncio.gather(*tasks)
    await idle(entry)
    assert len(device.media) == 5
    gaps = [
        written - replied
        for replied, written in zip(
            device.replied_at, device.written_at[1:], strict=False
        )
    ]
    assert len(gaps) == 4 and max(gaps) < 0.05


async def test_unloading_puts_the_function_back(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    device.held = (384, 0)
    tasks = await later(*(entry.runtime_data.media.async_press(NEXT) for _ in range(3)))
    await reached(device.reached_step)
    unload = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
    await settle()
    device.release.set()
    results = failures(await asyncio.gather(*tasks, return_exceptions=True))
    assert await unload
    assert results[0] is None and None not in results[1:]
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]
    assert record(hass_storage, entry) is None


async def test_turning_device_control_off_during_a_press_ends_every_change(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    device.held = (384, 0)
    task = (await later(entry.runtime_data.media.async_press(NEXT)))[0]
    await reached(device.reached_step)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_CONTROL_ENABLED: False}
    )
    unload = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
    await settle()
    device.release.set()
    await task
    assert await unload
    assert device.media == [(380, NEXT), (384, 0)]
    # It is put back when device control is on again.
    assert record(hass_storage, entry) is not None


async def test_unloading_does_not_wait_for_a_device_that_is_silent(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    device.faults[1] = "no_reply"
    with (
        patch.object(transport, "RESPONSE_TIMEOUT", 10),
        patch.object(media, "STOP_TIMEOUT", 0.05),
    ):
        task = (await later(entry.runtime_data.media.async_press(NEXT)))[0]
        await wait_until(lambda: len(device.media) == 2)
        async with asyncio.timeout(5):
            assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError, match="may or may not"):
        await task
    assert device.media == [(380, NEXT), (384, 0)]
    # The next start puts it back.
    assert record(hass_storage, entry) is not None


async def test_the_end_of_home_assistant_puts_the_function_back(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    device: MediaDevice,
    setup_media: Any,
) -> None:
    entry = await setup_media()
    device.held = (384, 0)
    task = (await later(entry.runtime_data.media.async_press(NEXT)))[0]
    await reached(device.reached_step)
    hass.loop.call_later(0.02, device.release.set)
    await hass.async_stop()
    assert hass.state is CoreState.stopped
    await task
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]


async def test_a_cancelled_caller_does_not_leave_the_function_behind(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    device.held = (384, 0)
    tasks = await later(*(entry.runtime_data.media.async_press(NEXT) for _ in range(2)))
    await reached(device.reached_step)
    for task in tasks:
        task.cancel()
    device.release.set()
    await asyncio.gather(*tasks, return_exceptions=True)
    await idle(entry)
    assert device.media == [(380, NEXT), (384, 0), (380, 6)]


async def test_a_press_that_waited_too_long_is_not_sent(
    device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media()
    with (
        patch.object(media, "PRESS_DEADLINE", 0),
        pytest.raises(HomeAssistantError, match="expired"),
    ):
        await entry.runtime_data.media.async_press(NEXT)
    await idle(entry)
    assert device.media == []


async def test_standby_ends_the_presses_that_wait(
    device: MediaDevice, setup_media: Any
) -> None:
    device.settings["is_on"] = 1
    entry = await setup_media()
    runtime = entry.runtime_data
    device.held = (384, 0)
    tasks = await later(*(runtime.media.async_press(NEXT) for _ in range(3)))
    await reached(device.reached_step)
    standby = (await later(runtime.async_set_power(0)))[0]
    await settle()
    device.release.set()
    results = failures(await asyncio.gather(*tasks, return_exceptions=True))
    await asyncio.gather(standby, return_exceptions=True)
    assert results[0] is None and None not in results[1:]
    assert device.sent == [(380, NEXT), (384, 0), (380, 6), (256, 0)]


@pytest.mark.parametrize(
    "settings,options",
    [
        ({"input_type": 1}, {}),
        ({"input_type": 2}, {}),
        ({"input_type": 3}, {}),
        ({"mode": 1}, {}),
        ({"is_on": 0}, {}),
        ({}, {CONF_CONNECTION_MODE: "fresh"}),
        ({}, {CONF_CONTROL_ENABLED: False}),
    ],
)
async def test_where_the_buttons_are_unavailable(
    hass: HomeAssistant,
    device: MediaDevice,
    setup_control: SetupControl,
    settings: dict[str, object],
    options: dict[str, object],
) -> None:
    device.settings |= settings
    mode = str(options.pop(CONF_CONNECTION_MODE, "persistent"))
    entry = await setup_control(
        device.configure, mode, **{CONF_MEDIA_BUTTON: "button_a", **options}
    )
    entities = entity_ids(hass, entry)
    for key, function in KEYS.items():
        assert hass.states.is_state(entities[key], "unavailable")
        with pytest.raises(HomeAssistantError, match="control is unavailable"):
            await entry.runtime_data.media.async_press(function)
    assert device.media == []


async def test_the_input_decides_at_once(
    hass: HomeAssistant,
    simulation: Simulation,
    device: MediaDevice,
    setup_control: SetupControl,
) -> None:
    entry = await setup_control(
        device.configure, "persistent", **{CONF_MEDIA_BUTTON: "button_a"}
    )
    entity = entity_ids(hass, entry)["media_play_pause"]
    assert not hass.states.is_state(entity, "unavailable")

    # The user turns the knob to OPT while two keys are requested.
    def turn_to_opt() -> None:
        device.settings["input_type"] = 1
        simulation.clients[-1].emit(event_frame(262, input_type=1))

    device.on_command[1] = turn_to_opt
    tasks = await later(*(entry.runtime_data.media.async_press(PLAY) for _ in range(3)))
    results = failures(await asyncio.gather(*tasks, return_exceptions=True))
    await idle(entry)
    assert results[0] is None and None not in results[1:]
    assert hass.states.is_state(entity, "unavailable")
    # The function returns with any input.
    assert device.media == [(380, PLAY), (384, 0), (380, 6)]


async def test_an_unsupported_function_is_refused(setup_media: Any) -> None:
    entry = await setup_media()
    with pytest.raises(HomeAssistantError, match="Unsupported"):
        await entry.runtime_data.media.async_press(6)


async def test_the_entities_follow_the_option(
    hass: HomeAssistant, simulation: Simulation, device: MediaDevice, setup_media: Any
) -> None:
    entry = await setup_media("off")
    assert not KEYS.keys() & entity_ids(hass, entry).keys()
    with pytest.raises(HomeAssistantError, match="control is unavailable"):
        await entry.runtime_data.media.async_press(PLAY)
    await restart(hass, entry, simulation, **{CONF_MEDIA_BUTTON: "button_b"})
    entities = entity_ids(hass, entry)
    assert KEYS.keys() <= entities.keys()
    await press(hass, entities["media_play_pause"])
    await idle(entry)
    assert device.media[0] == (382, PLAY)
    await restart(hass, entry, simulation, **{CONF_MEDIA_BUTTON: "off"})
    assert not KEYS.keys() & entity_ids(hass, entry).keys()
    registry = entity_registry.async_get(hass)
    assert registry.async_get(entities["media_play_pause"]) is None
    assert hass.states.get(entities["media_play_pause"]) is None
