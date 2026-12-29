"""Entry-owned persistent monitoring and reconciliation scheduling."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from types import MappingProxyType
from typing import TYPE_CHECKING

from .connection import async_look_at_usb
from .control import depends_on_peq, is_baseline_fresh, recalls_peq
from .errors import ErrorText
from .protocol import (
    CMD_APTX,
    CMD_INPUT,
    CMD_MUTE,
    CMD_OUTPUT,
    CMD_PEQ_SLOT,
    CMD_STATUS,
    CMD_USB_MODE,
    CMD_VOLUME,
    CONTROL_ARGUMENTS,
    PEQ_COMMANDS,
    PEQ_FIELDS,
    PROFILE_COMMANDS,
    ROUTING_FIELDS,
    SAVE_COMMANDS,
    SCENE_COMMANDS,
    DeviceStatus,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
    validate_control_status,
    verify_control,
)
from .transport import (
    BACKOFF,
    BLUETOOTH,
    BLUETOOTH_RESTART_DELAY,
    BLUETOOTH_UNSTABLE,
    CONTROL_WAIT_TIMEOUT,
    RECALL_SETTLE,
    RECALLED_FIELDS,
    RESPONSE_TIMEOUT,
    SCENE_SETTLE,
    USB,
    USB_ANSWER_DELAY,
    USB_RESTART_DELAY,
    Capabilities,
    CommunicationError,
    ControlRejected,
    DeviceSession,
    EditPlan,
    Recall,
    Target,
    async_persistent_session,
    capabilities_of,
    create_session,
    queries_peq,
)

if TYPE_CHECKING:
    from .coordinator import ToppingCoordinator

_LOGGER = logging.getLogger(__name__)
STABLE_SECONDS = 60
INITIAL_TIMEOUT = 60
MIN_REQUEST_INTERVAL = 2
EVENT_DEBOUNCE = 0.5
MAX_EVENT_DELAY = 2
# How long to wait for another step of a dragged volume over Bluetooth. A status takes
# about 1.3 s there, and a step that comes at its beginning would be refused.
MOVE_DEBOUNCE = 1.5
# Recorded: a wake at the device ends mute without an event, and the status reports
# that up to about a second later.
WAKE_SETTLE = 1.5
# Between two looks at whether the DAC is on USB.
PRESENCE_INTERVAL = 2
# A look normally takes milliseconds. Nothing else waits longer for it.
PRESENCE_TIMEOUT = 2
# Recorded: for about 0.1 s after the DAC appears, the system does not let it be opened.
# With this time, the second attempt is made before a refusal counts.
USB_READY_TIME = 3
# How long the preferred connection must be there without a break before a return.
RETURN_AFTER = 60
# How long to wait after a return that failed: at first, and at most.
RETURN_WAITS = (300, 3600)
# Why the monitor itself ends a healthy connection.
RETURNING = "preferred_connection"


class PersistentMonitor:
    """Keep one connection alive and reconcile independently of push traffic."""

    def __init__(self, coordinator: ToppingCoordinator, interval: int) -> None:
        self.coordinator = coordinator
        self.interval = interval
        # The connections that may be used, the preferred one first.
        self.targets = coordinator.targets
        # The connection that is used, or tried next.
        self.target = self.targets[0]
        # How often another connection took over from the last one that worked.
        self.switches = 0
        self._last_ready: Target | None = None
        # Each connection has its own waiting time, so that a lost one never delays
        # the other, and two bad ones cannot replace each other all the time.
        self._not_before = dict.fromkeys(self.targets, 0.0)
        self._failures = dict.fromkeys(self.targets, 0)
        # What was seen of the preferred connection while the other one is used.
        self._presence: object = None
        self._present_since = self._presence_due = 0.0
        # What was on USB at the last look, and when it was not this DAC.
        self._usb_seen: object = None
        self._usb_other: object = None
        # Since when it is there, or 0 if that was before the start.
        self._usb_since = 0.0
        self._look: asyncio.Task[object] | None = None
        # Whether a new USB mode restarts the interface, until a status or the deadline.
        self._usb_restarting = self._usb_back = False
        self._usb_deadline = 0.0
        # None if it is not known, and empty if there was nothing.
        self._usb_before: object = None
        # From the return to the preferred connection until that one is stable.
        self._returning = False
        self._return_at = 0.0
        self._return_wait = RETURN_WAITS[0]
        # Until then, a failure of Bluetooth belongs to a new aptX setting.
        self._bluetooth_unstable = 0.0
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._first: asyncio.Future[DeviceStatus | CommunicationError] = (
            self._loop.create_future()
        )
        self._task: asyncio.Task[None] | None = None
        self._session: DeviceSession | None = None
        self._ready = False
        self._stopping = False
        self._manual_used = False
        self._expedite = False
        self._retry_waiting = False
        self._healthy_since: float | None = None
        self._manual_refresh = False
        self._event_first: float | None = None
        self._event_due: float | None = None
        self._requesting = False
        self._operation = asyncio.Lock()
        self._controlling = False
        self._control_reconciling = False
        # Another setting than the volume was changed during such a reading.
        self._setting_changed = False
        self._request_events: dict[str, int] = {}
        self._routing_dirty = False
        self._routing_during_request = False
        self._control_dirty = False
        self._wake_settled_at = 0.0
        self._pending_control_baseline: DeviceStatus | None = None
        # It is the result of a dragged volume, which more steps may follow.
        self._moved = False
        self._full_status_at: float | None = None
        # What the entities were told last.
        self._followed = False
        self._last_retrieve_at = 0.0
        # The unconfirmed command for which a status was read when its time was over.
        self._confirmation_read: float | None = None
        self._last_peq_at = 0.0
        self._event_during_control = False

    @property
    def capabilities(self) -> Capabilities:
        """What the open connection can do, or the next one while there is none."""
        if self._session is not None:
            return self._session.capabilities
        return capabilities_of(self.target)

    @property
    def _baseline_max_age(self) -> float:
        return self.interval + RESPONSE_TIMEOUT + MIN_REQUEST_INTERVAL

    def _baseline_fresh(self) -> bool:
        """Whether the last full status is clean and recent enough to act on."""
        return is_baseline_fresh(
            now=self._loop.time(),
            full_status_at=self._full_status_at,
            dirty=self._control_dirty,
            max_age=self._baseline_max_age,
        )

    @property
    def _dragging(self) -> bool:
        """Whether a dragged volume waits for the one status after its last step."""
        return self._moved and self._pending_control_baseline is not None

    @property
    def follows_drag(self) -> bool:
        """Whether the open connection is fast enough for a volume that is dragged.

        Over Bluetooth, only while a step needs no status before it. That takes longer
        than a step may wait, so the drag would end without any change.
        """
        if not self._ready or self._session is None or not self._session.follows_drag:
            return False
        return self.target.kind == USB or (
            self._baseline_fresh()
            and (self._pending_control_baseline is None or self._moved)
        )

    @property
    def settled(self) -> bool:
        """Whether nothing contradicts the last full status, which is recent enough."""
        return self._baseline_fresh()

    async def start(self) -> DeviceStatus:
        """Require initial validation before entry setup can succeed."""
        self._task = self.coordinator.hass.async_create_background_task(
            self._run(), "TOPPING Control persistent monitoring"
        )
        try:
            result = await asyncio.wait_for(
                self._first, timeout=INITIAL_TIMEOUT * len(self.targets)
            )
        except TimeoutError:
            raise CommunicationError("status_deadline", "session", "deadline") from None
        if isinstance(result, CommunicationError):
            raise result
        if not self._ready:
            raise CommunicationError("session_lost", "session", "disconnected")
        return self.coordinator.data

    def request_refresh(self) -> None:
        """Coalesce native update requests with any outstanding status request."""
        if self._ready and not self._stopping and not self._requesting:
            self._manual_refresh = True
            self._wake.set()

    def reconnect(self) -> None:
        """Release a healthy session or expedite one attempt during recovery."""
        if self._stopping:
            return
        if self._ready and self._session is not None:
            self._session.invalidate("manual_reconnect")
            self._manual_used = True
        elif not self._manual_used and self._retry_waiting:
            self._manual_used = True
            self._expedite = True
            self._wake.set()

    async def stop(self) -> None:
        """Fence notifications, then cancel and settle the session owner."""
        self._stopping = True
        if self._session is not None:
            self._session.invalidate("stopping")
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._look is not None:
            self._look.cancel()

    def _note_stable(self) -> None:
        """Forget earlier failures of a connection that has lasted long enough."""
        self._failures[self.target] = 0
        self._manual_used = False
        if self.target == self.targets[0]:
            self._returning = False
            self._return_wait = RETURN_WAITS[0]

    def _on_lost(self) -> None:
        self.coordinator.invalidate_pending_volume()
        if self._pending_control_baseline is not None:
            _LOGGER.debug(
                "Session lost before post-control status verification completed"
            )
            self._pending_control_baseline = None
        self._full_status_at = None
        self.coordinator.peq.clear()
        self.coordinator.media.lost()
        if (
            self._ready
            and self._healthy_since is not None
            and self._loop.time() - self._healthy_since >= STABLE_SECONDS
        ):
            self._note_stable()
        self._ready = False
        self._wake.set()
        if self.coordinator.last_update_success and self.coordinator.data is not None:
            if not self._stopping and self._session is not None:
                _LOGGER.info(
                    "%s is unavailable: %s",
                    self.coordinator.name,
                    self._session.failure,
                )
            self.coordinator.last_update_success = False
            self.coordinator.async_update_listeners()

    def _publish(self, status: DeviceStatus) -> None:
        if not self._ready or self._stopping:
            return
        coordinator = self.coordinator
        status = coordinator.media.mask(status)
        if not coordinator.last_update_success or coordinator.data != status:
            coordinator.async_set_updated_data(status)

    def _schedule_event_refresh(self) -> None:
        now = self._loop.time()
        if self._event_first is None:
            self._event_first = now
        self._event_due = min(now + EVENT_DEBOUNCE, self._event_first + MAX_EVENT_DELAY)
        self._wake.set()

    def _schedule_post_control_refresh(self, delay: float) -> None:
        now = self._loop.time()
        if self._control_dirty and self._event_due is not None:
            self._wake.set()
            return
        self._event_first = now
        self._event_due = now + delay
        self._wake.set()

    def _update_pending_control_baseline(self, field: str, value: int) -> None:
        if self._pending_control_baseline is None:
            return
        updated = DeviceStatus(
            MappingProxyType({**self._pending_control_baseline.raw, field: value})
        )
        try:
            validate_control_status(updated)
        except ProtocolError:
            self._pending_control_baseline = None
        else:
            self._pending_control_baseline = updated

    def _on_unrecognised(self, event: UnrecognisedEvent) -> None:
        if self._stopping:
            return
        if (
            event.command == CMD_STATUS
            and not self._controlling
            and not self._control_reconciling
            and self._session is not None
            and self._session.awaiting_status
        ):
            # The outstanding reply follows this unsolicited status and settles it.
            # Another request could otherwise repeat the exchange indefinitely.
            return
        if not self._controlling:
            self.coordinator.invalidate_pending_volume()
        self._event_during_control |= self._controlling
        self._control_dirty = True
        self._routing_dirty = True
        if self._requesting:
            self._routing_during_request = True
        self._pending_control_baseline = None
        if not self._controlling or self._requesting:
            self._schedule_event_refresh()

    def _on_event(self, event: StatusEvent) -> None:
        if self._stopping:
            return
        if event.field in PEQ_FIELDS:
            self.coordinator.peq.report(event.field, event.value)
            if self._ready:
                self.coordinator.async_update_listeners()
            if event.field == "enable":
                # Never in the full status, so a refresh could not confirm it.
                return
        if event.field == "mode" and event.value == 1:
            # The device may return to Preamp before the next full status.
            self.coordinator.note_dac_mode()
        status = self.coordinator.data
        if (
            event.field in RECALLED_FIELDS
            and event.field != "volume"
            and (status is None or status.raw.get(event.field) != event.value)
        ):
            self._setting_changed = True
        if (
            event.field == "is_on"
            and event.value == 1
            and not self._controlling
            and (status is None or status.raw.get("is_on") == 0)
        ):
            self._wake_settled_at = self._loop.time() + WAKE_SETTLE
            self._control_dirty = True
            self._schedule_event_refresh()
        input_options = status.raw.get("input_options") if status is not None else None
        coupled_route = event.field in ROUTING_FIELDS and (
            event.field != "input_type"
            or status is None
            or status.raw.get("volume_memory_mode") not in (1, 2)
            or type(input_options) is not int
            or event.value not in range(4)
            or not input_options & (1 << event.value)
            # Recalls a volume for another reason, for example after DAC mode.
            or self.coordinator.recalls(status, CMD_INPUT, event.value)
        )
        route = {"input_type": CMD_INPUT, "output_type": CMD_OUTPUT}.get(event.field)
        recalled = (
            route is not None
            and status is not None
            and recalls_peq(status, route)
            and status.raw.get(event.field) != event.value
        )
        if recalled:
            # The device does not always report that this also changed the slot.
            self.coordinator.peq.stale = True
            if not self._controlling:
                self._schedule_event_refresh()
        if not self._controlling and (
            coupled_route
            or (
                event.field
                in (
                    "is_on",
                    "is_mute",
                    "volume",
                    "input_type",
                    "headphone_gain",
                    "peq_index",
                )
                and self.coordinator.data is not None
                and self.coordinator.data.raw.get(event.field) != event.value
            )
        ):
            self.coordinator.invalidate_pending_volume()
        if coupled_route:
            self._routing_dirty = True
            if self._requesting:
                self._routing_during_request = True
        # The decoder bounds volume to 0-198; at the 1 dB step the verified
        # range is 0-99, so a larger value is never published.
        invalid_volume = (
            event.field == "volume"
            and status is not None
            and status.raw.get("step") == 1
            and event.value > 99
        )
        # The status after a completed control is newer than an event before it.
        self._event_during_control |= self._controlling
        if event.reconcile or coupled_route or invalid_volume:
            self._control_dirty = True
            self._pending_control_baseline = None
            if not self._controlling:
                self._request_events.pop(event.field, None)
                self._schedule_event_refresh()
            return
        if self._controlling:
            return
        if self._requesting:
            self._request_events[event.field] = event.value
        if not self._ready or (
            event.field in ("volume", "headphone_gain") and self._routing_dirty
        ):
            return
        status = self.coordinator.data
        if status.raw.get(event.field) != event.value:
            if event.field == "is_on":
                self._control_dirty = True
                self._pending_control_baseline = None
            else:
                self._update_pending_control_baseline(event.field, event.value)
            self._publish(
                DeviceStatus(MappingProxyType({**status.raw, event.field: event.value}))
            )
            if event.field == "is_on":
                self._schedule_event_refresh()

    async def set_control(
        self,
        command: int,
        value: int,
        authorised: Callable[[], bool],
        policy: Callable[[DeviceStatus], None],
        submitted: Callable[[DeviceStatus], None],
        deadline: float,
        context: DeviceStatus,
        reuse_until: float,
        recall: Recall | None = None,
        edit: EditPlan | None = None,
        *,
        moves: bool = False,
    ) -> DeviceStatus:
        """Operate immediately on a clean session or reconcile pending events first."""
        session = self._session
        if session is None or not self._ready:
            raise CommunicationError("no_session", "control", "not_ready")
        try:
            with self.coordinator.peq.let_pass(not depends_on_peq(command, value)):
                async with asyncio.timeout_at(
                    min(deadline, self._loop.time() + CONTROL_WAIT_TIMEOUT)
                ):
                    await self._operation.acquire()
        except TimeoutError:
            raise CommunicationError("retrieval_active", "control", "busy") from None
        was_submitted = self._event_during_control = False
        try:
            if self._stopping or self._session is not session or not self._ready:
                raise CommunicationError("session_changed", "control", "not_ready")
            session.check_live()
            if not authorised():
                raise ControlRejected("authorisation_ended", "control", "not_ready")
            reconciled = False
            if (
                self._control_dirty
                or (
                    (command != CMD_MUTE or value == 0)
                    and self._pending_control_baseline is not None
                    and not (moves and self._moved)
                )
                or (command == CMD_MUTE and not self._baseline_fresh())
                or (
                    depends_on_peq(command, value)
                    and self.coordinator.peq.stale
                    and queries_peq(self.coordinator.peq, self.coordinator.data)
                )
            ):
                self._control_reconciling = True
                self._setting_changed = False
                # Mute and standby must not wait for something they do not need.
                await self._retrieve_locked(
                    session, read_peq=depends_on_peq(command, value)
                )
                reconciled = True
                if self._stopping or self._session is not session or not self._ready:
                    raise CommunicationError("session_changed", "control", "not_ready")
                session.check_live()
                if self._control_dirty and (moves or not self._setting_changed):
                    # Nothing was written. The knob may still be turning, and the refresh
                    # that follows shows the end.
                    if depends_on_peq(command, value):
                        # The slot can have changed while the filters were read.
                        self.coordinator.peq.stale = True
                    raise ControlRejected(
                        ErrorText("device_changed"), "control", "state_mismatch"
                    )
                if self._control_dirty:
                    session.invalidate("state_mismatch")
                    raise CommunicationError(
                        "reconciliation_pending", "control", "state_mismatch"
                    )
            # Mute and volume share the fast cached path while the full-status
            # baseline remains clean and within its monotonic freshness bound. The
            # device reports every change of what their checks need.
            reuse_clean = command in (CMD_MUTE, CMD_VOLUME) and self._baseline_fresh()
            # The status that confirmed the change before this one.
            reuse_previous = (
                self._loop.time() < reuse_until and self.coordinator.data == context
            )
            baseline = (
                self.coordinator.data
                if reconciled or reuse_clean or reuse_previous
                else None
            )
            if edit is not None and (
                command in PROFILE_COMMANDS
                or not session.peq_recent
                or session.peq_busy
            ):
                # The filters are read too or waited for, and the status must be as new.
                baseline = None
            counts_slots = (
                command == CMD_PEQ_SLOT
                and depends_on_peq(command, value)
                and not session.peq_recent
            )
            if counts_slots:
                baseline = None
            baseline_verified = reconciled or self._pending_control_baseline is None

            def authorised_at_submission() -> bool:
                return authorised() and (
                    reconciled
                    or baseline is None
                    or (reuse_clean and self._baseline_fresh())
                    # Only for the first of several writes. After it, the age of the
                    # status and the events are checked.
                    or (
                        reuse_previous
                        and (was_submitted or self._loop.time() < reuse_until)
                    )
                )

            self._controlling = True

            def mark_submitted(before: DeviceStatus) -> None:
                nonlocal was_submitted
                was_submitted = True
                submitted(before)

            if edit is not None:
                try:
                    after = await session.edit_peq(
                        edit,
                        authorised_at_submission,
                        mark_submitted,
                        baseline=baseline,
                    )
                except ControlRejected:
                    if was_submitted:
                        # The result is not as planned.
                        self._read_everything_again()
                    raise
            elif moves:
                try:
                    after = await session.move_volume(
                        value,
                        authorised_at_submission,
                        policy,
                        mark_submitted,
                        baseline=baseline,
                    )
                except ControlRejected:
                    if was_submitted:
                        # The knob may still be turning.
                        self._read_everything_again()
                    raise
            elif command in SAVE_COMMANDS:
                after = await session.save_scene(
                    command, authorised, policy, mark_submitted
                )
            elif recall is not None:
                try:
                    after = await session.recall(
                        command,
                        value,
                        authorised,
                        policy,
                        mark_submitted,
                        recall.unmute_policy,
                    )
                except ControlRejected as error:
                    if was_submitted and error.status is not None:
                        # The change was made and read back; only unmuting was refused.
                        self._settle_control()
                    raise
            else:
                try:
                    after = await session.set_control(
                        command,
                        value,
                        authorised_at_submission,
                        policy,
                        mark_submitted,
                        baseline=baseline,
                        baseline_verified=baseline_verified,
                        read_peq=counts_slots,
                        volume_may_differ=command == CMD_VOLUME,
                    )
                except ControlRejected:
                    if was_submitted:
                        # The knob may still be turning.
                        self._read_everything_again()
                    raise
            if command in PEQ_COMMANDS:
                self.coordinator.peq.report(CONTROL_ARGUMENTS[command][0], value)
            if (command == CMD_MUTE or moves) and was_submitted:
                self._pending_control_baseline = after
                self._moved = moves
                self._schedule_post_control_refresh(
                    MOVE_DEBOUNCE
                    if moves and self.target.kind == BLUETOOTH
                    else EVENT_DEBOUNCE
                )
            elif command != CMD_MUTE and command not in SAVE_COMMANDS:
                self._settle_control()
                if command == CMD_VOLUME:
                    # Confirmed with a full status, so another drag can follow.
                    self._full_status_at = self._loop.time()
            return after
        finally:
            self._controlling = self._control_reconciling = False
            if self.coordinator.confirmation_ends is not None:
                # The monitor has to read a status when the time is over.
                self._wake.set()
            if was_submitted and session.failure is not None:
                self.coordinator.note_lost_change(
                    SCENE_SETTLE if command in SCENE_COMMANDS else RECALL_SETTLE
                )
            if was_submitted and command == CMD_APTX:
                self._bluetooth_unstable = self._loop.time() + BLUETOOTH_UNSTABLE
                if self.target.kind != BLUETOOTH:
                    self._hold_bluetooth(self._loop.time() + BLUETOOTH_RESTART_DELAY)
            if self._event_during_control and (
                not was_submitted or command in SAVE_COMMANDS
            ):
                # No status was read after this event, which nothing else shows.
                if depends_on_peq(command, value):
                    self.coordinator.peq.stale = True
                self._read_everything_again()
            if was_submitted and command == CMD_USB_MODE and self.target.kind == USB:
                # Also if its result is unknown.
                self._usb_restarting = session.failure is not None
                self._usb_back = False
                self._usb_deadline = self._loop.time() + USB_RESTART_DELAY
                self._usb_before = self._usb_seen or None
            self._operation.release()

    async def hold(self, work: Callable[[DeviceSession], Awaitable[None]]) -> None:
        """Keep the connection for several commands that change no safety setting.

        Events are handled as usual meanwhile, but no status is read in between.
        """
        session = self._session
        if session is None or not self._ready:
            raise CommunicationError("no_session", "control", "not_ready")
        try:
            with self.coordinator.peq.let_pass(True):
                async with asyncio.timeout(CONTROL_WAIT_TIMEOUT):
                    await self._operation.acquire()
        except TimeoutError:
            raise CommunicationError("retrieval_active", "control", "busy") from None
        try:
            if self._stopping or self._session is not session or not self._ready:
                raise CommunicationError("session_changed", "control", "not_ready")
            await work(session)
        finally:
            self._operation.release()

    async def read_again(self, session: DeviceSession) -> None:
        """Read the status while the connection is held."""
        self._control_reconciling = True
        try:
            await self._retrieve_locked(session, read_peq=False)
        finally:
            self._control_reconciling = False

    def _read_everything_again(self) -> None:
        """Rely on nothing that is known until the next full status."""
        self._control_dirty = True
        self._pending_control_baseline = None
        self._schedule_event_refresh()

    def _settle_control(self) -> None:
        """A full status followed the control, so its events are reconciled."""
        self._pending_control_baseline = None
        self._control_dirty = False
        self._routing_dirty = False
        if queries_peq(self.coordinator.peq, self.coordinator.data) and (
            self.coordinator.peq.stale
        ):
            # Another slot was reported after the filters were read.
            self._schedule_event_refresh()

    async def _retrieve(self, session: DeviceSession) -> None:
        async with self._operation:
            initial = not self._ready
            # The PEQ takes so long that a drag would end.
            await self._retrieve_locked(
                session, read_peq=not self._dragging or self.coordinator.peq.stale
            )
            if (
                initial
                and self._ready
                and queries_peq(self.coordinator.peq, self.coordinator.data)
            ):
                # After the status, so that monitoring does not depend on it.
                await self._read_peq(session)

    async def _read_peq(self, session: DeviceSession) -> None:
        if await session.read_peq():
            self._last_peq_at = self._loop.time()

    async def _retrieve_locked(
        self, session: DeviceSession, *, read_peq: bool = True
    ) -> None:
        """Preserve newer event values and reconcile the coupled routing and volume."""
        while (  # noqa: ASYNC110 - another wake can extend the time meanwhile.
            delay := self._wake_settled_at - self._loop.time()
        ) > 0:
            await asyncio.sleep(delay)
        self._requesting = True
        self._request_events.clear()
        self._routing_during_request = False
        self._manual_refresh = False
        self._event_first = self._event_due = None
        peq, known = self.coordinator.peq, self.coordinator.data_or_none
        peq_read_at = self._last_peq_at
        try:
            if (
                read_peq
                and self._ready
                and known is not None
                and (
                    peq.stale or self._loop.time() - self._last_peq_at >= self.interval
                )
                and queries_peq(peq, known)
            ):
                # The status must be the most recent of the two.
                if self._control_reconciling:
                    await session.read_peq_for_control()
                    self._last_peq_at = self._loop.time()
                else:
                    await self._read_peq(session)
            status = await session.read_status()
            if (
                known is not None
                and known.raw.get("is_on") == 0
                and status.raw.get("is_on") == 1
                and status.raw.get("is_mute") == 1
            ):
                # A wake that no event has reported yet.
                await asyncio.sleep(WAKE_SETTLE)
                status = await session.read_status()
            raw = dict(status.raw)
            if self._routing_during_request:
                # A request already in flight cannot reconcile the latest switch.
                self._schedule_event_refresh()
                if not self._ready:
                    return
                for field in (*ROUTING_FIELDS, "volume", "headphone_gain"):
                    if field in self.coordinator.data.raw:
                        raw[field] = self.coordinator.data.raw[field]
                    else:
                        raw.pop(field, None)
            for field, value in self._request_events.items():
                # Every change of the sampling rate is reported, sometimes in a
                # burst, so another read is not needed and would hold up controls.
                if raw.get(field) != value and field != "sampling":
                    self._schedule_event_refresh()
                if field not in ("volume", "headphone_gain") or not self._routing_dirty:
                    raw[field] = value
            if not self._routing_during_request:
                self._routing_dirty = False
            if not self._routing_dirty and self._event_due is None:
                self._control_dirty = False
            session.check_live()
            result = DeviceStatus(MappingProxyType(raw))
            previous = self.coordinator.data_or_none
            if previous is not None and (
                previous.raw.get("peq_memory_mode") != raw.get("peq_memory_mode")
            ):
                # The recalled slot is not reported, unlike the on/off state.
                peq.forget_slot()
                self._schedule_event_refresh()
            elif (
                previous is not None
                and self._last_peq_at == peq_read_at
                and any(
                    recalls_peq(previous, command)
                    and previous.raw.get(field) != raw.get(field)
                    for command, field in (
                        (CMD_INPUT, "input_type"),
                        (CMD_OUTPUT, "output_type"),
                    )
                )
            ):
                peq.stale = True
                self._schedule_event_refresh()
            if (
                self._pending_control_baseline is not None
                and not self._routing_during_request
            ):
                expected = self._pending_control_baseline
                self._pending_control_baseline = None
                expected_mute = expected.raw["is_mute"]
                assert type(expected_mute) is int
                try:
                    verify_control(expected, result, CMD_MUTE, expected_mute)
                except ProtocolError as error:
                    _LOGGER.debug(
                        "Mute reconciliation verification failed (%s): %s",
                        error.reason,
                        error,
                    )
                    session.invalidate(error.reason)
                    raise CommunicationError(
                        "verification_failed", "control", error.reason
                    ) from None
            now = self._loop.time()
            self._last_retrieve_at = now
            if not self._control_dirty:
                self._full_status_at = now
            if not self._ready:
                self._ready = True
                self._usb_restarting = False
                self._healthy_since = now
                if self._last_ready not in (None, self.target):
                    self.switches += 1
                    _LOGGER.info(
                        "%s now uses %s", self.coordinator.name, self.target.kind
                    )
                self._last_ready = self.target
                _LOGGER.debug("Persistent monitoring validated and available")
            self.coordinator.note_answer()
            self.coordinator.reconcile_volume_context(result)
            self.coordinator.note_dac_route(result)
            recovered = (
                not self._control_dirty
                and self._event_due is None
                and self.coordinator.confirm_pending(result)
            )
            if recovered:
                self.coordinator.async_set_updated_data(result)
            else:
                self._publish(result)
            if not self._first.done():
                self._first.set_result(result)
        finally:
            self._requesting = False

    async def _wait(self, delay: float) -> None:
        """Wake early on a notification, manual request or session loss."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), timeout=delay)
        self._wake.clear()

    def _until_presence(self, delay: float) -> float:
        """Shorten a wait if the preferred connection is looked for meanwhile."""
        if self.target == self.targets[0]:
            return delay
        return min(delay, max(0, self._presence_due - self._loop.time()))

    async def _may_return(self) -> bool:
        """Whether the preferred connection should replace the present one now."""
        if self.target == self.targets[0] or self._loop.time() < self._presence_due:
            return False
        presence = await self._look_for(self.targets[0])
        now = self._loop.time()
        self._presence_due = now + PRESENCE_INTERVAL
        if not presence or presence != self._presence:
            self._presence, self._present_since = presence, now
            return False
        return (
            now - self._present_since >= RETURN_AFTER
            and now >= max(self._return_at, self._not_before[self.targets[0]])
            # Nothing below waits, so no change can start before the connection ends.
            and not self._control_dirty
            and self._pending_control_baseline is None
            and self._event_due is None
            and self.coordinator.idle
        )

    async def _monitor(self, session: DeviceSession) -> None:
        await self._retrieve(session)
        while True:
            session.check_live()
            now = self._loop.time()
            if self._followed != self.follows_drag:
                self._followed = not self._followed
                self.coordinator.async_update_listeners()
            if (
                self._healthy_since is not None
                and now - self._healthy_since >= STABLE_SECONDS
            ):
                self._note_stable()
            if await self._may_return():
                session.invalidate(RETURNING)
                continue
            deadlines: list[float] = []
            entry = self.coordinator.config_entry
            assert entry is not None
            if not entry.pref_disable_polling and not (
                self._dragging and self._event_due is not None
            ):
                # Not between two steps of a drag. The status after the last one is due.
                deadlines.append(self._last_retrieve_at + self.interval)
            if self._manual_refresh:
                deadlines.append(now)
            ends = self.coordinator.confirmation_ends
            if ends is not None and ends != self._confirmation_read:
                # Otherwise control stays closed until the next poll or event.
                deadlines.append(ends)
            if self._event_due is not None:
                deadlines.append(self._event_due)
            if not deadlines:
                # Recheck the system preference without sending a BLE request.
                delay: float = self.interval
                if self._followed and self._full_status_at is not None:
                    # The entities show when the status is too old for a drag.
                    remaining = self._full_status_at + self._baseline_max_age - now
                    if remaining >= 0:
                        delay = min(delay, remaining + 0.01)
                await self._wait(self._until_presence(delay))
                continue
            due = max(min(deadlines), self._last_retrieve_at + MIN_REQUEST_INTERVAL)
            if due > now:
                await self._wait(self._until_presence(due - now))
                continue
            if ends is not None and now >= ends:
                self._confirmation_read = ends
            await self._retrieve(session)

    async def _look_for(self, target: Target) -> object:
        """Return a false value if an attempt to connect is of no use."""
        if target.kind != USB:
            # Only an attempt shows whether the device is there.
            return True
        try:
            presence = await self._look_at_usb()
        except Exception as error:
            # Never a reason to give up Bluetooth.
            _LOGGER.debug("Looking for USB failed: %s", type(error).__name__)
            return None
        if self._usb_restarting and (presence or ()) != self._usb_before:
            known = self._usb_before is not None
            self._usb_before = presence or ()
            if presence and known:
                self._not_before[target] = now = self._loop.time()
                if not self._usb_back:
                    _LOGGER.debug("USB is back after the new USB mode")
                    self._usb_back = True
                    # The first attempt can be too early.
                    self._usb_deadline = now + USB_ANSWER_DELAY
                    self._hold_bluetooth(self._usb_deadline)
        if not presence:
            # What is connected next can be this DAC, even if it looks the same.
            self._usb_other = None
            self.coordinator.note_usb_solved()
        elif presence == self._usb_other:
            # Only opening it shows which DAC it is, so once is enough.
            self.coordinator.note_usb_solved()
            return None
        if presence != self._usb_seen and self._first.done():
            self._usb_since = self._loop.time()
        self._usb_seen = presence
        return presence

    async def _look_at_usb(self) -> object:
        """Look for a DAC on USB, but wait only a limited time."""
        if self._look is not None and not self._look.done():
            # It can occupy a thread, so another one must not be started.
            raise TimeoutError
        self._look = look = self.coordinator.hass.async_create_background_task(
            async_look_at_usb(self.coordinator.hass),
            "TOPPING Control look at USB",
        )
        await asyncio.wait((look,), timeout=PRESENCE_TIMEOUT)
        if not look.done() or look.cancelled():
            raise TimeoutError
        return look.result()

    async def _present_targets(self) -> list[Target]:
        """Return the connections that are worth an attempt."""
        return [item for item in self.targets if await self._look_for(item)]

    def _use(self, target: Target) -> None:
        """Choose the next connection, on which nothing of the last one counts."""
        if target == self.target:
            return
        self.target = target
        self.coordinator.drop_requests()

    def _hold_bluetooth(self, until: float) -> None:
        """Do not try Bluetooth while the device restarts one of its connections."""
        for target in self.targets:
            if target.kind == BLUETOOTH:
                self._not_before[target] = max(self._not_before[target], until)

    def _is_expected(self, error: CommunicationError) -> bool:
        """Whether a failure belongs to a restart, so that it is no problem to report."""
        now = self._loop.time()
        if self.target.kind == BLUETOOTH:
            return now < self._bluetooth_unstable
        return (
            error.reason == "usb_no_access" and now - self._usb_since < USB_READY_TIME
        )

    def _note_attempt_failed(self, ended_by: str | None, expected: bool) -> None:
        """Decide when the connection that has just ended may be tried again."""
        now = self._loop.time()
        restarting = self._usb_restarting and now < self._usb_deadline
        if restarting and self.target.kind == USB:
            # Expected, so it counts neither as a failure nor as a failed return. Until
            # the deadline, Bluetooth waits, and USB is tried as soon as it is back.
            self._returning = False
            due = self._usb_deadline
            self._hold_bluetooth(due)
            if self._usb_back:
                due = now + (PRESENCE_INTERVAL if expected else BACKOFF[0])
            self._not_before[self.target] = due
            return
        delay: float
        if ended_by == "bluetooth_restart":
            # Expected, so it does not count as a failure.
            delay = BLUETOOTH_RESTART_DELAY
        elif expected:
            delay = PRESENCE_INTERVAL if self.target.kind == USB else BACKOFF[0]
        else:
            failures = self._failures[self.target]
            delay = BACKOFF[failures]
            self._failures[self.target] = min(failures + 1, len(BACKOFF) - 1)
        self._not_before[self.target] = now + delay
        if self._returning:
            self._returning = False
            self._return_at = now + self._return_wait
            self._return_wait = min(2 * self._return_wait, RETURN_WAITS[1])
        _LOGGER.debug("The %s connection may be tried in %ds", self.target.kind, delay)

    def _check_usb_restart(self, present: list[Target]) -> None:
        """Stop waiting for USB when it had enough time to come back."""
        if not self._usb_restarting or self._loop.time() < self._usb_deadline:
            return
        self._usb_restarting = False
        if all(target.kind != USB for target in present):
            _LOGGER.warning(
                "%s did not come back on USB after its USB mode was changed. If this "
                "lasts, change the mode back on the device",
                self.coordinator.name,
            )

    async def _await_next_target(self) -> None:
        """Wait until a connection may be tried, and choose the one that is due first.

        A DAC that is not on USB costs no attempt, and is tried when it appears.
        """
        # Ignore wakeups from invalidation or obsolete refresh requests.
        self._wake.clear()
        self._retry_waiting = True
        looks = any(target.kind == USB for target in self.targets)
        try:
            while not self._stopping:
                present = await self._present_targets()
                self._check_usb_restart(present)
                remaining: float = PRESENCE_INTERVAL
                if present:
                    target = min(present, key=self._not_before.__getitem__)
                    due = self._not_before[target] - self._loop.time()
                    if self._expedite or due <= 0:
                        self._use(target)
                        return
                    remaining = min(due, PRESENCE_INTERVAL) if looks else due
                await self._wait(remaining)
        finally:
            self._retry_waiting = self._expedite = False

    async def _run(self) -> None:
        """Own connection generations and bounded automatic recovery."""
        # The setup tries each of them once. Without any, an attempt tells why.
        untried = await self._present_targets() or [*self.targets[:1]]
        self.target = untried.pop(0)
        while not self._stopping:
            self._event_first = self._event_due = None
            self._manual_refresh = self._routing_dirty = self._control_dirty = False
            self._pending_control_baseline = None
            self._full_status_at = None
            self._healthy_since = None
            self._presence = None
            # The device may still be applying a change, and does not report every
            # effect. This also applies to the same connection, and after a reload.
            self._wake_settled_at = max(
                self._wake_settled_at, self.coordinator.change_settles_at
            )
            self._session = session = create_session(
                self.target,
                self._on_event,
                self._on_lost,
                on_unrecognised=self._on_unrecognised,
            )
            session.track_peq(self.coordinator.peq)
            session.levels = self.coordinator.levels
            session.on_status = self.coordinator.media.note
            session.on_speed = self._wake.set
            try:
                await self.coordinator.async_settle_others()
                async with async_persistent_session(
                    self.coordinator.hass, self.target, session
                ):
                    try:
                        await self._monitor(session)
                    finally:
                        session.invalidate("monitor_ended")
                        async with self._operation:
                            pass
            except Exception as raised:
                ended_by = session.failure.reason if session.failure else None
                if isinstance(raised, CommunicationError):
                    error = raised
                else:
                    _LOGGER.exception("Unexpected error in persistent monitoring")
                    error = CommunicationError(
                        "monitoring_failed", "session", "internal_failure"
                    )
                    # Always wait, so that a lasting error cannot repeat at once.
                    ended_by = None
                self._on_lost()
                if self.target.kind == USB and error.reason == "identity_mismatch":
                    self._usb_other = self._usb_seen
                if not self._first.done():
                    if not untried:
                        # The coordinator counts this failure.
                        self._first.set_result(error)
                        return
                    self.coordinator.note_failure(error)
                    self._use(untried.pop(0))
                    continue
                expected = self._is_expected(error)
                if not expected:
                    self.coordinator.note_failure(error)
                _LOGGER.debug("Persistent monitoring failed (%s)", error.reason)
                if ended_by == "manual_reconnect":
                    continue
                if ended_by == RETURNING:
                    self._returning = True
                    self._use(self.targets[0])
                    continue
                self._note_attempt_failed(ended_by, expected)
                await self._await_next_target()
            finally:
                self._session = None
