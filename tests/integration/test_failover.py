"""Use one simulated DAC over USB and Bluetooth, and lose either connection.

Both connections write to one record, which every test checks at its end: never two
connections at once, and never a change before a complete status.
"""

import asyncio
import json
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import nullcontext, suppress
from dataclasses import replace
from itertools import pairwise
from types import MappingProxyType
from typing import Any, ClassVar
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry
from homeassistant.helpers.event import async_track_state_change_event
from pytest_homeassistant.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
    MockUser,
)
from pytest_homeassistant.typing import (  # type: ignore[import-untyped]
    WebSocketGenerator,
)

from custom_components.topping_control import (
    config_flow,
    connection,
    coordinator,
    media,
    persistent,
    transport,
    usb_link,
)
from custom_components.topping_control.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODE,
    CONF_CONTROL_ENABLED,
    CONF_USB,
    CONNECTION_AUTO,
    CONNECTION_FRESH,
    CONNECTION_PERSISTENT,
    DOMAIN,
)
from custom_components.topping_control.protocol import (
    CMD_APTX,
    CMD_BUTTON_A,
    CMD_BUTTON_A_FUNCTION,
    CMD_INPUT,
    CMD_LINE_OUT,
    CMD_MUTE,
    CMD_PEQ_STATE,
    CMD_POWER,
    CMD_SCENE_1,
    CMD_STATUS,
    CMD_VOLUME,
    CONTROL_ARGUMENTS,
    KEY_NEXT_TRACK,
    CommandAcknowledgement,
    DeviceStatus,
    StatusEvent,
)
from custom_components.topping_control.transport import BLUETOOTH, USB

from .conftest import (
    ADDRESS,
    FRAME,
    Simulation,
    advertise,
    entity_ids,
    reached,
    settle,
    wait_until,
)
from .test_control import ControlDevice
from .test_peq_edit import EditDevice, set_filter
from .test_usb_link import fingerprint
from .usb_dac import PEQ_ON, REQUEST, UsbDac, UsbPorts, report

# Low, medium or high. It changes nothing else.
CMD_DISPLAY_BRIGHTNESS = 274
# Invented, like every identifier here.
FINGERPRINT = "ab" * 32
BOTH = {CONF_ADDRESS: ADDRESS, CONF_USB: FINGERPRINT}
LIMITS = {"max_volume_hpa_bal": 90, "loud_changes": "limits"}
OTHER = {USB: BLUETOOTH, BLUETOOTH: USB}
KINDS = pytest.mark.parametrize("kind", [USB, BLUETOOTH])


class Dac:
    """One device behind two connections, with a record of everything sent to it."""

    def __init__(self) -> None:
        self.raw: dict[str, object] = {
            **json.loads(zlib.decompress(FRAME[6:-4], wbits=-15))["data"],
            **ControlDevice().settings,
            "is_on": 1,
            "is_mute": 0,
            "input_type": 0,
            "volume": 100,
            "volume_memory_mode": 2,
            "input_options": 15,
            "output_options": 127,
            "convolution": 0,
            "simple": 0,
        }
        # Every written command, with the number of its connection.
        self.log: list[tuple[int, str, int, dict[str, object]]] = []
        self.sessions: list[Any] = []
        self.open: list[Any] = []
        # Whether two were ever open at once. The integration would catch an assertion.
        self.overlapped = False
        # Whether a change was ever sent before a status.
        self.too_early = False
        # What the computer sees on USB. A new value means that it was replugged.
        self.plug = 1
        self.plugged = True
        self.looks = 0
        # What the next look at USB raises, and whether looks never end.
        self.look_error: Exception | None = None
        self.look_hangs = False
        # What happens at the next command: the connection ends before it is written, or
        # after it, or there is no answer. "dropped" and "silent" do not reach the DAC.
        self.faults: dict[int, str] = {}
        # Why a kind of connection cannot be opened.
        self.refused: dict[str, str] = {}
        self.attempts = 0
        # Connections of these kinds cannot be closed.
        self.stuck: set[str] = set()
        # Stops the next command, or the next attempt to connect.
        self.held: int | str | None = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    @property
    def session(self) -> Any:
        return self.open[-1]

    @property
    def kinds(self) -> list[str]:
        """The connections in the order in which they were opened."""
        return [session.kind for session in self.sessions]

    @property
    def changes(self) -> list[tuple[str, int, dict[str, object]]]:
        """Everything that was written, except the reads."""
        return [
            (kind, command, data)
            for _, kind, command, data in self.log
            if command not in (CMD_STATUS, CMD_PEQ_STATE)
        ]

    def apply(self, command: int, data: Mapping[str, object]) -> None:
        self.raw.update({"volume": 110} if command == CMD_SCENE_1 else data)

    async def devices(self, _: HomeAssistant) -> list[int]:
        self.looks += 1
        if self.look_hangs:
            await asyncio.Event().wait()
        if self.look_error is not None:
            error, self.look_error = self.look_error, None
            raise error
        return [self.plug] if self.plugged else []

    async def hold(self, what: int | str) -> None:
        if self.held == what:
            self.held = None
            self.entered.set()
            await self.release.wait()

    def unplug(self) -> None:
        self.plugged = False
        self.plug += 1
        if self.open and self.session.kind == USB:
            self.session.invalidate("disconnected")

    def lose(self, kind: str) -> None:
        """End the open connection, and leave only the other one possible."""
        assert self.session.kind == kind
        if kind == USB:
            self.unplug()
        else:
            self.refused[BLUETOOTH] = "no_connectable_device"
            self.session.invalidate("disconnected")


class Link(transport.DeviceSession):
    """A connection to the simulated DAC that has only the required members."""

    dac: ClassVar[Dac]
    kind: ClassVar[str]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.connected = False
        self.read = False

    @property
    def is_open(self) -> bool:
        return self.connected

    @property
    def resolved(self) -> bool:
        return super().resolved and not self.connected

    async def connect(self, hass: HomeAssistant, key: str) -> None:
        dac = self.dac
        dac.attempts += 1
        assert key == {USB: FINGERPRINT, BLUETOOTH: ADDRESS}[self.kind]
        await dac.hold(self.kind)
        if self.kind == USB and not dac.plugged:
            raise transport.DeviceUnavailable("device_unavailable", "connect", "gone")
        if reason := dac.refused.get(self.kind):
            raise transport.DeviceUnavailable("device_unavailable", "connect", reason)
        dac.overlapped |= bool(dac.open)
        self.connected = True
        dac.open.append(self)
        dac.sessions.append(self)

    async def _cleanup(self) -> bool:
        # Closing takes a moment, in which nothing else may be opened.
        await asyncio.sleep(0.002)
        if self.connected and self.kind in self.dac.stuck:
            return False
        if self.connected:
            self.connected = False
            self.dac.open.remove(self)
        return True

    async def _transmit(self, request: transport._Request) -> None:
        dac, command = self.dac, request.command
        dac.too_early |= command != CMD_STATUS and not self.read
        fault = dac.faults.pop(command, None)
        if fault == "unsent":
            dac.lose(self.kind)
            self.check_live()
        self._submit(request)
        assert self.connected
        data = dict(request.arguments)
        dac.log.append((self.number, self.kind, command, data))
        await dac.hold(command)
        if command not in (CMD_STATUS, CMD_PEQ_STATE) and fault not in (
            "dropped",
            "silent",
        ):
            dac.apply(command, data)
        if fault in ("lost", "dropped"):
            dac.lose(self.kind)
        elif fault != "silent":
            self._loop.call_soon(self.answer, command, data)

    def answer(self, command: int, data: Mapping[str, object]) -> None:
        if command == CMD_STATUS:
            raw = dict(self.dac.raw)
            if self.kind == USB:
                # As recorded: these are not known over USB.
                del raw["convolution"], raw["simple"]
            self.read = True
            self.receive(DeviceStatus(MappingProxyType(raw)))
        else:
            volume, step = self.dac.raw["volume"], self.dac.raw["step"]
            assert isinstance(volume, int) and isinstance(step, int)
            self.receive(CommandAcknowledgement(command, 1, volume, step))

    def receive(self, *messages: Any) -> None:
        with self._validating():
            self._dispatch(list(messages))


@pytest.fixture
async def dac(
    hass: HomeAssistant, simulation: Simulation, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Dac]:
    """Replace both connections, and check the record at the end."""
    device = Dac()
    capabilities = {
        USB: transport.Capabilities(peq=False, levels=False),
        BLUETOOTH: transport.PersistentSession.capabilities,
    }
    sessions = {
        kind: type(
            kind, (Link,), {"dac": device, "kind": kind, "capabilities": capability}
        )
        for kind, capability in capabilities.items()
    }
    # Loaded here with the real one, or it would keep this one for the next tests.
    assert vars(config_flow)["async_devices"] is usb_link.async_devices
    monkeypatch.setattr(usb_link, "async_devices", device.devices)
    with (
        patch.dict(transport._SESSIONS, sessions),
        patch.multiple(transport, SCENE_SETTLE=0.02, RECALL_SETTLE=0.01),
        patch.object(transport, "RESPONSE_TIMEOUT", 0.2),
        patch.multiple(
            persistent,
            BACKOFF=(0.05, 0.1),
            EVENT_DEBOUNCE=0.01,
            MIN_REQUEST_INTERVAL=0,
            PRESENCE_INTERVAL=0.01,
            RECALL_SETTLE=0.01,
            SCENE_SETTLE=0.02,
        ),
    ):
        yield device
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                assert await hass.config_entries.async_unload(entry.entry_id)
        assert not device.open
        assert not device.overlapped
        assert not device.too_early
        assert not hass.data.get(transport._TRANSACTIONS)
        first: dict[int, int] = {}
        for number, _, command, _ in device.log:
            first.setdefault(number, command)
        assert set(first.values()) <= {CMD_STATUS}


def add_entry(
    hass: HomeAssistant,
    data: Mapping[str, object] = MappingProxyType(BOTH),
    *,
    unique_id: str = ADDRESS,
    **options: object,
) -> ConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        data=dict(data),
        options={
            CONF_CONTROL_ENABLED: True,
            CONF_CONNECTION_MODE: CONNECTION_PERSISTENT,
            CONF_CONNECTION: CONNECTION_AUTO,
            **LIMITS,
            **options,
        },
    )
    entry.add_to_hass(hass)
    result: ConfigEntry = entry
    return result


async def start(
    hass: HomeAssistant, dac: Dac, kind: str = USB, media_button: str = "off"
) -> ConfigEntry:
    """Set up an entry that is connected in the given way and does not return."""
    dac.plugged = kind == USB
    entry = add_entry(hass, media_button=media_button)
    assert await hass.config_entries.async_setup(entry.entry_id)
    dac.plugged = True
    assert dac.session.kind == kind
    return entry


async def taken_over(entry: ConfigEntry, dac: Dac, kind: str) -> None:
    """Wait until the entities show a status of the given connection."""
    await wait_until(
        lambda: (
            dac.open
            and dac.session.kind == kind
            and entry.runtime_data.last_update_success
            and entry.runtime_data.target.kind == kind
        )
    )


async def failed(request: Awaitable[None]) -> str:
    with pytest.raises(HomeAssistantError) as error:
        await request
    return str(error.value)


# Rule 1 and 4: one connection at a time, and the other one at once.


@KINDS
async def test_the_other_connection_takes_over(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    entities = entity_ids(hass, entry)
    dac.raw["volume"] = 95
    # Far longer than the test, so that any waiting time would show.
    with patch.object(persistent, "BACKOFF", (60,)):
        dac.lose(kind)
        assert not runtime.last_update_success
        assert hass.states.is_state(entities["volume"], "unavailable")
        await taken_over(entry, dac, OTHER[kind])
    assert dac.kinds == [kind, OTHER[kind]]
    assert runtime.switches == 1
    assert hass.states.is_state(entities["volume"], "-47.5")
    assert entity_ids(hass, entry) == entities
    await runtime.async_set_volume(-48)
    assert dac.changes == [(OTHER[kind], CMD_VOLUME, {"volume": 96})]


@KINDS
async def test_nothing_opens_before_the_last_connection_is_closed(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    dac.stuck.add(kind)
    with patch.object(transport, "BACKOFF", (0.01,)):
        dac.lose(kind)
        await asyncio.sleep(0.1)
        assert dac.kinds == [kind]
        assert not entry.runtime_data.last_update_success
        dac.stuck.clear()
        await taken_over(entry, dac, OTHER[kind])


@KINDS
async def test_the_unload_settles_a_connection_of_before(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    """Not only the one that would be used next."""
    entry = await start(hass, dac, kind)
    monitor = entry.runtime_data.monitor
    dac.stuck.add(kind)
    with patch.object(persistent, "BACKOFF", (60, 60)):
        dac.lose(kind)
        # The next connection was refused because of it, and waits.
        await wait_until(
            lambda: monitor.target.kind == OTHER[kind] and monitor._retry_waiting
        )
        dac.stuck.clear()
        assert await hass.config_entries.async_unload(entry.entry_id)
    # Without a timer of the cleanup, which would come later.
    assert not dac.open


@KINDS
async def test_the_removal_settles_every_connection(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    dac.stuck.add(kind)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert dac.open
    dac.stuck.clear()
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_CONNECTION: OTHER[kind]}
    )
    await hass.config_entries.async_remove(entry.entry_id)
    assert not dac.open


@pytest.mark.parametrize("mode", [CONNECTION_FRESH, CONNECTION_PERSISTENT])
async def test_another_connection_of_the_last_setup_is_settled_first(
    hass: HomeAssistant, dac: Dac, mode: str
) -> None:
    entry = await start(hass, dac)
    dac.stuck.add(USB)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            CONF_CONNECTION: BLUETOOTH,
            CONF_CONNECTION_MODE: mode,
        },
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert dac.kinds == [USB]
    dac.stuck.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert set(dac.kinds[1:]) == {BLUETOOTH}


@KINDS
async def test_a_removed_connection_is_settled_first(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    """The entry no longer names it, but the DAC can still be connected with it."""
    entry = await start(hass, dac, kind)
    dac.stuck.add(kind)
    removed = {USB: CONF_USB, BLUETOOTH: CONF_ADDRESS}[kind]
    # Only the connection that did not create the entry can be removed.
    owner = {USB: ADDRESS, BLUETOOTH: f"usb:{FINGERPRINT}"}[kind]
    hass.config_entries.async_update_entry(
        entry,
        data={name: value for name, value in entry.data.items() if name != removed},
        unique_id=owner,
        options={**entry.options, CONF_CONNECTION: OTHER[kind]},
    )
    # Also after another failed attempt, however early it failed.
    for early in (False, True, False):
        with (
            patch.object(media.MediaControl, "async_load", side_effect=OSError)
            if early
            else nullcontext()
        ):
            await hass.config_entries.async_reload(entry.entry_id)
        assert entry.state is (
            ConfigEntryState.SETUP_ERROR if early else ConfigEntryState.SETUP_RETRY
        )
        assert dac.kinds == [kind]
    dac.stuck.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert set(dac.kinds[1:]) == {OTHER[kind]}
    # Nothing is kept for an entry that no longer exists.
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert entry.entry_id not in hass.data[coordinator.LEFT_OPEN]


@KINDS
async def test_a_removed_connection_can_have_a_new_user(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    """It was closed later, and somebody else has opened it since."""
    entry = await start(hass, dac, kind)
    target = entry.runtime_data.target
    dac.stuck.add(kind)
    removed = {USB: CONF_USB, BLUETOOTH: CONF_ADDRESS}[kind]
    hass.config_entries.async_update_entry(
        entry,
        data={name: value for name, value in entry.data.items() if name != removed},
        unique_id={USB: ADDRESS, BLUETOOTH: f"usb:{FINGERPRINT}"}[kind],
        options={**entry.options, CONF_CONNECTION: OTHER[kind]},
    )
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    dac.stuck.clear()
    assert await transport.async_retry_cleanup(hass, target)
    other = transport.create_session(target, lambda event: None, lambda: None)
    await transport._claim(hass, target, other)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert set(dac.kinds[1:]) == {OTHER[kind]}
    assert transport.held_by(hass, target) is other
    transport._forget(hass.data[transport._TRANSACTIONS], target)


async def test_both_fail_in_turn_with_their_waiting_times(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac)
    attempts: list[str] = []
    dac.refused = {USB: "usb_no_access", BLUETOOTH: "no_connectable_device"}
    original = transport.create_session

    def create(target: transport.Target, *args: Any, **kwargs: Any) -> Any:
        attempts.append(target.kind)
        return original(target, *args, **kwargs)

    with (
        patch.object(persistent, "create_session", create),
        patch.object(persistent, "BACKOFF", (0.05, 0.05, 60)),
    ):
        dac.session.invalidate("disconnected")
        await wait_until(lambda: len(attempts) == 5)
        await asyncio.sleep(0.15)
        # Bluetooth at once, and then in turn until both wait for a minute.
        assert attempts == [BLUETOOTH, USB, BLUETOOTH, USB, BLUETOOTH]
        dac.refused.clear()
        entry.runtime_data.reconnect()
        await wait_until(lambda: entry.runtime_data.last_update_success)


async def test_a_dac_that_is_not_on_usb_costs_no_attempt(
    hass: HomeAssistant, dac: Dac
) -> None:
    """And it is used as soon as it appears, although Bluetooth still waits."""
    entry = await start(hass, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    dac.unplug()
    with patch.object(persistent, "BACKOFF", (0.01, 60)):
        dac.lose(BLUETOOTH)
        await wait_until(
            lambda: monitor._failures[transport.bluetooth_target(ADDRESS)] == 1
        )
        await asyncio.sleep(0.05)
        assert monitor._failures[transport.Target(USB, FINGERPRINT)] == 0
        assert dac.kinds == [BLUETOOTH]
        dac.plugged = True
        await taken_over(entry, dac, USB)


async def test_both_with_a_bad_contact_do_not_replace_each_other_all_the_time(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac)
    with patch.object(persistent, "BACKOFF", (0.05, 60)):
        for _ in range(60):
            if entry.runtime_data.last_update_success:
                dac.session.invalidate("disconnected")
            await asyncio.sleep(0.005)
        # Two for each connection: at once, and after its first waiting time.
        assert len(dac.sessions) <= 5
        entry.runtime_data.reconnect()
        await wait_until(lambda: entry.runtime_data.last_update_success)


@pytest.mark.parametrize("lasts", [False, True])
async def test_usb_cannot_be_opened_directly_after_it_appears(
    hass: HomeAssistant, dac: Dac, lasts: bool
) -> None:
    """Recorded: the system refuses it for 0.1 s. Only a longer refusal is a problem."""
    entry = await start(hass, dac)
    runtime = entry.runtime_data
    usb = runtime.monitor.targets[0]
    failures: list[str] = []
    with (
        patch.object(persistent, "USB_READY_TIME", 0.1 if lasts else 60),
        patch.object(
            runtime, "note_failure", lambda error: failures.append(error.reason)
        ),
    ):
        dac.refused = {USB: "usb_no_access", BLUETOOTH: "no_connectable_device"}
        dac.unplug()
        await wait_until(lambda: not dac.open)
        dac.plug += 1
        dac.plugged = True
        if lasts:
            await wait_until(lambda: "usb_no_access" in failures)
            assert runtime.monitor._failures[usb] > 0
        else:
            attempts = dac.attempts
            await wait_until(lambda: dac.attempts > attempts + 5)
            assert "usb_no_access" not in failures
        # Bluetooth stays away, as it would otherwise take over.
        del dac.refused[USB]
        await taken_over(entry, dac, USB)


async def test_the_setup_tries_both(hass: HomeAssistant, dac: Dac) -> None:
    dac.refused[USB] = "usb_no_access"
    entry = add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert dac.kinds == [BLUETOOTH]
    # Bluetooth was the first one that worked.
    assert entry.runtime_data.switches == 0


async def test_the_setup_fails_if_both_do(hass: HomeAssistant, dac: Dac) -> None:
    dac.refused = {USB: "usb_no_access", BLUETOOTH: "no_connectable_device"}
    entry = add_entry(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "no_connectable_device" in str(entry.reason)
    dac.refused.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)


# Rule 2 and 3: nothing twice, and nothing before a status.

LOST_CHANGES: dict[str, tuple[int, Callable[[Any], Awaitable[None]], object]] = {
    "volume": (CMD_VOLUME, lambda runtime: runtime.async_set_volume(-52), 104),
    "mute": (CMD_MUTE, lambda runtime: runtime.async_set_mute(1), 1),
    "power": (CMD_POWER, lambda runtime: runtime.async_set_power(0), 0),
    "input": (CMD_INPUT, lambda runtime: runtime.async_set_route(CMD_INPUT, 1), 1),
}


@KINDS
@pytest.mark.parametrize("change", LOST_CHANGES)
@pytest.mark.parametrize("fault", ["unsent", "dropped", "lost", "silent"])
async def test_a_lost_change_is_not_sent_again(
    hass: HomeAssistant, dac: Dac, kind: str, change: str, fault: str
) -> None:
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    command, request, value = LOST_CHANGES[change]
    field = CONTROL_ARGUMENTS[command][0]
    before = dac.raw[field]
    dac.faults[command] = fault
    # A change that waits, and one that only has the newest value.
    first = asyncio.ensure_future(request(runtime))
    await asyncio.sleep(0)
    later = [
        asyncio.ensure_future(runtime.async_set_setting(CMD_DISPLAY_BRIGHTNESS, 2)),
        asyncio.ensure_future(runtime.async_set_volume(-53)),
    ]
    results = await asyncio.gather(first, *later, return_exceptions=True)
    # The volume request may replace the first one, which then ends without an error.
    assert all(isinstance(item, HomeAssistantError) for item in results[1:])
    if fault == "silent":
        # The device still accepts the same connection.
        await wait_until(lambda: runtime.last_update_success)
    else:
        await taken_over(entry, dac, OTHER[kind])
    await asyncio.sleep(0.05)
    sent = [item for item in dac.changes if item[1] == command]
    assert len(sent) == (fault != "unsent")
    assert len(dac.changes) == len(sent)
    # The entities show what the device really did.
    if sent and fault == "lost":
        assert dac.raw[field] == value
    else:
        assert dac.raw[field] == before
    assert runtime.data.raw[field] == dac.raw[field]
    if change == "power" and fault in ("dropped", "silent"):
        # It could still take effect, so nothing else is possible for a while.
        assert hass.data[coordinator._PENDING].pop(ADDRESS)


@KINDS
@pytest.mark.parametrize("fault", ["lost", "dropped"])
async def test_a_borrowed_button_is_put_back_on_the_other_connection(
    hass: HomeAssistant, dac: Dac, kind: str, fault: str
) -> None:
    """The only thing that may be sent again, and only if a new status asks for it."""
    dac.raw["remote_a_key_function"] = original = 0
    entry = await start(hass, dac, kind, media_button="button_a")
    dac.held = CMD_BUTTON_A
    press = asyncio.ensure_future(entry.runtime_data.media.async_press(KEY_NEXT_TRACK))
    await reached(dac.entered)
    borrowed = dac.raw["remote_a_key_function"]
    assert borrowed != original
    dac.faults[CMD_BUTTON_A_FUNCTION] = fault
    dac.release.set()
    await asyncio.gather(press, return_exceptions=True)
    await taken_over(entry, dac, OTHER[kind])
    await wait_until(lambda: not entry.runtime_data.media.holds)
    await asyncio.sleep(0.05)
    assert dac.raw["remote_a_key_function"] == original
    back = {"remote_a_key_function": original}
    sent = [
        (kind, CMD_BUTTON_A_FUNCTION, {"remote_a_key_function": borrowed}),
        (kind, CMD_BUTTON_A, {}),
        (kind, CMD_BUTTON_A_FUNCTION, back),
    ]
    if fault == "dropped":
        sent.append((OTHER[kind], CMD_BUTTON_A_FUNCTION, back))
    assert dac.changes == sent


@KINDS
async def test_a_change_lost_after_its_reply(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    """The device has confirmed it, but the status that has to match is missing."""
    entry = await start(hass, dac, kind)
    dac.held = CMD_INPUT
    request = asyncio.ensure_future(entry.runtime_data.async_set_route(CMD_INPUT, 1))
    await reached(dac.entered)
    dac.faults[CMD_STATUS] = "lost"
    dac.release.set()
    await failed(request)
    await taken_over(entry, dac, OTHER[kind])
    assert dac.changes == [(kind, CMD_INPUT, {"input_type": 1})]
    assert entry.runtime_data.data.raw["input_type"] == 1


@KINDS
@pytest.mark.parametrize("reached_device", [False, True])
async def test_a_lost_power_change_is_uncertain_until_a_status_shows_it(
    hass: HomeAssistant, dac: Dac, kind: str, reached_device: bool
) -> None:
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    dac.faults[CMD_POWER] = "lost" if reached_device else "dropped"
    await failed(runtime.async_set_power(0))
    await taken_over(entry, dac, OTHER[kind])
    if not reached_device:
        assert runtime.control_state == ("confirming", None)
        assert "unavailable" in await failed(runtime.async_set_mute(1))
        assert not runtime.idle
        # The device was only slow.
        dac.raw["is_on"] = 0
        dac.session.receive(StatusEvent("is_on", 0))
    await wait_until(lambda: runtime.control_state == ("standby", None))
    assert [command for _, command, _ in dac.changes] == [CMD_POWER]


@KINDS
@pytest.mark.parametrize("polling", [True, False])
@pytest.mark.parametrize("answers", [True, False])
async def test_the_lock_after_a_lost_change_ends_in_time(
    hass: HomeAssistant, dac: Dac, kind: str, polling: bool, answers: bool
) -> None:
    """One status is read when the time is over, not only at the next poll."""
    entry = await start(hass, dac, kind)
    hass.config_entries.async_update_entry(entry, pref_disable_polling=not polling)
    runtime = entry.runtime_data
    dac.faults[CMD_POWER] = "dropped"
    with patch.object(coordinator, "CONFIRMATION_WINDOW", 0.3):
        await failed(runtime.async_set_power(0))
        await taken_over(entry, dac, OTHER[kind])
        assert runtime.control_state == ("confirming", None)
        await asyncio.sleep(0.1)
        reads = len(dac.log)
        if not answers:
            # The next connection settles it.
            dac.faults[CMD_STATUS] = "silent"
        await wait_until(lambda: runtime.control_available)
        await asyncio.sleep(0.1)
    assert len(dac.log) == reads + (1 if answers else 2)
    assert [command for _, command, _ in dac.changes] == [CMD_POWER]
    await runtime.async_set_mute(1)


async def test_the_lock_is_read_for_only_once(hass: HomeAssistant, dac: Dac) -> None:
    entry = await start(hass, dac)
    dac.faults[CMD_POWER] = "dropped"
    runtime = entry.runtime_data
    with (
        patch.object(coordinator, "CONFIRMATION_WINDOW", 0.1),
        patch.object(runtime, "confirm_pending", return_value=False),
    ):
        await failed(runtime.async_set_power(0))
        await taken_over(entry, dac, BLUETOOTH)
        await asyncio.sleep(0.3)
    # The first one of the new connection, and one after the time.
    assert [item[1:3] for item in dac.log[-2:]] == [(BLUETOOTH, CMD_STATUS)] * 2
    assert dac.log[-3][2] == CMD_POWER
    hass.data[coordinator._PENDING].clear()


async def test_nothing_is_read_for_the_lock_after_an_unload(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac)
    dac.faults[CMD_POWER] = "dropped"
    with patch.object(coordinator, "CONFIRMATION_WINDOW", 0.2):
        await failed(entry.runtime_data.async_set_power(0))
        await taken_over(entry, dac, BLUETOOTH)
        assert await hass.config_entries.async_unload(entry.entry_id)
        reads = len(dac.log)
        await asyncio.sleep(0.3)
        assert len(dac.log) == reads
        # The lock outlives it, and the first status of the next setup ends it.
        assert hass.data[coordinator._PENDING]
        assert await hass.config_entries.async_setup(entry.entry_id)
        await wait_until(lambda: entry.runtime_data.control_available)


@KINDS
@pytest.mark.parametrize("dac_mode", [True, False])
async def test_dac_mode_that_no_status_has_shown(
    hass: HomeAssistant, dac: Dac, kind: str, dac_mode: bool
) -> None:
    """Somebody returns to Preamp at the device before the next connection."""
    dac.raw |= {"mode": 0, "is_mute": 1, "output_type": 6}
    dac.plugged = kind == USB
    limits: dict[str, Any] = {
        f"max_volume_{output}": 0 for output in ("lo_se", "lo_bal", "hpa_se", "hpa_bal")
    }
    entry = add_entry(hass, **(limits | {"loud_changes": "muted"}))
    assert await hass.config_entries.async_setup(entry.entry_id)
    dac.plugged = True
    runtime = entry.runtime_data
    command = CMD_LINE_OUT if dac_mode else CMD_DISPLAY_BRIGHTNESS
    lose = dac.lose

    def back_to_preamp(kind: str) -> None:
        assert dac.raw["mode"] == int(dac_mode)
        dac.raw |= {"mode": 0, "is_mute": 0}
        lose(kind)

    dac.faults[command] = "lost"
    with patch.object(dac, "lose", back_to_preamp):
        await failed(runtime.async_set_setting(command, 1 if dac_mode else 2))
    await taken_over(entry, dac, OTHER[kind])
    assert (runtime.data.raw["mode"], runtime.data.raw["is_mute"]) == (0, 0)
    dac.log.clear()
    if dac_mode:
        # The next input has another level, which nobody knows.
        message = await failed(runtime.async_set_route(CMD_INPUT, 1))
        assert "mute the device first" in message
        assert dac.changes == []
    else:
        await runtime.async_set_route(CMD_INPUT, 1)
        assert dac.changes == [(OTHER[kind], CMD_INPUT, {"input_type": 1})]


@KINDS
@pytest.mark.parametrize("step", ["mute", "scene", "settling", "unmute"])
async def test_a_scene_lost_during_the_temporary_mute(
    hass: HomeAssistant, dac: Dac, kind: str, step: str
) -> None:
    """The device stays muted, and the other connection never unmutes it."""
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    if step == "mute":
        dac.faults[CMD_MUTE] = "lost"
    elif step == "scene":
        dac.faults[CMD_SCENE_1] = "lost"
    elif step == "settling":
        dac.held = CMD_SCENE_1
    request = asyncio.ensure_future(runtime.async_run_action(CMD_SCENE_1))
    if step == "settling":
        await reached(dac.entered)
        dac.faults[CMD_STATUS] = "lost"
        dac.release.set()
    elif step == "unmute":
        await wait_until(lambda: any(item[1] == CMD_SCENE_1 for item in dac.changes))
        dac.faults[CMD_MUTE] = "dropped"
    assert "muted" in await failed(request)
    await taken_over(entry, dac, OTHER[kind])
    await asyncio.sleep(0.05)
    expected = [
        (CMD_MUTE, {"is_mute": 1}),
        (CMD_SCENE_1, {}),
        (CMD_MUTE, {"is_mute": 0}),
    ][: {"mute": 1, "unmute": 3}.get(step, 2)]
    assert dac.changes == [(kind, *item) for item in expected]
    assert dac.raw["is_mute"] == runtime.data.raw["is_mute"] == 1


async def test_the_first_status_waits_for_a_change_that_was_lost(
    hass: HomeAssistant, dac: Dac
) -> None:
    """The device applies a scene some time after it was sent, without a report."""
    entry = await start(hass, dac)
    dac.faults[CMD_SCENE_1] = "dropped"
    loop = asyncio.get_running_loop()
    with patch.object(persistent, "SCENE_SETTLE", 0.3):
        await failed(entry.runtime_data.async_run_action(CMD_SCENE_1))
        lost = loop.time()
        loop.call_later(0.2, dac.raw.update, {"volume": 60})
        await taken_over(entry, dac, BLUETOOTH)
    assert loop.time() - lost > 0.25
    assert entry.runtime_data.data.raw["volume"] == 60


@KINDS
@pytest.mark.parametrize("way", ["reconnect", "reload"])
async def test_the_same_connection_also_waits_for_a_lost_change(
    hass: HomeAssistant, dac: Dac, kind: str, way: str
) -> None:
    """Otherwise unmuting would rely on the level from before the change."""
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    loop = asyncio.get_running_loop()
    dac.refused = {OTHER[kind]: "backend_failure"}
    dac.held = CMD_SCENE_1
    with (
        patch.object(persistent, "SCENE_SETTLE", 0.4),
        patch.object(persistent, "BACKOFF", (60,)),
    ):
        request = hass.async_create_task(runtime.async_run_action(CMD_SCENE_1))
        await dac.entered.wait()
        # The device takes the scene, but applies it later and without a report.
        dac.faults[CMD_SCENE_1] = "dropped"
        dac.held = None
        started = loop.time()
        loop.call_later(0.25, dac.raw.update, {"volume": 60})
        if way == "reload":
            assert await hass.config_entries.async_reload(entry.entry_id)
        else:
            runtime.reconnect()
        dac.release.set()
        assert "muted" in await failed(request)
        await taken_over(entry, dac, kind)
    assert loop.time() - started > 0.35
    runtime = entry.runtime_data
    assert runtime.data.raw["volume"] == 60
    assert runtime.data.raw["is_mute"] == 1


@KINDS
@pytest.mark.parametrize("lost_at", [334, 326])
async def test_a_peq_edit_that_is_lost(
    hass: HomeAssistant,
    dac: Dac,
    simulation: Simulation,
    kind: str,
    lost_at: int,
) -> None:
    """Over the real Bluetooth connection, whose device then appears on USB."""
    if kind == USB:
        entry = await start(hass, dac)
        runtime = entry.runtime_data
        sensor = entity_ids(hass, entry)["peq_boost"]
        assert hass.states.is_state(sensor, "unavailable")
        # Home Assistant skips an entity that is unavailable.
        await set_filter(hass, sensor, gain=-3)
        assert not dac.changes
        return
    device = EditDevice()
    device.peq["peq_index"] = 5
    simulation.configure = device.configure
    advertise(hass)
    dac.plugged = False
    with (
        patch.dict(transport._SESSIONS, {BLUETOOTH: transport.PersistentSession}),
        patch.object(transport, "PEQ_ATTEMPTS", 3),
        patch.object(transport, "RESPONSE_TIMEOUT", 0.5),
    ):
        entry = add_entry(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        runtime = entry.runtime_data
        await wait_until(lambda: runtime.peq.shown is not None)
        await hass.async_block_till_done()
        sensor = entity_ids(hass, entry)["peq_boost"]
        dac.plugged = True
        dac.raw.update(device.settings)
        device.lost_at = lost_at
        # The filters are read before the change then.
        runtime.peq.stale = True
        with pytest.raises(HomeAssistantError):
            await set_filter(hass, sensor, gain=-3)
        await taken_over(entry, dac, USB)
        await asyncio.sleep(0.05)
        assert [command for command, _ in device.edits] == [326] * (lost_at == 326)
        assert not dac.changes
        # The filters of the other connection are not shown as present.
        assert hass.states.is_state(sensor, "unavailable")
        assert runtime.peq.shown is None or runtime.peq.stale
        assert len(simulation.clients) == 1
        simulation.clients[0].assert_released(disconnected_early=True)
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("command", [CMD_DISPLAY_BRIGHTNESS, CMD_MUTE])
async def test_a_request_that_still_waits_is_dropped_at_the_switch(
    hass: HomeAssistant, dac: Dac, command: int
) -> None:
    """Even mute, which otherwise relies on nothing, and whatever held it back."""
    entry = await start(hass, dac)
    runtime = entry.runtime_data
    if command == CMD_MUTE:
        # Waits only for a change that runs, here one that does not end by itself.
        runtime._intent = runtime._new_intent(CMD_INPUT, 1)
        waiting = asyncio.ensure_future(runtime.async_set_mute(1))
    else:
        runtime.media.holds = True
        waiting = asyncio.ensure_future(runtime.async_set_setting(command, 2))
    await settle()
    assert len(runtime._waiting) == 1
    dac.lose(USB)
    await taken_over(entry, dac, BLUETOOTH)
    # At once, and not only when whatever held it back has ended.
    async with asyncio.timeout(1):
        assert await failed(waiting)
    runtime._intent = None
    runtime.media.holds = False
    runtime.wake_waiting()
    await settle()
    assert not dac.changes


@KINDS
async def test_volume_steps_that_are_not_sent_yet_are_dropped(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    # Longer than the switch, so that the steps would otherwise be sent after it.
    with patch.object(coordinator, "VOLUME_COALESCE", 0.3):
        steps = [
            asyncio.ensure_future(runtime.async_set_volume(value))
            for value in (-51, -52, -53)
        ]
        await settle()
        dac.lose(kind)
        await taken_over(entry, dac, OTHER[kind])
        await asyncio.gather(*steps, return_exceptions=True)
        assert isinstance(steps[-1].exception(), HomeAssistantError)
    await asyncio.sleep(0.05)
    assert not dac.changes


# aptX restarts Bluetooth, but not the connection over USB.


async def test_aptx_over_usb_keeps_the_connection(
    hass: HomeAssistant, dac: Dac
) -> None:
    dac.raw["aptx_enable"] = 1
    entry = await start(hass, dac)
    runtime = entry.runtime_data
    await runtime.async_set_setting(CMD_APTX, 0)
    # Confirmed by a status on the same connection, so nothing is left open.
    assert runtime.data.raw["aptx_enable"] == 0
    assert runtime.control_available
    assert not hass.data[coordinator._PENDING]
    assert dac.changes == [(USB, CMD_APTX, {"aptx_enable": 0})]
    assert dac.kinds == [USB]
    monitor = runtime.monitor
    assert set(monitor._failures.values()) == {0}
    await runtime.async_set_volume(-48)
    assert dac.kinds == [USB]


@pytest.mark.parametrize("fault", [None, "lost", "dropped"])
async def test_bluetooth_gets_time_to_come_back_after_aptx(
    hass: HomeAssistant, dac: Dac, fault: str | None
) -> None:
    dac.raw["aptx_enable"] = 1
    entry = await start(hass, dac)
    runtime = entry.runtime_data
    monitor = runtime.monitor
    bluetooth = monitor.targets[1]
    with patch.object(persistent, "BLUETOOTH_RESTART_DELAY", 0.3):
        if fault is None:
            await runtime.async_set_setting(CMD_APTX, 0)
            dac.lose(USB)
        else:
            dac.faults[CMD_APTX] = fault
            with patch.object(coordinator, "CONFIRMATION_WINDOW", 0.6):
                assert await failed(runtime.async_set_setting(CMD_APTX, 0))
        await asyncio.sleep(0.15)
        assert dac.kinds == [USB]
        await taken_over(entry, dac, BLUETOOTH)
    assert dac.kinds == [USB, BLUETOOTH]
    assert monitor._failures[bluetooth] == 0
    assert dac.changes == [(USB, CMD_APTX, {"aptx_enable": 0})]
    if fault == "dropped":
        # The old value keeps control closed for a while, as for power.
        assert not runtime.control_available
        await wait_until(lambda: runtime.control_available)
    assert runtime.control_available
    assert runtime.data.raw["aptx_enable"] == int(fault == "dropped")


async def lose_bluetooth(entry: ConfigEntry, dac: Dac) -> None:
    """Refuse Bluetooth once, let it work, and lose it once more, as recorded."""
    dac.refused[BLUETOOTH] = "no_connectable_device"
    looks = dac.attempts
    await wait_until(lambda: dac.attempts > looks)
    dac.refused.clear()
    await taken_over(entry, dac, BLUETOOTH)
    dac.session.invalidate("disconnected")
    await wait_until(lambda: not dac.open)
    await taken_over(entry, dac, BLUETOOTH)


@KINDS
@pytest.mark.parametrize("settled", [False, True])
async def test_bluetooth_that_fails_after_aptx_is_expected(
    hass: HomeAssistant, dac: Dac, kind: str, settled: bool
) -> None:
    """Recorded: it was back after 36 s, and was lost once more after 45 s."""
    dac.raw["aptx_enable"] = 1
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    monitor = runtime.monitor
    bluetooth = monitor.targets[1]
    failures: list[str] = []
    with (
        patch.object(persistent, "BLUETOOTH_RESTART_DELAY", 0.05),
        patch.object(persistent, "BLUETOOTH_UNSTABLE", 0 if settled else 60),
        patch.object(
            runtime, "note_failure", lambda error: failures.append(error.reason)
        ),
    ):
        await runtime.async_set_setting(CMD_APTX, 0)
        dac.plugged = False
        if kind == USB:
            dac.lose(USB)
        await lose_bluetooth(entry, dac)
    assert runtime.data.raw["aptx_enable"] == 0
    assert (monitor._failures[bluetooth] > 0) == settled
    assert ("no_connectable_device" in failures) == settled


async def test_aptx_that_was_not_sent_does_not_hold_bluetooth_back(
    hass: HomeAssistant, dac: Dac
) -> None:
    dac.raw["aptx_enable"] = 1
    entry = await start(hass, dac)
    dac.faults[CMD_APTX] = "unsent"
    assert await failed(entry.runtime_data.async_set_setting(CMD_APTX, 0))
    await taken_over(entry, dac, BLUETOOTH)
    assert dac.changes == []
    assert entry.runtime_data.data.raw["aptx_enable"] == 1


async def test_aptx_with_usb_as_the_only_connection(
    hass: HomeAssistant, dac: Dac
) -> None:
    dac.raw["aptx_enable"] = 1
    entry = add_entry(hass, connection=USB)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await entry.runtime_data.async_set_setting(CMD_APTX, 0)
    dac.session.invalidate("disconnected")
    await wait_until(lambda: len(dac.sessions) == 2)
    await taken_over(entry, dac, USB)
    assert dac.changes == [(USB, CMD_APTX, {"aptx_enable": 0})]


# A new volume ends the mute, and the device then plays at the old one for 0.1 s.


@KINDS
@pytest.mark.parametrize(
    "muted", ["status", "event", "by us", "with the volume", "later"]
)
async def test_no_volume_is_written_while_the_device_is_muted(
    hass: HomeAssistant, dac: Dac, kind: str, muted: str
) -> None:
    """The old volume can be far louder than the new one."""
    dac.raw |= {"volume": 60, "is_mute": int(muted == "status")}
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    requests: list[Awaitable[None]] = []

    def mute_at_the_device() -> None:
        dac.raw["is_mute"] = 1
        dac.session.receive(StatusEvent("is_mute", 1))

    if muted == "event":
        # The status that is known is still a fresh one without the mute.
        mute_at_the_device()
    elif muted == "by us":
        await runtime.async_set_mute(1)
    elif muted == "with the volume":
        requests.append(asyncio.ensure_future(runtime.async_set_mute(1)))
    requests.append(asyncio.ensure_future(runtime.async_set_volume(-90)))
    if muted == "later":
        await settle()
        mute_at_the_device()
    results = await asyncio.gather(*requests, return_exceptions=True)
    assert isinstance(results[-1], HomeAssistantError)
    await asyncio.sleep(0.05)
    assert CMD_VOLUME not in [command for _, command, _ in dac.changes]
    assert (dac.raw["is_mute"], dac.raw["volume"]) == (1, 60)


# A loss during the switch, and the end of the entry at every moment.


async def test_the_next_connection_is_lost_too(hass: HomeAssistant, dac: Dac) -> None:
    entry = await start(hass, dac)
    dac.held = CMD_STATUS
    dac.session.invalidate("disconnected")
    # Before its first status.
    await reached(dac.entered)
    assert dac.kinds == [USB, BLUETOOTH]
    assert "unavailable" in await failed(entry.runtime_data.async_set_mute(1))
    dac.session.invalidate("disconnected")
    dac.release.set()
    await taken_over(entry, dac, USB)
    assert dac.kinds == [USB, BLUETOOTH, USB]
    # Bluetooth never worked, so nothing took over.
    assert entry.runtime_data.switches == 0
    assert not dac.changes


@pytest.mark.parametrize("moment", ["closing", "connecting", "reading", "waiting"])
async def test_the_entry_ends_during_the_switch(
    hass: HomeAssistant, dac: Dac, moment: str
) -> None:
    entry = await start(hass, dac)
    if moment == "connecting":
        dac.held = BLUETOOTH
    elif moment == "reading":
        dac.held = CMD_STATUS
    elif moment == "waiting":
        dac.refused[BLUETOOTH] = "no_connectable_device"
    dac.lose(USB)
    if moment in ("connecting", "reading"):
        await reached(dac.entered)
    elif moment == "waiting":
        await wait_until(lambda: entry.runtime_data.monitor._retry_waiting)
    assert await hass.config_entries.async_unload(entry.entry_id)
    opened = len(dac.sessions)
    assert not dac.open
    dac.release.set()
    await asyncio.sleep(0.05)
    assert len(dac.sessions) == opened


@KINDS
async def test_the_entry_ends_during_a_change(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    dac.held = CMD_INPUT
    request = asyncio.ensure_future(entry.runtime_data.async_set_route(CMD_INPUT, 1))
    await reached(dac.entered)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "stopping" in await failed(request)
    assert dac.kinds == [kind]
    assert len(dac.changes) == 1


# Rule 5: back to the preferred connection.


@pytest.fixture
def quick_return() -> Any:
    with patch.object(persistent, "RETURN_AFTER", 0.05):
        yield


async def test_the_return_to_usb(
    hass: HomeAssistant, dac: Dac, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(persistent, "RETURN_AFTER", 0.4)
    entry = await start(hass, dac)
    dac.unplug()
    await taken_over(entry, dac, BLUETOOTH)
    await asyncio.sleep(0.1)
    assert dac.kinds == [USB, BLUETOOTH]
    dac.plugged = True
    loop = asyncio.get_running_loop()
    there = loop.time()
    await taken_over(entry, dac, USB)
    assert loop.time() - there >= 0.4
    assert dac.kinds == [USB, BLUETOOTH, USB]
    assert entry.runtime_data.switches == 2


@pytest.mark.usefixtures("quick_return")
@pytest.mark.parametrize("seen", [False, True])
async def test_a_cable_with_a_bad_contact(
    hass: HomeAssistant, dac: Dac, seen: bool
) -> None:
    """Also if it is only gone between two looks, but then has a new number.

    A break between two looks that changes nothing cannot be noticed.
    """
    entry = await start(hass, dac, BLUETOOTH)
    for _ in range(15):
        dac.plug += 1
        dac.plugged = not seen
        await asyncio.sleep(0.015)
        dac.plugged = True
        await asyncio.sleep(0.015)
    assert dac.kinds == [BLUETOOTH]
    await taken_over(entry, dac, USB)


@pytest.mark.usefixtures("quick_return")
@pytest.mark.parametrize("reason", ["running", "waiting", "uncertain", "contradicted"])
async def test_no_return_while_something_is_open(
    hass: HomeAssistant, dac: Dac, reason: str
) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    runtime = entry.runtime_data
    request: asyncio.Future[None] | None = None
    ended: Callable[[], None]
    if reason == "running":
        dac.held = CMD_INPUT
        request = asyncio.ensure_future(runtime.async_set_route(CMD_INPUT, 1))
        await reached(dac.entered)
        ended = dac.release.set
    elif reason == "waiting":
        runtime.media.holds = True

        def ended() -> None:
            runtime.media.holds = False
            runtime.wake_waiting()

        request = asyncio.ensure_future(
            runtime.async_set_setting(CMD_DISPLAY_BRIGHTNESS, 2)
        )
    elif reason == "uncertain":
        pending = hass.data.setdefault(coordinator._PENDING, {})
        pending[ADDRESS] = (runtime.data, CMD_POWER, 0, float("inf"))
        ended = pending.clear
    else:
        monitor = runtime.monitor
        monitor._control_dirty = True

        def ended() -> None:
            monitor._control_dirty = False

    await asyncio.sleep(0.15)
    assert dac.kinds == [BLUETOOTH]
    ended()
    if request is not None:
        await request
    await taken_over(entry, dac, USB)
    assert len(dac.changes) == (request is not None)


@pytest.mark.usefixtures("quick_return")
async def test_a_failed_return_waits_longer_each_time(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    loop = asyncio.get_running_loop()
    dac.refused[USB] = "usb_no_access"
    waits = []
    for number in range(1, 6):
        before = monitor._return_at
        await wait_until(lambda: monitor._return_at != before)  # noqa: B023
        waits.append(round(monitor._return_at - loop.time()))
        # Bluetooth is back at once.
        await wait_until(lambda: len(dac.sessions) == number + 1)  # noqa: B023
        await taken_over(entry, dac, BLUETOOTH)
        await asyncio.sleep(0.1)
        assert len(dac.sessions) == number + 1
        monitor._return_at = 0.0
    assert waits == [300, 600, 1200, 2400, 3600]
    assert dac.kinds == [BLUETOOTH] * 6
    # A return that lasts ends this.
    dac.refused.clear()
    monitor._not_before = dict.fromkeys(monitor._not_before, 0.0)
    await taken_over(entry, dac, USB)
    assert monitor._returning
    with patch.object(persistent, "STABLE_SECONDS", 0):
        entry.runtime_data.monitor.request_refresh()
        await wait_until(lambda: not monitor._returning)
    assert monitor._return_wait == 300


@pytest.mark.usefixtures("quick_return")
async def test_a_return_that_is_lost_soon_has_failed(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    await taken_over(entry, dac, USB)
    dac.session.invalidate("disconnected")
    await taken_over(entry, dac, BLUETOOTH)
    await asyncio.sleep(0.15)
    assert dac.kinds == [BLUETOOTH, USB, BLUETOOTH]


@pytest.mark.usefixtures("quick_return")
async def test_another_dac_on_usb_is_tried_only_once(
    hass: HomeAssistant, dac: Dac
) -> None:
    """Until something else is connected, because only opening it shows which it is."""
    entry = await start(hass, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    dac.refused[USB] = "identity_mismatch"
    await wait_until(lambda: len(dac.sessions) == 2)
    await taken_over(entry, dac, BLUETOOTH)
    # Neither time nor the loss of Bluetooth is a reason to try it again.
    monitor._return_at = 0.0
    monitor._not_before = dict.fromkeys(monitor._not_before, 0.0)
    attempts = monitor._failures[monitor.targets[0]]
    await asyncio.sleep(0.15)
    assert dac.kinds == [BLUETOOTH] * 2
    dac.session.invalidate("disconnected")
    await wait_until(lambda: len(dac.sessions) == 3)
    await taken_over(entry, dac, BLUETOOTH)
    assert monitor._failures[monitor.targets[0]] == attempts
    # The right one is found as usual.
    dac.refused.clear()
    dac.plug += 1
    await taken_over(entry, dac, USB)


@pytest.mark.usefixtures("quick_return")
async def test_the_right_dac_is_tried_after_another_one_was_removed(
    hass: HomeAssistant, dac: Dac
) -> None:
    """The computer gives it the same name and number as the other one."""
    entry = await start(hass, dac, BLUETOOTH)
    dac.refused[USB] = "identity_mismatch"
    await wait_until(lambda: len(dac.sessions) == 2)
    await taken_over(entry, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    monitor._return_at = 0.0
    monitor._not_before = dict.fromkeys(monitor._not_before, 0.0)
    dac.plugged = False
    looks = dac.looks
    await wait_until(lambda: dac.looks > looks + 1)
    dac.refused.clear()
    dac.plugged = True
    await taken_over(entry, dac, USB)


# Looking for USB can fail too, which is never a reason to give up Bluetooth.


@pytest.mark.usefixtures("quick_return")
@pytest.mark.parametrize("moment", ["start", "healthy", "waiting"])
async def test_an_error_while_looking_for_usb(
    hass: HomeAssistant, dac: Dac, caplog: pytest.LogCaptureFixture, moment: str
) -> None:
    caplog.set_level("DEBUG", "custom_components.topping_control")
    if moment == "start":
        dac.look_error = RuntimeError("private")
        entry = add_entry(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    else:
        entry = await start(hass, dac, BLUETOOTH)
        dac.look_error = RuntimeError("private")
        if moment == "waiting":
            dac.session.invalidate("disconnected")
    await wait_until(lambda: dac.look_error is None)
    # It only means that USB was not seen, so everything goes on as usual.
    await taken_over(entry, dac, USB)
    assert dac.kinds == [BLUETOOTH, USB]
    assert "RuntimeError" in caplog.text
    assert "private" not in caplog.text


async def test_a_look_for_usb_that_never_ends(hass: HomeAssistant, dac: Dac) -> None:
    with patch.object(persistent, "PRESENCE_TIMEOUT", 0.02, create=True):
        dac.look_hangs = True
        entry = add_entry(hass)
        async with asyncio.timeout(1):
            assert await hass.config_entries.async_setup(entry.entry_id)
        await asyncio.sleep(0.1)
        dac.session.invalidate("disconnected")
        await wait_until(lambda: len(dac.sessions) == 2)
        await taken_over(entry, dac, BLUETOOTH)
        # Each of them can occupy a thread, so there is never a second one.
        assert dac.looks == 1
        look = entry.runtime_data.monitor._look
        async with asyncio.timeout(1):
            assert await hass.config_entries.async_unload(entry.entry_id)
        await settle()
        assert look is not None and look.cancelled()
    assert dac.kinds == [BLUETOOTH] * 2


async def test_a_look_for_usb_that_is_cancelled(hass: HomeAssistant, dac: Dac) -> None:
    """By something else than the end of the entry."""
    entry = await start(hass, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    dac.look_hangs = True
    await wait_until(lambda: monitor._look is not None and not monitor._look.done())
    dac.look_hangs = False
    assert monitor._look is not None
    monitor._look.cancel()
    await settle()
    dac.session.invalidate("disconnected")
    await wait_until(lambda: len(dac.sessions) == 2)
    await wait_until(lambda: entry.runtime_data.last_update_success)


async def test_usb_is_found_after_a_look_that_took_too_long(
    hass: HomeAssistant, dac: Dac
) -> None:
    looked = asyncio.Event()

    async def slow(_: HomeAssistant) -> list[int]:
        await looked.wait()
        return []

    with (
        patch.object(persistent, "PRESENCE_TIMEOUT", 0.02, create=True),
        patch.object(persistent, "RETURN_AFTER", 0.05),
    ):
        with patch.object(usb_link, "async_devices", slow):
            entry = add_entry(hass)
            async with asyncio.timeout(1):
                assert await hass.config_entries.async_setup(entry.entry_id)
        looked.set()
        await taken_over(entry, dac, USB)
    assert dac.kinds == [BLUETOOTH, USB]


@pytest.mark.usefixtures("quick_return")
async def test_no_return_before_usb_may_be_tried_again(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    monitor = entry.runtime_data.monitor
    usb = monitor.targets[0]
    monitor._not_before[usb] = float("inf")
    await asyncio.sleep(0.15)
    assert dac.kinds == [BLUETOOTH]
    monitor._not_before[usb] = 0.0
    await taken_over(entry, dac, USB)


async def test_the_reconnect_button_keeps_the_connection(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    entry.runtime_data.reconnect()
    await wait_until(lambda: len(dac.sessions) == 2)
    await taken_over(entry, dac, BLUETOOTH)
    assert dac.kinds == [BLUETOOTH] * 2


# Rule 6, 7 and 10: which connections an entry has.


@KINDS
async def test_only_one_connection(hass: HomeAssistant, dac: Dac, kind: str) -> None:
    entry = add_entry(hass, connection=kind)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert [target.kind for target in entry.runtime_data.targets] == [kind]
    dac.session.invalidate("disconnected")
    await wait_until(lambda: len(dac.sessions) == 2)
    assert dac.kinds == [kind] * 2


async def test_an_entry_of_before_does_not_look_at_usb(
    hass: HomeAssistant, dac: Dac
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        data={CONF_ADDRESS: ADDRESS},
        options={CONF_CONNECTION_MODE: CONNECTION_PERSISTENT},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    dac.session.invalidate("disconnected")
    await wait_until(lambda: len(dac.sessions) == 2)
    await wait_until(lambda: entry.runtime_data.last_update_success)
    assert dac.kinds == [BLUETOOTH] * 2
    assert dac.looks == 0
    assert entry.runtime_data.switches == 0
    assert all(
        entity.startswith(("sensor.", "binary_sensor.", "button."))
        for entity in entity_ids(hass, entry).values()
        if hass.states.get(entity) is not None
        and not hass.states.is_state(entity, "unavailable")
    )


async def test_without_a_choice_bluetooth_stays_the_only_connection(
    hass: HomeAssistant, dac: Dac
) -> None:
    """Data with both, but the options of an earlier version."""
    entry = add_entry(hass)
    options = {k: v for k, v in entry.options.items() if k != CONF_CONNECTION}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert dac.kinds == [BLUETOOTH]
    assert [target.kind for target in entry.runtime_data.targets] == [BLUETOOTH]
    assert dac.looks == 0


@pytest.mark.parametrize("choice", [CONNECTION_AUTO, None])
async def test_fresh_connections_use_bluetooth_only(
    hass: HomeAssistant, dac: Dac, choice: str | None
) -> None:
    entry = add_entry(hass, connection_mode=CONNECTION_FRESH)
    if choice is None:
        options = {k: v for k, v in entry.options.items() if k != CONF_CONNECTION}
        hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert not entry.runtime_data.persistent
    await entry.runtime_data.async_set_mute(1)
    assert set(dac.kinds) == {BLUETOOTH}
    assert dac.looks == 0


async def test_usb_is_always_persistent(hass: HomeAssistant, dac: Dac) -> None:
    """Without an address there is no identifier for Bluetooth either."""
    entry = add_entry(
        hass, {CONF_USB: FINGERPRINT}, unique_id=f"usb:{FINGERPRINT}", connection=USB
    )
    hass.config_entries.async_update_entry(entry, options={})
    dac.plugged = False
    assert not await hass.config_entries.async_setup(entry.entry_id)
    dac.plugged = True
    assert await hass.config_entries.async_reload(entry.entry_id)
    runtime = entry.runtime_data
    assert runtime.persistent and runtime.address is None
    registry = device_registry.async_get(hass)
    identifier = (DOMAIN, f"usb:{FINGERPRINT}")
    device = registry.async_get_device_by_identifier(identifier, entry.entry_id)
    assert device is not None
    assert not device.connections
    # Adding Bluetooth keeps the identity.
    entities = entity_ids(hass, entry)
    hass.config_entries.async_update_entry(entry, data=BOTH)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entity_ids(hass, entry) == entities
    changed = registry.async_get_device_by_identifier(identifier, entry.entry_id)
    assert changed is not None and changed.id == device.id
    assert {kind for kind, _ in changed.connections} == {"bluetooth"}


async def test_a_long_time_without_usb_is_no_failure(
    hass: HomeAssistant, dac: Dac
) -> None:
    """The cable was out for hours, and is noticed at once when it comes back."""
    entry = add_entry(hass, connection=USB)
    assert await hass.config_entries.async_setup(entry.entry_id)
    with patch.object(persistent, "BACKOFF", (0.01, 60)):
        dac.unplug()
        await asyncio.sleep(0.1)
        dac.plugged = True
        await wait_until(lambda: len(dac.sessions) == 2)


@pytest.mark.parametrize(
    ("data", "unique_id", "options", "key"),
    [
        ({}, ADDRESS, {}, "missing_address"),
        ({CONF_ADDRESS: ""}, ADDRESS, {}, "missing_address"),
        ({CONF_USB: "short"}, "usb:short", {}, "missing_address"),
        ({**BOTH, CONF_USB: "short"}, ADDRESS, {}, "inconsistent_identity"),
        ({**BOTH, CONF_ADDRESS: 1}, f"usb:{FINGERPRINT}", {}, "inconsistent_identity"),
        (BOTH, "AA:BB:CC:DD:EE:02", {}, "inconsistent_identity"),
        ({CONF_ADDRESS: ADDRESS}, f"usb:{FINGERPRINT}", {}, "inconsistent_identity"),
        ({CONF_USB: FINGERPRINT}, ADDRESS, {}, "inconsistent_identity"),
        ({CONF_ADDRESS: ADDRESS}, ADDRESS, {CONF_CONNECTION: USB}, "missing_address"),
        (BOTH, ADDRESS, {CONF_CONNECTION: "cable"}, "missing_address"),
    ],
)
async def test_an_inconsistent_entry_is_refused(
    hass: HomeAssistant,
    dac: Dac,
    data: dict[str, object],
    unique_id: str,
    options: dict[str, object],
    key: str,
) -> None:
    entry = add_entry(hass, data, unique_id=unique_id, **options)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.error_reason_translation_key == key
    assert not dac.sessions and not dac.looks


def test_usb_is_preferred(hass: HomeAssistant) -> None:
    targets = connection.entry_targets(add_entry(hass))
    assert [target.kind for target in targets] == [USB, BLUETOOTH]
    assert connection.PREFERENCE == (USB, BLUETOOTH)


# Rule 8 and 9: what the present connection can do, and what never depends on it.


async def test_what_usb_cannot_do_is_unavailable(hass: HomeAssistant, dac: Dac) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    runtime = entry.runtime_data
    assert runtime.reported("simple") == 0
    runtime.peq.report("enable", 1)
    limited = replace(
        transport._SESSIONS[USB].capabilities, commands=frozenset({CMD_MUTE})
    )
    with patch.object(transport._SESSIONS[USB], "capabilities", limited):
        dac.lose(BLUETOOTH)
        await taken_over(entry, dac, USB)
        assert runtime.reported("simple") is None
        assert not runtime.peq.reported
        entities = entity_ids(hass, entry)
        assert hass.states.is_state(entities["volume_control"], "unavailable")
        assert not hass.states.is_state(entities["mute_control"], "unavailable")
        assert "unavailable" in await failed(runtime.async_set_volume(-60))
    assert not dac.changes


@KINDS
async def test_the_limits_do_not_depend_on_the_connection(
    hass: HomeAssistant, dac: Dac, kind: str
) -> None:
    entry = await start(hass, dac, kind)
    runtime = entry.runtime_data
    for _ in range(2):
        assert runtime.effective_volume_limit == -45
        assert "maximum" in await failed(runtime.async_set_volume(-44.5))
        if not runtime.switches:
            dac.lose(kind)
            await taken_over(entry, dac, OTHER[kind])
    assert runtime.switches == 1
    assert not dac.changes


# The volume that follows a slider or dial over USB. test_local_adapter.py has the same
# over Bluetooth.
#
# Measured on 29 December 2026: the device reports a new volume after 60 to 118 ms. While
# the knob is turned, it can report one volume for a change of ours and a step of the knob,
# 0.5 dB below ours. Then ours is never reported.

VOLUME = 0x7102
COMMAND = "topping_control/move_volume"


@pytest.fixture
async def device(hass: HomeAssistant, usb_ports: UsbPorts) -> UsbDac:
    device = usb_ports.add()
    device.settings |= {"volume": 180, "is_mute": 0, "step": 0}
    # As measured, but shorter.
    device.on_change = lambda *change: device.later(0.02, device.change, *change)
    return device


@pytest.fixture
async def entry(hass: HomeAssistant, device: UsbDac) -> AsyncIterator[ConfigEntry]:
    key = await fingerprint(hass)
    entry = add_entry(hass, {CONF_USB: key}, unique_id=f"usb:{key}")
    with (
        patch.multiple(
            persistent, EVENT_DEBOUNCE=0.1, MIN_REQUEST_INTERVAL=0, BACKOFF=(0.05,)
        ),
        patch.object(usb_link, "MOVE_WAIT", 0.1),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        device.written.clear()
        yield entry
        await hass.config_entries.async_unload(entry.entry_id)


def state_of(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state is not None
    return state


def states(hass: HomeAssistant, entity_id: str) -> list[tuple[str, bool]]:
    """Collect every new state from now on, and whether it is unconfirmed."""
    seen: list[tuple[str, bool]] = []

    @callback
    def note(event: Event[EventStateChangedData]) -> None:
        if (new := event.data["new_state"]) is not None:
            seen.append((new.state, new.attributes.get("pending", False)))

    async_track_state_change_event(hass, entity_id, note)
    return seen


async def is_checked(device: UsbDac) -> None:
    """Wait for the one status after the last step."""
    await wait_until(lambda: device.written[-1:] == [REQUEST])
    await asyncio.sleep(0.05)


async def test_each_step_is_confirmed_by_its_report(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    entity = entity_ids(hass, entry)["volume_control"]
    assert state_of(hass, entity).attributes["follows_drag"] is True
    seen = states(hass, entity)
    sensor = states(hass, entity_ids(hass, entry)["volume"])
    levels = [-90, -91.5, -95, -94, -94.5]
    for before, after in pairwise(levels):
        await entry.runtime_data.async_move_volume(before, after)
        assert float(state_of(hass, entity).state) == after
    # Nothing was read in between.
    assert REQUEST not in device.written
    assert device.changes == [(VOLUME, raw) for raw in (183, 190, 188, 189)]
    await is_checked(device)
    assert device.written.count(REQUEST) == 1
    # One new state for each step.
    assert seen == [(str(float(level)), False) for level in levels[1:]]
    # Also of the sensor, so an automation has to wait for the end of a drag by itself.
    assert [float(state) for state, _ in sensor] == levels[1:]


async def test_it_gets_louder_slowly(device: UsbDac, entry: ConfigEntry) -> None:
    device_volume = device.settings["volume"]
    move = entry.runtime_data.async_move_volume
    await failed(move(-90, -88.5))
    assert device.changes == []
    started = time.monotonic()
    for step in range(6):
        await move(-90 + step, -89 + step)
    # The first at once, and 5 dB after it.
    assert time.monotonic() - started >= 0.5
    await move(-84, -99)
    await move(-99, -98)
    assert device.settings["volume"] == 196 != device_volume
    # Quieter needs no wait, also directly after a step that the next louder one would
    # wait 10 s for. So the speed of the computer does not matter.
    with patch.object(coordinator, "LOUDER_PER_SECOND", 0.1):
        await move(-98, -97)
    async with asyncio.timeout(5):
        await move(-97, -99)
    assert device.settings["volume"] == 198


async def test_never_above_the_limit(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data
    limit = runtime.effective_volume_limit
    assert limit is not None
    await runtime.async_set_volume(limit - 0.5)
    device.written.clear()
    await failed(runtime.async_move_volume(limit - 0.5, limit + 0.5))
    assert device.changes == []
    await runtime.async_move_volume(limit - 0.5, limit)
    assert device.changes == [(VOLUME, int(-2 * limit))]


async def test_what_is_refused(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data
    move = runtime.async_move_volume
    # Another level than the user has seen, no level, and one that the step cannot show.
    for before, after in (
        (-91, -92),
        (-90, -99.5),
        (-90, -90.25),
        (float("nan"), -91),
        (-90, -90),
    ):
        await failed(move(before, after))
    # A second drag, for example on another tablet.
    first = asyncio.create_task(move(-90, -91))
    await asyncio.sleep(0)
    await failed(move(-90, -95))
    await first
    assert device.changes == [(VOLUME, 182)]
    # The mute stays.
    await runtime.async_set_mute(1)
    await failed(move(-91, -92))
    assert device.settings["is_mute"] == 1
    assert device.changes == [(VOLUME, 182), (0x7103, 1)]


async def test_not_during_another_change(device: UsbDac, entry: ConfigEntry) -> None:
    runtime = entry.runtime_data
    other = asyncio.create_task(runtime.async_set_volume(-92))
    await asyncio.sleep(0)
    await failed(runtime.async_move_volume(-90, -91))
    await other
    assert device.changes == [(VOLUME, 184)]


async def test_not_after_a_wait_for_a_louder_step(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """The user has let go, or somebody has turned the knob meanwhile."""
    move = entry.runtime_data.async_move_volume
    await move(-90, -89)
    waiting = asyncio.create_task(move(-89, -88))
    await asyncio.sleep(0.01)
    device.change("volume", 179)
    await failed(waiting)
    assert device.changes == [(VOLUME, 178)]


@pytest.mark.parametrize("own", [False, True])
async def test_the_knob_is_turned_during_a_step(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry, own: bool
) -> None:
    """Measured: one report for both, or one for each."""
    runtime = entry.runtime_data
    entity = entity_ids(hass, entry)["volume_control"]

    def change(field: str, value: int) -> None:
        def turned() -> None:
            device.settings[field] = value + 1
            reports = [report(VOLUME, value)] if own else []
            device.send(*reports, report(VOLUME, value + 1))

        device.later(0.02, turned)

    device.on_change = change
    assert "changed" in await failed(runtime.async_move_volume(-90, -91))
    # The state is the one of the device, and the connection stays.
    assert hass.states.is_state(entity, "-91.5")
    assert device.opened == 1 and runtime.target.kind == USB
    device.written.clear()
    await is_checked(device)
    device.on_change = device.change
    await runtime.async_move_volume(-91.5, -92)
    assert device.settings["volume"] == 184


async def test_a_step_without_a_report(device: UsbDac, entry: ConfigEntry) -> None:
    """Not measured: the knob could cancel a step. A status decides, and nothing waits."""
    runtime = entry.runtime_data
    device.on_change = lambda *_: None
    assert "changed" in await failed(runtime.async_move_volume(-90, -89.5))
    assert runtime.data.raw["volume"] == 180
    # Only the report was lost.
    device.on_change = lambda field, value: device.settings.update({field: value})
    await runtime.async_move_volume(-90, -91)
    assert runtime.data.raw["volume"] == 182
    device.on_change = device.change
    started = time.monotonic()
    await runtime.async_set_mute(1)
    assert time.monotonic() - started < 1
    assert device.settings["is_mute"] == 1 and device.opened == 1


async def test_steps_while_the_knob_keeps_turning(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """Every one is refused, but nothing is wrong with the connection."""
    runtime = entry.runtime_data
    turning = True

    def turn() -> None:
        if turning:
            volume = device.settings["volume"]
            device.settings["volume"] = 190 if volume != 190 else 191
            device.report_setting("volume")
            device.later(0.005, turn)

    turn()
    for _ in range(8):
        level = runtime.data.raw["volume"] / -2
        with suppress(HomeAssistantError):
            await runtime.async_move_volume(level, level - 1)
        await asyncio.sleep(0.03)
    turning = False
    assert device.opened == 1 and runtime.target.kind == USB
    await wait_until(lambda: runtime.data.raw["volume"] == device.settings["volume"])


async def test_a_delayed_step_is_no_reason_to_hurry(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """The time between two louder steps counts from the write."""
    runtime = entry.runtime_data
    written: list[float] = []
    change = device.on_change

    def note(*arguments: Any) -> None:
        written.append(time.monotonic())
        change(*arguments)

    device.on_change = note
    await runtime.monitor._operation.acquire()
    first = asyncio.create_task(runtime.async_move_volume(-90, -89))
    await asyncio.sleep(0.09)
    runtime.monitor._operation.release()
    await first
    await runtime.async_move_volume(-89, -88)
    assert written[1] - written[0] >= 0.095


async def test_the_periodic_status_waits_for_the_end_of_a_drag(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """With the PEQ it took 1.7 s at the device, and a step waits for 1 s at most."""
    runtime = entry.runtime_data
    assert runtime.monitor is not None
    # Most other tests never query the PEQ.
    with patch.object(transport, "PEQ_ATTEMPTS", 3):
        await runtime.async_request_refresh()
        await wait_until(lambda: not runtime.peq.stale)
        await is_checked(device)
        device.written.clear()
        # Both are due during the drag.
        runtime.monitor.interval = 0.3
        until = time.monotonic() + 0.6
        while time.monotonic() < until:
            await runtime.async_move_volume(-90, -90.5)
            await runtime.async_move_volume(-90.5, -90)
        assert REQUEST not in device.written
        monitor = runtime.monitor
        drag, read_at = monitor._last_retrieve_at, monitor._last_peq_at
        await wait_until(lambda: monitor._last_retrieve_at > drag)
        # The PEQ is read with the next periodic status.
        assert monitor._last_peq_at == read_at
        await wait_until(lambda: monitor._last_peq_at > read_at)


async def test_the_knob_is_turned_before_our_report(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data

    def change(field: str, value: int) -> None:
        device.change(field, 181)
        device.later(0.05, device.change, field, value)

    device.on_change = change
    await failed(runtime.async_move_volume(-90, -93))
    assert runtime.data.raw["volume"] == 186
    assert device.opened == 1


@pytest.mark.parametrize(
    ("field", "value"), [("is_mute", 1), ("output_type", 0), ("headphone_gain", 1)]
)
async def test_another_setting_changes_during_a_step(
    device: UsbDac, entry: ConfigEntry, field: str, value: int
) -> None:
    runtime = entry.runtime_data

    def change(*written: Any) -> None:
        device.change(field, value)
        device.later(0.02, device.change, *written)

    device.settings[field] = 1 - value if field != "output_type" else 4
    await runtime.async_request_refresh()
    await wait_until(lambda: runtime.data.raw[field] == device.settings[field])
    device.on_change = change
    if field == "is_mute":
        device.mute_pause = 0
    await failed(runtime.async_move_volume(-90, -91))
    assert runtime.data.raw[field] == device.settings[field]


async def test_the_release_follows_the_last_step(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry
) -> None:
    """The final level goes the normal way, also if a step is still running."""
    runtime = entry.runtime_data
    step = asyncio.create_task(runtime.async_move_volume(-90, -91))
    await wait_until(lambda: device.changes)
    await runtime.async_set_volume(-97)
    await step
    assert device.changes == [(VOLUME, 182), (VOLUME, 194)]
    # It was confirmed by a full status.
    assert device.written[-1] == REQUEST
    assert runtime.data.raw["volume"] == 194


async def test_a_step_that_was_not_sent_gives_way(
    device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data
    await runtime.monitor._operation.acquire()
    step = asyncio.create_task(runtime.async_move_volume(-90, -91))
    await asyncio.sleep(0.01)
    final = asyncio.create_task(runtime.async_set_volume(-97))
    await asyncio.sleep(0.01)
    runtime.monitor._operation.release()
    await failed(step)
    await final
    assert device.changes == [(VOLUME, 194)]


async def test_a_late_step_is_not_sent(device: UsbDac, entry: ConfigEntry) -> None:
    runtime = entry.runtime_data
    await runtime.monitor._operation.acquire()
    with patch.object(coordinator, "MOVE_DEADLINE", 0.05):
        await failed(runtime.async_move_volume(-90, -91))
    runtime.monitor._operation.release()
    await asyncio.sleep(0.05)
    assert device.changes == []
    # Nothing is wrong with the connection.
    assert runtime.last_update_success


async def test_mute_during_a_drag(device: UsbDac, entry: ConfigEntry) -> None:
    runtime = entry.runtime_data
    step = asyncio.create_task(runtime.async_move_volume(-90, -91))
    await wait_until(lambda: device.changes)
    await runtime.async_set_mute(1)
    await step
    await failed(runtime.async_move_volume(-91, -92))
    assert device.changes == [(VOLUME, 182), (0x7103, 1)]


async def test_an_unmute_is_checked_before_a_step(
    device: UsbDac, entry: ConfigEntry
) -> None:
    runtime = entry.runtime_data
    await runtime.async_set_mute(1)
    await runtime.async_set_mute(0)
    device.written.clear()
    await runtime.async_move_volume(-90, -91)
    assert device.written[0] == REQUEST and len(device.changes) == 1


async def test_cable_pulled_during_a_step(device: UsbDac, entry: ConfigEntry) -> None:
    runtime = entry.runtime_data
    device.on_change = lambda field, value: device.unplug()
    await failed(runtime.async_move_volume(-90, -91))
    assert not runtime.last_update_success
    await failed(runtime.async_move_volume(-90, -91))
    assert len(device.changes) == 1


async def test_a_wrong_status_after_the_last_step_ends_the_connection(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """The report was not true, so nothing that was reported counts any more."""
    runtime = entry.runtime_data
    device.on_change = lambda field, value: device.send(report(VOLUME, value))
    await runtime.async_move_volume(-90, -91)
    await wait_until(lambda: device.opened == 2 and runtime.last_update_success)
    assert runtime.data.raw["volume"] == 180


async def test_not_over_bluetooth(hass: HomeAssistant, dac: Dac) -> None:
    entry = await start(hass, dac, BLUETOOTH)
    volume = entity_ids(hass, entry)["volume_control"]
    assert state_of(hass, volume).attributes["follows_drag"] is False
    level = float(state_of(hass, volume).state)
    sent = len(dac.log)
    await failed(entry.runtime_data.async_move_volume(level, level - 1))
    assert len(dac.log) == sent
    assert float(state_of(hass, volume).state) == level


# The knob during an ordinary change (#303). test_control.py has more cases, also over
# Bluetooth.


@pytest.mark.parametrize("own", [False, True])
async def test_the_knob_is_turned_during_an_ordinary_change(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry, own: bool
) -> None:
    """Measured: one report for both, or one for each."""
    runtime = entry.runtime_data

    def change(field: str, value: int) -> None:
        def turned() -> None:
            device.settings[field] = value + 1
            reports = [report(VOLUME, value)] if own else []
            device.send(*reports, report(VOLUME, value + 1))

        device.later(0.02, turned)

    device.on_change = change
    assert "changed" in await failed(runtime.async_set_volume(-95))
    entity = entity_ids(hass, entry)["volume_control"]
    assert hass.states.is_state(entity, "-95.5")
    assert device.changes == [(VOLUME, 190)]
    await is_checked(device)
    assert device.opened == 1 and runtime.target.kind == USB
    device.on_change = device.change
    await runtime.async_set_volume(-96)
    assert device.settings["volume"] == 192


async def test_an_ordinary_change_without_a_report(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """The status decides, in both directions."""
    runtime = entry.runtime_data
    device.on_change = lambda *_: None
    assert "changed" in await failed(runtime.async_set_volume(-95))
    assert runtime.data.raw["volume"] == 180
    device.on_change = lambda field, value: device.settings.update({field: value})
    await runtime.async_set_volume(-95)
    assert runtime.data.raw["volume"] == 190
    assert device.changes == [(VOLUME, 190)] * 2 and device.opened == 1


async def test_ordinary_changes_while_the_knob_keeps_turning(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """Each one is refused or confirmed, but nothing is wrong with the connection."""
    runtime = entry.runtime_data
    turning = True

    def turn() -> None:
        if turning:
            device.settings["volume"] = 190 if device.settings["volume"] != 190 else 191
            device.report_setting("volume")
            device.later(0.03, turn)

    turn()
    refused = 0
    for level in range(-99, -92):
        try:
            await runtime.async_set_volume(level)
        except HomeAssistantError as error:
            assert error.translation_key in ("device_changed", "volume_invalidated")
            refused += 1
    turning = False
    assert refused and device.opened == 1 and runtime.target.kind == USB
    # Never repeated.
    assert len(device.changes) <= 7
    await wait_until(lambda: runtime.data.raw["volume"] == device.settings["volume"])


@pytest.mark.parametrize("first", [False, True])
async def test_the_peq_is_switched_off_together_with_the_status(
    device: UsbDac, entry: ConfigEntry, first: bool
) -> None:
    """The new value is known before its event is looked at, but it is still news."""
    runtime = entry.runtime_data
    assert runtime.peq.reported["enable"] == device.peq_on == 1
    session = runtime._persistent_monitor._session

    def answer() -> None:
        device.on_request = device.answer
        switched = [report(PEQ_ON, 0)]
        status = [] if first else device.reply()
        device.peq_on = 0
        status = status or device.reply()
        reports = [*switched, *status] if first else [*status, *switched]
        session._on_reports(session._link, reports, False)

    def change(field: str, value: int) -> None:
        device.on_request = answer
        device.change(field, value)

    device.on_change = change
    assert "state_mismatch" in await failed(runtime.async_set_volume(-95))
    assert device.changes == [(VOLUME, 190)]


async def test_an_ordinary_change_without_any_answer(
    device: UsbDac, entry: ConfigEntry
) -> None:
    """A status that cannot be read says nothing about the volume."""
    runtime = entry.runtime_data

    def silent(field: str, value: int) -> None:
        device.on_request = lambda: None

    device.on_change = silent
    with patch.object(transport, "RESPONSE_TIMEOUT", 0.2):
        await failed(runtime.async_set_volume(-95))
    assert not runtime.last_update_success
    assert device.changes == [(VOLUME, 190)]
    device.on_request = device.answer


# The command of the cards


type Send = Callable[..., Awaitable[dict[str, Any]]]


@pytest.fixture
async def send(hass: HomeAssistant, hass_ws_client: WebSocketGenerator) -> Send:
    socket = await hass_ws_client(hass)

    async def send(**message: object) -> dict[str, Any]:
        await socket.send_json_auto_id({"type": COMMAND, **message})
        result: dict[str, Any] = await socket.receive_json()
        return result

    return send


async def test_the_command(
    hass: HomeAssistant, device: UsbDac, entry: ConfigEntry, send: Send
) -> None:
    entities = entity_ids(hass, entry)
    volume = entities["volume_control"]
    assert (await send(entity_id=volume, **{"from": -90, "to": -91}))["success"]
    assert device.changes == [(VOLUME, 182)]
    result = await send(entity_id=volume, **{"from": -90, "to": -92})
    assert result["error"]["code"] == "home_assistant_error"
    for entity in (entities["balance_control"], entities["volume"], "number.missing"):
        result = await send(entity_id=entity, **{"from": -91, "to": -92})
        assert result["error"]["code"] == "not_found"
    for levels in ({"from": -91}, {"from": -91, "to": "loud"}):
        result = await send(entity_id=volume, **levels)
        assert result["error"]["code"] == "invalid_format"
    assert await hass.config_entries.async_unload(entry.entry_id)
    result = await send(entity_id=volume, **{"from": -91, "to": -92})
    assert result["error"]["code"] == "not_found"
    assert len(device.changes) == 1


async def test_the_command_needs_the_permission_to_control(
    hass: HomeAssistant,
    device: UsbDac,
    entry: ConfigEntry,
    hass_admin_user: MockUser,
    send: Send,
) -> None:
    volume = entity_ids(hass, entry)["volume_control"]
    # Reading is not enough.
    hass_admin_user.groups = []
    hass_admin_user.mock_policy({"entities": {"entity_ids": {volume: {"read": True}}}})
    result = await send(entity_id=volume, **{"from": -90, "to": -91})
    assert result["error"]["code"] == "unauthorized"
    assert device.changes == []
