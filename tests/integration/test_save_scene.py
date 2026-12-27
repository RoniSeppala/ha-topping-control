"""Exercise the action that overwrites a scene of the device."""

import asyncio
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import probatio
import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry

from custom_components.topping_control import coordinator, persistent, transport
from custom_components.topping_control.const import (
    CONF_CONNECTION_MODE,
    CONF_CONTROL_ENABLED,
    CONF_MONITORING_ENABLED,
    DOMAIN,
)

from .conftest import (
    ADDRESS,
    SECOND,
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
    wait_until,
)
from .test_recall import MUTE, UNMUTE, RecallDevice, press
from .test_requests import MODES, hold

SAVES = {"c1": 401, "c2": 402}
RECALLS = {401: 302, 402: 304}
# What a recall was seen to bring back (docs/control-protocol.md). The selected PEQ
# slot belongs to it too, but this device always reports the same one.
STORED = (
    "volume",
    "input_type",
    "output_type",
    "input_options",
    "output_options",
    "volume_memory_mode",
    "brightness_type",
)
UNKNOWN = "may or may not have been overwritten"


class SceneDevice(RecallDevice):
    """Store the present settings, and answer as recorded or in a wrong way."""

    def __init__(self) -> None:
        super().__init__()
        # What differs from the recorded reply.
        self.reply: dict[str, object] = {}
        self.drops = False
        # Sent between the command and its reply.
        self.frames: list[bytes] = []
        # The next status is not answered, or is followed by this event.
        self.holds_status = False
        self.after_status: dict[str, int] = {}

    def configure(self, gatt: SimulatedGatt) -> None:
        super().configure(gatt)
        base = gatt.client.write_gatt_char.side_effect

        async def transmit(
            characteristic: Any, payload: bytes, *, response: bool
        ) -> None:
            request = decode_request(payload)
            command = request["cmd"]
            if command == 278 and self.holds_status:
                self.holds_status = False
                self.reached_step.set()
                return
            if command == 278 and self.after_status:
                event, self.after_status = self.after_status, {}
                await base(characteristic, payload, response=response)
                self.settings.update(event)
                field = next(iter(event))
                gatt.emit(
                    event_frame({"volume": 258, "output_type": 264}[field], **event)
                )
                return
            if command not in RECALLS:
                await base(characteristic, payload, response=response)
                return
            step = (command, 0)
            self.sent.append(step)
            gatt.expected_setters.append(step)
            self.recalled[RECALLS[command]] = {
                field: self.settings[field] for field in STORED
            }
            if step == self.held:
                self.reached_step.set()
                await self.release.wait()
            if self.drops:
                await gatt.disconnect()
                return
            for frame in self.frames:
                gatt.emit(frame)
            if step not in self.unanswered:
                gatt.emit(response_frame({**request, "type": 1, **self.reply}))

        gatt.client.write_gatt_char.side_effect = transmit


@pytest.fixture(autouse=True)
def short_waits() -> Iterator[None]:
    with (
        patch.object(transport, "SCENE_SETTLE", 0.1),
        patch.object(transport, "RECALL_SETTLE", 0.01),
        patch.object(transport, "RESPONSE_TIMEOUT", 0.3),
        patch.object(persistent, "BACKOFF", (0.05,)),
        patch.object(persistent, "EVENT_DEBOUNCE", 0.01),
        patch.object(persistent, "MIN_REQUEST_INTERVAL", 0.01),
        patch.object(coordinator, "CONTROL_RECOVERY_DELAY", 0.05),
    ):
        yield


def device_of(hass: HomeAssistant, *entries: ConfigEntry) -> dict[str, object]:
    registry = device_registry.async_get(hass)
    return {
        "device_id": [
            device.id
            for entry in entries
            for device in device_registry.async_entries_for_config_entry(
                registry, entry.entry_id
            )
        ]
    }


async def save(hass: HomeAssistant, target: dict[str, object], scene: object) -> None:
    await hass.services.async_call(
        DOMAIN, "save_scene", {**target, "scene": scene}, blocking=True
    )


def states(hass: HomeAssistant) -> dict[str, str]:
    # The time of the last status is the only state that may change.
    return {
        state.entity_id: state.state
        for state in hass.states.async_all()
        if state.attributes.get("device_class") != "timestamp"
    }


@MODES
@pytest.mark.parametrize("scene", SAVES)
@pytest.mark.parametrize("mute", [0, 1])
async def test_a_device_saves_once_and_nothing_changes(
    hass: HomeAssistant,
    mode: str,
    scene: str,
    mute: int,
    simulation: Simulation,
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    device.mute = mute
    # Louder than any limit: nothing is recalled, so none is needed.
    device.settings["volume"] = 0
    entry = await setup_control(device.configure, mode)
    if mode == "persistent":
        # The first PEQ reply can arrive after the setup, and must not change a state
        # during the save.
        entities = entity_ids(hass, entry)
        await wait_until(
            lambda: all(
                states(hass)[entities[key]] != "unknown"
                for key in ("peq_index_control", "peq_boost")
            )
        )
    before, settings = states(hass), dict(device.settings)
    # All six buttons of the device are targets.
    await save(hass, device_of(hass, entry), scene)
    assert device.sent == [(SAVES[scene], 0)]
    assert (device.settings, device.mute) == (settings, mute)
    assert states(hass) == before
    assert entry.runtime_data.control_available
    # The status was read directly before the command, and not after it.
    assert simulation.clients[-1].commands[-2:] == [278, SAVES[scene]]


@MODES
@pytest.mark.parametrize("key", ["scene_c1", "scene_c2", "button_a", "status"])
async def test_every_button_of_the_device_can_be_the_target(
    hass: HomeAssistant, mode: str, key: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    if key == "status":
        key = "retrieve_status" if mode == "fresh" else "reconnect"
    # The button does not choose the scene.
    await save(hass, {"entity_id": entity_ids(hass, entry)[key]}, "c2")
    assert device.sent == [(402, 0)]


@MODES
@pytest.mark.parametrize("scene", SAVES)
async def test_a_saved_scene_can_be_recalled(
    hass: HomeAssistant, mode: str, scene: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    device.mute = 1
    device.settings |= {"volume": 140, "brightness_type": 2, "input_options": 7}
    entry = await setup_control(device.configure, mode)
    entities = entity_ids(hass, entry)
    await save(hass, device_of(hass, entry), scene)
    saved = {field: device.settings[field] for field in STORED}
    device.settings |= {
        "volume": 180,
        "input_type": 1,
        "output_type": 6,
        "input_options": 15,
        "output_options": 65,
        "volume_memory_mode": 1,
        "brightness_type": 0,
    }
    await entry.runtime_data.async_request_refresh()
    await wait_until(lambda: hass.states.is_state(entities["volume"], "-90.0"))
    await press(hass, entities[f"scene_{scene}"])
    assert {field: device.settings[field] for field in STORED} == saved
    assert hass.states.is_state(entities["volume"], "-70.0")
    assert device.sent == [(SAVES[scene], 0), (RECALLS[SAVES[scene]], 0)]
    assert device.mute == 1


@MODES
async def test_the_present_settings_count_and_not_the_shown_ones(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    # Changed at the device, without an event.
    device.settings["volume"] = 120
    await save(hass, device_of(hass, entry), "c1")
    assert device.recalled[302]["volume"] == 120
    assert hass.states.is_state(entity_ids(hass, entry)["volume"], "-60.0")


@MODES
@pytest.mark.parametrize(
    ("settings", "options", "message", "key"),
    [
        ({}, {CONF_CONTROL_ENABLED: False}, "is unavailable", "control_unavailable"),
        ({"is_on": 0}, {}, "is unavailable", "control_unavailable"),
        ({"mcu_version": 612}, {}, "is unavailable", "control_unavailable"),
        (
            {"mode": 1, "output_type": 6, "volume": 0},
            {},
            "fixed DAC mode is unverified",
            "dac_action",
        ),
    ],
)
async def test_untested_states_are_refused(
    hass: HomeAssistant,
    mode: str,
    settings: dict[str, object],
    options: dict[str, object],
    message: str,
    key: str,
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    device.settings |= settings
    entry = await setup_control(device.configure, mode, **options)
    with pytest.raises(HomeAssistantError, match=message) as failure:
        await save(hass, device_of(hass, entry), "c1")
    assert failure.value.translation_key == key
    # Home Assistant skips a button that is unavailable, as in every other action.
    await save(hass, {"entity_id": entity_ids(hass, entry)["scene_c1"]}, "c1")
    assert device.sent == []


@MODES
@pytest.mark.parametrize(
    "change", [{"is_on": 0}, {"bt_version": 261}, {"mode": 1, "output_type": 6}]
)
async def test_a_state_that_is_not_shown_yet_is_refused(
    hass: HomeAssistant,
    mode: str,
    change: dict[str, object],
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    device.settings |= change
    if "mode" in change:
        device.settings["volume"] = 0
    with pytest.raises(HomeAssistantError) as failure:
        await save(hass, device_of(hass, entry), "c1")
    assert UNKNOWN not in str(failure.value)
    assert device.sent == []


@MODES
async def test_no_connection(
    hass: HomeAssistant,
    mode: str,
    simulation: Simulation,
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    runtime = entry.runtime_data
    simulation.connect.side_effect = TimeoutError()
    if mode == "fresh":
        await runtime.async_request_refresh()
    else:
        await simulation.clients[-1].disconnect()
    assert not runtime.last_update_success
    with pytest.raises(HomeAssistantError, match="control is unavailable"):
        await save(hass, device_of(hass, entry), "c1")
    assert device.sent == []


@MODES
async def test_paused_monitoring_sends_nothing(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(
        device.configure, mode, **{CONF_MONITORING_ENABLED: False}
    )
    # No button is available, so Home Assistant does not run the action.
    await save(hass, device_of(hass, entry), "c1")
    with pytest.raises(HomeAssistantError, match="control is unavailable"):
        await entry.runtime_data.async_save_scene(401)
    assert device.sent == []


@MODES
async def test_an_old_status_is_refused(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    with (
        patch.object(transport, "CONTROL_STATUS_MAX_AGE", -1),
        pytest.raises(HomeAssistantError, match="safety status expired") as failure,
    ):
        await save(hass, device_of(hass, entry), "c1")
    assert UNKNOWN not in str(failure.value)
    assert device.sent == []


@MODES
@pytest.mark.parametrize(
    ("unanswered", "drops", "reply"),
    [
        (True, False, {}),
        (False, True, {}),
        (False, False, {"errcode": 1}),
        (False, False, {"errmsg": "full"}),
        (False, False, {"data": {"scene": 1}}),
        (False, False, {"cmd": 302}),
        (False, False, {"session_id": 99}),
    ],
)
async def test_an_unknown_result_is_reported_and_never_sent_again(
    hass: HomeAssistant,
    mode: str,
    unanswered: bool,
    drops: bool,
    reply: dict[str, object],
    simulation: Simulation,
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    device.drops, device.reply = drops, reply
    if unanswered:
        device.unanswered = {(401, 0)}
    with pytest.raises(HomeAssistantError, match=UNKNOWN) as failure:
        await save(hass, device_of(hass, entry), "c1")
    assert failure.value.translation_key == "maybe_saved"
    failed = len(simulation.clients)
    await wait_until(
        lambda: (
            len(simulation.clients) > failed and entry.runtime_data.control_available
        )
    )
    await asyncio.sleep(0.05)
    assert device.sent == [(401, 0)]
    # Only a new request saves again.
    device.drops, device.reply, device.unanswered = False, {}, set()
    await save(hass, device_of(hass, entry), "c1")
    assert device.sent == [(401, 0)] * 2


@MODES
@pytest.mark.parametrize("end", ["cancel", "unload"])
async def test_an_interrupted_save_has_an_unknown_result(
    hass: HomeAssistant, mode: str, end: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    runtime = entry.runtime_data
    task = await hold(device, (401, 0), save(hass, device_of(hass, entry), "c1"))
    intent = runtime._intent
    if end == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(HomeAssistantError, match=f"{UNKNOWN}.*is stopping"):
            await task
    assert intent.error.translation_key == "maybe_saved"
    device.release.set()
    await asyncio.sleep(0.1)
    assert device.sent == [(401, 0)]


@MODES
@pytest.mark.parametrize("end", ["cancel", "unload"])
async def test_an_interruption_before_the_command_saves_nothing(
    hass: HomeAssistant, mode: str, end: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    runtime = entry.runtime_data
    device.holds_status = True
    task = asyncio.create_task(save(hass, device_of(hass, entry), "c1"))
    await reached(device.reached_step)
    intent = runtime._intent
    assert intent is not None and not intent.submitted
    if end == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert await hass.config_entries.async_unload(entry.entry_id)
        with pytest.raises(HomeAssistantError, match="is stopping") as failure:
            await task
        assert UNKNOWN not in str(failure.value)
    assert intent.error is None or intent.error.translation_key != "maybe_saved"
    await asyncio.sleep(0.1)
    assert device.sent == []


@MODES
@pytest.mark.parametrize("event", [{"volume": 130}, {"output_type": 6}])
async def test_a_change_at_the_device_before_the_command_saves_nothing(
    hass: HomeAssistant,
    mode: str,
    event: dict[str, int],
    setup_control: SetupControl,
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode)
    device.after_status = event
    with pytest.raises(HomeAssistantError, match="state_mismatch") as failure:
        await save(hass, device_of(hass, entry), "c1")
    assert not device.after_status
    assert UNKNOWN not in str(failure.value)
    await asyncio.sleep(0.1)
    assert device.sent == []


@MODES
async def test_nothing_is_saved_during_another_change(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode, max_volume_hpa_bal=100)
    runtime, target = entry.runtime_data, device_of(hass, entry)
    first = await hold(device, (274, 2), runtime.async_set_setting(274, 2))
    with pytest.raises(HomeAssistantError, match="in progress"):
        await save(hass, target, "c1")
    device.release.set()
    await first
    # A volume request waits a moment for a newer one before it is sent.
    volume = asyncio.create_task(runtime.async_set_volume(-80))
    await asyncio.sleep(0)
    with pytest.raises(HomeAssistantError, match="in progress"):
        await save(hass, target, "c1")
    await volume
    assert device.sent == [(274, 2), (258, 160)]


@MODES
@pytest.mark.parametrize("step", [MUTE, (302, 0), UNMUTE])
async def test_a_temporary_mute_is_never_saved(
    hass: HomeAssistant, mode: str, step: tuple[int, int], setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(
        device.configure, mode, loud_changes="limits", max_volume_hpa_bal=100
    )
    recall = await hold(device, step, entry.runtime_data.async_run_action(302))
    with pytest.raises(HomeAssistantError, match="in progress"):
        await save(hass, device_of(hass, entry), "c2")
    device.release.set()
    await recall
    assert device.sent == [MUTE, (302, 0), UNMUTE]


@MODES
async def test_only_mute_waits_for_a_save(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, mode, max_volume_hpa_bal=100)
    runtime = entry.runtime_data
    task = await hold(device, (401, 0), save(hass, device_of(hass, entry), "c1"))
    for request in (
        runtime.async_set_setting(274, 0),
        runtime.async_set_volume(-90),
        runtime.async_run_action(302),
        runtime.async_save_scene(401),
        runtime.async_save_scene(402),
    ):
        with pytest.raises(HomeAssistantError, match="in progress"):
            await request
    mute = asyncio.create_task(runtime.async_set_mute(1))
    await asyncio.sleep(0)
    device.release.set()
    await asyncio.gather(task, mute)
    assert device.sent == [(401, 0), MUTE]
    assert device.mute == 1
    assert hass.states.is_state(entity_ids(hass, entry)["mute_control"], "on")


@MODES
async def test_mute_behind_a_failed_save_is_reported_as_not_sent(
    hass: HomeAssistant, mode: str, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    device.reply = {"errcode": 1}
    entry = await setup_control(device.configure, mode)
    task = await hold(device, (401, 0), save(hass, device_of(hass, entry), "c1"))
    mute = asyncio.create_task(entry.runtime_data.async_set_mute(1))
    await asyncio.sleep(0)
    device.release.set()
    with pytest.raises(HomeAssistantError, match=UNKNOWN):
        await task
    # An unknown result ends the session, and nothing is sent over a new one.
    with pytest.raises(HomeAssistantError, match="control is unavailable"):
        await mute
    await wait_until(lambda: entry.runtime_data.control_available)
    assert device.sent == [(401, 0)]


async def test_a_change_at_the_device_during_a_save_is_shown(
    hass: HomeAssistant, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure, "persistent")
    task = await hold(device, (401, 0), save(hass, device_of(hass, entry), "c1"))
    device.settings["volume"] = 130
    device.frames = [event_frame(258, volume=130)]
    device.release.set()
    # The reply still says that the scene was saved.
    await task
    volume = entity_ids(hass, entry)["volume"]
    await wait_until(lambda: hass.states.is_state(volume, "-65.0"))
    assert entry.runtime_data.control_available
    assert device.sent == [(401, 0)]


@pytest.mark.parametrize("data", [{}, {"scene": "c3"}, {"scene": "C1"}, {"scene": 1}])
async def test_the_scene_must_be_named(
    hass: HomeAssistant, data: dict[str, object], setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure)
    with pytest.raises(probatio.Invalid):
        await hass.services.async_call(
            DOMAIN, "save_scene", {**device_of(hass, entry), **data}, blocking=True
        )
    assert device.sent == []


async def test_other_targets_and_requests_save_nothing(
    hass: HomeAssistant, setup_control: SetupControl
) -> None:
    device = SceneDevice()
    entry = await setup_control(device.configure)
    entities, runtime = entity_ids(hass, entry), entry.runtime_data
    hass.states.async_set("button.other", "unknown")
    # Home Assistant passes only the buttons of this integration.
    for entity_id in ("button.other", entities["volume"], entities["mute_control"]):
        await save(hass, {"entity_id": entity_id}, "c1")
    for request in (
        runtime.async_run_action(401),
        runtime.async_set_setting(401, 0),
        runtime.async_save_scene(302),
        runtime.async_save_scene(403),
    ):
        with pytest.raises(HomeAssistantError, match="Unsupported"):
            await request
    assert device.sent == []
    hass.states.async_remove("button.other")


@MODES
async def test_every_device_is_checked_before_the_first_save(
    hass: HomeAssistant,
    mode: str,
    simulation: Simulation,
    setup_control: SetupControl,
) -> None:
    devices = {ADDRESS: SceneDevice(), SECOND: SceneDevice()}

    def configure(gatt: SimulatedGatt) -> None:
        devices[gatt.client.address].configure(gatt)

    first = await setup_control(configure, mode)
    advertise(hass, SECOND)
    second = create_entry(
        hass, SECOND, options={CONF_CONTROL_ENABLED: True, CONF_CONNECTION_MODE: mode}
    )
    assert await hass.config_entries.async_setup(second.entry_id)
    target = device_of(hass, first, second)
    await save(hass, target, "c2")
    assert [device.sent for device in devices.values()] == [[(402, 0)]] * 2
    running = await hold(
        devices[SECOND], (274, 2), second.runtime_data.async_set_setting(274, 2)
    )
    with pytest.raises(HomeAssistantError, match="in progress"):
        await save(hass, target, "c1")
    devices[SECOND].release.set()
    await running
    assert devices[ADDRESS].sent == [(402, 0)]
    assert devices[SECOND].sent == [(402, 0), (274, 2)]
    # An unknown result ends the action. Home Assistant passes the targets in any
    # order, so either device can be the first one.
    for device in devices.values():
        device.sent.clear()
        device.reply = {"errcode": 1}
    with pytest.raises(HomeAssistantError, match=UNKNOWN):
        await save(hass, target, "c1")
    assert [step for device in devices.values() for step in device.sent] == [(401, 0)]
    assert await hass.config_entries.async_unload(second.entry_id)
