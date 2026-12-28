"""Read and change the PEQ of a simulated DX5 II over USB, and show its input level."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.topping_control import transport, usb_link
from custom_components.topping_control.input_level import InputLevelHub, LevelEvent
from custom_components.topping_control.peq import PeqState, PeqTracker
from custom_components.topping_control.peq_edit import (
    BOTH,
    FLAT,
    LEFT,
    RIGHT,
    AddProfile,
    PeqChange,
    RenameProfile,
    filter_edit,
    preamp_edit,
    validate_change,
)
from custom_components.topping_control.protocol import (
    CMD_MUTE,
    CMD_PEQ_ENABLE,
    CMD_PEQ_SLOT,
    DeviceStatus,
)

from .conftest import wait_until
from .test_usb_link import WRITES, Watched, connected, control, nothing_is_left, place
from .usb_dac import (
    ACTIVE,
    ADD,
    GET_PROFILES,
    PEQ_ON,
    PROFILES,
    SELECT,
    UNITY,
    UsbDac,
    UsbPorts,
    profile,
    report,
    write_frame,
)

__all__ = ["nothing_is_left"]

OPTIONS = {"max_volume_lo_bal": 100, "max_peq_boost": 12}
# What the simulated device has in the first filter of its first profile.
ON_LEFT, ON_RIGHT = 0x9105, 0x910A
PRIVATE = "Invented"


@pytest.fixture
def dac(usb_ports: UsbPorts) -> UsbDac:
    dac = usb_ports.add()
    dac.settings |= {"output_type": 6, "volume": 151}
    return dac


@pytest.fixture(autouse=True)
def short_waits() -> Iterator[None]:
    with (
        patch.object(usb_link, "PROFILE_WAIT", 0.3),
        # Most other tests never query the PEQ.
        patch.object(transport, "PEQ_ATTEMPTS", 3),
    ):
        yield


@pytest.fixture(autouse=True)
def names_are_private(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No name of a profile may reach the log, whatever happens."""
    caplog.set_level(logging.DEBUG, logger="custom_components.topping_control")
    yield
    for record in caplog.get_records("call"):
        if record.name.startswith("custom_components.topping_control"):
            assert PRIVATE not in record.getMessage() + str(record.exc_text)


@asynccontextmanager
async def tracked(hass: HomeAssistant) -> AsyncIterator[tuple[Watched, PeqTracker]]:
    """Open a session that knows the profiles."""
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        assert await session.read_peq()
        yield session, peq


async def change(session: Watched, item: PeqChange, **options: Any) -> DeviceStatus:
    """Make a change of the PEQ with the checks of the coordinator."""
    context = await session.read_status()

    def policy(status: DeviceStatus, state: PeqState) -> Any:
        return validate_change(status, state, item, {**OPTIONS, **options})

    return await session.edit_peq(
        transport.EditPlan(item.command, context, policy),
        lambda: True,
        lambda _: None,
    )


def edits(dac: UsbDac) -> list[tuple[int, int]]:
    """Return what was written, without the requests to read."""
    return [item for item in dac.changes if item[0] != GET_PROFILES]


def first(state: PeqState | None, side: str = "left") -> Any:
    assert state is not None
    return getattr(state, side).filters[0]


# Reading


async def test_the_profiles_are_read(hass: HomeAssistant, dac: UsbDac) -> None:
    async with tracked(hass) as (session, peq):
        assert peq.shown is not None
        assert peq.shown.names == ((1, "Invented"), (2, "Other"))
        assert (peq.shown.slot, peq.shown.slots) == (1, 2)
        item = first(peq.shown)
        assert (item.enabled, item.type, item.frequency_hz) == (True, 1, 1000)
        assert (item.gain, item.q_val) == (30, 7070)
        assert peq.shown.left == peq.shown.right
        assert peq.shown.boost == 3
        # Nothing tells whether both channels are joined.
        assert peq.shown.together is None
        assert dac.changes == [(GET_PROFILES, 1)]
        assert not session.ended


def without(*places: int) -> Callable[[list[bytes]], list[bytes]]:
    return lambda items: [item for at, item in enumerate(items) if at not in places]


def swapped(items: list[bytes]) -> list[bytes]:
    items[20], items[21] = items[21], items[20]
    return items


def twice(items: list[bytes]) -> list[bytes]:
    return [*items[:20], items[19], *items[20:]]


def eleven(items: list[bytes]) -> list[bytes]:
    return [items[0], report(PROFILES, 11, 2, 0), *items[2:]]


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (without(40), "invalid_reply"),
        (without(2), "invalid_reply"),
        (without(1), "deadline"),
        (without(158), "deadline"),
        (lambda items: items[:90], "deadline"),
        (swapped, "invalid_reply"),
        (twice, "invalid_reply"),
        (eleven, "invalid_reply"),
    ],
)
async def test_an_incomplete_upload_gives_no_profile(
    hass: HomeAssistant,
    dac: UsbDac,
    damage: Callable[[list[bytes]], list[bytes]],
    reason: str,
) -> None:
    dac.on_get_profiles = lambda: dac.send(*damage(dac.upload_reports()))
    async with connected(hass) as session:
        peq = PeqTracker(lambda: None)
        session.track_peq(peq)
        with (
            patch.object(transport, "RESPONSE_TIMEOUT", 0.3),
            pytest.raises(transport.CommunicationError) as error,
        ):
            await session.read_peq()
        assert error.value.reason == reason
        assert peq.state is None and not peq.reported


@pytest.mark.parametrize("active", [2, 9, 10, 255])
async def test_an_active_profile_that_does_not_exist(
    hass: HomeAssistant, dac: UsbDac, active: int
) -> None:
    dac.active = active
    async with tracked(hass) as (session, peq):
        assert peq.shown is None
        with pytest.raises(transport.CommunicationError):
            await change(session, preamp_edit(1, BOTH, gain=-3))
    assert edits(dac) == []


async def test_an_upload_for_another_program(hass: HomeAssistant, dac: UsbDac) -> None:
    async with tracked(hass) as (session, peq):
        for _ in range(3):
            dac.upload()
        # Also while a change waits for its reply, and before our own request.
        await control(session)
        dac.upload()
        assert await session.read_peq()
        assert not peq.stale and peq.shown is not None
        assert session.failure is None


async def test_an_upload_that_began_before_our_request(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """Its first half can be from the time before a change. The next one counts."""
    async with tracked(hass) as (session, peq):
        old = dac.upload_reports()
        dac.send(*old[:60])
        await asyncio.sleep(0.05)
        dac.profiles[0] = profile("Newer", (1, 1, 50, 0, 7070))

        def finish_the_old_one() -> None:
            dac.on_get_profiles = dac.upload
            dac.send(*old[60:])

        dac.on_get_profiles = finish_the_old_one
        assert await session.read_peq()
        assert first(peq.shown).frequency_hz == 50
        # Once by us, once more after the foreign one had ended.
        assert dac.changes.count((GET_PROFILES, 1)) == 3


async def test_a_change_during_the_upload(hass: HomeAssistant, dac: UsbDac) -> None:
    """Half of the profiles are from before it, so they are not used."""
    async with tracked(hass) as (session, peq):

        def torn() -> None:
            dac.on_get_profiles = dac.upload
            items = dac.upload_reports()
            dac.send(*items[:50], report(ON_LEFT, 1), *items[50:])

        dac.on_get_profiles = torn
        await session.read_peq()
        # What was read before stays visible, but nothing relies on it.
        assert peq.stale and not session.peq_recent
        assert await session.read_peq()
        assert not peq.stale and peq.shown is not None


async def test_two_programs_do_not_answer_each_other_forever(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """Every upload begins with the active profile, which is no news by itself."""
    async with tracked(hass) as (session, peq):
        for _ in range(3):
            dac.upload()
            await asyncio.sleep(0.03)
        await asyncio.sleep(0.1)
        assert session.events == [] and session.unrecognised == []
        assert not peq.stale


@pytest.mark.parametrize("wait", [False, True])
async def test_a_reported_profile_with_the_same_number(
    hass: HomeAssistant, dac: UsbDac, wait: bool
) -> None:
    """Another one can have taken the place of a deleted one."""
    async with tracked(hass) as (session, peq):
        del dac.profiles[0]
        dac.send(report(ACTIVE, 0, index=1))
        if wait:
            await wait_until(lambda: peq.stale)
        else:
            await asyncio.sleep(0.02)
        with pytest.raises(transport.ControlRejected):
            shown = ("Invented", 2)
            await change(session, replace(preamp_edit(1, BOTH, gain=-3), profile=shown))
    assert edits(dac) == []


async def test_a_change_at_the_device_makes_the_filters_old(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with tracked(hass) as (session, peq):
        # Another program changes one value after the other.
        for register, value in ((0x9101, 1), (0x9102, 70), (0x9105, 1)):
            dac.hold(register, value)
        await wait_until(lambda: peq.stale)
        assert [event.field for event in session.events] == ["peq_index"]
        assert await session.read_peq()
        assert not peq.stale and first(peq.shown).frequency_hz == 70


# Selecting, and on or off


async def test_select_and_mute_at_once(hass: HomeAssistant, dac: UsbDac) -> None:
    """The last report of the selection comes after the one that is the reply."""
    async with tracked(hass) as (session, peq):
        await control(session, CMD_PEQ_SLOT, 2)
        assert dac.active == 1
        # The reports of the selection that are still under way belong to it.
        assert (await control(session, CMD_MUTE, 1)).raw["is_mute"] == 1
        assert await session.read_peq()
        assert peq.shown is not None and peq.shown.slot == 2
        assert first(peq.shown).type == 4
    assert edits(dac)[0] == (SELECT, 1)


@pytest.mark.parametrize("value", [0, 1])
async def test_on_and_off(hass: HomeAssistant, dac: UsbDac, value: int) -> None:
    dac.peq_on = 1 - value
    async with tracked(hass) as (session, peq):
        await session.read_status()
        # Part of every status, unlike over Bluetooth.
        assert peq.reported["enable"] == 1 - value
        await control(session, CMD_PEQ_ENABLE, value)
        assert dac.peq_on == value and peq.reported["enable"] == value
        dac.peq_on = 1 - value
        dac.send(report(PEQ_ON, 1 - value))
        await wait_until(lambda: peq.reported["enable"] == 1 - value or session.events)
        await session.read_status()
        assert peq.reported["enable"] == 1 - value
    assert edits(dac) == [(PEQ_ON, value)]


@pytest.mark.parametrize("value", [0, 1])
async def test_the_recorded_reports_of_the_peq_switch(
    hass: HomeAssistant, dac: UsbDac, value: int
) -> None:
    """The simulated device sends, and the integration writes, what was recorded."""
    [item] = [item for item in WRITES["writes"] if place(item) == (PEQ_ON, value)]
    dac.peq_on = 1 - value
    async with tracked(hass) as (session, _):
        with patch.object(dac, "send", wraps=dac.send) as send:
            await control(session, CMD_PEQ_ENABLE, value)
    assert item["sent"] in [data[1:].hex() for data in dac.written]
    sent = [[data.hex() for data in call.args] for call in send.call_args_list]
    assert [data for _, data in item["reports"]] in sent


# Editing


async def test_an_edit_of_both_channels(hass: HomeAssistant, dac: UsbDac) -> None:
    """Each channel gets all of its values, and the on value is the last one."""
    before = [*dac.profiles[0]], [*dac.profiles[1]]
    async with tracked(hass) as (session, peq):
        await change(session, filter_edit(1, BOTH, 1, gain=-3.5))
        assert first(peq.shown).gain == first(peq.shown, "right").gain == -35
    values = [(1, 1), (2, 1000), (3, -35), (4, 7070), (5, 1)]
    assert edits(dac) == [
        *((0x9100 + sub, value) for sub, value in values),
        *((0x9105 + sub, value) for sub, value in values),
    ]
    expected = profile("Invented", (1, 1, 1000, -35, 7070))
    assert dac.profiles == [expected, before[1]] and dac.held == {}


@pytest.mark.parametrize(
    ("channel", "side", "last"), [(LEFT, "left", ON_LEFT), (RIGHT, "right", ON_RIGHT)]
)
async def test_an_edit_of_one_channel(
    hass: HomeAssistant, dac: UsbDac, channel: int, side: str, last: int
) -> None:
    async with tracked(hass) as (session, peq):
        await change(session, filter_edit(1, channel, 1, frequency=55))
        other = "right" if side == "left" else "left"
        assert first(peq.shown, side).frequency_hz == 55
        assert first(peq.shown, other).frequency_hz == 1000
        assert [register for register, _ in edits(dac)] == [*range(last - 4, last + 1)]
        # The channels differ now, so both can only be changed one by one.
        with pytest.raises(transport.ControlRejected):
            await change(session, filter_edit(1, BOTH, 1, gain=0))
    assert len(edits(dac)) == 5


@pytest.mark.parametrize(
    ("channel", "registers"),
    [
        (BOTH, [0x9C01, 0x9C02, 0x9C03, 0x9C04]),
        (LEFT, [0x9C01, 0x9C02]),
        (RIGHT, [0x9C03, 0x9C04]),
    ],
)
async def test_the_preamp(
    hass: HomeAssistant, dac: UsbDac, channel: int, registers: list[int]
) -> None:
    async with tracked(hass) as (session, peq):
        await change(session, preamp_edit(1, channel, gain=-6))
        assert peq.shown is not None
        for side, code in ((peq.shown.left, LEFT), (peq.shown.right, RIGHT)):
            changed = channel in (BOTH, code)
            assert side.gain == (round(UNITY * 10 ** (-6 / 20)) if changed else UNITY)
    assert [register for register, _ in edits(dac)] == registers


async def test_a_value_that_somebody_left_is_replaced(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """Otherwise it would take effect together with ours."""
    async with tracked(hass) as (session, peq):
        dac.hold(0x9103, 120)
        dac.hold(0x9108, 120)
        await wait_until(lambda: peq.stale)
        await change(session, filter_edit(1, BOTH, 1, frequency=80))
        assert first(peq.shown).gain == first(peq.shown, "right").gain == 30
    assert dac.held == {}


async def test_a_report_proves_nothing(hass: HomeAssistant, dac: UsbDac) -> None:
    """The device reports each value at once, also one that it has only held back."""
    dac.effective = False
    async with tracked(hass) as (session, peq):
        for item in (
            filter_edit(1, BOTH, 1, gain=-3),
            preamp_edit(1, BOTH, gain=-3),
            RenameProfile(1, "Renamed", ("Invented", "Other")),
            AddProfile("Added", FLAT),
        ):
            with pytest.raises(transport.ControlRejected) as error:
                await change(session, item)
            assert error.value.reason == "state_mismatch", item
            assert peq.shown is not None and first(peq.shown).gain == 30
            assert session.failure is None


async def test_reading_decides_without_a_report(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    hold, send = dac.hold, dac.send

    def silent(register: int, value: int) -> None:
        dac.send = lambda *_: None  # type: ignore[method-assign]
        hold(register, value)
        dac.send = send  # type: ignore[method-assign]

    dac.hold = silent  # type: ignore[method-assign]
    async with tracked(hass) as (session, peq):
        await change(session, filter_edit(1, BOTH, 1, gain=-3.5))
        assert first(peq.shown).gain == -35


async def test_a_foreign_edit_in_between_is_noticed(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    hold = dac.hold

    def interfere(register: int, value: int) -> None:
        hold(register, value)
        if register == ON_RIGHT:
            # Another program changes the second filter.
            hold(0x9203, 60)
            hold(0x9205, 1)

    dac.hold = interfere  # type: ignore[method-assign]
    async with tracked(hass) as (session, _):
        with pytest.raises(transport.CommunicationError):
            await change(session, filter_edit(1, BOTH, 1, gain=-3.5))


@pytest.mark.parametrize(
    "item",
    [
        filter_edit(1, BOTH, 1, gain=12),
        preamp_edit(1, LEFT, gain=6),
    ],
)
async def test_a_boost_above_the_limit_writes_nothing(
    hass: HomeAssistant, dac: UsbDac, item: PeqChange
) -> None:
    async with tracked(hass) as (session, _):
        with pytest.raises(transport.ControlRejected):
            await change(session, item, max_peq_boost=4)
    assert edits(dac) == []


@pytest.mark.parametrize("content", ["eleventh", "type"])
async def test_a_profile_that_is_not_understood_cannot_be_changed(
    hass: HomeAssistant, dac: UsbDac, content: str
) -> None:
    numbers = dac.profiles[0]
    if content == "eleventh":
        numbers[8 + 3 * 10] |= 1
    else:
        numbers[8] = 1 + 256 * 9 + 65536 * 30
    async with tracked(hass) as (session, peq):
        assert peq.shown is not None and peq.shown.boost is None
        with pytest.raises(transport.ControlRejected):
            await change(session, filter_edit(1, BOTH, 2, gain=0, enabled=True))
        assert edits(dac) == []
        # Another profile still can be selected.
        await control(session, CMD_PEQ_SLOT, 2)


async def test_an_edit_that_was_cancelled_is_still_complete(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The device would keep a part of it, and apply that with the next edit."""
    write, begun = os.write, asyncio.Event()
    loop = asyncio.get_running_loop()

    written: list[bytes] = []

    def slow(file: int, data: bytes) -> int:
        size = write(file, data)
        written.append(data)
        if data[6:8] == b"\x91\x02":
            loop.call_soon_threadsafe(begun.set)
            time.sleep(0.05)
        return size

    async def use() -> None:
        async with tracked(hass) as (session, _):
            await change(session, filter_edit(1, BOTH, 1, gain=-3.5))

    with patch.object(os, "write", slow):
        task = hass.async_create_task(use())
        await begun.wait()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
    # What the driver has taken. The simulated device drops it when the file is closed.
    values = (1, 1000, -35, 7070, 1)
    assert written[-10:] == [
        write_frame(first_one + place, value)
        for first_one in (0x9101, 0x9106)
        for place, value in enumerate(values)
    ]


async def test_a_lost_connection_during_an_edit(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """What the device kept is replaced by the next edit, which reads first."""
    hold = dac.hold

    def lose(register: int, value: int) -> None:
        hold(register, value)
        if register == 0x9103:
            dac.hold = lambda *_: None  # type: ignore[method-assign]
            dac.unplug()

    dac.hold = lose  # type: ignore[method-assign]
    with pytest.raises(transport.CommunicationError):
        async with tracked(hass) as (session, _):
            await change(session, filter_edit(1, BOTH, 1, gain=-3.5))
    assert list(dac.held) == [0x9101, 0x9102, 0x9103]
    dac.hold = hold  # type: ignore[method-assign]
    dac.ports.plug(dac)
    async with tracked(hass) as (session, peq):
        assert first(peq.shown).gain == 30
        await change(session, filter_edit(1, BOTH, 1, frequency=70))
        assert (first(peq.shown).frequency_hz, first(peq.shown).gain) == (70, 30)


@pytest.mark.parametrize("whole_channel", [False, True])
@pytest.mark.parametrize("ours", [False, True])
@pytest.mark.parametrize("left", [0x9103, 0x9C01])
async def test_what_is_held_elsewhere_does_not_take_effect(
    hass: HomeAssistant, dac: UsbDac, left: int, ours: bool, whole_channel: bool
) -> None:
    """An unfinished edit must not become part of the next one, in any filter.

    Whether the real device would apply it is unknown, so both are tested.
    """
    dac.whole_channel = whole_channel
    before = [*dac.profiles[0]]
    if ours:
        hold = dac.hold

        def lose(register: int, value: int) -> None:
            hold(register, value)
            if register == left:
                dac.hold = lambda *_: None  # type: ignore[method-assign]
                dac.unplug()

        dac.hold = lose  # type: ignore[method-assign]
        item = preamp_edit(1, LEFT, gain=6) if left > 0x9C00 else None
        with pytest.raises(transport.CommunicationError):
            async with tracked(hass) as (session, _):
                await change(session, item or filter_edit(1, LEFT, 1, gain=9))
        dac.hold = hold  # type: ignore[method-assign]
        dac.ports.plug(dac)
    async with tracked(hass) as (session, peq):
        if not ours:
            dac.hold(left, 90 if left < 0x9C00 else 2 * UNITY)
            await wait_until(lambda: peq.stale)
        assert left in dac.held
        dac.written.clear()
        await change(session, filter_edit(1, LEFT, 2, frequency=80))
        assert dac.held == {}
        # Its own on value came after all values.
        written = [register for register, _ in edits(dac)]
        ons = {0x9105, 0x9205, 0x9C02}
        first_on = min(at for at, item in enumerate(written) if item in ons)
        assert set(written[first_on:]) <= ons and written[-1] == 0x9205
        dac.written.clear()
        # Only once.
        await change(session, filter_edit(1, LEFT, 2, frequency=90))
        assert {register >> 8 for register, _ in edits(dac)} == {0x92}
    after = [*dac.profiles[0]]
    assert after[12] == 90
    assert [*after[:12], before[12], *after[13:]] == before


async def test_a_held_eleventh_filter_prevents_an_edit(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """It cannot be replaced, because it is never written."""
    async with tracked(hass) as (session, peq):
        dac.send(report(0x9B03, 120))
        await wait_until(lambda: peq.stale)
        with pytest.raises(transport.ControlRejected):
            await change(session, filter_edit(1, LEFT, 1, gain=-1))
        assert edits(dac) == []
        # The other channel has nothing to do with it.
        await change(session, filter_edit(1, RIGHT, 1, gain=-1))


async def test_an_eleventh_filter_that_appears_during_an_edit(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """The boost is unknown then, so the edit did not succeed as planned."""
    async with tracked(hass) as (session, _):
        upload = dac.on_get_profiles

        def answer() -> None:
            if edits(dac):
                dac.profiles[0][38] |= 1
            upload()

        dac.on_get_profiles = answer
        with pytest.raises(transport.ControlRejected) as error:
            await change(session, filter_edit(1, BOTH, 1, gain=-1))
        assert error.value.reason == "state_mismatch"


INTERRUPTED: list[tuple[PeqChange, int]] = [
    (filter_edit(1, BOTH, 1, gain=-1), 3),
    (AddProfile("Added", FLAT), 30),
    (RenameProfile(1, "Renamed", ("Invented", "Other")), 2),
]


@pytest.mark.parametrize(("item", "after"), INTERRUPTED)
async def test_a_write_that_fails_in_between(
    hass: HomeAssistant, dac: UsbDac, item: PeqChange, after: int
) -> None:
    """The connection ends, the result is uncertain, and nothing is repeated."""
    write = os.write
    done = 0

    def fail(file: int, data: bytes) -> int:
        nonlocal done
        if len(data) == 17 and data[4] and data[6:8] not in (b"\x71\x0c", b"\x11\x20"):
            done += 1
            if done > after:
                raise OSError(5, "Failed")
        return write(file, data)

    before = [[*numbers] for numbers in dac.profiles]
    with pytest.raises(transport.CommunicationError):
        async with tracked(hass) as (session, _):
            with patch.object(os, "write", fail):
                await change(session, item)
    assert done == after + 1
    assert dac.profiles == before


@pytest.mark.parametrize("item", [item for item, _ in INTERRUPTED[1:]])
async def test_a_profile_that_is_added_before_the_write(
    hass: HomeAssistant, dac: UsbDac, item: PeqChange
) -> None:
    """The next free slot is another one now, so nothing is written."""
    async with tracked(hass) as (session, _):
        read = session.read_peq_for_control

        async def then_add() -> None:
            await read()
            dac.profiles.append(profile("Third"))
            dac.send(report(0x110B, 1, 74, 0))
            dac.select(2)
            await wait_until(lambda: session.peq is not None and session.peq.stale)

        with (
            patch.object(session, "read_peq_for_control", then_add),
            pytest.raises(transport.CommunicationError),
        ):
            await change(session, item)
        assert edits(dac) == [] and len(dac.profiles) == 3


# Names and new profiles


@pytest.mark.parametrize("late", [None, 0])
@pytest.mark.parametrize("slow", [False, True])
@pytest.mark.parametrize("active", [0, 1])
async def test_rename(
    hass: HomeAssistant, dac: UsbDac, active: int, slow: bool, late: float | None
) -> None:
    """The real device mostly does not report the active profile after a name."""
    dac.active, dac.slow_upload, dac.late = active, slow, late
    filters = [numbers[4:] for numbers in dac.profiles]
    async with tracked(hass) as (session, peq):
        await change(session, RenameProfile(2, "Invented 2", ("Invented", "Other")))
        assert peq.shown is not None
        assert peq.shown.raw_names == ("Invented", "Invented 2")
        assert peq.shown.slot == active + 1
        assert session.failure is None
    # At the start, before and after the change. None of them was disturbed.
    assert dac.changes.count((GET_PROFILES, 1)) == 3
    assert [numbers[4:] for numbers in dac.profiles] == filters
    assert edits(dac)[0] == (0x110C, 1)
    # The device pads with zeros, also in the byte that a new profile uses.
    names = [data for data in dac.written if data[6:8] == b"\x11\x0d"]
    parts = b"".join(data[8:12][::-1] for data in names)
    assert parts == b"Invented 2".ljust(16, b"\0")
    assert [data[4:6] for data in names] == [bytes((4, at)) for at in range(4)]


async def test_a_name_without_a_report_takes_no_longer(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.late = None
    with patch.object(usb_link, "PROFILE_WAIT", 60):
        async with tracked(hass) as (session, peq):
            async with asyncio.timeout(5):
                await change(
                    session, RenameProfile(1, "Renamed", ("Invented", "Other"))
                )
            assert peq.shown is not None
            assert peq.shown.raw_names == ("Renamed", "Other")


@pytest.mark.parametrize("late", [None, 0, 0.1])
@pytest.mark.parametrize("slow", [False, True])
async def test_add(
    hass: HomeAssistant, dac: UsbDac, late: float | None, slow: bool
) -> None:
    dac.slow_upload, dac.late = slow, late
    before = [[*numbers] for numbers in dac.profiles]
    async with tracked(hass) as (session, peq):
        await change(session, AddProfile("Invented 3", FLAT))
        assert peq.shown is not None and peq.shown.slot == 3
        assert peq.shown.raw_names == ("Invented", "Other", "Invented 3")
        assert peq.shown.boost == 0
    assert dac.changes.count((GET_PROFILES, 1)) == 3
    assert dac.profiles[:2] == before and len(dac.profiles) == 3
    frames = [data for data in dac.written if data[6:8] == ADD.to_bytes(2, "big")]
    assert [data[4:6] for data in frames] == [bytes((74, at)) for at in range(74)]
    assert dac.profiles[2][3] >> 24 == 10
    # The unused eleventh filter, as it was recorded.
    assert dac.profiles[2][8 + 30 : 8 + 33] == [256, 1000, 7070]


@pytest.mark.parametrize("new", [False, True])
async def test_the_recorded_reports_of_a_name_and_a_new_profile(
    hass: HomeAssistant, dac: UsbDac, new: bool
) -> None:
    """Recorded with 8 profiles, of which the last one was active. Names are invented.

    Every frame was reported with its count, number and value, and then only the active
    profile, once.
    """
    dac.profiles = [profile(f"Invented {at}") for at in range(8)]
    dac.active = 7
    names = tuple(f"Invented {at}" for at in range(8))
    item = AddProfile("Added", FLAT) if new else RenameProfile(8, "Renamed", names)
    async with tracked(hass) as (session, peq):
        with patch.object(dac, "send", wraps=dac.send) as send:
            await change(session, item)
        assert peq.shown is not None and peq.shown.slot == 8 + new
        assert not peq.stale
    places = [(74, at, 0x110B) for at in range(74)]
    if not new:
        places = [(1, 1, 0x110C), *((4, at, 0x110D) for at in range(4))]
    written = [
        data[4:12]
        for data in dac.written
        if data[6:8] in (b"\x11\x0b", b"\x11\x0c", b"\x11\x0d")
    ]
    assert [
        (data[0], data[1], int.from_bytes(data[2:4], "big")) for data in written
    ] == places
    sent = [data for call in send.call_args_list for data in call.args]
    [start] = [at for at, data in enumerate(sent) if data[3:11] == written[0]]
    reports = sent[start : start + len(written) + 1]
    assert [data[3:11] for data in reports[:-1]] == written
    assert reports[-1] == report(ACTIVE, 7 + new, index=1)


@pytest.mark.parametrize("active", [0, 1])
@pytest.mark.parametrize("delay", [0, 0.01, 0.1, 0.3, 0.37, 0.39, 0.41])
async def test_the_report_after_a_name_comes_too_late(
    hass: HomeAssistant, dac: UsbDac, active: int, delay: float
) -> None:
    """It may disturb the first reading, and the second one confirms the name."""
    dac.slow_upload, dac.late, dac.active = True, None, active
    upload, uploads = dac.on_get_profiles, 0

    def answer() -> None:
        nonlocal uploads
        uploads += 1
        if uploads == 3:
            # The profiles take 0.39 s, and the status is read after them.
            dac.ports.loop.call_later(delay, dac.report_active)
        upload()

    dac.on_get_profiles = answer
    async with tracked(hass) as (session, peq):
        await change(session, RenameProfile(1, "Renamed", ("Invented", "Other")))
        assert peq.shown is not None
        assert peq.shown.raw_names == ("Renamed", "Other")
        assert session.failure is None
    assert uploads == 4 if delay == 0.1 else uploads in (3, 4)


async def test_ten_profiles_are_the_most(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.profiles = [profile(f"Invented {at}") for at in range(10)]
    async with tracked(hass) as (session, peq):
        assert peq.shown is not None and peq.shown.slots == 10
        with pytest.raises(transport.ControlRejected):
            await change(session, AddProfile("One more", FLAT))
    assert edits(dac) == []


@pytest.mark.parametrize("new", [False, True])
async def test_a_name_with_other_letters(
    hass: HomeAssistant, dac: UsbDac, new: bool
) -> None:
    """The real device read and wrote these bytes, but only for a new name."""
    old = ("Invented", "Other")
    item = AddProfile("Test ä", FLAT) if new else RenameProfile(2, "Test ä", old)
    names = (*old, "Test ä") if new else ("Invented", "Test ä")
    async with tracked(hass) as (session, peq):
        await change(session, item)
        assert peq.shown is not None and peq.shown.raw_names == names
    frames = [data for data in dac.written if data[6:8] in (b"\x11\x0b", b"\x11\x0d")]
    text = b"".join(data[8:12][::-1] for data in frames[:4])
    assert text[:15] == bytes.fromhex("54657374 20c3a4").ljust(15, b"\0")


async def test_a_name_that_does_not_fit(hass: HomeAssistant, dac: UsbDac) -> None:
    """14 characters are allowed, but these take more than 15 bytes."""
    name, names = "ä" * 8, ("Invented", "Other")
    async with tracked(hass) as (session, _):
        for item in (RenameProfile(1, name, names), AddProfile(name, FLAT)):
            with pytest.raises(transport.ControlRejected) as error:
                await change(session, item)
            assert error.value.reason == "not_ready"
            assert "control_unavailable" in repr(error.value.__dict__)
        assert session.failure is None
    assert edits(dac) == []


# The input level


def hub(received: list[LevelEvent]) -> tuple[InputLevelHub, Callable[[], None]]:
    levels = InputLevelHub(lambda: None, lambda: True)
    return levels, levels.subscribe(received.append)


async def test_levels_only_while_somebody_looks(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    received: list[LevelEvent] = []
    with (
        patch.object(usb_link, "LEVEL_CHECK", 0.01),
        patch.object(usb_link, "HEARTBEAT_INTERVAL", 0.05),
    ):
        async with connected(hass) as session:
            await asyncio.sleep(0.1)
            assert dac.heartbeats == 0
            session.levels, leave = hub(received)
            await wait_until(lambda: dac.heartbeats >= 3)
            dac.send_level(-20, -30, bytes((*range(200, 230),)))
            await wait_until(lambda: received[-1]["state"] == "running")
            level = received[-1]
            assert (level["left"], level["right"]) == (-20, -30)
            assert level["bands"] == list(range(-56, -26))
            leave()
            await asyncio.sleep(0.03)
            before = dac.heartbeats
            await asyncio.sleep(0.15)
            assert dac.heartbeats == before
    # The end of the connection ends it too, which the harness checks for timers.


async def test_the_heartbeat_has_its_recorded_interval() -> None:
    assert usb_link.HEARTBEAT_INTERVAL == 5


async def test_levels_are_thinned_and_delay_nothing(
    hass: HomeAssistant, dac: UsbDac, caplog: pytest.LogCaptureFixture
) -> None:
    received: list[LevelEvent] = []
    async with connected(hass) as session:
        session.levels, leave = hub(received)
        stop = asyncio.Event()

        async def play() -> None:
            # Four times as often as the device.
            at = 0
            while not stop.is_set():
                at += 1
                dac.send_level(-(at % 90), -10)
                await asyncio.sleep(0.005)

        playing = asyncio.create_task(play())
        started = time.monotonic()
        try:
            for value in range(150, 160):
                await control(session, value=value)
            took = time.monotonic() - started
            await wait_until(lambda: len(received) > 3)
            duration = time.monotonic() - started
        finally:
            stop.set()
            await playing
        leave()
        assert took < 5
        # Waiting, and then at most one in 0.08 s.
        assert len(received) <= 3 + duration / usb_link.LEVEL_INTERVAL
        assert session.events == [] and session.unrecognised == []
    assert "7130" not in caplog.text and "bands" not in caplog.text


@pytest.mark.parametrize("lost", range(10))
async def test_an_incomplete_level_is_skipped(
    hass: HomeAssistant, dac: UsbDac, lost: int
) -> None:
    received: list[LevelEvent] = []
    async with connected(hass) as session:
        session.levels, leave = hub(received)
        with patch.object(dac, "send") as send:
            dac.send_level(-1, -1)
        items = [item for call in send.call_args_list for item in call.args]
        assert len(items) == 10
        dac.send(*items[:lost], *items[lost + 1 :])
        await session.read_status()
        assert [event["state"] for event in received] == ["waiting"]
        dac.send_level(-2, -3)
        await wait_until(lambda: received[-1].get("left") == -2)
        leave()


# What must never be written


async def test_nothing_deletes_a_profile_or_selects_a_channel(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    async with tracked(hass) as (session, _):
        await change(session, filter_edit(1, LEFT, 1, gain=-1))
        await change(session, filter_edit(1, RIGHT, 1, gain=-1))
        await change(session, AddProfile("Invented 3", FLAT))
        await control(session, CMD_PEQ_SLOT, 1)
    assert {data[6:8] for data in dac.written} & {b"\x11\x0a", b"\x11\x12"} == set()
    assert dac.written[1] == write_frame(GET_PROFILES, 1)
