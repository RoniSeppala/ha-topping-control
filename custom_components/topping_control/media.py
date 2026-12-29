"""Media keys, sent by a remote button that borrows their function for a moment.

The DX5 II is a media keyboard for the computer on its USB port, but it has no known
command for a key. A press therefore assigns the function to a remote button, presses
that button over Bluetooth and puts the original function back. The device loses a
command that arrives before its reply to the previous one, so each step waits for it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .const import CONF_MEDIA_BUTTON, DOMAIN, MEDIA_BUTTON_A, MEDIA_BUTTON_B
from .errors import ErrorText, translated
from .protocol import (
    BUTTON_ASSIGNMENTS,
    BUTTON_FUNCTIONS,
    CMD_BUTTON_A,
    CMD_BUTTON_B,
    CONTROL_ARGUMENTS,
    MEDIA_FUNCTIONS,
    DeviceStatus,
)
from .transport import CommunicationError, ControlRejected, DeviceSession

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .coordinator import ToppingCoordinator

_LOGGER = logging.getLogger(__name__)
_BUTTONS = {MEDIA_BUTTON_A: CMD_BUTTON_A, MEDIA_BUTTON_B: CMD_BUTTON_B}
_STORAGE_VERSION = 1
# Presses that wait at the same time.
MAX_PRESSES = 10
# A key that comes much later than its press would surprise. Ten different ones took
# about 13 s at the recorded speed.
PRESS_DEADLINE = 20
# Enough for the step in progress and for putting the function back.
STOP_TIMEOUT = 5
# Consecutive attempts to read a status that nothing contradicts.
MAX_READS = 3
# Between attempts to put a function back that failed without an end of the connection.
# Over fresh connections, each attempt opens one of its own.
RETRY = 60
# Recorded: with OPT, the device confirms every step, but the computer gets no key.
# The other inputs are unknown.
_USB = 0


@dataclass(frozen=True)
class Borrowed:
    """A remote button whose function the integration has to put back."""

    button: int
    original: int
    # What the integration has assigned since. Another function is not its own.
    assigned: tuple[int, ...]


@dataclass(eq=False)
class Press:
    """One requested key, which is sent at most once."""

    function: int
    deadline: float
    outcome: asyncio.Future[None] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )

    def fail(self, error: HomeAssistantError) -> None:
        if not self.outcome.done():
            self.outcome.set_exception(error)


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, _STORAGE_VERSION, f"{DOMAIN}.{entry_id}.media")


async def async_remove_record(hass: HomeAssistant, entry_id: str) -> None:
    """Forget a borrowed button together with its entry."""
    await _store(hass, entry_id).async_remove()


def _parse(data: object) -> Borrowed | None:
    """Read a stored record, or return None if it is not one of this integration."""
    if not isinstance(data, Mapping) or data.keys() != {
        "button",
        "original",
        "assigned",
    }:
        return None
    button, original, assigned = data["button"], data["original"], data["assigned"]
    if (
        type(button) is not int
        or button not in BUTTON_ASSIGNMENTS
        or type(original) is not int
        or original not in CONTROL_ARGUMENTS[BUTTON_ASSIGNMENTS[button]][1]
        or not isinstance(assigned, list)
        or not assigned
        or any(
            type(value) is not int or value not in MEDIA_FUNCTIONS for value in assigned
        )
    ):
        return None
    return Borrowed(button, original, tuple(assigned))


class MediaControl:
    """Send media keys, and put the function of the button back in every case."""

    def __init__(self, coordinator: ToppingCoordinator, entry: ConfigEntry) -> None:
        self._coordinator = coordinator
        self._hass = coordinator.hass
        self._entry_id = entry.entry_id
        self._store = _store(coordinator.hass, entry.entry_id)
        self.button = _BUTTONS.get(entry.options.get(CONF_MEDIA_BUTTON, ""))
        self._presses: list[Press] = []
        self._record: Borrowed | None = None
        # What the storage holds.
        self._stored: Borrowed | None = None
        # The functions that the device really has, unlike those that are shown.
        self._actual: dict[int, int] = {}
        # Buttons whose present function the device has acknowledged since the work began.
        # A status is not enough, because a change in the menu may send no event.
        self._confirmed: set[int] = set()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._stopping = False
        self._fresh_retry_at = 0.0
        self._retry: asyncio.TimerHandle | None = None
        # Keys that were sent since the work began.
        self._sent = 0
        # Whether other changes have to wait until the function is back.
        self.holds = False

    async def async_load(self) -> None:
        """Remember a function that could not be put back before."""
        data = await self._store.async_load()
        if data is None:
            return
        self._record = self._stored = _parse(data)
        if self._stored is None:
            _LOGGER.warning("Ignoring an invalid record of a remote button")
            await self._store.async_remove()

    @property
    def available(self) -> bool:
        """Whether a key can be requested now, and would reach the computer."""
        return (
            self.button is not None
            and not self._stopping
            and self._coordinator.persistent
            and self._coordinator.available_for(self.button)
            # A key needs its function first.
            and self._coordinator.capabilities.supports(BUTTON_ASSIGNMENTS[self.button])
            and self._coordinator.data.raw["input_type"] == _USB
        )

    async def async_press(self, function: int) -> None:
        """Send one key, and return when the device has confirmed it."""
        if function not in MEDIA_FUNCTIONS:
            raise HomeAssistantError("Unsupported media function")
        if not self.available:
            raise translated(HomeAssistantError, ErrorText("control_unavailable"))
        if self._coordinator.standby_waits:
            raise translated(HomeAssistantError, ErrorText("standby_requested"))
        # Without an end, the keys would hold back the changes that wait for them.
        if len(self._live_presses()) >= MAX_PRESSES or (
            self._sent >= MAX_PRESSES and self._coordinator.others_wait
        ):
            raise translated(HomeAssistantError, ErrorText("too_many_waiting"))
        press = Press(function, asyncio.get_running_loop().time() + PRESS_DEADLINE)
        self._presses.append(press)
        self._start()
        # A cancelled caller cancels the outcome, and thereby a key that still waits.
        await press.outcome

    def _live_presses(self) -> list[Press]:
        """Return the presses that wait, without those that expired or were cancelled."""
        now = asyncio.get_running_loop().time()
        for press in self._presses:
            if now >= press.deadline:
                press.fail(translated(HomeAssistantError, ErrorText("control_expired")))
        self._presses = [press for press in self._presses if not press.outcome.done()]
        return self._presses

    def drop_presses(self, reason: ErrorText) -> None:
        """Give up every key that was not sent yet."""
        for press in self._presses:
            press.fail(translated(HomeAssistantError, reason))
        self._presses = []

    # What the device reports, and what the entities show.

    def note(self, status: DeviceStatus) -> None:
        """Record the real functions from a status that the device has just sent."""
        for button, name in BUTTON_FUNCTIONS.items():
            value = status.raw.get(name)
            if self._actual.get(button) != value:
                self._confirmed.discard(button)
            if type(value) is int:
                self._actual[button] = value
            else:
                self._actual.pop(button, None)

    def lost(self) -> None:
        """Require a new status after the end of a connection."""
        self._actual.clear()
        self._confirmed.clear()

    def mask(self, status: DeviceStatus) -> DeviceStatus:
        """Show the original function while the button is only borrowed."""
        if not self._coordinator.control_enabled or not self.is_borrowed(status):
            return status
        assert self._record is not None
        name = BUTTON_FUNCTIONS[self._record.button]
        return DeviceStatus(
            MappingProxyType({**status.raw, name: self._record.original})
        )

    def is_borrowed(self, status: DeviceStatus) -> bool:
        """Whether a status shows a function that has to be put back."""
        record = self._record
        if record is None:
            return False
        value = status.raw.get(BUTTON_FUNCTIONS[record.button])
        return (
            type(value) is int and value in record.assigned and value != record.original
        )

    def assigned_by_user(self, command: int, value: int, *, sent: bool) -> None:
        """Leave a function alone that another change has chosen.

        The original function is shown while it is borrowed. Choosing it can therefore
        need no command, and it still has to be put back.
        """
        if (
            self._record is not None
            and command == BUTTON_ASSIGNMENTS[self._record.button]
            and (sent or value != self._record.original)
        ):
            self._record = None

    # The work, which one task does step by step.

    @callback
    def check(self) -> None:
        """Put a function back, or forget it, as soon as that is possible."""
        if not self._running and not self._stopping and self._has_work():
            self._start()

    def _has_work(self) -> bool:
        self._forget_finished()
        return self._stored != self._record or self._can_restore()

    def _start(self) -> None:
        self.holds = self.holds or self._coordinator.persistent
        if self._running:
            return
        self._running = True
        self._confirmed.clear()
        self._task = self._hass.async_create_background_task(
            self._run(), "topping_control media keys"
        )

    async def async_stop(self) -> None:
        """Drop the keys that wait, and put the function back within a short time."""
        self._stopping = True
        self._cancel_retry()
        self.drop_presses(ErrorText("entry_stopping"))
        self._coordinator.wake_waiting()
        if not self._running and self._has_work():
            self._start()
        if self._running and self._task is not None:
            done, _ = await asyncio.wait((self._task,), timeout=STOP_TIMEOUT)
            if not done:
                self._task.cancel()
                await asyncio.wait((self._task,))

    def _cancel_retry(self) -> None:
        if self._retry is not None:
            self._retry.cancel()
            self._retry = None

    def _forget_finished(self) -> None:
        """Drop the record once the button has its own function, or a third one."""
        if (record := self._record) is None:
            return
        actual = self._actual.get(record.button)
        if actual is not None and (
            actual == record.original or actual not in record.assigned
        ):
            self._record = None

    def _can_restore(self) -> bool:
        """Whether a function has to be put back, and may be sent now."""
        record = self._record
        if (
            record is None
            or self._actual.get(record.button) not in record.assigned
            or not self._coordinator.may_restore(BUTTON_ASSIGNMENTS[record.button])
        ):
            return False
        return self._coordinator.persistent or (
            asyncio.get_running_loop().time() >= self._fresh_retry_at
            and not self._stopping
            and self._coordinator.may_put_back
        )

    @property
    def wanted(self) -> bool:
        """Whether anything is left to send."""
        self._forget_finished()
        return bool(self._live_presses()) or self._can_restore()

    async def _run(self) -> None:
        coordinator = self._coordinator
        self._cancel_retry()
        failed = False
        try:
            while True:
                if self._presses and not self.available:
                    self.drop_presses(ErrorText("control_unavailable"))
                if not self.wanted:
                    self.holds = False
                    coordinator.wake_waiting()
                    if self._record is None and self._stored is not None:
                        await self._store.async_remove()
                        self._stored = None
                    if not self._presses:
                        return
                    self.holds = True
                elif coordinator.persistent:
                    try:
                        await coordinator.async_hold_connection(
                            self._sequence, lambda: self.wanted
                        )
                    except (CommunicationError, HomeAssistantError) as error:
                        self._fail_presses(error)
                        # Without the keys, the function can often still be put back.
                        if failed or not self._can_restore():
                            raise
                        failed = True
                else:
                    assert self._record is not None
                    self._fresh_retry_at = asyncio.get_running_loop().time() + RETRY
                    await coordinator.async_put_back(
                        BUTTON_ASSIGNMENTS[self._record.button], self._record.original
                    )
        except (CommunicationError, HomeAssistantError) as error:
            self._fail_presses(error)
        except OSError as error:
            _LOGGER.error("The record of a remote button was not removed: %s", error)
        finally:
            self.drop_presses(ErrorText("control_cancelled"))
            self._confirmed.clear()
            self._running = self.holds = False
            self._sent = 0
            if self._record is not None and not self._stopping:
                # A new status asks earlier, but an unchanged one is not announced.
                self._retry = asyncio.get_running_loop().call_later(RETRY, self.check)
            coordinator.wake_waiting()

    def _fail_presses(self, error: CommunicationError | HomeAssistantError) -> None:
        _LOGGER.debug("Media keys ended: %s", error)
        if isinstance(error, CommunicationError):
            error = self._coordinator.connection_error(error)
        for press in self._presses:
            press.fail(error)
        self._presses = []

    async def _sequence(self, session: DeviceSession) -> None:
        """Make one step after the other until nothing is left or mute has to pass.

        Every step starts again from what is known then, because the device, the user
        and the requests can change while a step waits for its reply.
        """
        monitor = self._coordinator.monitor
        reads = 0
        while not self._coordinator.mute_waits:
            session.check_live()
            if self._presses and not self.available:
                self.drop_presses(ErrorText("control_unavailable"))
            if not self.wanted:
                return
            press = self._presses[0] if self._presses else None
            record = self._record
            button = self.button
            if press is None or (record is not None and record.button != button):
                press = None
                if record is None or not self._can_restore():
                    self.drop_presses(ErrorText("control_unavailable"))
                    return
                button, function = record.button, record.original
            else:
                function = press.function
            assert button is not None
            actual = self._actual.get(button)
            # Otherwise the function is assigned first, also if the last status shows it.
            only_press = (
                press is not None and actual == function and button in self._confirmed
            )
            if not monitor.settled:
                if reads == MAX_READS:
                    raise CommunicationError(
                        "reconciliation_pending", "control", "state_mismatch"
                    )
                reads += 1
                await monitor.read_again(session)
                continue
            reads = 0
            if actual is None:
                self.drop_presses(ErrorText("control_unavailable"))
                return
            if (
                press is not None
                and not only_press
                # A button that has the function anyway needs nothing put back.
                and (self._record is not None or actual != function)
            ):
                record = self._borrowing(button, actual, function)
                if record != self._stored:
                    await self._save(record)
                    continue
                self._record = record
            try:
                if only_press:
                    assert press is not None
                    await self._press(session, button, press)
                else:
                    await self._assign(session, button, actual, function, press)
            except ControlRejected as error:
                # Nothing was sent. The next round decides again.
                _LOGGER.debug("Media step not sent: %s", error)

    def _borrowing(self, button: int, actual: int, function: int) -> Borrowed:
        """Return the record that has to be stored before a function is assigned."""
        record = self._record or Borrowed(button, actual, ())
        if function in (record.original, *record.assigned):
            return record
        return replace(record, assigned=(*record.assigned, function))

    async def _save(self, record: Borrowed) -> None:
        """Store what has to be put back, and make sure that it was written.

        Home Assistant only logs a failed write.
        """
        await self._store.async_save({**asdict(record), "assigned": [*record.assigned]})
        if _parse(await _store(self._hass, self._entry_id).async_load()) != record:
            _LOGGER.error(
                "The function of the remote button could not be stored, so no media "
                "key was sent"
            )
            raise translated(HomeAssistantError, ErrorText("control_unavailable"))
        self._stored = record
        if self._record is not None:
            self._record = record

    def _guard(
        self, button: int, actual: int, press: Press | None
    ) -> Callable[[], None]:
        """Return the last check, which runs directly before a command is written."""

        def check() -> None:
            if (
                self._coordinator.mute_waits
                or not self._coordinator.monitor.settled
                or self._actual.get(button) != actual
                or not (
                    self._can_restore()
                    if press is None
                    else self.available and not press.outcome.done()
                )
            ):
                raise ControlRejected("authorisation_ended", "control", "not_ready")

        return check

    async def _assign(
        self,
        session: DeviceSession,
        button: int,
        actual: int,
        function: int,
        press: Press | None,
    ) -> None:
        """Give the button a function, for a key or because it is the original one."""
        await session.send(
            BUTTON_ASSIGNMENTS[button],
            {BUTTON_FUNCTIONS[button]: function},
            self._guard(button, actual, press),
        )
        self._actual[button] = function
        self._confirmed.add(button)

    async def _press(self, session: DeviceSession, button: int, press: Press) -> None:
        """Press the button, whose function is known to be the requested key."""
        submitted = False

        def submit() -> None:
            nonlocal submitted
            submitted = True
            self._presses.remove(press)
            self._sent += 1

        try:
            await session.send(
                button, {}, self._guard(button, press.function, press), submit
            )
        except asyncio.CancelledError:
            if submitted:
                cancelled = ErrorText("control_cancelled")
                press.fail(self._coordinator.uncertain_press(cancelled))
            raise
        except CommunicationError as error:
            if submitted:
                press.fail(self._coordinator.uncertain_press(error))
            raise
        if not press.outcome.done():
            press.outcome.set_result(None)
