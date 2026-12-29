"""Play changes of the PEQ before they are stored, which only USB can do.

The device ends a preview that was started only once after 2 s, and otherwise plays it on
even if its program is gone. So everything here makes sure that one of this integration
always ends, and that no value is written after it has ended, because the device would
store that value. A preview of another program is never touched.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from secrets import token_hex
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.hass_dict import HassKey

from .control import validate_policy
from .errors import ErrorText, translated
from .peq import PeqState, PreviewState
from .peq_edit import PeqEdit, StorePreview, validate_edit, validate_preview
from .protocol import (
    CMD_APTX,
    CMD_BALANCE,
    CMD_MUTE,
    CMD_PEQ_ENABLE,
    CMD_PEQ_SLOT,
    CMD_POWER,
    CMD_USB_MODE,
    CMD_VOLUME,
    PLAIN_COMMANDS,
    RANGE_OPTIONS,
    DeviceStatus,
    ProtocolError,
    verify_control,
)
from .transport import USB, CommunicationError, ControlRejected, DeviceSession
from .usb_link import UsbSession, async_preview_marks
from .usb_protocol import AUDITION, preview_writes

if TYPE_CHECKING:
    from .coordinator import ControlIntent, ToppingCoordinator

_LOGGER = logging.getLogger(__name__)
# A preview ends when its card has not been heard of for this long.
HEARTBEAT_LIMIT = 30
# The device ends a preview 2.04 s after its start, unless it accepts the repeated start.
# All values have to be there before that. In seconds, the pause as tested.
START_PAUSE = 0.06
START_LIMIT = 1.5
# The device reports late what ends a preview, at most after 760 ms, for standby. What
# was written shortly before the report may have been stored. In seconds.
REPORT_LATE = 1
# Before another attempt to end a preview.
RETRY = 10
STOP_TIMEOUT = 5
# These change nothing that a preview depends on. Nothing may delay mute and power.
_KEEPING = frozenset(
    {
        CMD_MUTE,
        CMD_POWER,
        CMD_VOLUME,
        CMD_BALANCE,
        *RANGE_OPTIONS,
        *PLAIN_COMMANDS,
    }
) - {
    # These restart a connection.
    CMD_APTX,
    CMD_USB_MODE,
}
# Devices on which this integration may have left a preview. Outlives a reload. After a
# restart, the marks of the preview tell.
_UNFINISHED: HassKey[set[str]] = HassKey("topping_control_unfinished_preview")


@dataclass(eq=False)
class Playing:
    """One preview, which belongs to one card."""

    notify: Callable[[Mapping[str, Any]], None] = field(repr=False)
    token: str = field(default_factory=lambda: token_hex(16), repr=False)
    # Nobody wants it any more.
    closed: bool = False
    # What is stored, and what is heard instead.
    stored: PeqState | None = field(default=None, repr=False)
    heard: PeqState | None = field(default=None, repr=False)
    # What the device has to say about it. Anything else means that it is over.
    begun: PreviewState | None = field(default=None, repr=False)
    # When a value was allowed last.
    written_at: float | None = field(default=None, repr=False)
    # What an error has to add while the device is muted for the start.
    muted: str | None = None


def _rejected(message: ErrorText, reason: str = "not_ready") -> ControlRejected:
    return ControlRejected(message, "control", reason)


class PeqPreview:
    """Own the preview of one device."""

    def __init__(self, coordinator: ToppingCoordinator) -> None:
        self._coordinator = coordinator
        self._hass = coordinator.hass
        # By which the device names our preview, once they are loaded.
        self._marks: tuple[int, int] | None = None
        self._own: Playing | None = None
        # One step at a time. Another change can come in between, but not during one.
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        # Whether the connection is used for the preview now.
        self.holds = False
        self._stopping = False
        self._expiry: asyncio.TimerHandle | None = None
        self._retry: asyncio.TimerHandle | None = None

    async def async_load(self) -> None:
        """Find out how the device names a preview of this installation."""
        if any(target.kind == USB for target in self._coordinator.linked):
            self._marks = await async_preview_marks(
                self._hass, self._coordinator.identity
            )

    # What is known

    @property
    def playing(self) -> bool:
        """Whether a card plays a preview."""
        return self._own is not None

    @property
    def state(self) -> str | None:
        """Whose preview is heard instead of the stored profile, or None if unknown."""
        peq = self._coordinator.peq
        if self._own is not None or self._noted:
            return "own"
        if not peq.previews:
            return None
        if (preview := peq.preview) is None:
            # Something plays that this integration does not understand.
            return "other"
        if not preview.active:
            return "off"
        return "own" if self._is_ours(preview) else "other"

    def _is_ours(self, preview: PreviewState | None) -> bool:
        return (
            preview is not None
            and preview.active
            and (preview.marks, preview.source) == (self._marks, AUDITION)
        )

    @property
    def _noted(self) -> bool:
        return self._coordinator.identity in self._hass.data.get(_UNFINISHED, ())

    def _note(self, unfinished: bool) -> None:
        noted = self._hass.data.setdefault(_UNFINISHED, set())
        if unfinished:
            noted.add(self._coordinator.identity)
        else:
            noted.discard(self._coordinator.identity)

    # What a card asks for

    def get(self, token: str) -> Playing:
        """Return the preview of a card, or refuse if it has ended."""
        if self._own is None or self._own.token != token:
            raise translated(HomeAssistantError, ErrorText("peq_preview_ended"))
        return self._own

    async def async_start(self, playing: Playing) -> None:
        """Play the stored profile as a preview, so that changes of it can be heard."""
        coordinator = self._coordinator
        if self._own is not None:
            raise translated(HomeAssistantError, ErrorText("peq_preview_running"))
        if (
            coordinator.target.kind != USB
            or not coordinator.persistent
            or not coordinator.peq.previews
            or coordinator.peq.reported.get("enable") != 1
            or self._marks is None
        ):
            raise translated(HomeAssistantError, ErrorText("peq_preview_unavailable"))
        self._check_control()
        await self._do(lambda session: self._start(session, playing), playing)

    def _check_control(self) -> None:
        if self._stopping or not self._coordinator.may_edit_peq:
            raise translated(HomeAssistantError, ErrorText("control_unavailable"))

    def keep_alive(self, playing: Playing) -> None:
        """Note that the card is still there."""
        if self._own is playing:
            self._cancel(self._expiry)
            self._expiry = self._hass.loop.call_later(
                HEARTBEAT_LIMIT, self._spawn_end, playing, "expired"
            )

    async def async_change(self, playing: Playing, edit: PeqEdit) -> None:
        """Change what is heard, with the same checks as for a stored change."""
        self._check_control()
        await self._do(lambda session: self._change(session, playing, edit))

    async def async_save(self, playing: Playing) -> None:
        """End the preview, and then store what was heard like any other change."""
        self._check_control()
        if not await self.async_end(playing, "saved"):
            # Something else has ended it, for example a change that failed.
            raise translated(HomeAssistantError, ErrorText("peq_preview_ended"))
        # Only now, because a change could still have been on its way.
        stored, heard = playing.stored, playing.heard
        assert stored is not None and heard is not None
        change = StorePreview(
            stored.slot,
            stored.profile(stored.slot),
            (stored.left, stored.right),
            (heard.left, heard.right),
        )
        if change.before != change.after:
            await self._coordinator.async_change_peq(change)

    async def async_end(self, playing: Playing, reason: str) -> bool:
        """Play the stored profile again, and return whether this has ended it."""
        ended = False
        if reason != "saved":
            # A change that is on its way is given up. Saving waits for it instead.
            playing.closed = True

        async def end(session: UsbSession) -> None:
            nonlocal ended
            if self._own is playing:
                self._drop(reason)
                await self._end(session)
                ended = True

        if self._own is playing:
            await self._do(end)
        return ended

    @callback
    def close(self, playing: Playing) -> None:
        """End a preview whose card is gone, also one that is just starting."""
        playing.closed = True
        if self._own is playing:
            self._spawn_end(playing, "closed")

    # What changes meanwhile

    @callback
    def check(self) -> None:
        """End a preview that something has overtaken, or that was left behind."""
        coordinator = self._coordinator
        if self._stopping or self.holds or self._tasks:
            # It is checked again after them.
            return
        connected = coordinator.last_update_success and coordinator.peq.previews
        if (playing := self._own) is not None:
            if not connected:
                self._drop("connection")
            elif (reason := self._overtaken(playing)) is not None:
                self._spawn_end(playing, self._reason(playing, reason))
            return
        if not connected or self._retry is not None:
            return
        if not self._is_ours(coordinator.peq.preview):
            if coordinator.peq.preview is not None:
                self._note(False)
        elif coordinator.may_end_preview:
            self._spawn(self._do(self._end))

    def _overtaken(self, playing: Playing) -> str | None:
        """Return why a preview must end now, if there is a reason."""
        return "closed" if playing.closed else self._cause(playing)

    def _cause(self, playing: Playing) -> str | None:
        """Return what has ended a preview, or is about to, at the device."""
        peq = self._coordinator.peq
        assert playing.stored is not None
        if self._coordinator.data.raw["is_on"] != 1:
            return "standby"
        if peq.reported.get("enable") != 1:
            return "peq_off"
        if peq.preview != playing.begun:
            return "device"
        if (
            peq.stale
            or peq.shown is None
            or peq.shown.contents != playing.stored.contents
        ):
            return "profile"
        return None

    async def async_before(self, request: ControlIntent) -> bool:
        """End a preview before another change, or refuse the change.

        Returns whether one was ended. The change has the connection already.
        """
        # A start that failed has left the device muted, and nobody knows what is heard
        # without that.
        unmute = self._own is None and (request.command, request.value) == (CMD_MUTE, 0)
        if request.command in _KEEPING and not unmute:
            return False
        coordinator, peq = self._coordinator, self._coordinator.peq
        if request.edit is not None and self._own is not None:
            raise _rejected(ErrorText("peq_preview_running"))
        ours = self._own is not None or self._noted or self._is_ours(peq.preview)
        ended = False
        if (
            ours
            and (peq.previews or unmute)
            and coordinator.persistent
            and coordinator.target.kind == USB
        ):
            self.holds = True
            try:
                if self._own is not None:
                    self._drop("control")
                await coordinator.monitor.hold(self._for_usb(self._end))
            finally:
                self.holds = False
            ended = True
        elif ours and (unmute or request.edit is not None):
            raise _rejected(ErrorText("peq_preview_unfinished"))
        if self.state == "other" and (
            request.edit is not None
            or request.command == CMD_PEQ_SLOT
            or (request.command, request.value) == (CMD_PEQ_ENABLE, 1)
        ):
            raise _rejected(ErrorText("peq_preview_other"))
        return ended

    # The steps. Each has the connection for itself.

    @staticmethod
    def _for_usb[T](
        step: Callable[[UsbSession], Awaitable[T]],
    ) -> Callable[[DeviceSession], Awaitable[T]]:
        def on_usb(session: DeviceSession) -> Awaitable[T]:
            if not isinstance(session, UsbSession):
                raise _rejected(ErrorText("peq_preview_unavailable"))
            return step(session)

        return on_usb

    async def _do(
        self,
        step: Callable[[UsbSession], Awaitable[None]],
        starting: Playing | None = None,
    ) -> None:
        """Take a step, which goes on if its caller gives up."""
        task = self._hass.async_create_background_task(
            self._take(step, starting), "topping_control PEQ preview"
        )
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            raise self._error(
                _rejected(ErrorText("entry_stopping")), starting
            ) from None

    def _error(
        self, error: CommunicationError, starting: Playing | None
    ) -> HomeAssistantError:
        """Translate an error, and say if the start has left the device muted."""
        return self._coordinator.connection_error(
            error, None if starting is None else starting.muted
        )

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.debug("PEQ preview: %s", error)
        self.check()

    async def _take(
        self,
        step: Callable[[UsbSession], Awaitable[None]],
        starting: Playing | None,
    ) -> None:
        coordinator = self._coordinator

        async def hold(session: DeviceSession) -> None:
            self.holds = True
            try:
                self._give_way()
                await self._for_usb(step)(session)
            finally:
                self.holds = False

        try:
            async with self._lock:
                await coordinator.async_hold_connection(hold)
        except CommunicationError as error:
            raise self._error(error, starting) from None
        finally:
            if not coordinator.stopping:
                coordinator.async_update_listeners()

    def _spawn(self, step: Awaitable[object]) -> None:
        async def run() -> None:
            # The next check tries it again.
            with suppress(HomeAssistantError):
                await step

        task = self._hass.async_create_background_task(
            run(), "topping_control end of the PEQ preview"
        )
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    @callback
    def _spawn_end(self, playing: Playing, reason: str) -> None:
        self._spawn(self.async_end(playing, reason))

    @staticmethod
    def _cancel(timer: asyncio.TimerHandle | None) -> None:
        if timer is not None:
            timer.cancel()

    def _drop(self, reason: str) -> None:
        """Tell the card that its preview is over. The device is told separately."""
        playing, self._own = self._own, None
        self._cancel(self._expiry)
        self._expiry = None
        if playing is not None:
            reason = self._reason(playing, reason)
            playing.closed = True
            playing.notify({"type": "ended", "reason": reason})

    def _give_way(self) -> None:
        """Let mute and standby go first."""
        if self._coordinator.mute_waits or self._coordinator.standby_waits:
            raise ControlRejected("mute_or_standby_requested", "control", "not_ready")

    async def _settle(self, session: UsbSession, *, again: bool = False) -> None:
        """Require a status that nothing contradicts."""
        monitor = self._coordinator.monitor
        if again or not monitor.settled:
            await monitor.read_again(session)
            session.check_live()
        self._give_way()
        if self._stopping or not self._coordinator.may_edit_peq or not monitor.settled:
            raise _rejected(ErrorText("control_unavailable"))

    def _guard(self, playing: Playing) -> None:
        """Refuse a value unless it is known to go into this preview."""
        self._give_way()
        if self._stopping:
            raise _rejected(ErrorText("entry_stopping"))
        if self._own is not playing or self._overtaken(playing) is not None:
            raise _rejected(ErrorText("peq_preview_ended"), "state_mismatch")
        if not self._coordinator.may_edit_peq or not self._coordinator.monitor.settled:
            raise _rejected(ErrorText("control_unavailable"))
        playing.written_at = self._hass.loop.time()

    def _is_over(self, playing: Playing) -> bool:
        """Whether the device may have stored a value, because something has ended it."""
        return (
            playing.written_at is not None
            and self._hass.loop.time() - playing.written_at < REPORT_LATE
            and self._cause(playing) is not None
        )

    def _reason(self, playing: Playing, reason: str) -> str:
        """Tell the user to check the stored profile, if that is necessary.

        An error already tells it after a change that failed, and saving compares the
        profile.
        """
        if reason in ("connection", "failed", "saved") or not self._is_over(playing):
            return reason
        return "check"

    async def _set_mute(
        self,
        session: UsbSession,
        playing: Playing,
        mute: int,
        policy: Callable[[DeviceStatus], None],
    ) -> DeviceStatus:
        """Mute or unmute for the start, and confirm it with the full status."""

        def check(status: DeviceStatus) -> None:
            self._give_way()
            policy(status)

        def submitted(_: DeviceStatus) -> None:
            # Whether it arrives is not known until the status says so.
            playing.muted = "maybe_still_muted"

        status = await session.set_control(
            CMD_MUTE,
            mute,
            lambda: not self._stopping and self._coordinator.may_edit_peq,
            check,
            submitted,
            verify_on_session=True,
        )
        if playing.muted is not None:
            playing.muted = "stays_muted" if mute else None
        # Publishes it, too, and settles what was reported meanwhile.
        await self._coordinator.monitor.read_again(session)
        session.check_live()
        return status

    async def _start(self, session: UsbSession, playing: Playing) -> None:
        coordinator, peq = self._coordinator, self._coordinator.peq
        if self._own is not None:
            raise _rejected(ErrorText("peq_preview_running"))
        # Always, because the monitor can still expect the last change, for example an
        # unmute, and would take the mute of the start for a mistake.
        await self._settle(session, again=True)
        await session.wait_for_profiles()
        if not session.peq_recent:
            await session.read_peq_for_control()
            await session.wait_for_profiles()
        if not await session.ask_preview():
            self._give_way()
            raise _rejected(ErrorText("peq_preview_unknown"), "deadline")
        if self._is_ours(peq.preview):
            await self._end(session)
            # What was read before that can belong to the preview.
            await session.read_peq_for_control()
            await session.wait_for_profiles()
        if peq.preview is None or peq.preview.active:
            raise _rejected(ErrorText("peq_preview_other"))
        if (stored := peq.shown) is None or peq.stale:
            raise _rejected(ErrorText("peq_unknown"))
        try:
            validate_preview(coordinator.data, stored, coordinator.options)
            writes = preview_writes(stored)
        except ProtocolError as error:
            raise ControlRejected(error.message, "control", error.reason) from None
        if playing.closed:
            raise _rejected(ErrorText("peq_preview_ended"))
        assert self._marks is not None
        begun = PreviewState(True, stored.slot - 1, self._marks, AUDITION)
        playing.begun = begun
        playing.stored = playing.heard = stored

        def may_unmute(status: DeviceStatus) -> None:
            validate_policy(status, CMD_MUTE, 0, coordinator.options)

        # The device may play what an earlier preview has left there until all of it is
        # replaced. So it is muted first, and every end but the last line leaves it
        # muted. If it was muted before, nothing is sent, and it stays muted.
        muted = await self._set_mute(session, playing, 1, may_unmute)

        def still_muted() -> None:
            self._guard(playing)
            if coordinator.data.raw["is_mute"] != 1:
                raise _rejected(ErrorText("device_changed"), "state_mismatch")

        def nothing_else_changed(status: DeviceStatus) -> None:
            still_muted()
            verify_control(muted, status, CMD_MUTE, 1)
            may_unmute(status)

        def peq_on() -> None:
            """The device would turn the PEQ on for the preview."""
            self._give_way()
            if peq.reported.get("enable") != 1:
                raise _rejected(ErrorText("peq_preview_unavailable"))

        try:
            peq_on()
            # Before the first frame, because the result of a lost one is not known.
            self._note(True)
            started = self._hass.loop.time()

            def in_time() -> None:
                still_muted()
                if self._hass.loop.time() - started > START_LIMIT:
                    raise _rejected(ErrorText("peq_preview_ended"), "deadline")

            await session.write_preview_state(begun, peq_on)
            self._own = playing
            self.keep_alive(playing)
            await asyncio.sleep(started + START_PAUSE - self._hass.loop.time())
            await session.fill_preview(writes, in_time)
            # Only this makes it last.
            await session.write_preview_state(begun, in_time, repeated=True)
            # Along with it, the device reports something that only a status can settle.
            await self._settle(session)
            still_muted()
            if playing.muted is not None:
                await self._set_mute(session, playing, 0, nothing_else_changed)
                self._guard(playing)
            # A late report would have arrived by now.
            playing.written_at = None
        except BaseException as error:
            await self._give_up(session, playing, error)
            raise

    async def _change(
        self, session: UsbSession, playing: Playing, edit: PeqEdit
    ) -> None:
        coordinator = self._coordinator
        if self._own is not playing:
            raise _rejected(ErrorText("peq_preview_ended"))
        await self._settle(session)
        assert playing.heard is not None
        try:
            heard, requests = validate_edit(
                coordinator.data, playing.heard, edit, coordinator.options
            )
            writes = session.preview_changes(playing.heard, requests)
        except ProtocolError as error:
            raise ControlRejected(error.message, "control", error.reason) from None
        if not writes:
            return
        written = False

        def guard() -> None:
            nonlocal written
            self._guard(playing)
            written = True

        try:
            await session.write_preview_values(writes, guard)
        except BaseException as error:
            if (
                written
                or not isinstance(error, CommunicationError)
                or error.reason not in ("not_ready", "busy")
            ):
                await self._give_up(session, playing, error)
            raise
        playing.heard = heard

    async def _give_up(
        self, session: UsbSession, playing: Playing, error: BaseException
    ) -> None:
        """End a preview whose contents are not known any more."""
        # A write can fail before the loss of the device is noticed.
        lost = session.failure is not None or not isinstance(error, ControlRejected)
        self._drop("connection" if lost else "failed")
        peq = self._coordinator.peq
        # Known now, but maybe not after the next question.
        over = self._is_over(playing)
        peq.stale = True
        if not isinstance(error, Exception):
            return
        if session.failure is not None:
            if over:
                raise _rejected(ErrorText("peq_preview_maybe_stored"))
            return
        try:
            # Mute goes first, and the preview is ended after it.
            self._give_way()
            answered = await session.ask_preview()
            if playing.written_at is not None:
                over = over or not (answered and self._is_ours(peq.preview))
            await self._end(session)
        except CommunicationError as failed:
            _LOGGER.debug("The PEQ preview goes on for now: %s", failed)
            if over:
                raise _rejected(ErrorText("peq_preview_maybe_stored")) from None
            return
        if over:
            await self._compare(session, playing)

    async def _compare(self, session: UsbSession, playing: Playing) -> None:
        """Tell the user if a value may have been stored, because the preview was over.

        The device needs a moment to report the end, and a value can be sent in it.
        """
        peq, before = self._coordinator.peq, playing.stored
        try:
            await session.wait_for_profiles()
            await session.read_peq_for_control()
        except CommunicationError as failed:
            _LOGGER.debug("The profile was not compared: %s", failed)
            raise _rejected(ErrorText("peq_preview_maybe_stored")) from None
        now = peq.shown
        if now is None or before is None or now.slot != before.slot:
            raise _rejected(ErrorText("peq_preview_maybe_stored"))
        if now.settings != before.settings:
            raise _rejected(ErrorText("peq_preview_stored"))

    async def _end(self, session: UsbSession) -> None:
        """Make the device play the stored profile, unless the preview is not ours."""
        peq = self._coordinator.peq
        try:
            if not await session.ask_preview():
                raise _rejected(ErrorText("peq_preview_unfinished"), "deadline")
            if self._is_ours(preview := peq.preview):
                assert preview is not None
                await session.write_preview_state(
                    PreviewState(False, 0, (0, 0)), lambda: None
                )
            if peq.preview is None or self._is_ours(peq.preview):
                raise _rejected(ErrorText("peq_preview_unfinished"), "state_mismatch")
        except CommunicationError as error:
            if session.failure is None:
                self._try_later()
                if peq.control_waiting.is_set():
                    self._give_way()
            _LOGGER.debug("The PEQ preview was not ended: %s", error)
            raise
        self._note(False)
        # Everything is read again before the next change.
        peq.stale = True
        self._coordinator.monitor.request_refresh()

    def _try_later(self) -> None:
        def retry() -> None:
            self._retry = None
            self.check()

        self._cancel(self._retry)
        self._retry = None
        if not self._stopping:
            waits = 0 if self._coordinator.peq.control_waiting.is_set() else RETRY
            self._retry = self._hass.loop.call_later(waits, retry)

    async def async_stop(self) -> None:
        """End a preview within a short time, while the connection is still there."""
        first, self._stopping = not self._stopping, True
        self._cancel(self._retry)
        self._retry = None
        peq = self._coordinator.peq
        if first and self._own is not None:
            self._spawn_end(self._own, "stopping")
        elif (
            first
            and self._coordinator.control_enabled
            and peq.previews
            and (self._noted or self._is_ours(peq.preview))
        ):
            self._spawn(self._do(self._end))
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=STOP_TIMEOUT)
        tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)
        self._drop("stopping")
