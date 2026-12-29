"""Lose reports of a simulated DX5 II, as when this computer is busy.

The driver keeps 63 reports for each program. While they are not read, it drops the newer
ones silently. So the lost ones follow those that are still read.
"""

import asyncio
import os
import socket
import threading
from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.topping_control import transport, usb_link
from custom_components.topping_control.peq import PeqTracker
from custom_components.topping_control.peq_edit import BOTH, preamp_edit
from custom_components.topping_control.protocol import (
    CMD_BALANCE,
    CMD_INPUT,
    CMD_MUTE,
    CMD_SCENE_1,
    CMD_VOLUME,
    DeviceStatus,
    ProtocolError,
    UnrecognisedEvent,
)

from .conftest import wait_until
from .test_usb_link import (
    LIMIT,
    STATUS,
    connected,
    control,
    forbidden,
    nothing_is_left,
    recall,
)
from .test_usb_peq import change, edits, first, tracked
from .usb_dac import (
    ACTIONS,
    EMPTY,
    GET_PROFILES,
    REGISTERS,
    REPLY,
    REQUEST,
    UNITY,
    UsbDac,
    UsbPorts,
    profile,
    report,
    unread,
    write_frame,
)

__all__ = ["nothing_is_left"]

READ_PROFILES = write_frame(GET_PROFILES, 1)
WHOLE = len(REPLY)
# Two profiles, after the active one and two numbers.
UPLOAD = 3 + 2 * 78


class Loser:
    """Sends reports as one reply, of which some are lost."""

    def __init__(self, dac: UsbDac) -> None:
        self.dac = dac
        # The thread that reads has to wait for this.
        self.late = threading.Lock()
        # Of the damaged reply that is being sent.
        self.unsent = 0

    def __call__(
        self, items: list[bytes], at: int, count: int, pause: float = 0
    ) -> None:
        async def reply(end: socket.socket) -> None:
            await self.send(end, items[:at], items[at + count :], pause)

        self.dac.send_with(reply)

    async def send(
        self, end: socket.socket, before: list[bytes], after: list[bytes], pause: float
    ) -> None:
        self.unsent = len(after)
        while len(before) > 30:
            for item in before[:30]:
                end.send(item)
            before = before[30:]
            await self.everything_is_read(end)
        with self.late:
            # More than the driver keeps, wherever the thread is.
            for item in [*before, *[EMPTY] * 2 * LIMIT]:
                end.send(item)
        await self.everything_is_read(end)
        for start in range(0, len(after), 30):
            for item in after[start : start + 30]:
                end.send(item)
                self.unsent -= 1
            await self.everything_is_read(end)
            await asyncio.sleep(pause)

    @staticmethod
    async def everything_is_read(end: socket.socket) -> None:
        while end.fileno() >= 0 and unread(end):  # noqa: ASYNC110
            await asyncio.sleep(0.001)
        # The thread has also noticed that there is no more.
        await asyncio.sleep(0.02)


@pytest.fixture
def dac(usb_ports: UsbPorts) -> UsbDac:
    return usb_ports.add()


@pytest.fixture
def lose(dac: UsbDac) -> Iterator[Loser]:
    loser, read = Loser(dac), os.read

    def read_late(file: int, size: int) -> bytes:
        with loser.late:
            return read(file, size)

    with patch.object(os, "read", read_late):
        yield loser


# The place of the first lost report, and how many are lost.
PLACES = [
    pytest.param(0, 1, id="first"),
    pytest.param(0, 30, id="start"),
    pytest.param(35, 1, id="one in the middle"),
    pytest.param(35, 20, id="middle"),
    pytest.param(WHOLE - 20, 20, id="end"),
    pytest.param(WHOLE - 1, 1, id="last"),
    pytest.param(0, WHOLE, id="everything"),
]


def lose_once(dac: UsbDac, lose: Loser, at: int, count: int) -> None:
    def answer() -> None:
        dac.on_request = dac.answer
        lose(dac.reply(), at, count)

    dac.on_request = answer


# Status


@pytest.mark.parametrize(("at", "count"), PLACES)
async def test_the_first_status(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, at: int, count: int
) -> None:
    """Home Assistant is busy when it starts, and must not give up USB for that."""
    lose_once(dac, lose, at, count)
    async with connected(hass) as session:
        assert dac.written == [REQUEST] * 2
        assert (await session.read_status()).raw == STATUS
        assert session.failure is None
    assert dac.written == [REQUEST] * 3
    assert dac.opened == 1


@pytest.mark.parametrize(("at", "count"), PLACES)
async def test_a_later_status(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, at: int, count: int
) -> None:
    async with connected(hass) as session:
        lose_once(dac, lose, at, count)
        assert (await session.read_status()).raw == STATUS
        # Something else can have been lost too.
        assert UnrecognisedEvent(CMD_BALANCE) in session.unrecognised
        assert session.failure is None
    assert dac.written == [REQUEST] * 3


async def test_the_rest_of_a_reply_can_follow_the_next_request(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    """A reply takes about as long as the wait before the status is requested again."""
    everything_is_read = lose.everything_is_read

    async def requested_again(end: socket.socket) -> None:
        await everything_is_read(end)
        await wait_until(lambda: len(dac.written) == 3)

    async with connected(hass) as session:
        lose_once(dac, lose, 0, 1)
        with patch.object(lose, "everything_is_read", requested_again):
            assert (await session.read_status()).raw == STATUS
        assert session.failure is None
    assert dac.written == [REQUEST] * 3


async def test_a_change_that_was_lost_is_in_the_status(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    """The first half of the reply shows the old volume. Nothing puts halves together."""
    async with connected(hass) as session:

        def answer() -> None:
            dac.on_request = dac.answer
            old = dac.reply()
            dac.settings["volume"] = 60
            lose([*old[:30], report(REGISTERS["volume"], 60), *old[30:]], 30, 1)

        dac.on_request = answer
        assert (await session.read_status()).raw["volume"] == 60
    assert dac.written == [REQUEST] * 3


async def test_nothing_is_repeated_after_a_complete_reply(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    """What was lost after the last record does not belong to the reply."""
    async with connected(hass) as session:
        dac.on_request = lambda: lose(dac.reply(), WHOLE, 0)
        assert (await session.read_status()).raw == STATUS
        await wait_until(lambda: session.unrecognised)
        await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    assert dac.written == [REQUEST] * 2


async def test_nothing_is_repeated_without_a_loss(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with tracked(hass) as (session, peq):
        assert (await session.read_status()).raw == STATUS
        await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
        assert peq.shown is not None and session.failure is None
        assert session.unrecognised == []
    assert dac.written == [REQUEST, READ_PROFILES, REQUEST]


@pytest.mark.parametrize("begin", [False, True])
async def test_losses_without_an_end(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, begin: bool
) -> None:
    """The time limit of the first request stays, and nothing is written after it."""

    async def read() -> None:
        async with connected(hass) as session:
            dac.on_request = lambda: lose(dac.reply(), 35, 1)
            await session.read_status()

    if begin:
        dac.on_request = lambda: lose(dac.reply(), 35, 1)
    loop = asyncio.get_running_loop()
    with (
        patch.object(transport, "RESPONSE_TIMEOUT", 0.8),
        patch.object(usb_link, "SUPERSEDED_DELAY", 0.02),
        pytest.raises(transport.CommunicationError) as error,
    ):
        started = loop.time()
        await read()
    assert loop.time() - started < 3
    assert error.value.reason == ("deadline" if begin else "superseded")
    written = len(dac.written)
    assert 3 <= written < 40
    await asyncio.sleep(0.2)
    assert dac.written == [REQUEST] * written


# Profiles


@pytest.mark.parametrize(
    ("at", "count"),
    [
        pytest.param(0, 1, id="active profile"),
        pytest.param(1, 1, id="first number"),
        pytest.param(0, 20, id="start"),
        pytest.param(20, 1, id="directly after the start"),
        pytest.param(70, 5, id="middle"),
        # The next report has the expected number, but belongs to the other profile.
        pytest.param(70, 78, id="as many as a profile has"),
        pytest.param(UPLOAD - 1, 1, id="last"),
        pytest.param(0, UPLOAD, id="everything"),
    ],
)
async def test_an_upload(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, at: int, count: int
) -> None:
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        dac.active = 1
        unsent: list[int] = []

        def upload_again() -> None:
            # It is not known what the real device does with a request before the end.
            unsent.append(lose.unsent)
            dac.upload()

        def upload() -> None:
            dac.on_get_profiles = upload_again
            lose(dac.upload_reports(), at, count, 0.03)

        dac.on_get_profiles = upload
        assert await session.read_peq()
        assert peq.shown is not None
        assert peq.shown.slot == 2
        assert first(peq.shown).frequency_hz == 105
        assert unsent == [0]
        await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
        assert session.failure is None
        assert dac.written == [REQUEST, READ_PROFILES, READ_PROFILES]


async def test_an_upload_that_begins_after_the_loss(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    """It is complete, but the request is only repeated when it is over."""
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)

        def upload() -> None:
            dac.on_get_profiles = dac.upload
            lose(dac.upload_reports(), 0, 0, 0.03)

        dac.on_get_profiles = upload
        assert await session.read_peq()
        assert peq.shown is not None and peq.shown.slot == 1
        await asyncio.sleep(3 * usb_link.SUPERSEDED_DELAY)
        # An answer that nobody waits for would end the session.
        assert session.failure is None
        assert (await session.read_status()).raw == STATUS
    assert dac.written == [REQUEST, READ_PROFILES, READ_PROFILES, REQUEST]


async def test_uploads_with_losses_without_an_end(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        dac.on_get_profiles = lambda: lose(dac.upload_reports(), 70, 1)
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 1.5),
            patch.object(usb_link, "SUPERSEDED_DELAY", 0.03),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await session.read_peq()
        assert error.value.reason == "deadline"
        assert peq.shown is None
    written = len(dac.written)
    assert 3 <= written < 40
    await asyncio.sleep(0.2)
    assert dac.written == [REQUEST, *[READ_PROFILES] * (written - 1)]


async def test_mute_does_not_wait_for_the_repetition(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        dac.on_get_profiles = lambda: lose(dac.upload_reports(), 70, 1)
        with (
            patch.object(usb_link, "SUPERSEDED_DELAY", 1),
            patch.object(transport, "PEQ_HANDOVER", 0.01),
        ):
            reading = hass.async_create_task(session.read_peq())
            await wait_until(lambda: session._again)
            peq.control_waiting.set()
            assert not await reading
            await control(session, CMD_MUTE, 1)
            assert session._again is None
        assert session.failure is None
    assert dac.changes == [(GET_PROFILES, 1), (REGISTERS["is_mute"], 1)]


async def test_an_edit_after_a_loss(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    dac.settings |= {"output_type": 6, "volume": 151}
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)

        def upload() -> None:
            dac.on_get_profiles = dac.upload
            lose(dac.upload_reports(), 0, 20)

        dac.on_get_profiles = upload
        assert await session.read_peq()
        # The beginning of the first upload was lost. It may still come, so the first
        # edit waits for UPLOAD_LOST, and the next one does not.
        loop = asyncio.get_running_loop()
        with patch.object(transport, "PEQ_ATTEMPTS", 3):
            started = loop.time()
            await change(session, preamp_edit(1, BOTH, gain=-2))
            assert usb_link.UPLOAD_LOST <= loop.time() - started < usb_link.UPLOAD_LIMIT
            started = loop.time()
            await change(session, preamp_edit(1, BOTH, gain=-3))
            assert loop.time() - started < usb_link.UPLOAD_LOST
        assert session.failure is None
        assert peq.shown is not None and peq.shown.left.gain == round(
            UNITY * 10 ** (-3 / 20)
        )
    # Two values for each channel, for each edit.
    assert len(edits(dac)) == 8


# Changes


async def test_a_reply_to_the_first_request_confirms_no_change(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    """If its beginning was not lost after all, each reply is one request late."""
    async with connected(hass) as session:
        # The state at the time of each request.
        late: list[list[bytes]] = []

        def answer() -> None:
            late.append(dac.reply())
            if len(late) == 1:
                lose([], 0, 0)
            else:
                dac.send(*late[-2])

        dac.on_request = answer
        assert (await session.read_status()).raw == STATUS
        assert (await control(session)).raw["volume"] == 182
        assert session.failure is None
    # The status from before the change did not count.
    assert dac.written == [
        *[REQUEST] * 4,
        write_frame(REGISTERS["volume"], 182),
        *[REQUEST] * 2,
    ]


@pytest.mark.parametrize(
    ("command", "field", "value"),
    [
        (CMD_VOLUME, "volume", 182),
        (CMD_MUTE, "is_mute", 1),
        (CMD_INPUT, "input_type", 2),
    ],
)
@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("reported", [False, True])
async def test_a_loss_while_a_change_waits_for_its_reply(
    hass: HomeAssistant,
    dac: UsbDac,
    lose: Loser,
    command: int,
    field: str,
    value: int,
    applied: bool,
    reported: bool,
) -> None:
    """The result is uncertain, whether or not the reply was lost."""

    def lossy(name: str, new: int) -> None:
        if applied:
            dac.settings[name] = new
        lose([report(REGISTERS[name], new)], int(reported), int(not reported))

    async with connected(hass) as session:
        dac.on_change = lossy
        submitted: list[Any] = []
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.4),
            pytest.raises(transport.CommunicationError),
        ):
            await control(session, command, value, submitted.append)
        assert len(submitted) == 1
        assert session.failure is not None
        with pytest.raises(transport.CommunicationError):
            await session.read_status()
    await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    assert dac.changes == [(REGISTERS[field], value)]


@pytest.mark.parametrize(("at", "count"), PLACES)
@pytest.mark.parametrize("applied", [False, True])
async def test_a_loss_in_the_status_that_confirms_a_change(
    hass: HomeAssistant,
    dac: UsbDac,
    lose: Loser,
    at: int,
    count: int,
    applied: bool,
) -> None:
    """Something else can have changed meanwhile, so it is no success either way."""

    def do(name: str, new: int) -> None:
        if applied:
            dac.settings[name] = new
        lose_once(dac, lose, at, count)
        dac.send(report(REGISTERS[name], new))

    async with connected(hass) as session:
        dac.on_change = do
        with pytest.raises(transport.CommunicationError) as error:
            await control(session)
        assert error.value.reason == "state_mismatch"
    await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    assert dac.changes == [(REGISTERS["volume"], 182)]


async def test_a_loss_in_the_status_before_a_change(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    async with connected(hass) as session:
        lose_once(dac, lose, 35, 1)
        with pytest.raises(transport.CommunicationError) as error:
            await control(session, submitted=forbidden)
        assert error.value.reason == "state_mismatch"
    assert dac.changes == []


async def test_a_loss_while_an_edit_is_read_back(
    hass: HomeAssistant, dac: UsbDac, lose: Loser
) -> None:
    dac.settings |= {"output_type": 6, "volume": 151}
    async with tracked(hass) as (session, _):
        reads = 0

        def upload() -> None:
            nonlocal reads
            reads += 1
            if edits(dac):
                dac.on_get_profiles = dac.upload
                lose(dac.upload_reports(), 70, 1)
            else:
                dac.upload()

        dac.on_get_profiles = upload
        with pytest.raises(transport.CommunicationError):
            await change(session, preamp_edit(1, BOTH, gain=-3))
    await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    written = edits(dac)
    assert len(written) == len(set(written)) == 4
    # Stored once, and the DAC still has its profiles.
    assert len(dac.profiles) == 2 and dac.profiles[1] == profile(
        "Other", (1, 4, 105, -20, 7071)
    )


# Scenes, whose volume is only known afterwards

MUTE, SCENE = (REGISTERS["is_mute"], 1), (ACTIONS["scene_1"], 1)
UNMUTE = (REGISTERS["is_mute"], 0)


@pytest.fixture
def scene(dac: UsbDac) -> Iterator[None]:
    dac.scene = {"volume": 60}
    with patch.object(transport, "SCENE_SETTLE", 0.3):
        yield


@pytest.mark.usefixtures("scene")
@pytest.mark.parametrize("too_loud", [False, True])
async def test_a_loss_before_the_status_of_a_scene(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, too_loud: bool
) -> None:
    """The whole status is read after the loss, so it decides, and the limit applies."""

    def act(field: str, value: int) -> None:
        if field == "scene_1":
            # The report of the new volume is lost.
            dac.settings |= dac.scene
            dac.send(report(ACTIONS[field], value))
            dac.ports.loop.call_later(0.05, lose, [], 0, 0)
        else:
            dac.change(field, value)

    def unmute(status: DeviceStatus) -> None:
        assert dac.settings["is_mute"] == 1
        assert UnrecognisedEvent(CMD_BALANCE) in session.unrecognised
        assert status.raw["volume"] == 60
        if too_loud:
            raise ProtocolError("policy_rejected", "Too loud")

    async with connected(hass) as session:
        dac.on_change = act
        if too_loud:
            with pytest.raises(transport.ControlRejected):
                await recall(session, CMD_SCENE_1, unmute=unmute)
        else:
            after = await recall(session, CMD_SCENE_1, unmute=unmute)
            assert (after.raw["volume"], after.raw["is_mute"]) == (60, 0)
        assert session.failure is None
    assert dac.changes == [MUTE, SCENE, *([] if too_loud else [UNMUTE])]
    assert dac.settings["is_mute"] == int(too_loud)


@pytest.mark.usefixtures("scene")
@pytest.mark.parametrize(("at", "count"), PLACES)
async def test_a_loss_in_the_status_of_a_scene(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, at: int, count: int
) -> None:
    """The volume can have changed again, so the device stays muted."""

    def act(field: str, value: int) -> None:
        if field == "scene_1":
            lose_once(dac, lose, at, count)
        dac.change(field, value)

    async with connected(hass) as session:
        dac.on_change = act
        with pytest.raises(transport.CommunicationError) as error:
            await recall(session, CMD_SCENE_1, unmute=forbidden)
        assert error.value.reason == "state_mismatch"
        assert session.failure is not None
    await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    assert dac.changes == [MUTE, SCENE]
    assert dac.settings["is_mute"] == 1


@pytest.mark.usefixtures("scene")
@pytest.mark.parametrize("where", ["reply", "status"])
@pytest.mark.parametrize("applied", [False, True])
async def test_a_loss_while_the_unmute_is_confirmed(
    hass: HomeAssistant, dac: UsbDac, lose: Loser, where: str, applied: bool
) -> None:
    """The volume was accepted before. The unmute is uncertain, and is not repeated."""

    def act(field: str, value: int) -> None:
        if (field, value) != ("is_mute", 0):
            dac.change(field, value)
            return
        if applied:
            dac.settings[field] = value
        if where == "reply":
            lose([report(REGISTERS[field], value)], 0, 1)
        else:
            lose_once(dac, lose, 35, 1)
            dac.send(report(REGISTERS[field], value))

    accepted: list[object] = []
    async with connected(hass) as session:
        dac.on_change = act
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 1),
            pytest.raises(transport.CommunicationError),
        ):
            await recall(
                session,
                CMD_SCENE_1,
                unmute=lambda status: accepted.append(status.raw["volume"]),
            )
        assert session.failure is not None
    assert accepted and set(accepted) == {60}
    await asyncio.sleep(2 * usb_link.SUPERSEDED_DELAY)
    assert dac.changes == [MUTE, SCENE, UNMUTE]
    assert dac.settings["is_mute"] == int(not applied)


# The link


@pytest.mark.parametrize("profiles", [False, True])
@pytest.mark.parametrize("sooner", [0, 10, 20])
async def test_a_thread_that_is_held_up_while_it_reads(
    hass: HomeAssistant, dac: UsbDac, profiles: bool, sooner: int
) -> None:
    """Its pass ends, and the loss is noted, up to 20 reports before the real place."""
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        [end] = dac.programs
        assert session._link is not None
        file = session._link._file
        read = os.read
        ready, held, go = (threading.Event() for _ in range(3))
        reads = 0

        def read_late(number: int, size: int) -> bytes:
            nonlocal reads
            if number == file:
                ready.wait(5)
                reads += 1
                if reads == 21:
                    held.set()
                    go.wait(5)
            return read(number, size)

        async def answer(items: list[bytes]) -> None:
            for _ in range(20):
                end.send(EMPTY)
            ready.set()
            await wait_until(held.is_set)
            # The driver keeps these. The pass ends after 43 of them.
            for item in [*[EMPTY] * (LIMIT - 20 - sooner), *items[: 20 + sooner]]:
                end.send(item)
            go.set()
            while unread(end):  # noqa: ASYNC110
                await asyncio.sleep(0.001)
            await asyncio.sleep(0.02)
            for item in items[25 + sooner :]:
                end.send(item)
                await asyncio.sleep(0.001)

        def once() -> None:
            items = dac.upload_reports() if profiles else dac.reply()
            first_reply = dac.ports.loop.create_task(answer(items))

            async def follow() -> None:
                # The device sends one reply after the other.
                await first_reply
                (dac.upload if profiles else dac.answer)()

            def again() -> None:
                dac.tasks.append(dac.ports.loop.create_task(follow()))

            dac.on_request = dac.on_get_profiles = again
            dac.tasks.append(first_reply)

        dac.on_request = dac.on_get_profiles = once
        with patch.object(os, "read", read_late):
            if profiles:
                assert await session.read_peq()
                assert peq.shown is not None
                assert first(peq.shown).frequency_hz == 1000
            else:
                assert (await session.read_status()).raw == STATUS
        assert held.is_set()
        assert session.failure is None
        request = READ_PROFILES if profiles else REQUEST
        assert dac.written == [REQUEST, request, request]


@pytest.mark.parametrize("many", [usb_link.BATCH, usb_link.BATCH + 10])
async def test_a_loss_keeps_its_place(
    hass: HomeAssistant, dac: UsbDac, many: int
) -> None:
    """Also if the event loop was busy, and much is waiting."""
    [device] = await usb_link.async_devices(hass)
    received: list[tuple[list[bytes], bool]] = []
    link = usb_link._Link(
        device,
        lambda _, reports, gap: received.append((reports, gap)),
        *[lambda *_: None] * 2,
    )
    link._hand_over([REPLY[0]] * many, gap=True)
    link._hand_over([REPLY[1]])
    link._hand_over([], gap=True)
    link._hand_over([REPLY[2]])
    while link.deliver():
        pass
    assert received == [
        ([REPLY[0]] * usb_link.BATCH, False),
        ([REPLY[0]] * (many - usb_link.BATCH), True),
        ([REPLY[1]], True),
        ([REPLY[2]], False),
    ]
    assert await link.close(1)
