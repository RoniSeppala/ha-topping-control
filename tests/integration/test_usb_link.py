"""Connect to a simulated DX5 II through files like those of Linux."""

import asyncio
import errno
import gc
import hashlib
import hmac
import json
import logging
import os
import socket
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.topping_control import transport, usb_link, usb_protocol
from custom_components.topping_control.protocol import (
    ACTION_COMMANDS,
    CMD_BALANCE,
    CMD_BUTTON_A,
    CMD_CROSSFEED,
    CMD_INPUT,
    CMD_LINE_OUT,
    CMD_MUTE,
    CMD_OUTPUT,
    CMD_POWER,
    CMD_SAVE_SCENE_1,
    CMD_SCENE_1,
    CMD_VOLUME,
    CMD_VOLUME_MEMORY,
    CONTROL_ARGUMENTS,
    SAVE_COMMANDS,
    SCENE_COMMANDS,
    DeviceStatus,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
)

from . import test_persistent, usb_bridge
from .conftest import Simulation, wait_until
from .usb_dac import (
    EMPTY,
    EVIDENCE,
    NAMES,
    OTHER_SERIAL,
    REGISTERS,
    REQUEST,
    SERIAL,
    UsbDac,
    UsbPorts,
    report,
    write_frame,
)

STATUS: dict[str, Any] = EVIDENCE["bluetooth_status"]
VOLUME = 0x7102
# What the hardware session has written, and what the device reported after each.
WRITES: dict[str, Any] = json.loads(
    (
        Path(__file__).parents[1] / "unit/fixtures/dx5_ii_usb_write_evidence.json"
    ).read_bytes()
)
# Written in the session, and not allowed: the device replaced them with another function.
REFUSED = {
    *((register, value) for register in (0x7118, 0x7123, 0x7124) for value in (10, 12)),
    *((0x713D, 10), (0x713D, 12)),
}
# 0 and 1 were tested, but are not in the recording.
RECORDED: dict[int, list[int]] = {0x7121: [0, 1]}
for _item in WRITES["writes"]:
    _data = bytes.fromhex(_item["sent"])
    _place = (
        int.from_bytes(_data[5:7], "big"),
        int.from_bytes(_data[7:11], "big", signed=True),
    )
    if _place not in REFUSED:
        RECORDED.setdefault(_place[0], []).append(_place[1])
# Tested in a later session, but not recorded.
LATER: dict[str, tuple[int, ...]] = {
    # Bluetooth audio.
    "audio_bt_enable": (0, 2),
    # aptX.
    "aptx_enable": (0, 1),
    # Line mode.
    "mode": (0, 1),
    # Power trigger, 12 V.
    "power_trigger": (1,),
}


def resources() -> tuple[int, int]:
    """Count the threads and open files of this process."""
    gc.collect()
    return threading.active_count(), len(os.listdir("/proc/self/fd"))


@pytest.fixture(autouse=True)
async def nothing_is_left(
    hass: HomeAssistant, usb_ports: UsbPorts
) -> AsyncIterator[None]:
    """Every test must end without a thread and without an open file."""
    # These threads stay, so they start before the count.
    await asyncio.gather(
        *(hass.async_add_executor_job(time.sleep, 0.01) for _ in range(20))
    )
    await usb_link.async_fingerprint_key(hass)
    before = resources()
    yield
    await usb_ports.close()
    await hass.async_block_till_done()
    names = [thread.name for thread in threading.enumerate()]
    assert not [name for name in names if "topping" in name]
    assert resources() <= before


@pytest.fixture
def dac(usb_ports: UsbPorts) -> UsbDac:
    return usb_ports.add()


async def fingerprint(hass: HomeAssistant, serial: bytes = SERIAL) -> str:
    key = await usb_link.async_fingerprint_key(hass)
    return hmac.new(key, serial, hashlib.sha256).hexdigest()


class Watched(usb_link.UsbSession):
    """A session that keeps what it passes on."""

    def __init__(self) -> None:
        self.events: list[StatusEvent] = []
        self.unrecognised: list[UnrecognisedEvent] = []
        self.ended = 0
        super().__init__(
            self.events.append, self._count, on_unrecognised=self.unrecognised.append
        )

    def _count(self) -> None:
        self.ended += 1


@asynccontextmanager
async def connected(
    hass: HomeAssistant, serial: bytes = SERIAL
) -> AsyncIterator[Watched]:
    session = Watched()
    target = transport.Target(transport.USB, await fingerprint(hass, serial))
    async with transport.async_persistent_session(
        hass, target, session, strict_cleanup=True
    ):
        yield session


def accept(_: DeviceStatus) -> None:
    """Allow every state."""


def forbidden(_: DeviceStatus) -> None:
    pytest.fail("Something was sent")


async def control(
    session: transport.DeviceSession,
    command: int = CMD_VOLUME,
    value: int = 182,
    submitted: Callable[[DeviceStatus], None] = accept,
    policy: Callable[[DeviceStatus], None] = accept,
) -> DeviceStatus:
    return await session.set_control(
        command, value, lambda: True, policy, submitted, verify_on_session=True
    )


# Finding


async def test_only_the_control_interface_of_a_dx5_ii_is_found(
    hass: HomeAssistant, usb_ports: UsbPorts
) -> None:
    assert await usb_link.async_devices(hass) == []
    dac = usb_ports.add()
    assert await usb_link.async_devices(hass) == [
        usb_link.UsbDevice("hidraw0", "0:0", "1:1")
    ]
    port = next(usb_ports.devices.iterdir())
    for path, wrong in (
        (port / "idVendor", "152b"),
        (port / "idProduct", "8751"),
        *((port / "product", name) for name in ("DX5", "DX5 II Pro", "dx5 ii", "")),
        (next(port.glob("*/bInterfaceNumber")), "03"),
    ):
        right = path.read_text()
        path.write_text(wrong + "\n")
        assert await usb_link.async_devices(hass) == [], path
        path.write_bytes(b"\xff\xfe")
        assert await usb_link.async_devices(hass) == []
        path.unlink()
        assert await usb_link.async_devices(hass) == []
        path.write_text(right)
    assert len(await usb_link.async_devices(hass)) == 1
    assert dac.opened == 0


async def test_a_device_differs_after_every_new_connection(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    """Linux gives it the same name and node again if it returns quickly."""
    seen = await usb_link.async_devices(hass)
    assert await usb_link.async_devices(hass) == seen
    for _ in range(3):
        usb_ports.remove(dac)
        usb_ports.plug(dac)
        (device,) = await usb_link.async_devices(hass)
        assert (device.name, device.number) == (seen[0].name, seen[0].number)
        assert device not in seen
        seen.append(device)
    assert SERIAL.rstrip(b"\0").decode() not in repr(seen)


@pytest.mark.parametrize("file", ["busnum", "devnum"])
@pytest.mark.parametrize("content", [None, b"\xff\xfe"])
async def test_a_device_without_connection_numbers_is_still_found(
    hass: HomeAssistant,
    usb_ports: UsbPorts,
    dac: UsbDac,
    file: str,
    content: bytes | None,
) -> None:
    path = next(usb_ports.devices.glob(f"*/{file}"))
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content)
    assert await usb_link.async_devices(hass) == [usb_link.UsbDevice("hidraw0", "0:0")]
    # It can also be opened.
    await usb_link.async_identify(hass)
    assert dac.opened == 1


async def test_odd_entries_are_skipped(
    hass: HomeAssistant, usb_ports: UsbPorts
) -> None:
    usb_ports.add()
    usb_ports.add(OTHER_SERIAL, "hidraw7")
    (usb_ports.sysfs / "file").write_text("")
    (usb_ports.sysfs / "empty").mkdir()
    (usb_ports.sysfs / "gone").symlink_to(usb_ports.sysfs / "nowhere")
    (usb_ports.sysfs / "loop").symlink_to(usb_ports.sysfs / "loop")
    found = await usb_link.async_devices(hass)
    assert [device.name for device in found] == ["hidraw0", "hidraw7"]


async def test_computer_without_hidraw(hass: HomeAssistant, tmp_path: Path) -> None:
    with patch.object(usb_link, "SYSFS", tmp_path / "missing"):
        assert await usb_link.async_devices(hass) == []


async def test_the_real_file_is_checked_after_opening(tmp_path: Path) -> None:
    """The numbers of the opened file must be those of the device."""
    real = os.stat("/dev/null").st_rdev
    device = usb_link.UsbDevice("null", f"{os.major(real)}:{os.minor(real)}")
    with (
        patch.object(usb_link, "DEV", Path("/dev")),
        patch.object(usb_link, "_open", lambda path: os.open(path, os.O_RDWR)),
        patch.object(usb_link, "_find", lambda name: device),
    ):
        os.close(usb_link._open_device(device))
        with pytest.raises(transport.DeviceUnavailable) as error:
            usb_link._open_device(usb_link.UsbDevice("null", "1:99"))
        assert error.value.reason == "usb_not_found"
    with (
        patch.object(usb_link, "DEV", Path("/dev")),
        patch.object(usb_link, "_open", lambda path: os.open(path, os.O_RDWR)),
        patch.object(usb_link, "_find", lambda name: None),
        pytest.raises(transport.DeviceUnavailable),
    ):
        usb_link._open_device(device)


# Identity


async def test_the_key_is_created_once(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    keys = await asyncio.gather(
        *(usb_link.async_fingerprint_key(hass) for _ in range(5))
    )
    assert len(set(keys)) == 1 and len(keys[0]) == 32
    assert hass_storage["topping_control.usb"]["data"] == {"key": keys[0].hex()}
    del hass.data[usb_link._KEY]
    assert await usb_link.async_fingerprint_key(hass) == keys[0]
    # Another installation has another one.
    del hass.data[usb_link._KEY], hass_storage["topping_control.usb"]
    assert await usb_link.async_fingerprint_key(hass) != keys[0]


@pytest.mark.parametrize("data", [{}, {"key": "00"}, {"key": 5}, {"key": "x" * 64}])
async def test_a_damaged_key_is_replaced(
    hass: HomeAssistant, hass_storage: dict[str, Any], data: dict[str, Any]
) -> None:
    del hass.data[usb_link._KEY]
    hass_storage["topping_control.usb"]["data"] = data
    key = await usb_link.async_fingerprint_key(hass)
    assert len(key) == 32
    assert hass_storage["topping_control.usb"]["data"] == {"key": key.hex()}


async def test_the_key_is_not_in_a_representation(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The finished task stays in the data of Home Assistant, and shows its result."""
    key = b"Qx7Zw9Kv2Jp5Ym8Ht3Rb6Nf4Lc1Gd0Sa"
    del hass.data[usb_link._KEY]
    hass_storage["topping_control.usb"]["data"] = {"key": key.hex()}
    assert await usb_link.async_fingerprint_key(hass) == key
    task = hass.data[usb_link._KEY]
    for text in (repr(task), str(task), repr(task.result())):
        assert "_FingerprintKey" in text
        for start in range(len(key) - 3):
            part = key[start : start + 4]
            assert part.decode() not in text and part.hex() not in text


async def test_identify(hass: HomeAssistant, dac: UsbDac) -> None:
    found, status = await usb_link.async_identify(hass)
    assert found == await fingerprint(hass)
    assert status.raw == STATUS
    assert dac.written == [REQUEST]
    assert dac.opened == 1


@pytest.mark.parametrize(
    ("prepare", "reason"),
    [
        (lambda ports: None, "usb_not_found"),
        (lambda ports: [ports.add(), ports.add(name="hidraw1")], "usb_several"),
        (lambda ports: setattr(ports.add(), "open_error", errno.EACCES), None),
        (lambda ports: setattr(ports.add(), "open_error", errno.EPERM), None),
        # The files of a container can show a device that it does not have.
        (lambda ports: setattr(ports.add(), "open_error", errno.ENOENT), None),
        (
            lambda ports: setattr(ports.add(), "open_error", errno.EBUSY),
            "backend_failure",
        ),
        (
            lambda ports: setattr(ports.add(), "reported_name", b"DX1 II"),
            "model_mismatch",
        ),
        (lambda ports: ports.add(bytes(48)), "identity_mismatch"),
    ],
)
async def test_identify_refuses(
    hass: HomeAssistant,
    usb_ports: UsbPorts,
    prepare: Callable[[UsbPorts], object],
    reason: str | None,
) -> None:
    prepare(usb_ports)
    with pytest.raises(transport.CommunicationError) as error:
        await usb_link.async_identify(hass)
    assert error.value.reason == (reason or "usb_no_access")
    assert not error.value.cleanup_failed
    assert not hass.data[transport._TRANSACTIONS]


async def test_the_device_disappears_while_it_is_opened(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    def gone(path: str) -> int:
        usb_ports.remove(dac)
        raise OSError(errno.ENODEV, "gone")

    with (
        patch.object(usb_link, "_open", gone),
        pytest.raises(transport.DeviceUnavailable) as error,
    ):
        await usb_link.async_identify(hass)
    assert error.value.reason == "usb_not_found"


async def test_another_device_gets_the_name_while_it_is_opened(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    dac.on_open = lambda: usb_ports.remove(dac)
    with pytest.raises(transport.DeviceUnavailable) as error:
        await usb_link.async_identify(hass)
    assert error.value.reason == "usb_not_found"
    # Nothing is sent to an unknown device.
    assert dac.written == []


async def test_the_device_is_connected_again_while_it_is_opened(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    """The file belongs to the old connection, although the name and node are equal."""

    def reconnect() -> None:
        usb_ports.remove(dac)
        usb_ports.plug(dac)

    dac.on_open = reconnect
    with pytest.raises(transport.DeviceUnavailable) as error:
        await usb_link.async_identify(hass)
    assert error.value.reason == "usb_not_found"
    assert dac.written == []


@pytest.mark.parametrize("present", [True, False])
async def test_the_right_one_of_two_devices(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac, present: bool
) -> None:
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    second.settings["volume"] = 182
    if not present:
        usb_ports.remove(second)
        with pytest.raises(transport.DeviceUnavailable) as error:
            async with connected(hass, OTHER_SERIAL):
                pytest.fail("Connected to another device")
        assert error.value.reason == "identity_mismatch"
        assert dac.changes == []
        return
    async with connected(hass, OTHER_SERIAL) as session:
        # The first one is closed again.
        await wait_until(lambda: not dac.programs)
        assert (await control(session, value=180)).raw["volume"] == 180
    assert dac.changes == [] and second.changes == [(VOLUME, 180)]


@pytest.mark.parametrize("problem", ["access", "garbage", "gone"])
async def test_a_problem_with_one_device_does_not_hide_the_other(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac, problem: str
) -> None:
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    if problem == "access":
        dac.open_error = errno.EACCES
    elif problem == "garbage":
        dac.on_request = lambda: dac.send(b"\x22\x33" + bytes(14))
    else:
        dac.on_request = dac.unplug
    async with connected(hass, OTHER_SERIAL) as session:
        assert (await session.read_status()).raw == STATUS
    assert second.opened == 1
    # Without it, the problem is the reason.
    usb_ports.remove(second)
    if problem == "gone":
        usb_ports.plug(dac)
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass, OTHER_SERIAL):
            pytest.fail("Connected to another device")
    assert (
        error.value.reason
        == {
            "access": "usb_no_access",
            "garbage": "invalid_magic",
            "gone": "disconnected",
        }[problem]
    )


async def test_an_empty_fingerprint_matches_no_device(
    hass: HomeAssistant, usb_ports: UsbPorts
) -> None:
    usb_ports.add(bytes(48))
    for key in ("", "None"):
        with pytest.raises(transport.DeviceUnavailable):
            async with transport.async_persistent_session(
                hass, transport.Target(transport.USB, key), Watched()
            ):
                pytest.fail("Connected to an unknown device")


# Reading


async def test_status_and_changes(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.old_changes = [report(VOLUME, 60), report(0x7103, 1)] * 200
    dac.old_changes += [report(VOLUME, 180), report(0x7103, 0)]
    async with connected(hass) as session:
        assert (await session.read_status()).raw == STATUS
        assert session.events == []
        dac.settings |= {"volume": 160, "volume_memory_mode": 1}
        dac.report_setting("volume")
        dac.send(EMPTY, report(0x7121, 1), report(0x7109, 1), EMPTY)
        await wait_until(lambda: session.unrecognised)
        # One that can change the volume is passed on first if they arrive together.
        assert sorted(session.events, key=lambda event: event.field) == [
            StatusEvent("volume", 160),
            StatusEvent("volume_memory_mode", 1, True),
        ]
        assert session.unrecognised == [UnrecognisedEvent(0x7109)]
        assert (await session.read_status()).raw["volume"] == 160
    assert session.ended == 1
    assert dac.written == [REQUEST] * 3


async def test_only_one_request_at_a_time(hass: HomeAssistant, dac: UsbDac) -> None:
    async with connected(hass) as session:
        dac.on_request = lambda: None
        reading = hass.async_create_task(session.read_status())
        await wait_until(lambda: dac.written == [REQUEST] * 2)
        with pytest.raises(transport.CommunicationError) as error:
            await session.read_status()
        assert error.value.reason == "active_request"
        reading.cancel()
        await asyncio.wait((reading,))
    assert dac.written == [REQUEST] * 2


async def test_a_new_status_is_read_after_a_change_in_the_reply(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:

        def answer() -> None:
            dac.on_request = dac.answer
            old = dac.reply()
            dac.settings["volume"] = 60
            dac.send(*old[:30], report(VOLUME, 60), *old[30:])

        dac.on_request = answer
        assert (await session.read_status()).raw["volume"] == 60
    assert dac.written == [REQUEST] * 3


async def test_endless_changes_end_the_session(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:

        def answer() -> None:
            old = dac.reply()
            dac.settings["volume"] ^= 1
            change = report(VOLUME, dac.settings["volume"])
            dac.send(*old[:30], change, *old[30:])

        dac.on_request = answer
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.3),
            patch.object(usb_link, "SUPERSEDED_DELAY", 0.01),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await session.read_status()
        assert error.value.reason == "superseded"
    # It asked again a few times, and stopped with the session.
    assert 3 < len(dac.written) < 40


@pytest.mark.parametrize("cut", [0, 1, 40, 69])
async def test_an_incomplete_reply_gives_no_status(
    hass: HomeAssistant, dac: UsbDac, cut: int
) -> None:
    async with connected(hass) as session:
        dac.on_request = lambda: dac.send(*dac.reply()[:cut])
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.1),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await session.read_status()
        assert error.value.reason == "deadline"


@pytest.mark.parametrize("size", [1, 15, 17, 40, 64])
async def test_a_report_with_another_length_ends_the_session(
    hass: HomeAssistant, dac: UsbDac, size: int
) -> None:
    async with connected(hass) as session:
        dac.send(bytes(size))
        await wait_until(lambda: session.failure)
        assert session.failure is not None
        assert session.failure.reason == "invalid_length"


def flood(end: socket.socket, stop: threading.Event, item: bytes) -> None:
    """Send as much as the other end accepts, from another thread."""
    while not stop.is_set():
        try:
            end.send(item)
        except BlockingIOError:
            time.sleep(0.0001)
        except OSError:
            return


async def test_a_flood_ends_the_session(hass: HomeAssistant, dac: UsbDac) -> None:
    async with connected(hass) as session:
        [end] = dac.programs
        stop = threading.Event()
        # Repeated values with a name are passed on, one after the other.
        sender = threading.Thread(target=flood, args=(end, stop, report(VOLUME, 180)))
        sender.start()
        link = session._link
        assert link is not None
        try:
            # The event loop is busy meanwhile.
            time.sleep(1)  # noqa: ASYNC251
            assert len(link._waiting) <= usb_link.MAX_WAITING
            await wait_until(lambda: session.failure)
        finally:
            stop.set()
            sender.join()
        assert session.failure is not None
        assert session.failure.reason == "report_limit"


async def test_a_flood_of_empty_reports_never_reaches_the_event_loop(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:
        await session.read_status()
        [end] = dac.programs
        stop = threading.Event()
        sender = threading.Thread(target=flood, args=(end, stop, EMPTY))
        with patch.object(session, "_on_reports") as received:
            sender.start()
            await asyncio.sleep(0.2)
            stop.set()
            await hass.async_add_executor_job(sender.join)
        received.assert_not_called()


# What the driver keeps for each program.
LIMIT = 63


async def test_lost_reports_make_everything_uncertain(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The driver drops reports silently when the thread was late."""
    async with connected(hass) as session:
        await session.read_status()
        [end] = dac.programs
        # At once, without waiting for the thread like the simulated device does.
        for _ in range(2 * LIMIT):
            end.send(EMPTY)
        await wait_until(lambda: session.unrecognised)
        # It counts like a change of everything that has no event.
        assert session.unrecognised[0] == UnrecognisedEvent(CMD_BALANCE)
        assert (await session.read_status()).raw == STATUS


async def test_lost_reports_during_a_reply(hass: HomeAssistant, dac: UsbDac) -> None:
    async with connected(hass) as session:
        [end] = dac.programs

        def answer() -> None:
            dac.on_request = lambda: None
            for item in [*[EMPTY] * LIMIT, *dac.reply()]:
                end.send(item)

        dac.on_request = answer
        reading = hass.async_create_task(session.read_status())
        await wait_until(lambda: session._superseded)
        assert not reading.done()
        dac.on_request = dac.answer
        assert (await reading).raw == STATUS
    assert dac.written == [REQUEST] * 3


# Changing


# Every command of a setting that has a register, with one of its values.
SETTINGS = {
    command: (field, value)
    for command, (field, _) in CONTROL_ARGUMENTS.items()
    # The line mode has its own test, because it changes the volume too, and so has the
    # USB mode, because it ends the connection.
    if field in REGISTERS and field not in ("mode", "usb_mode")
    for value in (*RECORDED.get(REGISTERS[field], ()), *LATER.get(field, ()))
    if value != EVIDENCE["bluetooth_status"][field]
}


@pytest.mark.parametrize("command", SETTINGS)
async def test_change(hass: HomeAssistant, dac: UsbDac, command: int) -> None:
    field, value = SETTINGS[command]
    dac.settings["is_mute"] = int(command not in (CMD_MUTE, CMD_VOLUME))
    if field == "simple":
        # Only then can this one be changed.
        dac.settings["crossfeed_type"] = 1
    async with connected(hass) as session:
        submitted: list[DeviceStatus] = []
        before = await session.read_status()
        after = await control(session, command, value, submitted.append)
        assert before.raw[field] != value == after.raw[field]
        # The reply is no change that somebody else has made.
        assert StatusEvent(field, value) not in session.events
        assert len(submitted) == 1
        assert session.failure is None
        assert dac.written[3] == write_frame(REGISTERS[field], value)
        assert dac.changes == [(REGISTERS[field], value)]
    # The status, the change, and the status that confirms it.
    assert dac.written.count(REQUEST) == 4


@pytest.mark.parametrize("protected", [False, True])
async def test_dac_mode_and_back(
    hass: HomeAssistant, dac: UsbDac, protected: bool
) -> None:
    """Leaving it recalls another volume than the one of before."""
    dac.settings["output_type"] = 6
    recall = partial(
        usb_link.UsbSession.recall,
        authorised=lambda: True,
        policy=accept,
        submitted=accept,
        unmute_policy=accept if protected else None,
    )
    around = ([(0x7103, 1)], [(0x7103, 0)]) if protected else ([], [])
    expected: list[tuple[int, int]] = []
    with patch.object(transport, "RECALL_SETTLE", 0.01):
        async with connected(hass) as session:
            for value, volume in ((1, 0), (0, 70)):
                after = await recall(session, CMD_LINE_OUT, value)
                assert (after.raw["mode"], after.raw["volume"]) == (value, volume)
                assert after.raw["is_mute"] == 0
                expected += [*around[0], (0x710E, value), *around[1]]
                assert dac.changes == expected
            assert session.failure is None


@pytest.mark.parametrize("when", ["before the reply", "in the reply", "after it"])
async def test_a_restart_of_bluetooth_is_no_change(
    hass: HomeAssistant, dac: UsbDac, when: str
) -> None:
    """Recorded: 7138 goes to 0 around the status after a change, and later to 1."""

    def answer() -> None:
        reply = dac.reply()
        place = {"before the reply": 0, "in the reply": 30, "after it": len(reply)}
        dac.send(*reply[: place[when]])
        dac.restart_bluetooth()
        dac.send(*reply[place[when] :])
        dac.on_request = dac.answer

    # Longer than the change takes, also on a busy computer.
    dac.bluetooth_restart = 1
    async with connected(hass) as session:
        dac.on_request = answer
        assert (await control(session)).raw["volume"] == 182
        # While it is 0, everything else works.
        assert dac.bluetooth_ready == 0
        assert (await session.read_status()).raw["volume"] == 182
        await wait_until(lambda: dac.bluetooth_ready == 1)
        assert (await control(session, value=184)).raw["volume"] == 184
        assert session.unrecognised == []
        assert session.failure is None
    assert dac.changes == [(VOLUME, 182), (VOLUME, 184)]


async def test_a_status_between_the_end_of_the_mute_and_the_new_volume(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The device then plays at the old volume, and only a moment later at the new one."""
    dac.settings |= {"is_mute": 1, "volume": 60}
    dac.mute_pause = 0.2
    async with connected(hass) as session:
        await session.read_status()
        dac.change("volume", 180)
        status = await session.read_status()
        assert (status.raw["is_mute"], status.raw["volume"]) == (0, 60)
        await wait_until(lambda: StatusEvent("volume", 180) in session.events)
        assert session.events[0] == StatusEvent("is_mute", 0)
        assert (await session.read_status()).raw["volume"] == 180


async def test_every_setting_was_tried() -> None:
    names = {field for field, _ in SETTINGS.values()}
    assert names == REGISTERS.keys() - {"mode", "usb_mode"}


async def test_waking_ends_the_mute_without_a_report(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.settings |= {"is_on": 0, "is_mute": 1}
    async with connected(hass) as session:
        after = await control(session, CMD_POWER, 1)
        assert (after.raw["is_on"], after.raw["is_mute"]) == (1, 0)
        assert [event.field for event in session.events] == [
            *("vu_meter_level", "vu_meter_level"),
            "display_mode",
        ]
        assert session.failure is None


async def test_a_setting_without_a_report(hass: HomeAssistant, dac: UsbDac) -> None:
    """The status decides, in both directions."""
    async with connected(hass) as session:
        for value in (0, 1, 2):
            after = await control(session, CMD_CROSSFEED, value)
            assert after.raw["crossfeed_type"] == value
        dac.on_change = lambda field, value: None
        with pytest.raises(transport.CommunicationError) as error:
            await control(session, CMD_CROSSFEED, 0)
        assert error.value.reason == "state_mismatch"
    assert dac.changes == [(0x712B, value) for value in (0, 1, 2, 0)]


async def save(
    session: transport.DeviceSession, command: int = CMD_SAVE_SCENE_1
) -> DeviceStatus:
    return await session.save_scene(command, lambda: True, accept, lambda _: None)


async def test_saving_a_scene(hass: HomeAssistant, dac: UsbDac) -> None:
    async with connected(hass) as session:
        assert (await save(session)).raw == STATUS
        assert dac.written[-2:] == [write_frame(0x7135, 1), REQUEST]
        assert session.failure is None

        def change(field: str, value: int) -> None:
            dac.settings["volume"] = 60

        dac.on_change = change
        with pytest.raises(transport.CommunicationError) as error:
            await save(session)
        assert error.value.reason == "state_mismatch"
    assert dac.changes == [(0x7135, 1)] * 2


async def test_saving_a_scene_needs_a_device_that_answers(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:

        def silent(field: str, value: int) -> None:
            dac.on_request = lambda: None

        dac.on_change = silent
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.5),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await save(session)
        assert error.value.reason == "deadline"


async def test_pressing_a_button_needs_a_device_that_answers(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:
        await session.send(CMD_BUTTON_A, {}, lambda: None)
        assert dac.written[-2:] == [write_frame(0x7125, 1), REQUEST]
        dac.on_change = lambda field, value: dac.unplug()
        with pytest.raises(transport.CommunicationError):
            await session.send(CMD_BUTTON_A, {}, lambda: None)


async def recall(
    session: transport.DeviceSession,
    command: int,
    value: int = 0,
    unmute: Callable[[DeviceStatus], None] | None = accept,
) -> DeviceStatus:
    return await session.recall(
        command, value, lambda: True, accept, accept, unmute, read_peq=False
    )


@pytest.fixture
def short_settling() -> Iterator[None]:
    with (
        patch.object(transport, "SCENE_SETTLE", 0.1),
        patch.object(transport, "RECALL_SETTLE", 0.1),
    ):
        yield


@pytest.mark.usefixtures("short_settling")
async def test_a_scene_is_recalled_under_mute(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.scene = {"theme": 6, "input_type": 0, "output_type": 6, "volume": 60}
    seen: list[int] = []

    def unmute(status: DeviceStatus) -> None:
        # The mute stays during the recall, so nothing was heard yet.
        seen.append(dac.settings["is_mute"])
        assert status.raw["volume"] == 60

    async with connected(hass) as session:
        after = await recall(session, CMD_SCENE_1, unmute=unmute)
        assert after.raw["volume"] == 60 and after.raw["is_mute"] == 0
        assert seen and set(seen) == {1}
        assert dac.changes == [(0x7103, 1), (0x7111, 1), (0x7103, 0)]

        def refuse(status: DeviceStatus) -> None:
            raise ProtocolError("policy_rejected", "Too loud")

        with pytest.raises(transport.ControlRejected):
            await recall(session, CMD_SCENE_1, unmute=refuse)
        # Too loud, so it stays muted.
        assert dac.settings["is_mute"] == 1


@pytest.mark.usefixtures("short_settling")
@pytest.mark.parametrize("reported", [False, True])
async def test_a_volume_memory_that_recalls_a_louder_volume(
    hass: HomeAssistant, dac: UsbDac, reported: bool
) -> None:
    """The device recalled -30 dB instead of -90 dB, and kept the mute."""

    def change(field: str, value: int) -> None:
        dac.change(field, value)
        if field == "volume_memory_mode":
            dac.settings["volume"] = 60
            if reported:
                dac.report_setting("volume")

    dac.on_change = change
    limits: list[int] = []

    def refuse(status: DeviceStatus) -> None:
        limits.append(int(str(status.raw["volume"])))
        raise ProtocolError("policy_rejected", "Too loud")

    async with connected(hass) as session:
        with pytest.raises(transport.ControlRejected):
            await recall(session, CMD_VOLUME_MEMORY, 1, unmute=refuse)
        assert limits == [60]
        assert dac.changes == [(0x7103, 1), (0x7121, 1)]
        assert dac.settings["is_mute"] == 1
        # Without the mute, the same change is not taken for a success.
        dac.settings |= {"is_mute": 0, "volume": 180, "volume_memory_mode": 0}
        await session.read_status()
        with pytest.raises(transport.CommunicationError) as error:
            await control(session, CMD_VOLUME_MEMORY, 1)
        assert error.value.reason == "state_mismatch"


@pytest.mark.usefixtures("short_settling")
async def test_a_button_is_pressed_without_a_report(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.settings["remote_a_key_function"] = 3
    async with connected(hass) as session:
        after = await recall(session, CMD_BUTTON_A, unmute=None)
        assert after.raw["brightness_type"] == 2
        assert dac.changes == [(0x7125, 1)]


# The order of the reports, which decides about the volume and the mute


@pytest.mark.parametrize("arrived", [1, 2])
async def test_a_volume_change_at_the_device_stops_our_change(
    hass: HomeAssistant, dac: UsbDac, arrived: int
) -> None:
    """The end of the mute is reported 0.15 s before the volume that caused it."""
    dac.settings |= {"is_mute": 1, "volume": 182}
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            await session.read_status()
            link = session._link
            assert link is not None
            reports = [report(0x7103, 0), report(VOLUME, 20)][:arrived]
            checks = 0

            def policy(_: DeviceStatus) -> None:
                nonlocal checks
                checks += 1
                if checks == 1:
                    link._hand_over(reports)

            # Muted, so the policy would allow this change.
            await control(session, 354, 1, forbidden, policy)
    assert error.value.reason == "state_mismatch"
    assert dac.changes == []


@pytest.mark.parametrize("pause", [0, 0.05])
async def test_a_volume_change_at_the_device_during_our_change(
    hass: HomeAssistant, dac: UsbDac, pause: float
) -> None:
    """Whatever has arrived by then, the change is not reported as done."""
    dac.settings |= {"is_mute": 1, "volume": 182}
    later: list[asyncio.TimerHandle] = []

    def change(field: str, value: int) -> None:
        dac.settings |= {"is_mute": 0, "volume": 20, field: value}
        dac.report_setting("is_mute")
        dac.report_setting(field)
        later.append(dac.ports.loop.call_later(pause, dac.report_setting, "volume"))

    dac.on_change = change
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            await control(session, 354, 1)
    later[0].cancel()
    assert error.value.reason == "state_mismatch"


@pytest.mark.usefixtures("short_settling")
async def test_a_volume_change_at_the_device_ends_our_temporary_mute(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.scene = {"volume": 60}

    def change(field: str, value: int) -> None:
        dac.change(field, value)
        if field == "scene_1":
            dac.change("volume", 20)

    dac.on_change = change
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            await recall(session, CMD_SCENE_1, unmute=forbidden)
    assert error.value.reason == "state_mismatch"
    # We have not unmuted.
    assert dac.changes == [(0x7103, 1), (0x7111, 1)]


async def test_a_mute_during_the_first_status_stops_our_change(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """A new volume would end the mute that somebody has just requested."""

    def answer() -> None:
        dac.on_request = dac.answer
        old = dac.reply()
        dac.settings["is_mute"] = 1
        dac.send(*old[:30], report(0x7103, 1), *old[30:])

    def policy(status: DeviceStatus) -> None:
        if status.raw["is_mute"]:
            raise ProtocolError("policy_rejected", "Muted")

    async with connected(hass) as session:
        dac.on_request = answer
        with pytest.raises(transport.ControlRejected):
            await control(session, submitted=forbidden, policy=policy)
        assert (await session.read_status()).raw["is_mute"] == 1
    assert dac.changes == []


async def test_a_new_sampling_rate_does_not_stop_a_change(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The device repeats it while music starts, whatever is being controlled."""

    def change(field: str, value: int) -> None:
        dac.send(report(0x710F, 48000))
        dac.change(field, value)

    dac.on_change = change
    async with connected(hass) as session:
        assert (await control(session)).raw["volume"] == 182


async def test_a_short_visit_to_dac_mode_is_noticed(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """There the volume is fixed at 0 dB, and a status after it does not show it."""
    async with connected(hass) as session:
        dac.send(report(0x710E, 1), report(0x710E, 0))
        await wait_until(lambda: len(session.events) == 2)
        assert session.events == [
            StatusEvent("mode", 1, True),
            StatusEvent("mode", 0, True),
        ]


async def test_a_new_step_does_not_repeat_the_status_for_the_old_number(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The number of the volume changes without a report."""
    async with connected(hass) as session:
        await control(session, value=182)
        dac.written.clear()
        dac.change("volume", 180)
        dac.change("step", 1)
        await wait_until(lambda: StatusEvent("step", 1, True) in session.events)
        assert (await session.read_status()).raw["volume"] == 90
    assert dac.written == [REQUEST]


@pytest.mark.parametrize(
    ("command", "value", "register"),
    [
        # The balance and the function of a button change what a control does.
        *((CMD_INPUT, 1, item) for item in (0x7116, 0x7123, 0x7109, 0x1206)),
        *((CMD_VOLUME, 182, item) for item in (0x7116, 0x7132, 0x1114, 0x7121)),
        *((CMD_OUTPUT, 6, item) for item in (0x7116, 0x1114, 0x711B)),
    ],
)
async def test_a_foreign_report_makes_a_change_uncertain(
    hass: HomeAssistant, dac: UsbDac, command: int, value: int, register: int
) -> None:
    dac.settings["peq_memory_mode"] = 2

    def change(field: str, value: int) -> None:
        dac.send(report(register, 5))
        dac.change(field, value)

    dac.on_change = change
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            await control(session, command, value)
    assert error.value.reason == "state_mismatch"
    assert len(dac.changes) == 1


@pytest.mark.parametrize("memory", [0, 2])
async def test_peq_reports_of_a_new_input(
    hass: HomeAssistant, dac: UsbDac, memory: int
) -> None:
    """They belong to it only if the PEQ follows the input."""
    dac.settings["peq_memory_mode"] = memory

    def change(field: str, value: int) -> None:
        dac.send(report(0x1206, 3, index=1), report(0x7132, 0))
        dac.change(field, value)

    dac.on_change = change
    async with connected(hass) as session:
        if memory == 0:
            assert (await control(session, CMD_INPUT, 1)).raw["input_type"] == 1
            return
        with pytest.raises(transport.CommunicationError):
            await control(session, CMD_INPUT, 1)


# The recorded frames


def place(item: dict[str, Any]) -> tuple[int, int]:
    """Return the register and value of a recorded change."""
    data = bytes.fromhex(item["sent"])
    return int.from_bytes(data[5:7], "big"), int.from_bytes(data[7:11], signed=True)


# The registers that only the device changes, or that are not writable.
REPORTED = NAMES | {
    0x7109: "usb_mode",
    0x710F: "sampling",
    0x712A: "dc_detection_sensitivity",
}


@pytest.mark.parametrize(
    "item",
    [
        item
        for item in WRITES["writes"]
        # The PEQ is turned on and off in test_usb_peq.py.
        if place(item) not in REFUSED and place(item)[0] in NAMES
    ],
    ids=lambda item: item["sent"][10:22],
)
async def test_the_recorded_reports_are_understood(
    hass: HomeAssistant, dac: UsbDac, item: dict[str, Any]
) -> None:
    """Send each recorded change, and answer with the recorded reports and delays."""
    register, value = place(item)
    [command] = [
        command
        for command, found in usb_protocol.COMMAND_REGISTERS.items()
        if found == register
    ]
    field = NAMES[register]
    if command not in (*ACTION_COMMANDS, *SAVE_COMMANDS):
        others = [
            other
            for other in (*RECORDED[register], *LATER.get(field, ()))
            if other != value
        ]
        dac.settings[field] = others[0]
        # As in the hardware session, where only a volume change ended the mute.
        if field not in ("is_mute", "volume"):
            dac.settings["is_mute"] = 1
    if field in ("is_on", "crossfeed_type") and value == 0:
        dac.settings["convolution"] = 0
    if field == "step":
        dac.settings["volume"] = 180 if value else 90
    if field == "simple":
        dac.settings["crossfeed_type"] = 1
    recalled: dict[str, int] = {}
    if command in SCENE_COMMANDS:
        for _, data in item["reports"]:
            changed, number = place({"sent": data})
            if changed in REPORTED and changed != register:
                recalled[REPORTED[changed]] = number
        assert {"volume", "input_type", "output_type", "theme"} <= set(recalled)

    async def answer() -> None:
        start = hass.loop.time()
        for delay, data in item["reports"]:
            await asyncio.sleep(start + delay / 1000 - hass.loop.time())
            dac.send(bytes.fromhex(data))

    def change(changed: str, number: int) -> None:
        if changed != field:
            # The mute around a scene.
            dac.change(changed, number)
            return
        dac.settings |= recalled
        if field in dac.settings:
            old = dac.settings[field]
            dac.settings[field] = value
            if field == "step" and old != value:
                dac.settings["volume"] = 90 if value else 180
            if field == "is_on" and value:
                dac.settings["is_mute"] = 0
        dac.tasks.append(hass.loop.create_task(answer()))

    dac.on_change = change
    async with connected(hass) as session:
        if command in SCENE_COMMANDS:
            # Longer than the recorded reports take.
            with patch.object(transport, "SCENE_SETTLE", 1):
                after = await recall(session, command)
            assert after.raw == STATUS | recalled
        elif command in SAVE_COMMANDS:
            await save(session, command)
        elif command in ACTION_COMMANDS:
            await session.send(command, {}, lambda: None)
        elif field == "brightness_type" and value < 2:
            # The reports of a burst of changes, which contradict each other.
            with pytest.raises(transport.CommunicationError):
                await control(session, command, value)
        else:
            assert (await control(session, command, value)).raw[field] == value
    written = [data[1:].hex() for data in dac.written if data != REQUEST]
    if command in SCENE_COMMANDS:
        assert dac.changes == [(0x7103, 1), (register, 1), (0x7103, 0)]
        written = written[1:2]
    assert written == [item["sent"]]


def test_the_recording_has_no_serial_number() -> None:
    registers = set()
    for item in WRITES["writes"]:
        for data in (item["sent"], *(data for _, data in item["reports"])):
            assert len(bytes.fromhex(data)) == 16
            registers.add(data[10:14])
    assert "7102" in registers and "7133" not in registers


# The safety tests of the Bluetooth connection


@pytest.mark.parametrize("connection", ["usb"], indirect=True)
async def test_the_bridge_really_uses_usb(
    hass: HomeAssistant, usb_ports: UsbPorts, simulation: Simulation
) -> None:
    """Otherwise the safety tests would check Bluetooth twice."""
    entry = await test_persistent.setup_persistent(hass, simulation)
    [bridged] = usb_ports.all
    assert bridged.opened == 1 and bridged.written == [REQUEST] * 2
    [connection] = simulation.connect.call_args_list
    assert connection.args[0] is None
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_every_test_that_is_left_out_exists() -> None:
    names = {
        name
        for module in usb_bridge.MODULES
        for name in vars(import_module(f"{__package__}.{module}"))
    }
    entries = [entry for group in usb_bridge.SKIPPED.values() for entry in group]
    assert len(entries) == len(set(entries))
    assert {entry.partition("[")[0] for entry in entries} <= names


async def test_value_or_command_without_evidence_sends_nothing(
    hass: HomeAssistant, dac: UsbDac, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with connected(hass) as session:
        # The channels of the PEQ.
        assert not session.capabilities.supports(342)
        with pytest.raises(transport.ControlRejected):
            await session.send(342, {"channel": 1}, lambda: None)
        # The device replaces this function of a button with another one.
        monkeypatch.setitem(CONTROL_ARGUMENTS, 356, ("multifunction_key", range(16)))
        with pytest.raises(transport.ControlRejected) as error:
            await control(session, 356, 10, forbidden)
        assert error.value.reason == "not_ready"
        # The session can still be used.
        assert (await control(session)).raw["volume"] == 182
    assert dac.changes == [(VOLUME, 182)]


async def test_a_standby_after_the_12_v_trigger_is_not_undone(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """Not seen: with 12 V, the device stayed on for the second of the test."""

    def change(field: str, value: int) -> None:
        dac.change(field, value)
        dac.change("is_on", 0)

    dac.on_change = change
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            await control(session, 348, 1)
    assert error.value.reason == "state_mismatch"
    assert dac.changes == [(0x7115, 1)]


async def test_the_present_value_is_not_written(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:
        assert (await control(session, value=180)).raw == STATUS
    assert dac.changes == []


async def expect_uncertain(
    hass: HomeAssistant, dac: UsbDac, reason: str, timeout: float = 0.2
) -> None:
    """Require one write, no repetition, and an error."""
    submitted: list[DeviceStatus] = []
    with (
        patch.object(transport, "RESPONSE_TIMEOUT", timeout),
        pytest.raises(transport.CommunicationError) as error,
    ):
        async with connected(hass) as session:
            await control(session, submitted=submitted.append)
    assert error.value.reason == reason
    assert not isinstance(error.value, transport.ControlRejected)
    assert session.failure is not None and session.ended == 1
    assert len(submitted) == 1
    assert dac.changes == [(VOLUME, 182)]


async def test_silence_after_a_write(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.on_change = lambda field, value: None
    await expect_uncertain(hass, dac, "deadline")


async def test_a_late_reply_does_not_answer_the_next_request(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.on_change = lambda field, value: None
    await expect_uncertain(hass, dac, "deadline")
    dac.written.clear()
    # The device has done it after all, and reports it on the next connection.
    dac.old_changes = [report(VOLUME, 182)]
    dac.settings["volume"] = 182
    dac.on_change = dac.change
    async with connected(hass) as session:
        assert (await session.read_status()).raw["volume"] == 182
        assert (await control(session, value=180)).raw["volume"] == 180
    assert dac.changes == [(VOLUME, 180)]


async def test_a_report_without_the_change(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.on_change = lambda field, value: dac.send(report(VOLUME, value))
    await expect_uncertain(hass, dac, "state_mismatch", 1)


async def test_a_change_at_the_device_overtakes_the_reply(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    def change(field: str, value: int) -> None:
        dac.change(field, 60)
        dac.change(field, value)

    dac.on_change = change
    await expect_uncertain(hass, dac, "state_mismatch")


async def test_a_change_at_the_device_follows_the_reply(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    def change(field: str, value: int) -> None:
        dac.change(field, value)
        dac.change(field, 60)

    dac.on_change = change
    await expect_uncertain(hass, dac, "state_mismatch")


async def test_a_change_that_has_arrived_stops_the_write(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """It may still wait for the event loop when the checks have passed."""
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            link = session._link
            assert link is not None
            checks = 0

            def policy(_: DeviceStatus) -> None:
                nonlocal checks
                checks += 1
                if checks == 1:
                    link._hand_over([report(VOLUME, 60)])

            await control(session, submitted=forbidden, policy=policy)
    assert error.value.reason == "state_mismatch"
    assert dac.changes == []


@pytest.mark.usefixtures("short_settling")
async def test_a_mute_that_ends_after_a_refused_unmute_is_reported(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """Its report is not the reply to our unmute, which was never sent."""
    dac.scene = {"volume": 60}

    def refuse(status: DeviceStatus) -> None:
        raise ProtocolError("policy_rejected", "Too loud")

    async with connected(hass) as session:
        with pytest.raises(transport.ControlRejected):
            await recall(session, CMD_SCENE_1, unmute=refuse)
        assert session.failure is None
        session.events.clear()
        # Somebody unmutes at the device.
        dac.change("is_mute", 0)
        await wait_until(lambda: session.events)
        assert session.events == [StatusEvent("is_mute", 0)]
        await control(session, CMD_MUTE, 1)
    assert dac.changes == [(0x7103, 1), (0x7111, 1), (0x7103, 1)]


async def test_the_same_change_by_somebody_else_before_the_write(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """It is not taken for the reply to ours, so nothing is written."""
    with pytest.raises(transport.CommunicationError) as error:
        async with connected(hass) as session:
            link = session._link
            assert link is not None
            checks = 0

            def policy(_: DeviceStatus) -> None:
                nonlocal checks
                checks += 1
                if checks == 1:
                    link._hand_over([report(VOLUME, 182)])

            await control(session, submitted=forbidden, policy=policy)
    assert error.value.reason == "state_mismatch"
    assert dac.changes == []


async def test_too_many_open_files(hass: HomeAssistant, dac: UsbDac) -> None:
    with (
        patch.object(os, "eventfd", side_effect=OSError(errno.EMFILE, "Simulated")),
        pytest.raises(transport.CommunicationError) as error,
    ):
        await usb_link.async_identify(hass)
    assert error.value.reason == "backend_failure"


async def test_a_refusal_directly_before_the_write(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with connected(hass) as session:
        checks = 0

        def policy(_: DeviceStatus) -> None:
            nonlocal checks
            checks += 1
            if checks == 2:
                raise ProtocolError("policy_rejected", "Refused")

        with pytest.raises(transport.ControlRejected):
            await control(session, submitted=forbidden, policy=policy)
        assert session.failure is None
        assert (await session.read_status()).raw == STATUS
    assert dac.changes == []


# The cable


async def test_cable_pulled_while_idle(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    async with connected(hass) as session:
        await session.read_status()
        started = time.monotonic()
        dac.unplug()
        await wait_until(lambda: session.failure)
        assert time.monotonic() - started < 0.5
        assert session.failure is not None
        assert session.failure.reason == "disconnected"
        with pytest.raises(transport.CommunicationError):
            await control(session, submitted=forbidden)
    assert dac.changes == [] and session.ended == 1
    usb_ports.plug(dac)
    async with connected(hass) as session:
        assert (await session.read_status()).raw == STATUS


async def test_cable_pulled_directly_before_the_write(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    submitted: list[DeviceStatus] = []
    with pytest.raises(transport.CommunicationError):
        async with connected(hass) as session:
            checks = 0

            def policy(_: DeviceStatus) -> None:
                nonlocal checks
                checks += 1
                if checks == 2:
                    [end] = dac.programs
                    end.shutdown(socket.SHUT_RDWR)

            await control(session, submitted=submitted.append, policy=policy)
    assert session.failure is not None and session.ended == 1
    # It was tried, so nobody knows whether it arrived.
    assert len(submitted) == 1
    assert dac.changes == []


@pytest.mark.parametrize("done", [False, True])
async def test_cable_pulled_after_the_write(
    hass: HomeAssistant, dac: UsbDac, done: bool
) -> None:
    def change(field: str, value: int) -> None:
        if done:
            dac.change(field, value)
        dac.unplug()

    dac.on_change = change
    await expect_uncertain(hass, dac, "disconnected", 5)


class SlowFile:
    """Hold every write of a certain length until it is released."""

    def __init__(self, fails: bool = False) -> None:
        self.write = os.write
        self.entered = threading.Event()
        self.release = threading.Event()
        self.fails = fails

    def __call__(self, file: int, data: bytes) -> int:
        if len(data) == 17 and data != REQUEST:
            self.entered.set()
            self.release.wait(5)
            if self.fails:
                raise OSError(errno.EIO, "Simulated")
        return self.write(file, data)


async def test_a_write_that_blocks(hass: HomeAssistant, dac: UsbDac) -> None:
    slow = SlowFile()
    submitted: list[DeviceStatus] = []
    session = Watched()
    target = transport.Target(transport.USB, await fingerprint(hass))
    with (
        patch.object(os, "write", slow),
        patch.object(transport, "WRITE_TIMEOUT", 0.1),
        patch.object(transport, "DISCONNECT_TIMEOUT", 0.1),
    ):
        with pytest.raises(transport.CommunicationError) as error:
            async with transport.async_persistent_session(hass, target, session):
                await control(session, submitted=submitted.append)
        assert error.value.stage == "write_control"
        assert error.value.reason == "deadline"
        # The device stays owned until the write has ended, so nobody else opens it.
        assert error.value.cleanup_failed and not session.resolved
        assert len(submitted) == 1
        with pytest.raises(transport.CommunicationError) as error:
            async with connected(hass):
                pytest.fail("Opened twice")
        assert error.value.reason == "previous_cleanup"
        slow.release.set()
        assert await transport.async_retry_cleanup(hass, target)
    assert session.resolved


async def test_a_write_that_fails(hass: HomeAssistant, dac: UsbDac) -> None:
    slow = SlowFile(fails=True)
    slow.release.set()
    submitted: list[DeviceStatus] = []
    with (
        patch.object(os, "write", slow),
        pytest.raises(transport.CommunicationError) as error,
    ):
        async with connected(hass) as session:
            await control(session, submitted=submitted.append)
    assert error.value.reason == "backend_failure"
    assert len(submitted) == 1 and session.resolved


async def test_an_incomplete_write(hass: HomeAssistant, dac: UsbDac) -> None:
    with (
        patch.object(os, "write", lambda file, data: len(data) - 1),
        pytest.raises(transport.CommunicationError) as error,
    ):
        await usb_link.async_identify(hass)
    assert error.value.reason == "backend_failure"


async def test_nothing_is_written_after_the_stop(
    usb_ports: UsbPorts, dac: UsbDac
) -> None:
    """Also if the write was already waiting for its thread."""
    device = usb_link._find("hidraw0")
    assert device is not None
    link = usb_link._Link(device, *[lambda *_: None] * 3)
    await link.open()
    link.stop()
    with patch.object(os, "write") as write, pytest.raises(OSError, match="Not open"):
        await asyncio.wrap_future(link.write((bytes(16), 0)))
    write.assert_not_called()
    assert await link.close(1)


async def test_nothing_is_opened_after_the_stop(
    usb_ports: UsbPorts, dac: UsbDac
) -> None:
    device = usb_link._find("hidraw0")
    assert device is not None
    link = usb_link._Link(device, *[lambda *_: None] * 3)
    link.stop()
    await link.open()
    assert not link.is_open
    assert dac.opened == 0
    assert await link.close(1)


# The end


async def stop_when(hass: HomeAssistant, reached: Callable[[], object]) -> None:
    """Cancel a complete use of the device at one of its stages."""

    async def use() -> None:
        async with connected(hass) as session:
            await control(session)
            await asyncio.Event().wait()

    task = hass.async_create_task(use())
    await wait_until(reached)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert not hass.data[transport._TRANSACTIONS]


@pytest.mark.parametrize("requests", range(4))
async def test_cancelled_at_every_stage(
    hass: HomeAssistant, dac: UsbDac, requests: int
) -> None:
    """While it waits for each of the replies, and when everything is done."""
    if requests < 3:
        answers = [dac.answer] * requests + [lambda: None]
        dac.on_request = lambda: answers.pop(0)()
        await stop_when(hass, lambda: dac.written.count(REQUEST) == requests + 1)
    else:
        await stop_when(hass, lambda: dac.written.count(REQUEST) == 3)
    assert len(dac.changes) == (requests >= 2)


@pytest.mark.parametrize("fails", [False, True])
async def test_cancelled_while_opening(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac, fails: bool
) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow() -> None:
        entered.set()
        release.wait(5)
        if fails:
            raise OSError(errno.EIO, "Simulated")

    if fails:
        # The simulated file is not returned then.
        def failing(path: str) -> int:
            slow()
            raise AssertionError

        opening = patch.object(usb_link, "_open", failing)
    else:
        dac.on_open = slow
        opening = patch.object(usb_link, "_open", usb_ports.open)
    with opening:
        task = hass.async_create_task(usb_link.async_identify(hass))
        await wait_until(entered.is_set)
        task.cancel()
        await asyncio.sleep(0.02)
        # The clean-up waits until the file is there, and then closes it.
        assert not task.done()
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert dac.written == []


async def test_opening_takes_too_long(hass: HomeAssistant, dac: UsbDac) -> None:
    release = threading.Event()

    def slow() -> None:
        release.wait(5)

    dac.on_open = slow
    with (
        patch.object(usb_link, "OPEN_TIMEOUT", 0.05),
        patch.object(transport, "DISCONNECT_TIMEOUT", 0.05),
        patch.object(transport, "BACKOFF", (0.05,)),
    ):
        with pytest.raises(transport.CommunicationError) as error:
            await usb_link.async_identify(hass)
        assert error.value.reason == "deadline" and error.value.cleanup_failed
        release.set()
        # There is no entry yet that would close it later, so this happens by itself.
        await wait_until(lambda: not hass.data[transport._TRANSACTIONS])
    assert dac.written == []


async def test_the_session_ends_between_two_devices(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac
) -> None:
    """Stopping must not go on with the next device."""
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    session = Watched()
    dac.on_request = lambda: session.invalidate("stopping")
    with pytest.raises(transport.CommunicationError):
        async with transport.async_persistent_session(
            hass, transport.Target(transport.USB, "unknown"), session
        ):
            pytest.fail("Connected")
    assert second.opened == 0


async def test_the_event_loop_closes_first(usb_ports: UsbPorts, dac: UsbDac) -> None:
    device = usb_link._find("hidraw0")
    assert device is not None
    link = usb_link._Link(device, *[lambda *_: None] * 3)
    await link.open()
    with patch.object(
        link._loop, "call_soon_threadsafe", side_effect=RuntimeError("closed")
    ):
        await wait_until(lambda: dac.programs)
        dac.send(report(VOLUME, 1))
        reader = link._reader
        assert reader is not None
        await wait_until(lambda: not reader.is_alive())
    assert await link.close(1)


# Private data


async def test_the_serial_number_never_appears(
    hass: HomeAssistant,
    usb_ports: UsbPorts,
    dac: UsbDac,
    caplog: pytest.LogCaptureFixture,
    hass_storage: dict[str, Any],
) -> None:
    caplog.set_level(logging.DEBUG)
    texts: list[str] = []

    def note(session: usb_link.UsbSession, *more: object) -> None:
        link = session._link
        for item in (session, link, session._decoder, session.failure, *more):
            texts.extend((repr(item), str(item)))
        for owner in (session, session._decoder):
            texts.append(repr(vars(owner)))

    texts.append(repr(await usb_link.async_devices(hass)))
    texts.append(repr(await usb_link.async_identify(hass)))
    async with connected(hass) as session:
        note(session, await control(session))
        # In the middle of the serial number.
        dac.on_request = lambda: dac.send(*dac.reply()[:64])
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.1),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await session.read_status()
        note(session, error.value, error.value.__context__, error.getrepr())
    for broken in (62, 69):
        async with connected_again(hass, dac) as session:
            damaged = dac.reply()
            damaged[broken] = damaged[broken][:-1] + b"\x01"
            dac.on_request = lambda damaged=damaged: dac.send(*damaged)  # type: ignore[misc]
            with pytest.raises(transport.CommunicationError) as error:
                await session.read_status()
            note(session, error.value, error.value.__context__, error.getrepr())
    dac.open_error = errno.EACCES
    with pytest.raises(transport.CommunicationError) as error:
        await usb_link.async_identify(hass)
    texts.append(repr(error.getrepr()))
    texts.extend((caplog.text, repr(hass_storage)))
    serial = SERIAL.rstrip(b"\0")
    for start in range(0, len(serial) - 3):
        part = serial[start : start + 4]
        for form in (part.decode(), part.hex(), part.hex(" "), repr(part)[2:-1]):
            assert not [text for text in texts if form in text], form


@asynccontextmanager
async def connected_again(hass: HomeAssistant, dac: UsbDac) -> AsyncIterator[Watched]:
    dac.on_request = dac.answer
    async with connected(hass) as session:
        yield session
