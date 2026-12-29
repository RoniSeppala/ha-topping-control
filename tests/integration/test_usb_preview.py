"""Hear PEQ changes over USB before they are stored, with a simulated DX5 II.

The simulated device stores every value that arrives without an active preview, and it
can end a preview at any moment. So the stored profiles show every mistake.
"""

import asyncio
import copy
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.typing import (  # type: ignore[import-untyped]
    MockHAClientWebSocket,
    WebSocketGenerator,
)

from custom_components.topping_control import (
    peq_preview,
    persistent,
    transport,
    usb_link,
)
from custom_components.topping_control.const import CONF_USB
from custom_components.topping_control.diagnostics import (
    async_get_config_entry_diagnostics,
)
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
)
from custom_components.topping_control.protocol import (
    CMD_CROSSFEED,
    CMD_OUTPUT,
    CMD_PEQ_ENABLE,
    CMD_PEQ_SLOT,
)
from custom_components.topping_control.transport import ControlRejected

from .conftest import entity_ids, wait_until
from .test_failover import add_entry
from .test_peq_edit import attributes, set_filter
from .test_usb_link import fingerprint
from .usb_dac import (
    ACTIVE,
    GET_PROFILES,
    PEQ_ON,
    PREVIEW,
    PROFILE_VALUES,
    SELECT,
    START_ALONE,
    UNITY,
    UsbDac,
    UsbPorts,
    profile,
    report,
    write_frame,
)

MUTE, POWER, VOLUME = 0x7103, 0x7101, 0x7102
FIRST_GAIN = 8
OPTIONS = {"max_peq_boost": 12, "max_volume_lo_bal": 99, "max_volume_lo_se": 99}
FOREIGN = (0x01020000, 0x11111111, 0x22222222)


@pytest.fixture(autouse=True)
def quick() -> Iterator[None]:
    with (
        patch.multiple(
            persistent,
            MIN_REQUEST_INTERVAL=0,
            PRESENCE_INTERVAL=0.01,
            USB_READY_TIME=0,
            BACKOFF=(0.02, 0.05),
        ),
        patch.object(transport, "PEQ_ATTEMPTS", 3),
        patch.object(peq_preview, "RETRY", 0.1),
        patch.object(usb_link, "PREVIEW_WAIT", 0.2),
        patch.object(usb_link, "UPLOAD_LOST", 0.3),
    ):
        yield


@pytest.fixture
def dac(usb_ports: UsbPorts) -> UsbDac:
    dac = usb_ports.add()
    dac.settings |= {"output_type": 6, "volume": 151, "is_on": 1, "is_mute": 0}
    # Every start mutes. Whoever tests that looks at the changes.
    return dac


async def set_up(hass: HomeAssistant, dac: UsbDac, **options: object) -> ConfigEntry:
    key = await fingerprint(hass)
    entry = add_entry(
        hass,
        {CONF_USB: key},
        unique_id=f"usb:{key}",
        **{**OPTIONS, **options},
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await ready(entry)
    return entry


async def ready(entry: ConfigEntry) -> None:
    await wait_until(
        lambda: (
            entry.runtime_data.last_update_success
            and entry.runtime_data.peq.previews
            and not entry.runtime_data.peq.stale
            and entry.runtime_data.monitor.settled
        )
    )


@pytest.fixture
async def entry(hass: HomeAssistant, dac: UsbDac) -> AsyncIterator[ConfigEntry]:
    entry = await set_up(hass, dac)
    yield entry
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture(autouse=True)
def no_leftover(hass: HomeAssistant) -> Iterator[None]:
    yield
    hass.data.pop(peq_preview._UNFINISHED, None)


class Card:
    """What one card asks for and is told."""

    def __init__(self, entry: ConfigEntry) -> None:
        self.preview = entry.runtime_data.preview
        self.events: list[Any] = []
        self.playing = peq_preview.Playing(self.events.append)

    async def start(self) -> Card:
        await self.preview.async_start(self.playing)
        return self

    async def change(self, edit: Any) -> None:
        await self.preview.async_change(self.preview.get(self.playing.token), edit)

    async def save(self) -> None:
        await self.preview.async_save(self.preview.get(self.playing.token))

    async def cancel(self) -> None:
        await self.preview.async_end(self.preview.get(self.playing.token), "cancelled")

    @property
    def reason(self) -> str | None:
        return self.events[-1]["reason"] if self.events else None


def key_of(error: pytest.ExceptionInfo[HomeAssistantError]) -> str | None:
    return error.value.translation_key


def stored(dac: UsbDac) -> list[list[int]]:
    return copy.deepcopy(dac.profiles)


def values(dac: UsbDac) -> list[tuple[int, int]]:
    """Return the values of filters and preamps that were written."""
    return [item for item in dac.changes if 0x9100 < item[0] < 0x9D00]


def without_last(numbers: list[int]) -> list[int]:
    """Leave out the filter 11, which is off, and what follows the filters."""
    numbers = numbers[-74:]
    return [*numbers[:34], *numbers[37:67]]


async def play(card: Card, dac: UsbDac) -> None:
    await card.start()
    assert dac.previewing


# Playing


async def test_a_preview_begins_with_the_stored_profile(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """Whatever an earlier preview has left there is replaced."""
    before = stored(dac)
    assert without_last(dac.heard) != without_last(dac.scratch)
    card = Card(entry)
    await play(card, dac)
    assert dac.profiles == before
    assert without_last(dac.heard) == without_last(before[0])
    assert card.events == [] and entry.runtime_data.preview.state == "own"
    # All values once: two preamps and eleven filters for each channel.
    assert len(values(dac)) == 2 * (2 + 11 * 5)
    # The last filter is off, as recorded.
    last = [value for register, value in values(dac) if register >> 8 == 0x9B]
    assert last == [1, 632, 0, 7070, 0] * 2
    # The device is muted until everything is confirmed.
    written = [item for item in dac.changes if item[0] != GET_PROFILES]
    assert [item[0] for item in written[:4]] == [MUTE, *[PREVIEW] * 3]
    assert written[0] == (MUTE, 1) and written[-1] == (MUTE, 0)
    assert dac.settings["is_mute"] == 0
    assert entry.runtime_data.data.raw["is_mute"] == 0
    await card.cancel()
    assert not dac.previewing and dac.profiles == before
    assert dac.preview == (0, 0, 0)


@pytest.mark.parametrize("active", [0, 1])
async def test_changes_are_heard_and_not_stored(
    hass: HomeAssistant, dac: UsbDac, active: int
) -> None:
    dac.active = active
    before = stored(dac)
    entry = await set_up(hass, dac)
    card = await Card(entry).start()
    slot = active + 1
    await card.change(filter_edit(slot, BOTH, 1, gain=-4))
    await card.change(filter_edit(slot, LEFT, 2, enabled=True, frequency=50, gain=1))
    await card.change(preamp_edit(slot, RIGHT, gain=-6))
    heard = dac.heard
    # The first filter of both channels, the second one of the left, and the preamp.
    assert [heard[at] >> 16 & 0xFF for at in (4, 37)] == [0x100 - 40] * 2
    assert heard[7:9] == [1 + 256 + (10 << 16), 50]
    assert heard[40] & 1 == 0
    assert heard[1] == UNITY and heard[3] == round(UNITY * 10 ** (-6 / 20))
    assert dac.profiles == before
    playing = card.playing.heard
    assert playing is not None and playing.left != playing.right
    # The stored profile is what the entities show.
    shown = entry.runtime_data.peq.shown
    assert shown == card.playing.stored
    await hass.config_entries.async_unload(entry.entry_id)
    assert not dac.previewing and dac.profiles == before


async def test_nothing_is_written_without_a_change(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    card = await Card(entry).start()
    count = len(dac.changes)
    await card.change(filter_edit(1, BOTH, 1, gain=3))
    assert len(dac.changes) == count
    # Saving only ends the preview then.
    await card.save()
    assert len(dac.changes) == count + 3 + dac.changes[count:].count((GET_PROFILES, 1))
    assert not dac.previewing and card.reason == "saved"


async def test_save(hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry) -> None:
    """The preview ends first. Then only what differs is written, and compared."""
    other = stored(dac)[1]
    card = await Card(entry).start()
    await card.change(filter_edit(1, LEFT, 1, gain=9))
    await card.change(filter_edit(1, RIGHT, 1, gain=9))
    await card.change(preamp_edit(1, BOTH, gain=-6))
    heard = dac.heard
    ends: list[bool] = []
    hold = dac.hold

    def watched(register: int, value: int) -> None:
        ends.append(dac.previewing)
        hold(register, value)

    count = len(dac.changes)
    with patch.object(dac, "hold", watched):
        await card.save()
    assert not any(ends) and not dac.previewing
    assert without_last(dac.profiles[0]) == without_last(heard)
    assert dac.profiles[1] == other
    written = [item[0] for item in dac.changes[count:] if item in values(dac)]
    # What makes it quieter comes first.
    assert written == [
        *(0x9C01, 0x9C02, 0x9C03, 0x9C04),
        *range(0x9101, 0x910B),
    ]
    assert entry.runtime_data.peq.shown.left == card.playing.heard.left  # type: ignore[union-attr]
    assert card.events == [{"type": "ended", "reason": "saved"}]


@pytest.mark.parametrize("how", ["knob", "cable", "late"])
async def test_a_save_that_stops_halfway(
    dac: UsbDac, entry: ConfigEntry, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user is told that a part of the changes may be stored."""
    before = stored(dac)
    card = await Card(entry).start()
    for index in (1, 2, 3):
        await card.change(filter_edit(1, BOTH, index, gain=-4 - index))
    hold, stops = dac.hold, 0

    def then_stops(register: int, value: int) -> None:
        nonlocal stops
        hold(register, value)
        stops += 1
        # The first of six filters, with ten values.
        if stops != 10:
            return
        if how == "knob":
            dac.settings["volume"] += 1
            dac.report_setting("volume")
        elif how == "cable":
            dac.unplug()
        else:
            monkeypatch.setattr(transport, "CONTROL_STATUS_MAX_AGE", 0)

    with (
        patch.object(dac, "hold", then_stops),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.save()
    assert key_of(error) == "maybe_stored"
    assert not dac.previewing
    assert dac.profiles != before
    # The other filters were not sent any more.
    assert stops <= 20


async def test_a_save_that_is_refused_before_it_begins(
    dac: UsbDac, entry: ConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is stored then, so the error does not say that."""
    before = stored(dac)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    end = card.preview.async_end

    async def then_late(*args: Any) -> bool:
        ended: bool = await end(*args)
        monkeypatch.setattr(transport, "CONTROL_STATUS_MAX_AGE", -1)
        return ended

    with (
        patch.object(card.preview, "async_end", then_late),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.save()
    assert key_of(error) == "safety_status_expired"
    assert dac.profiles == before


async def test_save_waits_for_a_change(dac: UsbDac, entry: ConfigEntry) -> None:
    """What the user heard last is stored, also if it was still on its way."""
    card = await Card(entry).start()
    changing = asyncio.create_task(card.change(filter_edit(1, BOTH, 1, gain=-4)))
    await asyncio.sleep(0)
    await card.save()
    await changing
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 0x100 - 40
    assert card.events == [{"type": "ended", "reason": "saved"}]


async def test_nothing_is_saved_after_a_change_that_failed(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 2, enabled=True, gain=-2))
    dac.on_ask_preview = lambda: None
    changing = asyncio.create_task(card.change(filter_edit(1, BOTH, 1, gain=-4)))
    await asyncio.sleep(0)
    saving = asyncio.create_task(card.save())
    for task in (changing, saving):
        with pytest.raises(HomeAssistantError):
            await task
    dac.on_ask_preview = dac.report_preview
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


async def test_save_is_refused_if_the_stored_profile_has_changed(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """Between the end of the preview and the change."""
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    end = card.preview.async_end

    async def then_change(*args: Any) -> bool:
        ended: bool = await end(*args)
        dac.hold(0x9104, 9000)
        dac.hold(0x9105, 1)
        return ended

    with (
        patch.object(card.preview, "async_end", then_change),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.save()
    assert key_of(error) == "peq_profile_changed"
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 30


async def test_the_boost_limit(hass: HomeAssistant, dac: UsbDac) -> None:
    """The same limit as for a stored change."""
    entry = await set_up(hass, dac, max_peq_boost=4)
    card = await Card(entry).start()
    count = len(dac.changes)
    with pytest.raises(HomeAssistantError) as error:
        await card.change(filter_edit(1, BOTH, 1, gain=4.1))
    assert key_of(error) == "peq_boost_exceeded"
    assert len(dac.changes) == count
    # The preview goes on.
    assert card.events == [] and dac.previewing
    await card.change(filter_edit(1, BOTH, 1, gain=4))
    with pytest.raises(HomeAssistantError):
        await card.change(filter_edit(1, BOTH, 2, enabled=True, gain=1))
    await card.save()
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 40
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_loud_stored_profile_can_only_get_quieter(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    dac.profiles[0] = profile("Loud", (1, 1, 1000, 100, 7070))
    entry = await set_up(hass, dac, max_peq_boost=3)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=9))
    with pytest.raises(HomeAssistantError):
        await card.change(filter_edit(1, BOTH, 1, gain=9.5))
    await card.save()
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 90
    await hass.config_entries.async_unload(entry.entry_id)


# Muted while it starts


async def test_the_old_values_are_not_heard(dac: UsbDac, entry: ConfigEntry) -> None:
    """The device could play what an earlier preview has left there."""
    heard: list[bool] = []
    receive = dac.receive

    def watched(data: bytes) -> None:
        receive(data)
        if dac.previewing and not dac.settings["is_mute"]:
            heard.append(without_last(dac.heard) == without_last(dac.profiles[0]))

    dac.receive = watched  # type: ignore[method-assign]
    card = await Card(entry).start()
    assert heard and all(heard)
    # Only the start mutes.
    count = len(dac.changes)
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    await card.save()
    assert MUTE not in [item[0] for item in dac.changes[count:]]


async def test_a_muted_device_stays_muted(hass: HomeAssistant, dac: UsbDac) -> None:
    dac.settings["is_mute"] = 1
    entry = await set_up(hass, dac)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    await card.save()
    assert MUTE not in [item[0] for item in dac.changes]
    assert dac.settings["is_mute"] == 1
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("name", "value"),
    [("volume", 100), ("headphone_gain", 1), ("output_type", 5), ("input_type", 1)],
)
async def test_something_else_changes_while_it_is_muted(
    dac: UsbDac, entry: ConfigEntry, name: str, value: int
) -> None:
    """It is not unmuted then, and the preview ends."""
    before = stored(dac)
    starting = asyncio.create_task(Card(entry).start())
    await wait_until(lambda: len(values(dac)) > 10)
    dac.settings[name] = value
    with pytest.raises(HomeAssistantError) as error:
        await starting
    assert key_of(error) in ("stays_muted", "maybe_still_muted")
    assert dac.settings["is_mute"] == 1 and (MUTE, 0) not in dac.changes
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


async def test_someone_unmutes_at_the_device_while_it_starts(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """No more values are written, and the stored profile is heard again."""
    starting = asyncio.create_task(Card(entry).start())
    await wait_until(lambda: len(values(dac)) > 10)
    count = len(values(dac))
    dac.change("is_mute", 0)
    with pytest.raises(HomeAssistantError):
        await starting
    assert len(values(dac)) - count <= 10
    await wait_until(lambda: not dac.previewing)


async def test_not_above_the_volume_limit(hass: HomeAssistant, dac: UsbDac) -> None:
    """It could not be unmuted again, so it is not muted either."""
    entry = await set_up(hass, dac, max_volume_lo_bal=160)
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "limit_exceeded"
    assert dac.changes == [(GET_PROFILES, 1)] and not dac.settings["is_mute"]
    await hass.config_entries.async_unload(entry.entry_id)


# Who may start one


async def test_not_without_device_control(hass: HomeAssistant, dac: UsbDac) -> None:
    entry = await set_up(hass, dac, control_enabled=False)
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "control_unavailable"
    assert dac.changes == [(GET_PROFILES, 1)] and not dac.previewing
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("prepare", "key"),
    [
        (lambda dac: setattr(dac, "peq_on", 0), "peq_preview_unavailable"),
        (lambda dac: dac.settings.update(is_on=0), "peq_preview_unavailable"),
        (lambda dac: dac.settings.update(mode=1), "control_unavailable"),
    ],
)
async def test_not_in_this_state(
    hass: HomeAssistant, dac: UsbDac, prepare: Callable[[UsbDac], None], key: str
) -> None:
    prepare(dac)
    device = await fingerprint(hass)
    entry = add_entry(hass, {CONF_USB: device}, unique_id=f"usb:{device}", **OPTIONS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    # In standby, the filters are not read.
    await wait_until(
        lambda: entry.runtime_data.peq.previews or not dac.settings["is_on"]
    )
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == key
    assert values(dac) == [] and not dac.previewing
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_device_that_does_not_answer_the_question(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    """No preview is offered, and everything else works as before."""
    dac.on_ask_preview = lambda: None
    key = await fingerprint(hass)
    entry = add_entry(hass, {CONF_USB: key}, unique_id=f"usb:{key}", **OPTIONS)
    assert await hass.config_entries.async_setup(entry.entry_id)
    sensor = entity_ids(hass, entry)["peq_boost"]
    await wait_until(lambda: dac.preview_questions == 2)
    await wait_until(lambda: entry.runtime_data.peq.shown is not None)
    assert attributes(hass, sensor)["preview"] is None
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "peq_preview_unavailable"
    await set_filter(hass, sensor, filter=1, channel="both", gain=-1)
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 0x100 - 10
    # It is not asked again for every edit.
    assert dac.preview_questions == 2
    await hass.config_entries.async_unload(entry.entry_id)


async def test_two_cards(dac: UsbDac, entry: ConfigEntry) -> None:
    one, two = Card(entry), Card(entry)
    results = await asyncio.gather(one.start(), two.start(), return_exceptions=True)
    [failed] = [item for item in results if isinstance(item, HomeAssistantError)]
    assert failed.translation_key == "peq_preview_running"
    assert dac.previewing
    winner, loser = (one, two) if results[0] is one else (two, one)
    # A card that has no preview cannot change or end the other one.
    for action in (loser.change(filter_edit(1, BOTH, 1, gain=0)), loser.cancel()):
        with pytest.raises(HomeAssistantError) as error:
            await action
        assert key_of(error) == "peq_preview_ended"
    assert winner.events == []
    await winner.cancel()
    await two.preview.async_start(peq_preview.Playing(two.events.append))
    assert dac.previewing


# What ends it


async def test_a_card_that_is_not_heard_of(dac: UsbDac, entry: ConfigEntry) -> None:
    card = await Card(entry).start()
    with patch.object(peq_preview, "HEARTBEAT_LIMIT", 0.3):
        for _ in range(5):
            await asyncio.sleep(0.1)
            card.preview.keep_alive(card.playing)
        assert dac.previewing and card.events == []
        await wait_until(lambda: not dac.previewing)
    assert card.reason == "expired"


def test_the_limit_without_a_sign_of_the_card() -> None:
    assert peq_preview.HEARTBEAT_LIMIT == 30


async def test_a_card_that_goes_while_the_preview_starts(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    before = stored(dac)
    card = Card(entry)
    starting = asyncio.create_task(card.start())
    await wait_until(lambda: len(values(dac)) > 10)
    card.preview.close(card.playing)
    with pytest.raises(HomeAssistantError):
        await starting
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


@pytest.mark.parametrize("how", ["unload", "reload", "stop"])
async def test_the_end_of_the_entry(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry, how: str
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    if how == "unload":
        await hass.config_entries.async_unload(entry.entry_id)
    elif how == "reload":
        await hass.config_entries.async_reload(entry.entry_id)
    else:
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await wait_until(lambda: not dac.programs)
    assert not dac.previewing and dac.profiles == before
    assert card.reason == "stopping"


async def test_the_end_of_the_entry_while_it_starts(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    before = stored(dac)
    starting = asyncio.create_task(Card(entry).start())
    await wait_until(lambda: len(values(dac)) > 10)
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError):
        await starting
    assert not dac.previewing and dac.profiles == before


async def test_control_is_turned_off_during_a_preview(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """The entry is set up again, and still ends what it has begun itself."""
    await Card(entry).start()
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "control_enabled": False}
    )
    await hass.config_entries.async_reload(entry.entry_id)
    assert not dac.previewing


# Lost connections


def lose_after(dac: UsbDac, frames: int) -> asyncio.Future[None]:
    """Pull out the cable after this many frames of any kind."""
    receive, seen = dac.receive, 0
    lost: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def counted(data: bytes) -> None:
        nonlocal seen
        seen += 1
        if seen <= frames:
            receive(data)
        if seen == frames:
            dac.receive = receive  # type: ignore[method-assign]
            dac.unplug()
            lost.set_result(None)

    dac.receive = counted  # type: ignore[method-assign]
    return lost


def expected_mute(dac: UsbDac) -> int:
    """Return whether the start of a preview has left the device muted."""
    return int((MUTE, 1) in dac.changes and (MUTE, 0) not in dac.changes)


# Until the values, then a few of them, and everything after them.
@pytest.mark.parametrize("frames", [*range(1, 16), 40, 80, *range(108, 120)])
async def test_the_cable_is_lost_while_a_preview_starts(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry, frames: int
) -> None:
    before = stored(dac)
    lost = lose_after(dac, frames)
    card = Card(entry)
    try:
        await card.start()
    except HomeAssistantError as error:
        muted = expected_mute(dac)
        if muted:
            assert error.translation_key in ("maybe_still_muted", "stays_muted")
    else:
        # The start needs fewer frames than this.
        assert frames > 115 and dac.previewing
        del dac.receive
        dac.unplug()
        await wait_until(lambda: card.reason == "connection")
        muted = 0
    assert lost.done() or frames > 115
    assert dac.settings["is_mute"] == muted
    assert not card.preview.playing
    # The device keeps the preview, and only the next connection can end it.
    if dac.previewing:
        assert card.preview.state == "own"
    dac.ports.plug(dac)
    await ready(entry)
    await wait_until(lambda: not dac.previewing and card.preview.state == "off")
    assert dac.profiles == before
    # Nothing unmutes it later.
    assert dac.settings["is_mute"] == muted


# The question, ten values, and the question.
@pytest.mark.parametrize("frames", range(1, 13))
async def test_the_cable_is_lost_during_a_change(
    dac: UsbDac, entry: ConfigEntry, frames: int
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    lose_after(dac, frames)
    with pytest.raises(HomeAssistantError):
        await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert card.reason == "connection"
    assert dac.previewing and dac.profiles == before
    dac.ports.plug(dac)
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before
    # What is only held by the device does not get into a later change.
    await ready(entry)
    await entry.runtime_data.async_change_peq(filter_edit(1, BOTH, 2, frequency=70))
    assert dac.profiles[0][FIRST_GAIN] == before[0][FIRST_GAIN]


# The question, the three frames and the question.
@pytest.mark.parametrize("frames", range(1, 6))
async def test_the_cable_is_lost_while_a_preview_ends(
    dac: UsbDac, entry: ConfigEntry, frames: int
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    lose_after(dac, frames)
    with pytest.raises(HomeAssistantError):
        await card.save()
    # Nothing was stored, because the end was not confirmed.
    assert dac.profiles == before
    assert dac.previewing == (frames < 4)
    dac.ports.plug(dac)
    await ready(entry)
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


async def test_the_cable_is_lost_between_two_changes(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    card = await Card(entry).start()
    dac.unplug()
    await wait_until(lambda: card.reason == "connection")
    sensor = entity_ids(hass, entry)["peq_boost"]
    with pytest.raises(HomeAssistantError) as error:
        await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert key_of(error) == "peq_preview_ended"
    assert dac.previewing
    dac.ports.plug(dac)
    await wait_until(lambda: not dac.previewing)
    await ready(entry)
    await wait_until(lambda: attributes(hass, sensor)["preview"] == "off")


async def test_unmute_after_a_start_that_was_lost(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """Filters of an earlier preview can still be there, so it is ended first."""
    coordinator = entry.runtime_data
    heard: list[bool] = []
    lose_after(dac, 40)
    with pytest.raises(HomeAssistantError):
        await Card(entry).start()
    assert dac.previewing and dac.settings["is_mute"] == 1
    receive = dac.receive

    def note(data: bytes) -> None:
        if data == write_frame(MUTE, 0):
            heard.append(dac.previewing)
        receive(data)

    dac.receive = note  # type: ignore[method-assign]
    # Nothing ends it by itself here.
    with patch.object(peq_preview.PeqPreview, "check"):
        # Otherwise, what was known before the loss would seem to be the new connection.
        await wait_until(lambda: not coordinator.last_update_success)
        dac.ports.plug(dac)
        await wait_until(
            lambda: coordinator.last_update_success and coordinator.peq.previews
        )
        assert dac.previewing
        dac.on_ask_preview = lambda: None
        with (
            patch.object(usb_link, "PREVIEW_WAIT", 0.05),
            pytest.raises(HomeAssistantError) as error,
        ):
            await coordinator.async_set_mute(0)
        assert key_of(error) == "peq_preview_unfinished"
        assert dac.settings["is_mute"] == 1 and heard == []
        dac.on_ask_preview = dac.report_preview
        await coordinator.async_set_mute(0)
    assert dac.settings["is_mute"] == 0
    assert heard == [False]


async def test_a_start_directly_after_an_unmute(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """The status that confirms the unmute has not been read yet."""
    coordinator = entry.runtime_data
    dac.change("is_mute", 1)
    await wait_until(lambda: coordinator.data.raw["is_mute"] == 1)
    await coordinator.async_set_mute(0)
    opened = dac.opened
    await play(Card(entry), dac)
    assert dac.settings["is_mute"] == 0 and dac.opened == opened


async def test_after_a_crash(hass: HomeAssistant, dac: UsbDac) -> None:
    """Only the marks in the device tell that the preview is ours."""
    entry = await set_up(hass, dac)
    await Card(entry).start()
    begun = dac.preview
    with patch.object(usb_link.UsbSession, "write_preview_state", side_effect=OSError):
        await hass.config_entries.async_unload(entry.entry_id)
    assert dac.preview == begun and begun[0] == 0x01020000 and 0 not in begun[1:]
    # The memory of a new process is empty.
    hass.data.pop(peq_preview._UNFINISHED)
    before = stored(dac)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before
    await hass.config_entries.async_unload(entry.entry_id)


async def test_after_a_crash_without_control(hass: HomeAssistant, dac: UsbDac) -> None:
    """Nothing may be written then, but the sensor tells what is heard."""
    entry = await set_up(hass, dac)
    marks = entry.runtime_data.preview._marks
    await hass.config_entries.async_unload(entry.entry_id)
    dac.preview = (0x01020000, *marks)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "control_enabled": False}
    )
    count = len([item for item in dac.changes if item[0] != GET_PROFILES])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_until(lambda: entry.runtime_data.peq.previews)
    await hass.async_block_till_done()
    sensor = entity_ids(hass, entry)["peq_boost"]
    assert attributes(hass, sensor)["preview"] == "own"
    await hass.config_entries.async_unload(entry.entry_id)
    assert dac.previewing
    assert len([item for item in dac.changes if item[0] != GET_PROFILES]) == count


# Another program


async def test_a_foreign_preview(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """The sensor says so, and no change of the PEQ is sent. It is never ended."""
    before = stored(dac)
    sensor = entity_ids(hass, entry)["peq_boost"]
    assert attributes(hass, sensor)["preview"] == "off"
    dac.play_foreign((1, 1, 40, 90, 7070))
    await wait_until(lambda: attributes(hass, sensor)["preview"] == "other")
    state = hass.states.get(sensor)
    # It still describes the stored profile.
    assert state is not None and state.state == "3.0"
    count = len(dac.changes)
    changes: list[PeqChange] = [
        filter_edit(1, BOTH, 1, gain=-1),
        preamp_edit(1, BOTH, gain=-1),
        AddProfile("New", FLAT),
        RenameProfile(1, "Renamed", ("Invented", "Other")),
    ]
    for item in changes:
        with pytest.raises(HomeAssistantError) as error:
            await entry.runtime_data.async_change_peq(item)
        assert key_of(error) == "peq_preview_other"
    for action in (
        Card(entry).start(),
        entry.runtime_data.async_set_setting(CMD_PEQ_SLOT, 2),
    ):
        with pytest.raises(HomeAssistantError) as error:
            await action
        assert key_of(error) == "peq_preview_other"
    await entry.runtime_data.async_set_mute(1)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.config_entries.async_unload(entry.entry_id)
    sent = [item for item in dac.changes[count:] if item[0] != GET_PROFILES]
    assert sent == [(MUTE, 1)]
    assert dac.preview[1:] == FOREIGN[1:] and dac.profiles == before


async def test_a_foreign_preview_that_was_not_reported(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """It is asked for directly before an edit, too."""
    before = stored(dac)
    dac.preview = FOREIGN
    await asyncio.sleep(0.1)
    with (
        patch.object(transport, "CONTROL_STATUS_MAX_AGE", 0.05),
        pytest.raises(HomeAssistantError) as error,
    ):
        await entry.runtime_data.async_change_peq(filter_edit(1, BOTH, 1, gain=-1))
    assert key_of(error) == "peq_preview_other"
    assert dac.profiles == before and values(dac) == []


async def test_a_foreign_preview_that_ends(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    dac.play_foreign()
    await wait_until(lambda: entry.runtime_data.preview.state == "other")
    dac.preview = (0, 0, 0)
    dac.report_preview()
    await wait_until(lambda: entry.runtime_data.preview.state == "off")
    await entry.runtime_data.async_change_peq(filter_edit(1, BOTH, 1, gain=-1))
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 0x100 - 10


@pytest.mark.parametrize("reported", [False, True])
async def test_another_program_ends_our_preview(
    dac: UsbDac, entry: ConfigEntry, reported: bool
) -> None:
    """Nothing may be written after it, because it would be stored."""
    before = stored(dac)
    card = await Card(entry).start()
    count = len(values(dac))
    dac.preview = (0, 0, 0)
    if reported:
        dac.report_preview()
        await wait_until(lambda: card.reason == "device")
    with pytest.raises(HomeAssistantError) as error:
        await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert key_of(error) == "peq_preview_ended"
    assert len(values(dac)) == count and dac.profiles == before
    assert not card.preview.playing


async def test_another_program_takes_over_our_preview(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    card = await Card(entry).start()
    count = len(dac.changes)
    dac.play_foreign()
    await wait_until(lambda: card.reason == "device")
    await wait_until(lambda: not card.preview._tasks)
    written = [item for item in dac.changes[count:] if item[0] != GET_PROFILES]
    assert written == [] and dac.previewing
    assert card.preview.state == "other"


@pytest.mark.parametrize("command", ["slot", "enable"])
async def test_a_change_after_another_program_took_over_unnoticed(
    dac: UsbDac, entry: ConfigEntry, command: str
) -> None:
    """It would end the preview of the other program, or make it heard."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    dac.preview = FOREIGN
    with pytest.raises(HomeAssistantError) as error:
        if command == "slot":
            await coordinator.async_set_setting(CMD_PEQ_SLOT, 2)
        else:
            await coordinator.async_set_setting(CMD_PEQ_ENABLE, 1)
    assert key_of(error) == "peq_preview_other"
    assert dac.preview == FOREIGN and dac.active == 0
    assert not card.preview.playing


async def test_an_answer_that_cannot_be_read(dac: UsbDac, entry: ConfigEntry) -> None:
    """Something may be heard that this integration does not know."""
    dac.send(*(report(PREVIEW, item, 3, at) for at, item in enumerate((7 << 24, 0, 0))))
    await wait_until(lambda: entry.runtime_data.preview.state == "other")
    dac.send(*(report(PREVIEW, 0, 3, at) for at in range(3)))
    await wait_until(lambda: entry.runtime_data.preview.state == "off")
    dac.send(report(PREVIEW, 0))
    await wait_until(lambda: entry.runtime_data.preview.state == "other")


async def test_the_answer_ends_in_the_middle_of_a_change(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """The next change is not written, and what is stored stays."""
    before = stored(dac)
    card = await Card(entry).start()
    count = len(values(dac))
    dac.on_ask_preview = lambda: None
    with pytest.raises(HomeAssistantError) as error:
        await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert key_of(error) == "peq_preview_unknown"
    assert len(values(dac)) == count and card.reason == "failed"
    dac.on_ask_preview = dac.report_preview
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


# Other changes during a preview


async def test_mute_goes_before_a_preview_that_starts(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    before = stored(dac)
    starting = asyncio.create_task(Card(entry).start())
    await wait_until(lambda: len(values(dac)) > 10)
    count = len(values(dac))
    await entry.runtime_data.async_set_mute(1)
    assert dac.settings["is_mute"] == 1
    # The filter that was being written, but no other one.
    assert len(values(dac)) - count <= 10
    with pytest.raises(HomeAssistantError):
        await starting
    await wait_until(lambda: not dac.previewing)
    # The mute that was asked for is not ended with that of the start.
    assert dac.settings["is_mute"] == 1 and (MUTE, 0) not in dac.changes
    assert dac.profiles == before


async def test_standby_goes_before_a_preview_that_starts(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    before = stored(dac)
    starting = asyncio.create_task(Card(entry).start())
    await wait_until(lambda: len(values(dac)) > 10)
    count = len(values(dac))
    await entry.runtime_data.async_set_power(0)
    assert dac.settings["is_on"] == 0
    assert len(values(dac)) - count <= 10
    with pytest.raises(HomeAssistantError):
        await starting
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


@pytest.mark.parametrize("standby", [False, True])
async def test_mute_and_standby_do_not_wait_for_an_answer(
    dac: UsbDac, entry: ConfigEntry, standby: bool
) -> None:
    """The device does not say any more whether a preview plays."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    dac.on_ask_preview = lambda: None
    with patch.object(usb_link, "PREVIEW_WAIT", 60):
        changing = asyncio.create_task(card.change(filter_edit(1, BOTH, 1, gain=-4)))
        questions = dac.preview_questions
        await wait_until(lambda: dac.preview_questions > questions)
        async with asyncio.timeout(3):
            if standby:
                await coordinator.async_set_power(0)
            else:
                await coordinator.async_set_mute(1)
        dac.on_ask_preview = dac.report_preview
        with pytest.raises(HomeAssistantError):
            await changing
        await wait_until(lambda: not dac.previewing)


async def test_what_does_not_end_a_preview(dac: UsbDac, entry: ConfigEntry) -> None:
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    await coordinator.async_set_volume(-80)
    await coordinator.async_set_mute(1)
    await coordinator.async_set_mute(0)
    assert dac.previewing and card.events == []
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert dac.heard[4] >> 16 & 0xFF == 0x100 - 40
    assert card.events == []


async def test_standby_ends_a_preview(dac: UsbDac, entry: ConfigEntry) -> None:
    """It is sent first. So the device does not wake up with the preview."""
    card = await Card(entry).start()
    count = len(dac.changes)
    await entry.runtime_data.async_set_power(0)
    await wait_until(lambda: not dac.previewing)
    assert dac.changes[count] == (POWER, 0)
    # The device ends it, too, which may be known first.
    await wait_until(lambda: card.reason in ("standby", "device"))


@pytest.mark.parametrize(
    ("change", "register"),
    [
        (lambda item: item.async_set_setting(CMD_PEQ_SLOT, 2), SELECT),
        (lambda item: item.async_set_setting(CMD_PEQ_ENABLE, 0), PEQ_ON),
        (lambda item: item.async_set_route(CMD_OUTPUT, 5), 0x7105),
        (lambda item: item.async_set_setting(CMD_CROSSFEED, 1), 0x712B),
    ],
)
async def test_other_changes_end_a_preview_first(
    dac: UsbDac, entry: ConfigEntry, change: Callable[[Any], Any], register: int
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    count = len(dac.changes)
    await change(entry.runtime_data)
    written = [item[0] for item in dac.changes[count:] if item[0] != GET_PROFILES]
    assert written[:4] == [PREVIEW] * 3 + [register]
    assert not dac.previewing and dac.profiles == before
    assert card.reason == "control"


@pytest.mark.parametrize(
    ("happens", "reason"),
    [
        (lambda dac: dac.select(1), ("profile",)),
        (lambda dac: dac.change_peq(PEQ_ON, 0, 1, 1), ("peq_off",)),
        # The device ends the preview, too, which may be known first.
        (lambda dac: dac.change("is_on", 0), ("standby", "device")),
    ],
)
async def test_something_at_the_device_ends_a_preview(
    dac: UsbDac,
    entry: ConfigEntry,
    happens: Callable[[UsbDac], None],
    reason: tuple[str, ...],
) -> None:
    before = stored(dac)
    card = await Card(entry).start()
    happens(dac)
    await wait_until(lambda: card.reason is not None)
    await wait_until(lambda: not dac.previewing)
    assert card.reason in reason
    assert dac.profiles == before


async def test_a_stored_edit_during_our_preview(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """For example of an automation. It would go into the preview."""
    before = stored(dac)
    card = await Card(entry).start()
    sensor = entity_ids(hass, entry)["peq_boost"]
    count = len(dac.changes)
    with pytest.raises(HomeAssistantError) as error:
        await set_filter(hass, sensor, filter=1, channel="both", gain=-1)
    assert key_of(error) == "peq_preview_running"
    assert len(dac.changes) == count and dac.profiles == before
    assert dac.previewing and card.events == []


def requests(dac: UsbDac) -> int:
    """Count the requests for all profiles."""
    return len([item for item in dac.changes if item[0] == GET_PROFILES])


@pytest.mark.parametrize("seen", [False, True])
async def test_a_change_waits_for_the_end_of_an_upload(
    dac: UsbDac, entry: ConfigEntry, seen: bool
) -> None:
    """The device would lose a part of it. The preview goes on."""
    card = await Card(entry).start()
    dac.slow_upload, dac.queue = True, 0
    dac.upload()
    await wait_until(lambda: dac.uploading)
    if seen:
        monitor = entry.runtime_data.monitor
        await wait_until(lambda: monitor._session.peq_busy)
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    assert not dac.uploading and card.events == []
    assert dac.heard[4] >> 16 & 0xFF == dac.heard[37] >> 16 & 0xFF == 0x100 - 40


async def test_an_upload_starts_during_a_change(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """The device reports a value that it has lost, too. So it is written again."""
    card = await Card(entry).start()
    dac.slow_upload, dac.queue = True, 0
    receive, count = dac.receive, len(values(dac))

    def then_upload(data: bytes) -> None:
        if len(values(dac)) == count + 1 and not dac.uploading:
            del dac.receive
            dac.upload()
        receive(data)

    dac.receive = then_upload  # type: ignore[method-assign]
    await card.change(filter_edit(1, BOTH, 1, gain=-4, frequency=77))
    assert dac.heard[4] >> 16 & 0xFF == dac.heard[37] >> 16 & 0xFF == 0x100 - 40
    assert dac.heard[5] == dac.heard[38] == 77
    assert len(values(dac)) > count + 10 and card.events == []


# The five frames of the first filter, with the question before them.
@pytest.mark.parametrize("frames", range(1, 5))
@pytest.mark.parametrize("how", ["itself", "foreign", "slot"])
async def test_a_preview_ends_between_two_frames(
    dac: UsbDac, entry: ConfigEntry, how: str, frames: int
) -> None:
    """The frames that remain are not sent, and the on value is the last of them."""
    before = stored(dac)
    card = await Card(entry).start()
    receive, count = dac.receive, len(values(dac))

    def then_ended(data: bytes) -> None:
        receive(data)
        if len(values(dac)) == count + frames:
            dac.receive = receive  # type: ignore[method-assign]
            if how == "itself":
                dac.send(*dac.end_preview())
                return
            word = dac.preview[0]
            dac.preview = {
                "foreign": FOREIGN,
                "slot": (word | 1 << 8, *dac.preview[1:]),
            }[how]
            dac.report_preview()

    dac.receive = then_ended  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError):
        await card.change(filter_edit(1, BOTH, 1, gain=-4, frequency=77))
    # Not even one more frame, although the device reported this one first.
    assert len(values(dac)) <= count + frames + 1
    assert dac.profiles == before
    assert card.reason in ("device", "failed")
    await wait_until(lambda: not card.preview._tasks)
    assert dac.previewing == (how == "foreign")


@pytest.mark.parametrize("known", [False, True])
async def test_a_value_that_was_stored_because_the_preview_was_over(
    dac: UsbDac, entry: ConfigEntry, known: bool
) -> None:
    """The device needs a moment to report the end. The user is told what happened."""
    before = stored(dac)
    card = await Card(entry).start()
    receive, count = dac.receive, len(values(dac))

    def late(data: bytes) -> None:
        if len(values(dac)) == count + 5 and dac.previewing:
            # Before the on value of the left channel, but reported only after it.
            dac.receive = receive  # type: ignore[method-assign]
            reports = dac.end_preview()
            receive(data)
            dac.send(*reports)
            if not known:
                dac.on_get_profiles = lambda: None
            return
        receive(data)

    dac.receive = late  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError) as error:
        await card.change(filter_edit(1, BOTH, 2, enabled=True, gain=-4))
    assert key_of(error) == (
        "peq_preview_stored" if known else "peq_preview_maybe_stored"
    )
    # Only that the filter of the left channel is on. The rest was dropped with the
    # preview, or not sent any more.
    changed = [
        (at, new ^ old)
        for at, (new, old) in enumerate(zip(dac.profiles[0], before[0], strict=True))
        if new != old
    ]
    assert changed == [(FIRST_GAIN + 3, 1)]
    assert not card.preview.playing


@pytest.mark.parametrize(
    "how", ["end", "slot", "off", "standby", "late", "cancel", "control"]
)
async def test_an_end_that_is_reported_after_the_change(
    dac: UsbDac, entry: ConfigEntry, how: str
) -> None:
    """The change has succeeded for the card, but the device may have stored it."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 2, enabled=True, gain=-4))
    late = 0 if how == "late" else peq_preview.REPORT_LATE
    with patch.object(peq_preview, "REPORT_LATE", late):
        if how == "slot":
            dac.select(1)
        elif how == "off":
            dac.change_peq(PEQ_ON, 0, 1, 1)
        elif how == "standby":
            # Verified: reported only 760 ms after the command.
            dac.change("is_on", 0)
        else:
            dac.send(*dac.end_preview())
        if how in ("cancel", "control"):
            # Before anything else could react to the report.
            card.preview._tasks.add(task := asyncio.create_task(asyncio.sleep(0.05)))
            await wait_until(lambda: not coordinator.peq.preview.active)
            await task
            card.preview._tasks.discard(task)
            assert not card.events
        if how == "cancel":
            await card.cancel()
        elif how == "control":
            await coordinator.async_set_setting(CMD_PEQ_SLOT, 2)
        await wait_until(lambda: bool(card.events))
    assert (card.reason == "check") == (how != "late")
    assert len(card.events) == 1
    await wait_until(lambda: not card.preview._tasks)


@pytest.mark.parametrize("waits", ["mute", "cable"])
async def test_a_value_may_be_stored_and_the_profile_cannot_be_read(
    dac: UsbDac, entry: ConfigEntry, waits: str
) -> None:
    """The preview ends during a change, and then mute goes first or the cable is out."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    receive, count = dac.receive, len(values(dac))

    def end(data: bytes) -> None:
        receive(data)
        if len(values(dac)) == count + 3 and dac.previewing:
            dac.send(*dac.end_preview())

    dac.receive = end  # type: ignore[method-assign]
    ask = card.preview._give_up

    async def give_up(*args: Any) -> None:
        if waits == "mute":
            coordinator.peq.control_waiting.set()
            with patch.object(
                card.preview,
                "_give_way",
                side_effect=ControlRejected("mute", "control", "not_ready"),
            ):
                try:
                    await ask(*args)
                finally:
                    coordinator.peq.control_waiting.clear()
        else:
            args[0].invalidate("test")
            await ask(*args)

    with (
        patch.object(card.preview, "_give_up", give_up),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.change(filter_edit(1, BOTH, 2, enabled=True, gain=-4))
    assert key_of(error) == "peq_preview_maybe_stored"


async def test_a_slot_is_selected_before_the_first_value(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """Nothing was written, so there is nothing to check."""
    start = dac.start_preview

    def select(numbers: tuple[int, int, int]) -> None:
        start(numbers)
        dac.select(1)

    dac.start_preview = select  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "stays_muted"
    assert "stored profile" not in str(error.value)
    assert not values(dac) and dac.settings["is_mute"] == 1


async def test_the_slot_is_selected_directly_before_the_second_start(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """The second start then is a first one, which the device ends after 2 s."""
    start, starts = dac.start_preview, []

    def select(numbers: tuple[int, int, int]) -> None:
        starts.append(numbers)
        if len(starts) == 2:
            dac.select(dac.active)
        start(numbers)

    dac.start_preview = select  # type: ignore[method-assign]
    before = stored(dac)
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "stays_muted"
    await wait_until(lambda: not dac.previewing)
    assert dac.settings["is_mute"] == 1 and dac.profiles == before


@pytest.mark.parametrize("control", ["mute", "volume"])
async def test_a_preview_ends_during_another_change(
    dac: UsbDac, entry: ConfigEntry, control: str
) -> None:
    """Its reports are no reason to doubt the change."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    change = dac.on_change

    def end(field: str, value: int) -> None:
        change(field, value)
        dac.send(*dac.end_preview())

    dac.on_change = end
    if control == "mute":
        await coordinator.async_set_mute(1)
    else:
        await coordinator.async_set_volume(-91)
    await wait_until(lambda: bool(card.events))
    assert card.reason in ("device", "profile")


async def test_the_device_ends_a_preview_by_itself(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """As it did about 2 s after a start. Nothing was on its way then."""
    before = stored(dac)
    card = await Card(entry).start()
    count = len(values(dac))
    dac.send(*dac.end_preview())
    await wait_until(lambda: card.reason in ("device", "profile"))
    with pytest.raises(HomeAssistantError) as error:
        await card.save()
    assert key_of(error) == "peq_preview_ended"
    await ready(entry)
    assert len(values(dac)) == count and dac.profiles == before


async def test_a_start_while_the_peq_is_off(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """The device would turn it on, so nothing is sent, also not the mute."""
    coordinator = entry.runtime_data
    dac.peq_on = 0
    dac.send(report(PEQ_ON, 0))
    await wait_until(lambda: coordinator.peq.reported.get("enable") == 0)
    count = len(dac.changes)
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "peq_preview_unavailable"
    assert dac.changes[count:] == [] and dac.settings["is_mute"] == 0


async def test_the_peq_is_turned_off_while_a_preview_starts(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """Directly before the first frame, while the device is muted for the start."""
    change = dac.on_change

    def off(field: str, value: int) -> None:
        change(field, value)
        if (field, value) == ("is_mute", 1):
            # Only the status that follows shows it.
            dac.peq_on = 0

    dac.on_change = off
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "stays_muted"
    assert not [item for item in dac.changes if item[0] == PREVIEW]
    assert dac.peq_on == 0


async def test_a_foreign_preview_turns_the_peq_on(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """The device turns it off again by itself. Nobody corrects it."""
    coordinator = entry.runtime_data
    dac.peq_on = 0
    dac.send(report(PEQ_ON, 0))
    await wait_until(lambda: coordinator.peq.reported.get("enable") == 0)
    dac.start_preview(FOREIGN)
    dac.filled |= PROFILE_VALUES
    dac.start_preview(FOREIGN)
    await wait_until(lambda: coordinator.preview.state == "other")
    assert coordinator.peq.reported["enable"] == 1
    await ready(entry)
    dac.send(*dac.end_preview())
    await wait_until(lambda: coordinator.preview.state == "off")
    await wait_until(lambda: coordinator.peq.reported.get("enable") == 0)
    await ready(entry)
    assert not [item for item in dac.changes if item[0] in (PEQ_ON, PREVIEW)]


@pytest.mark.parametrize("how", ["off", "on", "same slot", "slot", "standby"])
async def test_what_the_device_ends_a_preview_for(
    dac: UsbDac, entry: ConfigEntry, how: str
) -> None:
    """Verified with the device. Here another program or the remote does it."""
    before = stored(dac)
    card = await Card(entry).start()
    count = len(dac.changes)
    if how in ("off", "on"):
        dac.change_peq(PEQ_ON, how == "on", 1, 0)
    elif how == "standby":
        dac.change("is_on", 0)
    else:
        dac.select(dac.active + (how == "slot"))
    await wait_until(lambda: bool(card.events))
    await wait_until(lambda: not card.preview._tasks and not dac.previewing)
    assert dac.profiles == before
    assert not [item for item in dac.changes[count:] if item[0] >> 8 in (0x9A, 0x9C)]
    assert not card.preview.playing
    if how in ("on", "same slot"):
        # Only the report of the end tells it.
        assert card.reason in ("device", "profile")


async def let_time_pass(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Refresh as if the interval had passed, which also reads the profiles."""
    monitor = entry.runtime_data.monitor
    before = monitor._last_retrieve_at
    monitor._last_peq_at = float("-inf")
    monitor.request_refresh()
    await wait_until(lambda: monitor._last_retrieve_at > before and monitor.settled)
    await hass.async_block_till_done()


async def test_the_profiles_are_read_during_our_preview(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    """Verified: they are the stored ones, and the preview goes on."""
    coordinator = entry.runtime_data
    card = await Card(entry).start()
    await card.change(filter_edit(1, BOTH, 1, gain=-4))
    count = requests(dac)
    await let_time_pass(hass, entry)
    assert requests(dac) == count + 1
    assert dac.previewing and card.events == []
    sensor = entity_ids(hass, entry)["peq_boost"]
    assert attributes(hass, sensor)["left"]["filters"][0]["gain"] == 3
    await coordinator.async_set_mute(1)
    await card.change(filter_edit(1, BOTH, 1, gain=-5))
    assert dac.heard[4] >> 16 & 0xFF == 0x100 - 50 and card.events == []


@pytest.mark.parametrize("mode", ["persistent", "fresh"])
async def test_a_connection_during_a_foreign_preview(
    hass: HomeAssistant, dac: UsbDac, mode: str
) -> None:
    """The stored profile is shown, and that something else is heard."""
    dac.preview = FOREIGN
    entry = add_entry(
        hass,
        {CONF_USB: (key := await fingerprint(hass))},
        unique_id=f"usb:{key}",
        **{**OPTIONS, "connection_mode": mode},
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_until(lambda: entry.runtime_data.preview.state == "other")
    await hass.async_block_till_done()
    sensor = entity_ids(hass, entry)["peq_boost"]
    assert attributes(hass, sensor)["preview"] == "other"
    assert attributes(hass, sensor)["left"]["filters"][0]["gain"] == 3
    assert dac.preview == FOREIGN
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert dac.preview == FOREIGN


# The start, which the device ends after 2 s if it is not repeated


async def test_a_preview_lasts(dac: UsbDac, entry: ConfigEntry) -> None:
    card = await Card(entry).start()
    await asyncio.sleep(START_ALONE + 0.3)
    assert dac.previewing and card.events == []
    starts = [item for item in dac.changes if item[0] == PREVIEW]
    assert len(starts) == 6 and starts[:3] == starts[3:]
    # The repetition comes after the last value, and before the unmute.
    order = [item[0] for item in dac.changes if item[0] != GET_PROFILES]
    assert order[-4:] == [PREVIEW] * 3 + [MUTE] and order[-5] >> 8 == 0x9B


@pytest.mark.parametrize(
    ("muted", "wait", "frames"),
    # With the long wait, the device ends the preview by itself.
    [(False, 0.2, 9), (True, 0.2, 9), (False, 3, 6), (True, 3, 6)],
)
async def test_the_second_start_is_not_accepted(
    hass: HomeAssistant, dac: UsbDac, muted: bool, wait: float, frames: int
) -> None:
    """The device then only repeats it, and would end the preview after 2 s."""
    dac.settings["is_mute"] = int(muted)
    entry = await set_up(hass, dac)
    before, hold = stored(dac), dac.hold

    def without(register: int, value: int) -> None:
        hold(register, value)
        # As if the device had missed it, although it has reported it.
        dac.filled.discard(0x9B0A)

    dac.hold = without  # type: ignore[method-assign]
    card = Card(entry)
    with (
        patch.object(usb_link, "ACCEPT_WAIT", wait),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.start()
    assert key_of(error) == ("peq_preview_ended" if muted else "stays_muted")
    assert [item[0] for item in dac.changes].count(PREVIEW) == frames
    assert (MUTE, 0) not in dac.changes and dac.settings["is_mute"] == 1
    assert not dac.previewing and not card.preview.playing
    assert dac.profiles == before
    await hass.config_entries.async_unload(entry.entry_id)


async def test_an_end_is_not_taken_for_the_second_start(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """It has the same reports, but the active profile comes first."""
    before, start, starts = stored(dac), dac.start_preview, []

    def ended(numbers: tuple[int, int, int]) -> None:
        starts.append(numbers)
        if len(starts) == 1:
            start(numbers)
            return
        # The worst case: the state in the last report is already the one of a new start.
        dac.send(report(ACTIVE, dac.active, index=1), *dac.after_preview_change())

    dac.start_preview = ended  # type: ignore[method-assign]
    with (
        patch.object(usb_link, "ACCEPT_WAIT", 0.2),
        pytest.raises(HomeAssistantError) as error,
    ):
        await Card(entry).start()
    assert key_of(error) == "stays_muted"
    assert not dac.previewing and dac.settings["is_mute"] == 1
    assert dac.profiles == before


@pytest.mark.parametrize("after", [0x9B01, 0x9B04, 0x9B09])
async def test_the_cable_is_lost_in_the_last_filter(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry, after: int
) -> None:
    """Later edits are not refused because of a filter that they never write."""
    hold = dac.hold

    def lose(register: int, value: int) -> None:
        hold(register, value)
        if register == after:
            dac.hold = hold  # type: ignore[method-assign]
            dac.unplug()

    dac.hold = lose  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError):
        await Card(entry).start()
    await wait_until(lambda: not entry.runtime_data.last_update_success)
    dac.ports.plug(dac)
    await wait_until(lambda: not dac.previewing)
    await ready(entry)
    count = len(dac.changes)
    await set_filter(
        hass, entity_ids(hass, entry)["peq_boost"], filter=1, channel="both", gain=-1
    )
    assert dac.profiles[0][FIRST_GAIN] >> 16 == 0x100 - 10
    assert not [item for item in dac.changes[count:] if item[0] >> 8 == 0x9B]


async def test_a_start_that_takes_too_long(dac: UsbDac, entry: ConfigEntry) -> None:
    """It is given up before the device ends it, and the device stays muted."""
    before = stored(dac)
    card = Card(entry)
    with (
        patch.object(peq_preview, "START_LIMIT", 0.2),
        pytest.raises(HomeAssistantError) as error,
    ):
        await card.start()
    assert key_of(error) == "stays_muted"
    assert 0 < len(values(dac)) < 114
    assert not dac.previewing and dac.settings["is_mute"] == 1
    assert dac.profiles == before and not card.preview.playing


async def test_a_value_of_the_start_is_not_reported(
    dac: UsbDac, entry: ConfigEntry
) -> None:
    """Something old could be heard in its place."""
    before = stored(dac)
    send = dac.send

    def without(*reports: bytes) -> None:
        send(*(item for item in reports if item[5:7] != b"\x94\x03"))

    dac.send = without  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError) as error:
        await Card(entry).start()
    assert key_of(error) == "stays_muted"
    assert not dac.previewing and dac.settings["is_mute"] == 1
    assert dac.profiles == before


def test_the_limits_of_the_start() -> None:
    assert peq_preview.START_LIMIT == 1.5
    assert 114 * usb_link.PREVIEW_PACE < 0.6


# The commands of the card


class Socket:
    def __init__(self, socket: MockHAClientWebSocket, sensor: str) -> None:
        self.socket, self.sensor = socket, sensor
        self.events: list[dict[str, Any]] = []

    async def ask(self, command: str, **data: object) -> dict[str, Any]:
        await self.socket.send_json_auto_id(
            {
                "type": f"topping_control/{command}",
                "entity_id": self.sensor,
                **data,
            }
        )
        while (reply := await self.socket.receive_json())["type"] == "event":
            self.events.append(reply["event"])
        result: dict[str, Any] = reply
        return result

    async def event(self) -> dict[str, Any]:
        if not self.events:
            self.events.append((await self.socket.receive_json())["event"])
        return self.events.pop(0)


@pytest.fixture
async def socket(
    hass: HomeAssistant, entry: ConfigEntry, hass_ws_client: WebSocketGenerator
) -> Socket:
    return Socket(await hass_ws_client(hass), entity_ids(hass, entry)["peq_boost"])


async def test_the_commands(dac: UsbDac, socket: Socket) -> None:
    started = await socket.ask("preview_peq")
    assert started["success"], started
    begun = await socket.event()
    assert begun["type"] == "playing" and begun["left"] == begun["right"]
    assert begun["left"]["filters"][0]["gain"] == 3
    token = begun["token"]
    changed = await socket.ask(
        "change_peq_preview",
        token=token,
        channel="left",
        filter=1,
        filter_type="low_shelf",
        gain=-2.5,
        frequency=80,
        q=0.7,
    )
    left = changed["result"]["left"]["filters"][0]
    assert (left["type"], left["gain"], left["frequency"]) == ("low_shelf", -2.5, 80)
    assert changed["result"]["right"] == begun["right"]
    preamp = await socket.ask(
        "change_peq_preview", token=token, channel="left", gain=-3
    )
    assert preamp["result"]["left"]["preamp"]["gain"] == -3
    assert (await socket.ask("peq_preview", token=token, action="keep"))["success"]
    assert dac.previewing and dac.profiles[0][FIRST_GAIN] >> 16 == 30
    assert (await socket.ask("peq_preview", token=token, action="save"))["success"]
    assert await socket.event() == {"type": "ended", "reason": "saved"}
    assert not dac.previewing and dac.profiles[0][FIRST_GAIN] >> 16 == 0x100 - 25
    late = await socket.ask("peq_preview", token=token, action="cancel")
    assert late["error"]["translation_key"] == "peq_preview_ended"


@pytest.mark.parametrize("how", ["disconnect", "cancel"])
async def test_a_client_that_goes_while_the_preview_starts(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry, socket: Socket, how: str
) -> None:
    before = stored(dac)
    begun: list[asyncio.Task[Any]] = []
    start = peq_preview.PeqPreview.async_start

    async def noted(*args: Any) -> None:
        task = asyncio.current_task()
        assert task is not None
        begun.append(task)
        await start(*args)

    with patch.object(peq_preview.PeqPreview, "async_start", noted):
        await socket.socket.send_json_auto_id(
            {"type": "topping_control/preview_peq", "entity_id": socket.sensor}
        )
        await wait_until(lambda: len(values(dac)) > 10)
    if how == "disconnect":
        await socket.socket.close()
    else:
        begun[0].cancel()
    preview = entry.runtime_data.preview
    await wait_until(lambda: not dac.previewing and not preview._tasks)
    assert not preview.playing and dac.profiles == before
    # It was not finished, so it stays muted.
    assert dac.settings["is_mute"] == 1


@pytest.mark.parametrize("how", ["unsubscribe", "disconnect"])
async def test_a_client_that_goes(dac: UsbDac, socket: Socket, how: str) -> None:
    before = stored(dac)
    started = await socket.ask("preview_peq")
    await socket.event()
    if how == "unsubscribe":
        await socket.socket.send_json_auto_id(
            {"type": "unsubscribe_events", "subscription": started["id"]}
        )
    else:
        await socket.socket.close()
    await wait_until(lambda: not dac.previewing)
    assert dac.profiles == before


async def test_refused_commands(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry, socket: Socket
) -> None:
    begun = (await socket.ask("preview_peq"), await socket.event())[1]
    token = begun["token"]
    again = await socket.ask("preview_peq")
    assert again["error"]["translation_key"] == "peq_preview_running"
    for data in (
        {"channel": "both", "filter": 11, "gain": 1},
        {"channel": "both", "filter": 1, "gain": 13},
        {"channel": "both"},
    ):
        reply = await socket.ask("change_peq_preview", token=token, **data)
        assert reply["error"]["translation_key"] in ("peq_range", "peq_nothing")
    wrong = await socket.ask("peq_preview", token="invented", action="keep")
    assert wrong["error"]["translation_key"] == "peq_preview_ended"
    unknown = await socket.ask("peq_preview", token=token, action="play")
    assert unknown["error"]["code"] == "invalid_format"
    socket.sensor = entity_ids(hass, entry)["input"]
    assert (await socket.ask("preview_peq"))["error"]["code"] == "not_found"
    assert dac.previewing and socket.events == []


async def test_a_user_without_permission(
    hass: HomeAssistant,
    dac: UsbDac,
    entry: ConfigEntry,
    socket: Socket,
    hass_admin_user: Any,
) -> None:
    hass_admin_user.groups = []
    for command, data in (
        ("preview_peq", {}),
        ("change_peq_preview", {"token": "", "channel": "both", "gain": 0}),
        ("peq_preview", {"token": "", "action": "keep"}),
    ):
        reply = await socket.ask(command, **data)
        assert reply["error"]["code"] == "unauthorized"
    assert not dac.previewing


async def test_diagnostics(
    hass: HomeAssistant, dac: UsbDac, entry: ConfigEntry
) -> None:
    async def told() -> object:
        data = await async_get_config_entry_diagnostics(hass, entry)
        marks = entry.runtime_data.preview._marks
        assert not any(str(mark) in str(data) for mark in marks)
        return data["coordinator"]["peq_preview"]

    assert await told() == "off"
    card = await Card(entry).start()
    assert await told() == "own"
    await card.cancel()
    dac.play_foreign()
    await wait_until(lambda: entry.runtime_data.preview.state == "other")
    assert await told() == "other"
