"""Change the USB mode over USB, which ends its own connection.

Recorded: the device does not report the new mode. The interface goes at once and comes
back with the same name and numbers, after 1.2 s in mode 1, and after 11.4 s in mode 0.
Then it cannot be opened for 0.1 s, and the first status followed after about 2 s.
"""

import asyncio
import errno
import logging
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from custom_components.topping_control import (
    coordinator,
    persistent,
    transport,
    usb_link,
)
from custom_components.topping_control.const import CONF_USB
from custom_components.topping_control.peq_edit import BOTH, preamp_edit
from custom_components.topping_control.protocol import CMD_STATUS, CMD_USB_MODE
from custom_components.topping_control.transport import (
    BLUETOOTH,
    USB,
    USB_ANSWER_DELAY,
    USB_RESTART_DELAY,
)

from .conftest import entity_ids, wait_until
from .test_failover import Dac, add_entry, failed, start, taken_over
from .test_failover import dac as dac
from .test_usb_link import fingerprint
from .usb_dac import GET_PROFILES, REGISTERS, UsbDac, UsbPorts, report

CHANGE = (USB, CMD_USB_MODE, {"usb_mode": 0})


@pytest.fixture
def quick() -> Iterator[None]:
    """Shorten the waiting times, but keep an ordinary failure far longer."""
    with patch.multiple(
        persistent,
        USB_RESTART_DELAY=0.4,
        USB_ANSWER_DELAY=0.4,
        PRESENCE_INTERVAL=0.01,
        MIN_REQUEST_INTERVAL=0,
        # Two steps, so that a failure is counted.
        BACKOFF=(60, 60),
    ):
        yield


# With the real USB session, and USB as the only connection


@pytest.fixture
async def device(hass: HomeAssistant, usb_ports: UsbPorts) -> UsbDac:
    device = usb_ports.add()
    device.ready_time = 0.1
    assert device.settings["usb_mode"] == 1
    return device


async def only_usb(hass: HomeAssistant) -> ConfigEntry:
    key = await fingerprint(hass)
    entry = add_entry(hass, {CONF_USB: key}, unique_id=f"usb:{key}")
    assert await hass.config_entries.async_setup(entry.entry_id)
    return entry


@pytest.fixture
async def entry(hass: HomeAssistant, device: UsbDac, quick: None) -> Any:
    entry = await only_usb(hass)
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)
    # Some tests end before the mode is confirmed.
    hass.data.get(coordinator._PENDING, {}).clear()


async def change(entry: ConfigEntry, value: int = 0) -> None:
    await entry.runtime_data.async_set_setting(CMD_USB_MODE, value)


async def test_the_mode_is_confirmed_after_the_restart(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["usb_mode_control"]
    for value, option in ((0, "UAC 1.0"), (1, "UAC 2.0")):
        opened = device.opened
        await change(entry, value)
        # Nothing is shown as changed, or accepted, before a status confirms it.
        assert hass.states.is_state(entity, "unavailable")
        assert not runtime.control_available
        assert await failed(runtime.async_set_mute(1))
        await wait_until(lambda: runtime.control_available)
        assert hass.states.is_state(entity, option)
        # The old interface was not opened again.
        assert device.opened == opened + 1
    assert device.changes == [(0x7109, 0), (0x7109, 1)]
    assert set(runtime.monitor._failures.values()) == {0}


# How the times of the device are shortened, and how long it is away in each mode.
SCALE = 0.05
RESTARTS = {0: 11.4 * SCALE, 1: 1.2 * SCALE}


async def test_the_recorded_times(
    hass: HomeAssistant,
    device: UsbDac,
    entry: ConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mode 0 needs far longer, and is still no lost connection."""
    runtime = entry.runtime_data
    refusals = []
    note = runtime.note_failure

    def note_failure(error: transport.CommunicationError) -> None:
        refusals.append(error.reason)
        note(error)

    def restart(field: str, value: int) -> None:
        device.restart_time = RESTARTS[value]
        device.change(field, value)

    device.on_change = restart
    with (
        patch.multiple(
            persistent,
            USB_RESTART_DELAY=USB_RESTART_DELAY * SCALE,
            USB_ANSWER_DELAY=USB_ANSWER_DELAY * SCALE,
            PRESENCE_INTERVAL=2 * SCALE,
        ),
        patch.object(runtime, "note_failure", note_failure),
    ):
        for value in (0, 1):
            await change(entry, value)
            await wait_until(lambda: runtime.control_available)
            assert runtime.data.raw["usb_mode"] == value
    assert "did not come back" not in caplog.text
    assert "usb_no_access" not in refusals
    assert set(runtime.monitor._failures.values()) == {0}
    assert device.changes == [(0x7109, 0), (0x7109, 1)]


@pytest.mark.parametrize("applied", [True, False])
async def test_an_interface_that_stays(
    device: UsbDac, entry: ConfigEntry, applied: bool
) -> None:
    """Not recorded. It is opened again after the waiting time, and shows what it did."""
    runtime = entry.runtime_data

    def stay(field: str, value: int) -> None:
        if applied:
            device.settings[field] = value
        device.send(report(REGISTERS[field], value))

    device.on_change = stay
    started = asyncio.get_running_loop().time()
    await change(entry)
    await wait_until(lambda: runtime.last_update_success)
    assert asyncio.get_running_loop().time() - started >= 0.4
    assert runtime.data.raw["usb_mode"] == int(not applied)
    assert runtime.control_available == applied
    assert device.changes == [(0x7109, 0)]


async def test_no_answer_at_all(device: UsbDac, entry: ConfigEntry) -> None:
    runtime = entry.runtime_data
    device.on_change = lambda field, value: None
    with patch.object(transport, "RESPONSE_TIMEOUT", 0.1):
        assert await failed(change(entry))
        await wait_until(lambda: runtime.last_update_success)
    # It could still take effect, so nothing else is possible for a while.
    assert runtime.control_state == ("confirming", None)
    assert device.changes == [(0x7109, 0)]


async def test_a_cable_that_is_pulled_before_the_change(
    device: UsbDac, entry: ConfigEntry, usb_ports: UsbPorts
) -> None:
    runtime = entry.runtime_data
    device.unplug()
    await wait_until(lambda: not runtime.last_update_success)
    assert await failed(change(entry))
    assert device.changes == []
    assert not runtime.monitor._usb_restarting


@pytest.mark.parametrize(
    ("product", "number"), [("DX5 II UAC1", "8750"), ("DX5 II", "8751")]
)
async def test_another_name_or_number_in_the_new_mode(
    hass: HomeAssistant,
    device: UsbDac,
    entry: ConfigEntry,
    usb_ports: UsbPorts,
    caplog: pytest.LogCaptureFixture,
    product: str,
    number: str,
) -> None:
    """Such a device is not opened, and is found again when the mode is back."""
    runtime = entry.runtime_data
    plug = usb_ports.plug

    def plug_other(dac: UsbDac, interface: str = "02") -> None:
        dac.product = product
        plug(dac, interface)
        next(usb_ports.devices.glob("*/idProduct")).write_text(f"{number}\n")

    with patch.object(usb_ports, "plug", plug_other):
        await change(entry)
        await wait_until(lambda: "did not come back on USB" in caplog.text)
    assert device.name in usb_ports.plugged
    await asyncio.sleep(0.05)
    warnings = [item for item in caplog.records if item.levelno == logging.WARNING]
    assert len([item for item in warnings if "USB mode" in item.message]) == 1
    assert not runtime.last_update_success
    assert hass.states.is_state(entity_ids(hass, entry)["volume"], "unavailable")
    assert device.opened == 1
    # The user changes the mode back at the device.
    device.product = "DX5 II"
    device.settings["usb_mode"] = 1
    usb_ports.remove(device)
    usb_ports.plug(device)
    await wait_until(lambda: runtime.last_update_success)
    assert runtime.data.raw["usb_mode"] == 1
    assert device.changes == [(0x7109, 0)]


async def test_a_reload_during_the_restart(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    await change(entry)
    assert hass.data[coordinator._PENDING]
    await wait_until(lambda: device.name in device.ports.plugged)
    # An attempt before that would be repeated by Home Assistant.
    await asyncio.sleep(device.ready_time)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await wait_until(lambda: entry.runtime_data.control_available)
    assert entry.runtime_data.data.raw["usb_mode"] == 0
    assert device.changes == [(0x7109, 0)]


@pytest.mark.parametrize("noticed", [False, True])
async def test_an_interface_that_disappears_just_before_the_write(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry, noticed: bool
) -> None:
    """The change counts as sent from _submit() on, although nothing was written.

    The session can notice the lost interface before the write fails, or after it.
    """
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["usb_mode_control"]
    session, loop = runtime.monitor._session, asyncio.get_running_loop()
    write, attempts = usb_link._Link._write, []
    shown: list[tuple[str, bool | None]] = []

    def note(event: Event[EventStateChangedData]) -> None:
        state = event.data["new_state"]
        assert state is not None
        shown.append((state.state, state.attributes.get("pending")))

    remove = async_track_state_change_event(hass, entity, note)

    def disappear(link: usb_link._Link, frames: Any) -> None:
        # In the thread that writes.
        if int.from_bytes(frames[0][0][6:8], "big") != REGISTERS["usb_mode"]:
            write(link, frames)
            return
        attempts.append(session._command)
        loop.call_soon_threadsafe(device.unplug)
        if not noticed:
            raise OSError(errno.ENODEV, "No such device")
        end = time.monotonic() + 2
        while not session._restarted and time.monotonic() < end:
            time.sleep(0.001)
        attempts.append(session._restarted)
        # The other end is closed, so this fails by itself.
        write(link, frames)

    with (
        patch.object(usb_link._Link, "_write", disappear),
        # The first status waits this long after a lost change, less than the window.
        patch.object(persistent, "RECALL_SETTLE", 0.05),
        patch.object(coordinator, "CONFIRMATION_WINDOW", 0.6),
    ):
        with pytest.raises(HomeAssistantError) as error:
            await change(entry)
        assert "write_control" in repr(error.value.__dict__)
        assert attempts == [CMD_USB_MODE, True][: 1 + noticed]
        assert not runtime.control_available
        device.ports.plug(device)
        await wait_until(lambda: runtime.last_update_success)
        # The old mode proves nothing yet: the change could still take effect.
        assert runtime.data.raw["usb_mode"] == 1
        assert runtime.control_state == ("confirming", None)
        await wait_until(lambda: runtime.control_available)
        await hass.async_block_till_done()
    remove()
    assert hass.states.is_state(entity, "UAC 2.0")
    # The new mode was shown only as requested, until the change failed.
    assert shown == [("UAC 1.0", True), ("unavailable", None), ("UAC 2.0", False)]
    # Neither at that time nor later.
    assert len(attempts) == 1 + noticed
    assert device.changes == []


@pytest.fixture
def reads_peq(monkeypatch: pytest.MonkeyPatch) -> None:
    # Most other tests never query the PEQ.
    monkeypatch.setattr(transport, "PEQ_ATTEMPTS", 3)


@pytest.mark.parametrize("ours", [False, True])
@pytest.mark.parametrize("rest", [False, True])
async def test_a_new_mode_during_an_upload(
    device: UsbDac, reads_peq: None, entry: ConfigEntry, ours: bool, rest: bool
) -> None:
    """The mode does not wait for the profiles, and the next connection knows nothing.

    Not recorded: what the device does with the rest of the upload.
    """
    runtime = entry.runtime_data
    await wait_until(lambda: runtime.peq.shown is not None and not runtime.peq.stale)
    old, begun = device.upload_reports(), asyncio.Event()

    def begin() -> None:
        device.on_get_profiles = device.upload
        device.send(*old[:60])
        if rest:
            device.old_changes = old[60:]
        begun.set()

    if ours:
        device.on_get_profiles = begin
        # Another program has changed a filter, so the profiles are read again.
        device.hold(0x9105, 1)
    else:
        begin()
    await begun.wait()
    session = runtime.monitor._session
    await wait_until(lambda: session._decoder._arriving)
    await change(entry)
    await wait_until(lambda: runtime.control_available)
    assert runtime.data.raw["usb_mode"] == 0
    await wait_until(lambda: not runtime.peq.stale)
    decoder = runtime.monitor._session._decoder
    assert decoder is not session._decoder
    assert (decoder._expected, decoder._arriving, decoder.uploading) == (
        0,
        False,
        False,
    )
    # So a change of the PEQ does not wait for an upload that will never end.
    with patch.object(usb_link, "UPLOAD_LOST", 60):
        async with asyncio.timeout(3):
            await runtime.async_change_peq(preamp_edit(1, BOTH, gain=-3))
    changes = [item for item in device.changes if item[0] != GET_PROFILES]
    assert changes[0] == (0x7109, 0)
    assert {register for register, _ in changes[1:]} == set(range(0x9C01, 0x9C05))


# With Bluetooth as the other connection


@pytest.fixture
def restarting(dac: Dac, quick: None, monkeypatch: pytest.MonkeyPatch) -> None:
    ended_by = usb_link.UsbSession.capabilities.ended_by
    capabilities = transport.Capabilities(peq=False, levels=False, ended_by=ended_by)
    monkeypatch.setattr(transport._SESSIONS[USB], "capabilities", capabilities)
    dac.raw["usb_mode"] = 1


@pytest.fixture
async def both(hass: HomeAssistant, dac: Dac, restarting: None) -> ConfigEntry:
    return await start(hass, dac)


def replug(dac: Dac) -> None:
    dac.plug += 1
    dac.plugged = True


@pytest.mark.parametrize("fault", [None, "lost", "dropped"])
async def test_a_short_restart_does_not_switch_to_bluetooth(
    dac: Dac, both: ConfigEntry, fault: str | None
) -> None:
    runtime = both.runtime_data
    if fault is None:
        await change(both)
        dac.plugged = False
    else:
        dac.faults[CMD_USB_MODE] = fault
        with patch.object(coordinator, "CONFIRMATION_WINDOW", 0.5):
            await failed(change(both))
    await asyncio.sleep(0.1)
    assert dac.kinds == [USB]
    replug(dac)
    await taken_over(both, dac, USB)
    assert dac.kinds == [USB, USB]
    assert runtime.switches == 0
    assert set(runtime.monitor._failures.values()) == {0}
    assert dac.changes == [CHANGE]
    assert runtime.data.raw["usb_mode"] == int(fault == "dropped")
    # Without the change, it could still take effect for a while.
    assert runtime.control_available == (fault != "dropped")
    # But not for longer, and without another change or a poll.
    await wait_until(lambda: runtime.control_available)
    assert dac.changes == [CHANGE]


async def test_bluetooth_takes_over_if_usb_stays_away(
    dac: Dac, both: ConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """Also if the device has another name or number in the new mode."""
    runtime = both.runtime_data
    loop = asyncio.get_running_loop()
    started = loop.time()
    await change(both)
    dac.plugged = False
    await taken_over(both, dac, BLUETOOTH)
    assert loop.time() - started >= 0.4
    assert "did not come back on USB" in caplog.text
    # The status over Bluetooth confirms the mode, which can be changed back there.
    assert runtime.control_available
    assert runtime.data.raw["usb_mode"] == 0
    with patch.object(persistent, "RETURN_AFTER", 0.05):
        await change(both, 1)
        replug(dac)
        await taken_over(both, dac, USB)
    assert dac.kinds == [USB, BLUETOOTH, USB]
    assert dac.changes == [CHANGE, (BLUETOOTH, CMD_USB_MODE, {"usb_mode": 1})]


@pytest.mark.parametrize("lasts", [False, True])
async def test_a_first_attempt_that_is_too_early(
    dac: Dac, both: ConfigEntry, lasts: bool
) -> None:
    """USB is tried again before Bluetooth, but not without an end."""
    monitor = both.runtime_data.monitor
    with patch.object(persistent, "BACKOFF", (0.2, 60)):
        await change(both)
        dac.plugged = False
        # So late that Bluetooth would be due before the second attempt.
        await asyncio.sleep(0.3)
        dac.refused[USB] = "usb_no_access"
        replug(dac)
        await wait_until(lambda: monitor._usb_back)
        await asyncio.sleep(0.05)
        assert not both.runtime_data.last_update_success
        if not lasts:
            dac.refused.clear()
        await taken_over(both, dac, BLUETOOTH if lasts else USB)
    assert dac.kinds == [USB, BLUETOOTH if lasts else USB]
    assert set(monitor._failures.values()) == {0}
    assert not monitor._usb_restarting
    assert dac.changes == [CHANGE]


async def test_bluetooth_takes_over_if_usb_is_back_but_silent(
    dac: Dac, both: ConfigEntry
) -> None:
    """An attempt that lasts longer than the waiting time is an ordinary failure."""
    monitor = both.runtime_data.monitor
    with patch.object(transport, "RESPONSE_TIMEOUT", 0.6):
        await change(both)
        dac.faults[CMD_STATUS] = "silent"
        replug(dac)
        await taken_over(both, dac, BLUETOOTH)
    assert dac.kinds == [USB, USB, BLUETOOTH]
    assert monitor._failures[monitor.targets[0]] == 1
    assert not monitor._usb_restarting
    assert dac.changes == [CHANGE]


@pytest.mark.parametrize("restarts", [True, False])
async def test_the_look_before_the_change_failed(
    hass: HomeAssistant, dac: Dac, restarting: None, restarts: bool
) -> None:
    """The first look after it is then what a new interface is compared with."""
    dac.look_error = OSError()
    entry = add_entry(hass, connection=USB)
    assert await hass.config_entries.async_setup(entry.entry_id)
    monitor = entry.runtime_data.monitor
    assert monitor._usb_seen is None
    loop = asyncio.get_running_loop()
    started = loop.time()
    if restarts:
        dac.plugged = False
        await change(entry)
        await asyncio.sleep(0.1)
        assert dac.kinds == [USB]
        replug(dac)
    else:
        await change(entry)
    await taken_over(entry, dac, USB)
    # The old interface is not opened before the waiting time is over.
    assert (loop.time() - started < 0.4) == restarts
    assert dac.kinds == [USB, USB]
    assert dac.changes == [CHANGE]


async def test_a_manual_reconnect_ends_the_wait(
    dac: Dac, both: ConfigEntry, caplog: pytest.LogCaptureFixture
) -> None:
    """A later loss has nothing to do with the restart."""
    monitor = both.runtime_data.monitor
    with patch.object(persistent, "USB_RESTART_DELAY", 60):
        await change(both)
        await wait_until(lambda: monitor._retry_waiting)
        monitor.reconnect()
        await taken_over(both, dac, USB)
        assert not monitor._usb_restarting
        # Bluetooth was held for the restart only.
        monitor._not_before = dict.fromkeys(monitor.targets, 0.0)
        dac.lose(USB)
        await taken_over(both, dac, BLUETOOTH)
    assert monitor._failures[monitor.targets[0]] == 1
    assert "did not come back on USB" not in caplog.text


async def test_the_restart_is_not_a_failed_return(dac: Dac, both: ConfigEntry) -> None:
    monitor = both.runtime_data.monitor
    with (
        patch.object(persistent, "RETURN_AFTER", 0.05),
        patch.object(persistent, "BACKOFF", (0.01, 0.01)),
    ):
        dac.lose(USB)
        await taken_over(both, dac, BLUETOOTH)
        replug(dac)
        await taken_over(both, dac, USB)
    assert monitor._returning
    await change(both)
    replug(dac)
    await taken_over(both, dac, USB)
    assert monitor._return_wait == persistent.RETURN_WAITS[0]
    assert monitor._return_at == 0


async def test_a_change_that_was_not_sent_is_an_ordinary_loss(
    dac: Dac, both: ConfigEntry
) -> None:
    dac.faults[CMD_USB_MODE] = "unsent"
    assert await failed(change(both))
    # At once, although USB is away.
    with patch.object(persistent, "USB_RESTART_DELAY", 60):
        await taken_over(both, dac, BLUETOOTH)
    assert dac.changes == []


async def test_the_loss_after_the_restart_is_an_ordinary_one(
    dac: Dac, both: ConfigEntry
) -> None:
    await change(both)
    replug(dac)
    await taken_over(both, dac, USB)
    monitor = both.runtime_data.monitor
    dac.lose(USB)
    await taken_over(both, dac, BLUETOOTH)
    assert monitor._failures[monitor.targets[0]] == 1
    assert dac.changes == [CHANGE]


async def test_over_bluetooth_the_connection_stays(
    hass: HomeAssistant, dac: Dac, quick: None
) -> None:
    dac.raw["usb_mode"] = 1
    entry = await start(hass, dac, BLUETOOTH)
    await change(entry)
    assert entry.runtime_data.control_available
    assert dac.kinds == [BLUETOOTH]
    assert dac.changes == [(BLUETOOTH, CMD_USB_MODE, {"usb_mode": 0})]
