"""Use the shared session through a connection that has only the required members."""

import asyncio
import json
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from types import MappingProxyType
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.topping_control import transport
from custom_components.topping_control.peq import PeqTracker
from custom_components.topping_control.protocol import (
    CMD_APTX,
    CMD_BUTTON_A,
    CMD_MUTE,
    CMD_PEQ_ENABLE,
    CMD_PEQ_SLOT,
    CMD_PEQ_STATE,
    CMD_POWER,
    CMD_SCENE_1,
    CMD_STATUS,
    CMD_VOLUME,
    CommandAcknowledgement,
    DeviceStatus,
    ProtocolError,
    StatusEvent,
)

from .conftest import ADDRESS, FRAME, SetupControl, Simulation, entity_ids
from .test_control import ControlDevice

RAW: dict[str, object] = {
    **json.loads(zlib.decompress(FRAME[6:-4], wbits=-15))["data"],
    **ControlDevice().settings,
    "is_on": 1,
    "is_mute": 0,
    "volume": 100,
}
TARGET = transport.Target("fake", "one")
type Sent = tuple[int, dict[str, object]]
READ: Sent = (CMD_STATUS, {})


class FakeConnection(transport.DeviceSession):
    """A device behind a connection without frames, session identifiers or an MTU."""

    capabilities = transport.Capabilities(
        commands=frozenset({CMD_MUTE, CMD_VOLUME, CMD_SCENE_1}), peq=False, levels=False
    )

    def __init__(self) -> None:
        self.events: list[StatusEvent] = []
        self.ended = 0
        super().__init__(self.events.append, self._count_end)
        self.raw = dict(RAW)
        self.key: str | None = None
        self.sent: list[Sent] = []
        # What is done instead of answering a command.
        self.fault: Callable[[], None] | None = None

    def _count_end(self) -> None:
        self.ended += 1

    @property
    def is_open(self) -> bool:
        return self.key is not None

    @property
    def resolved(self) -> bool:
        return super().resolved and self.key is None

    async def connect(self, hass: HomeAssistant, key: str) -> None:
        self.key = key

    async def _cleanup(self) -> bool:
        self.key = None
        return True

    async def _transmit(self, request: transport._Request) -> None:
        self._submit(request)
        self.sent.append((request.command, dict(request.arguments)))
        self._loop.call_soon(self._answer, request.command, request.arguments)

    def _answer(self, command: int, arguments: Mapping[str, object]) -> None:
        if command == CMD_STATUS:
            self.receive(DeviceStatus(MappingProxyType(dict(self.raw))))
        elif self.fault is not None:
            self.fault()
        else:
            self.raw.update({"volume": 90} if command == CMD_SCENE_1 else arguments)
            self.receive(CommandAcknowledgement(command, 1))

    def receive(self, *messages: transport._Message) -> None:
        with self._validating():
            self._dispatch(list(messages))


def accept(_: DeviceStatus) -> None:
    """Allow every state."""


async def set_volume(
    session: transport.DeviceSession,
    submitted: Callable[[DeviceStatus], None] = accept,
    policy: Callable[[DeviceStatus], None] = accept,
    authorised: Callable[[], bool] = lambda: True,
) -> DeviceStatus:
    return await session.set_control(CMD_VOLUME, 101, authorised, policy, submitted)


@pytest.fixture(autouse=True)
def short_recall() -> Iterator[None]:
    with patch.object(transport, "SCENE_SETTLE", 0):
        yield


async def test_status_and_release(hass: HomeAssistant) -> None:
    session = FakeConnection()
    async with transport.async_persistent_session(hass, TARGET, session):
        assert session.key == "one"
        assert hass.data[transport._TRANSACTIONS] == {"fake:one": session}
        assert (await session.read_status()).raw["volume"] == 100
        session.receive(StatusEvent("volume", 99))
        assert session.events == [StatusEvent("volume", 99)]
        # Another connection to the same target has to wait, but not one to another.
        with pytest.raises(transport.CommunicationError, match="active_transaction"):
            async with transport.async_persistent_session(
                hass, TARGET, FakeConnection()
            ):
                pytest.fail("Two connections to one target")
        other = FakeConnection()
        async with transport.async_persistent_session(
            hass, transport.Target("fake", "two"), other
        ):
            assert other.key == "two"
    assert session.sent == [READ]
    assert session.resolved and session.ended == 1
    assert not hass.data[transport._TRANSACTIONS]


async def test_control_is_checked_directly_before_the_write(
    hass: HomeAssistant,
) -> None:
    session = FakeConnection()
    order: list[object] = []

    def policy(_: DeviceStatus) -> None:
        order.append(("check", len(session.sent)))

    def submitted(_: DeviceStatus) -> None:
        order.append(("submitted", len(session.sent)))

    async with transport.async_persistent_session(hass, TARGET, session):
        after = await set_volume(session, submitted, policy)
    assert after.raw["volume"] == 101
    assert session.sent == [READ, (CMD_VOLUME, {"volume": 101}), READ]
    # Only the status was sent before the last check and the record of the write.
    assert order == [("check", 1), ("check", 1), ("submitted", 1)]


@pytest.mark.parametrize("reason", ["policy", "authorisation", "event"])
async def test_refused_control_sends_nothing(hass: HomeAssistant, reason: str) -> None:
    session = FakeConnection()
    submitted: list[DeviceStatus] = []
    checks = 0

    def policy(_: DeviceStatus) -> None:
        nonlocal checks
        checks += 1
        if checks == 2:
            # The last check, directly before the write.
            if reason == "policy":
                raise ProtocolError("policy_rejected", "Refused")
            if reason == "event":
                session.receive(StatusEvent("volume", 120))

    async with transport.async_persistent_session(hass, TARGET, session):
        with pytest.raises(transport.CommunicationError) as error:
            await set_volume(
                session,
                submitted.append,
                policy,
                lambda: reason != "authorisation" or checks == 0,
            )
        refused = isinstance(error.value, transport.ControlRejected)
        assert refused is (reason != "event")
        # A refusal leaves the connection usable, unlike a contradiction.
        assert (session.failure is None) is refused
    assert session.sent == [READ]
    assert not submitted


@pytest.mark.parametrize("silent", [False, True])
async def test_lost_control_is_uncertain_and_not_repeated(
    hass: HomeAssistant, silent: bool
) -> None:
    session = FakeConnection()
    submitted: list[DeviceStatus] = []
    session.fault = (lambda: None) if silent else (lambda: session.invalidate("lost"))
    with (
        patch.object(transport, "RESPONSE_TIMEOUT", 0.05),
        pytest.raises(transport.CommunicationError) as error,
    ):
        async with transport.async_persistent_session(hass, TARGET, session):
            await set_volume(session, submitted.append)
    assert error.value.reason == ("deadline" if silent else "lost")
    assert len(submitted) == 1
    assert session.sent == [READ, (CMD_VOLUME, {"volume": 101})]
    assert session.ended == 1 and session.resolved


async def test_connection_that_ended_unnoticed(hass: HomeAssistant) -> None:
    session = FakeConnection()
    async with transport.async_persistent_session(hass, TARGET, session):
        session.key = None
        with pytest.raises(transport.CommunicationError, match="disconnected"):
            await session.read_status()
    assert not session.sent


@pytest.mark.parametrize("louder", [False, True])
async def test_recall_unmutes_only_an_accepted_level(
    hass: HomeAssistant, louder: bool
) -> None:
    session = FakeConnection()

    def unmute_policy(status: DeviceStatus) -> None:
        assert status.raw["volume"] == 90 and status.raw["is_mute"] == 1
        if louder:
            raise ProtocolError("policy_rejected", "Too loud")

    async def recall() -> DeviceStatus:
        return await session.recall(
            CMD_SCENE_1, 0, lambda: True, accept, accept, unmute_policy
        )

    async with transport.async_persistent_session(hass, TARGET, session):
        if louder:
            with pytest.raises(transport.ControlRejected):
                await recall()
        else:
            assert (await recall()).raw["is_mute"] == 0
    assert session.raw["is_mute"] == int(louder)
    changes = [item for item in session.sent if item != READ]
    assert changes == [
        (CMD_MUTE, {"is_mute": 1}),
        (CMD_SCENE_1, {}),
        *([] if louder else [(CMD_MUTE, {"is_mute": 0})]),
    ]


async def test_unsupported_command_sends_nothing(hass: HomeAssistant) -> None:
    session = FakeConnection()
    submitted: list[DeviceStatus] = []
    async with transport.async_persistent_session(hass, TARGET, session):
        for work in (
            session.set_control(CMD_POWER, 0, lambda: True, accept, submitted.append),
            session.send(
                CMD_BUTTON_A, {}, lambda: None, lambda: pytest.fail("submitted")
            ),
        ):
            with pytest.raises(transport.ControlRejected) as error:
                await work
            assert error.value.reason == "not_ready"
        assert not session.sent and not submitted
        assert session.failure is None
        # The connection is still usable.
        assert (await session.read_status()).raw["is_on"] == 1


@pytest.mark.parametrize("commands", [None, frozenset({CMD_PEQ_SLOT})])
async def test_control_that_needs_an_unreadable_peq(
    hass: HomeAssistant, commands: frozenset[int] | None
) -> None:
    """It is refused without a query, and does not count as a missing answer."""
    session = FakeConnection()
    peq = PeqTracker(lambda: None)
    session.track_peq(peq)
    limited = replace(FakeConnection.capabilities, commands=commands)
    with patch.object(FakeConnection, "capabilities", limited):
        async with transport.async_persistent_session(hass, TARGET, session):
            with pytest.raises(transport.ControlRejected):
                await session.set_control(
                    CMD_PEQ_SLOT, 5, lambda: True, accept, accept, read_peq=True
                )
            assert session.failure is None
    assert not session.sent and peq.failures == 0


def test_the_peq_query_follows_one_setting() -> None:
    assert transport.Capabilities(commands=frozenset()).supports(CMD_PEQ_STATE)
    assert not transport.Capabilities(peq=False).supports(CMD_PEQ_STATE)


async def test_open_session_decides_what_is_available(
    hass: HomeAssistant, setup_control: SetupControl
) -> None:
    """Otherwise a refused command could seem to be possible, and be tried forever."""
    entry = await setup_control(ControlDevice().configure, "persistent")
    runtime = entry.runtime_data
    limited = replace(runtime.capabilities, commands=frozenset({CMD_MUTE}))
    with patch.object(runtime.monitor._session, "capabilities", limited):
        assert runtime.available_for(CMD_MUTE)
        assert not runtime.available_for(CMD_POWER)
    assert runtime.available_for(CMD_POWER)


class AnsweringDevice(ControlDevice):
    """A device whose link is not affected by an aptX change."""

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, None if name == "silent" else value)


async def test_aptx_without_a_restart_of_the_connection_is_confirmed_at_once(
    hass: HomeAssistant, simulation: Simulation, setup_control: SetupControl
) -> None:
    kept = replace(transport.PersistentSession.capabilities, ended_by=frozenset())
    with patch.object(transport.PersistentSession, "capabilities", kept):
        entry = await setup_control(AnsweringDevice().configure, "persistent")
        simulation.clients[0].expected_setters = [(CMD_APTX, 0)]
        await entry.runtime_data.async_set_setting(CMD_APTX, 0)
        assert entry.runtime_data.data.raw["aptx_enable"] == 0
        # Nothing waits for a confirmation, which would block mute.
        assert entry.runtime_data.control_available
        assert len(simulation.clients) == 1


async def test_peq_that_cannot_be_read_is_not_queried(hass: HomeAssistant) -> None:
    session = FakeConnection()
    peq = PeqTracker(lambda: None)
    status = DeviceStatus(MappingProxyType(dict(RAW)))
    with patch.object(transport, "PEQ_ATTEMPTS", 3):
        assert transport.queries_peq(peq, status)
        session.track_peq(peq)
        assert not transport.queries_peq(peq, status)
        # Bluetooth can read it again.
        transport.PersistentSession(accept_event, lambda: None).track_peq(peq)
        assert transport.queries_peq(peq, status)


def accept_event(_: StatusEvent) -> None:
    """Ignore an event."""


def test_bluetooth_target() -> None:
    target = transport.bluetooth_target(ADDRESS.lower())
    assert target == transport.Target(transport.BLUETOOTH, ADDRESS)
    # The name that the cleanup of earlier versions used.
    assert target.owner == ADDRESS
    capabilities = transport.capabilities_of(target)
    assert capabilities.supports(CMD_PEQ_ENABLE) and capabilities.peq
    assert capabilities.levels


async def test_entities_follow_what_the_connection_can_do(
    hass: HomeAssistant, simulation: Simulation, setup_control: SetupControl
) -> None:
    limited = replace(
        transport.PersistentSession.capabilities,
        commands=frozenset({CMD_MUTE}),
        peq=False,
        levels=False,
    )
    with patch.object(transport.PersistentSession, "capabilities", limited):
        entry = await setup_control(ControlDevice().configure, "persistent")
        runtime = entry.runtime_data
        entities = entity_ids(hass, entry)
        for key in ("power_control", "peq_control", "scene_c1", "peq_boost"):
            assert hass.states.is_state(entities[key], "unavailable"), key
        for key in ("mute_control", "volume"):
            assert not hass.states.is_state(entities[key], "unavailable"), key
        assert not runtime.may_restore(CMD_POWER)
        levels: list[dict[str, object]] = []
        leave = runtime.levels.subscribe(levels.append)
        leave()
        assert [level["state"] for level in levels] == ["unavailable"]
        with pytest.raises(HomeAssistantError, match="unavailable"):
            await runtime.async_set_power(0)
        await asyncio.sleep(0)
        assert set(simulation.clients[0].commands) == {CMD_STATUS}
        simulation.clients[0].expected_setters = [(CMD_MUTE, 1)]
        await runtime.async_set_mute(1)
        assert CMD_MUTE in simulation.clients[0].commands


async def test_media_keys_need_the_function_of_the_button(
    hass: HomeAssistant, setup_control: SetupControl
) -> None:
    """A button that can be pressed, but not assigned, would send the wrong key."""
    entry = await setup_control(
        ControlDevice().configure, "persistent", media_button="button_a"
    )
    media = entry.runtime_data.media
    assert media.button is not None
    limited = replace(
        transport.PersistentSession.capabilities, commands=frozenset({media.button})
    )
    with patch.object(transport.PersistentSession, "capabilities", limited):
        assert entry.runtime_data.available_for(media.button)
        assert not media.available
