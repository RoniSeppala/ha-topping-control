"""Find a DX5 II on the USB ports of this computer, and connect to it through hidraw.

The rules and their reasons are in docs/usb-connection.md.
"""

import asyncio
import errno
import hashlib
import hmac
import logging
import os
import select
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from secrets import token_hex
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from . import transport
from .const import DOMAIN
from .errors import ErrorText
from .peq import PeqState, PreviewState
from .protocol import (
    CMD_BALANCE,
    CMD_INPUT,
    CMD_PEQ_FILTER,
    CMD_PEQ_PREAMP,
    CMD_PEQ_PROFILE,
    CMD_PEQ_STATE,
    CMD_STATUS,
    CMD_USB_MODE,
    PROFILE_COMMANDS,
    CommandAcknowledgement,
    DeviceStatus,
    InputLevel,
    PeqReply,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
)
from .transport import (
    USB,
    Capabilities,
    CommunicationError,
    ControlRejected,
    DeviceSession,
    DeviceUnavailable,
    IncompatibleDevice,
    Target,
    async_persistent_session,
)
from .usb_protocol import (
    COMMAND_REGISTERS,
    EMPTY_REPORT,
    HEARTBEAT,
    LAST_BAND,
    LEVEL_REPORTS,
    PEQ_CHANGES,
    PEQ_ENABLED,
    PEQ_REPORTS,
    PREVIEW_REPORTS,
    PREVIEW_REQUEST,
    SAMPLING,
    SIDE_REPORTS,
    UNREPORTED,
    Group,
    PreviewReport,
    SupersededProfiles,
    SupersededReply,
    UsbDecoder,
    UsbMessage,
    UsbWrite,
    WriteReport,
    build_change,
    build_preview,
    edit_groups,
    is_level_report,
    parse_level,
)

_LOGGER = logging.getLogger(__name__)

SYSFS = Path("/sys/class/hidraw")
DEV = Path("/dev")
_VENDOR, _PRODUCT = "152a", "8750"
# Several models share the numbers above.
_PRODUCT_NAME = "DX5 II"
_INTERFACE = "02"

OPEN_TIMEOUT = 5
# Longer than any report, so that a longer one is noticed.
_READ_SIZE = 64
# The driver keeps 64 reports for each program, about 0.13 s, and drops further ones.
# As a ring it is full with 63.
DRIVER_REPORTS = 63
# How long the thread lets reports collect, in milliseconds. Without this, the empty
# ones would wake it 500 times a second.
COLLECT = 10
# Reports that wait for the event loop. More of them end the session.
MAX_WAITING = 2048
# Stands between two reports where the driver may have dropped others.
LOST = b""
# Reports that are handled at once, before the event loop can do something else.
BATCH = 128
# How long to wait before a status that a change has overtaken is read again.
SUPERSEDED_DELAY = 0.1
# An upload of the profiles begins with the active one, and the rest follows at once.
UPLOAD_FOLLOWS = 0.05
# How long to wait for the reports of a change that the device does not always report.
# After a new name, the active profile came once within 0.05 s, and mostly not at all.
UNREPORTED_WAIT = 0.25
# The same for a new volume, also of a drag, which is not reported if the knob is turned
# at the same moment. Recorded: a report comes after 61 to 168 ms.
MOVE_WAIT = 0.5
# The same after a new profile. Recorded once: 0.35 s after the first of its values.
# The profiles are read after that in any case.
PROFILE_WAIT = 2
# How long an edit waits for the end of an upload. 10 profiles take about 1.9 s.
UPLOAD_LIMIT = 4
# An upload of which nothing has arrived for this long is over, or its request was lost.
# During uploads, the reports of other changes came up to 1.6 s late.
UPLOAD_LOST = 2
UPLOAD_CHECK = 0.02
# How long to wait for an answer about a preview. Recorded once: 0.23 s.
PREVIEW_WAIT = 1
# How long to wait until the device has accepted a preview. Verified: 0.1 s.
ACCEPT_WAIT = 1
# Between the values of a start, in seconds. 114 values in about 0.5 s were tested.
PREVIEW_PACE = 0.004
# The device sends input levels for up to 12 s after each heartbeat.
HEARTBEAT_INTERVAL = 5
# How often to look whether somebody wants the levels.
LEVEL_CHECK = 1
# Of about 48 levels a second, only the newest one is handed on this often, which is as
# many as Bluetooth has.
LEVEL_INTERVAL = 0.08
type _Message = DeviceStatus | PeqReply | WriteReport | StatusEvent | UnrecognisedEvent
# These have the same meaning for the shared session as a new balance. Register 0
# stands for lost reports, of which one can have been about the balance.
_BALANCE_REPORTS = (0, 0x7116)


# Finding the device


@dataclass(frozen=True)
class UsbDevice:
    """The control interface of one DX5 II."""

    # For example hidraw3. It can change whenever the device is connected again.
    name: str
    # The numbers of its device node, as major:minor.
    number: str
    # The numbers of its USB bus and of the device on it, as bus:device. Linux gives the
    # name and node of a removed device to the next one at once, but counts these up. So
    # they tell whether it was connected again. Empty if they cannot be read.
    connection: str = ""


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def _connection(device: Path) -> str:
    try:
        return f"{_read(device / 'busnum')}:{_read(device / 'devnum')}"
    except OSError, ValueError:
        return ""


def _find(name: str) -> UsbDevice | None:
    """Return a hidraw device if it is the control interface of a DX5 II.

    Only files without the serial number are read.
    """
    entry = SYSFS / name
    try:
        # The HID device is below its USB interface, and that is below the USB device.
        interface = (entry / "device").resolve(strict=True).parent
        device = interface.parent
        if (
            _read(interface / "bInterfaceNumber") == _INTERFACE
            and _read(device / "idVendor") == _VENDOR
            and _read(device / "idProduct") == _PRODUCT
            and _read(device / "product") == _PRODUCT_NAME
        ):
            return UsbDevice(name, _read(entry / "dev"), _connection(device))
    except OSError, RuntimeError, ValueError:
        # It is not connected by USB, or was removed meanwhile.
        pass
    return None


def _find_all() -> list[UsbDevice]:
    try:
        names = sorted(path.name for path in SYSFS.iterdir())
    except OSError:
        # Another operating system, or no such device.
        return []
    return [device for name in names if (device := _find(name)) is not None]


async def async_devices(hass: HomeAssistant) -> list[UsbDevice]:
    """Return the DX5 II control interfaces of this computer, without opening one."""
    return await hass.async_add_executor_job(_find_all)


# The device file


def _open(path: str) -> int:
    """Open the real device. Tests replace only this function."""
    return os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)


def _open_device(device: UsbDevice) -> int:
    """Open the file of a device, and make sure that it still belongs to it."""
    try:
        file = _open(str(DEV / device.name))
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM):
            reason = "usb_no_access"
        elif error.errno not in (errno.ENOENT, errno.ENXIO, errno.ENODEV):
            reason = "backend_failure"
        elif _find(device.name) == device:
            # A container that does not have the device.
            reason = "usb_no_access"
        else:
            reason = "usb_not_found"
        raise DeviceUnavailable("device_unavailable", "connect", reason) from None
    try:
        node = os.fstat(file).st_rdev
        opened = f"{os.major(node)}:{os.minor(node)}"
        if opened != device.number or _find(device.name) != device:
            # Another device has got the same name meanwhile.
            raise DeviceUnavailable("device_unavailable", "connect", "usb_not_found")
    except BaseException:
        os.close(file)
        raise
    return file


class _Link:
    """One opened device, with a thread that reads and one that does everything else.

    The second one opens, writes and closes, strictly in this order. So a device whose
    opening was cancelled is closed, and no file is closed while it is still written.
    """

    def __init__(
        self,
        device: UsbDevice,
        on_reports: Callable[[_Link, list[bytes], bool], None],
        on_end: Callable[[_Link, str], None],
        on_level: Callable[[InputLevel], None],
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._device = device
        self._on_reports = on_reports
        self._on_end = on_end
        self._on_level = on_level
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="topping_control usb")
        self._file: int | None = None
        self._reader: threading.Thread | None = None
        self._closing: Future[None] | None = None
        # Tells the reader to stop.
        self._stop = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        self._stopped = False
        # Shared with the reader.
        self._lock = threading.Lock()
        self._waiting: deque[bytes] = deque()
        self._ended: str | None = None
        self._scheduled = False
        # The newest complete input level, until the event loop takes it.
        self._level: InputLevel | None = None
        self.is_open = False

    async def open(self) -> None:
        """Open the device and start to read."""
        await asyncio.wrap_future(self._worker.submit(self._open))
        self.is_open = not self._stopped

    def write(self, *frames: tuple[bytes, float]) -> Future[None]:
        """Write at once, with the given pause in seconds after each frame.

        If this is cancelled before it has begun, nothing is sent. After that, all of it
        is sent: the device would hold a part of an edit back, and apply it with the
        next one.
        """
        return self._worker.submit(self._write, frames)

    def stop(self) -> None:
        """Ignore everything from now on, and let the reader end."""
        if not self._stopped:
            self._stopped = True
            self.is_open = False
            os.eventfd_write(self._stop, 1)

    async def close(self, timeout: float) -> bool:
        """Return whether both threads have ended and the device is closed."""
        self.stop()
        if self._closing is None:
            self._closing = self._worker.submit(self._close)
        # This does not cancel the closing when the time is up.
        await asyncio.wait((asyncio.wrap_future(self._closing),), timeout=timeout)
        if not self._closing.done():
            return False
        # The thread has nothing left to do, so this returns at once.
        self._worker.shutdown()
        return True

    # In the thread that opens, writes and closes.

    def _open(self) -> None:
        if self._stopped:
            return
        self._file = _open_device(self._device)
        reader = threading.Thread(
            target=self._read,
            args=(self._file,),
            name="topping_control usb reader",
            daemon=True,
        )
        reader.start()
        self._reader = reader

    def _write(self, frames: Sequence[tuple[bytes, float]]) -> None:
        if self._stopped or self._file is None:
            raise OSError(errno.ENODEV, "Not open")
        for data, pause in frames:
            if os.write(self._file, data) != len(data):
                raise OSError(errno.EIO, "Incomplete write")
            if pause:
                time.sleep(pause)

    def _close(self) -> None:
        if self._reader is not None:
            self._reader.join()
        if self._file is not None:
            os.close(self._file)
            self._file = None
        os.close(self._stop)

    # In the thread that reads.

    def _read(self, file: int) -> None:
        reason = "disconnected"
        try:
            reason = self._read_until_end(file)
        except OSError:
            # The device was removed.
            pass
        finally:
            self._hand_over([], ended=reason)

    def _read_until_end(self, file: int) -> str:
        """Hand over the reports until the device or the link ends."""
        both, stop = select.poll(), select.poll()
        for poll in (both, stop):
            poll.register(self._stop, select.POLLIN)
        both.register(file, select.POLLIN)
        group: list[bytes] = []
        level_at = 0.0
        while True:
            events = dict(both.poll())
            reports: list[bytes] = []
            count = 0
            try:
                # No more than the driver keeps, so that the end is noticed.
                while count < DRIVER_REPORTS and not self._stopped:
                    if not (report := os.read(file, _READ_SIZE)):
                        self._hand_over(reports)
                        return "disconnected"
                    count += 1
                    if report == EMPTY_REPORT:
                        continue
                    if not is_level_report(report):
                        reports.append(report)
                        continue
                    # Not with the others, so that they never wait for a level.
                    group = [*group[1 - LEVEL_REPORTS :], report]
                    if (
                        time.monotonic() - level_at >= LEVEL_INTERVAL
                        and (level := parse_level(group)) is not None
                    ):
                        level_at = time.monotonic()
                        self._hand_over_level(level)
            except BlockingIOError:
                if events.get(file, 0) & (select.POLLERR | select.POLLHUP):
                    self._hand_over(reports)
                    return "disconnected"
            except OSError:
                self._hand_over(reports)
                raise
            if not self._hand_over(reports, gap=count >= DRIVER_REPORTS):
                return "report_limit"
            if stop.poll(COLLECT):
                return "closed"

    def _hand_over(
        self, reports: list[bytes], *, gap: bool = False, ended: str | None = None
    ) -> bool:
        """Pass on in order. Return false if too much is waiting, or nobody."""
        if gap:
            # The driver keeps the oldest ones, so the lost ones follow them.
            reports = [*reports, LOST]
        with self._lock:
            if len(self._waiting) + len(reports) > MAX_WAITING:
                return False
            self._waiting.extend(reports)
            self._ended = ended
            if self._scheduled or not (reports or ended):
                return True
            self._scheduled = True
        try:
            self._loop.call_soon_threadsafe(self._deliver)
        except RuntimeError:
            # The event loop is closed, so nobody is left.
            return False
        return True

    def _hand_over_level(self, level: InputLevel) -> None:
        with self._lock:
            waiting, self._level = self._level, level
        if waiting is None:
            # The event loop can be closed.
            with suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._deliver_level)

    # In the event loop.

    def _deliver_level(self) -> None:
        with self._lock:
            level, self._level = self._level, None
        if level is not None and not self._stopped:
            self._on_level(level)

    def _deliver(self) -> None:
        if self.deliver():
            self._loop.call_soon(self._deliver)

    def deliver(self) -> bool:
        """Handle what has arrived, and return whether there is more."""
        reports: list[bytes] = []
        gap = False
        with self._lock:
            while self._waiting and len(reports) < BATCH and not gap:
                if (report := self._waiting.popleft()) == LOST:
                    gap = True
                else:
                    reports.append(report)
            more = self._scheduled = bool(self._waiting)
            ended = None
            if not more:
                ended, self._ended = self._ended, None
        if (reports or gap) and not self._stopped:
            self._on_reports(self, reports, gap)
        if ended is not None and not self._stopped:
            self.is_open = False
            self._on_end(self, ended)
        return more


# The session


def _for_session(
    event: StatusEvent | UnrecognisedEvent,
) -> StatusEvent | UnrecognisedEvent:
    if isinstance(event, UnrecognisedEvent) and event.command in _BALANCE_REPORTS:
        return UnrecognisedEvent(CMD_BALANCE)
    return event


# What each device may still hold back, by the fingerprint of its serial number.
_HELD: HassKey[dict[str, set[Group]]] = HassKey(f"{DOMAIN}_usb_held")


class UsbSession(DeviceSession):
    """A connection to a DX5 II on the USB ports of this computer."""

    capabilities = Capabilities(
        commands=PEQ_CHANGES | COMMAND_REGISTERS.keys(),
        plain_replies=True,
        ended_by=frozenset({CMD_USB_MODE}),
        unreported=frozenset(
            command
            for command, register in COMMAND_REGISTERS.items()
            if register in UNREPORTED
        ),
    )
    restarting = "usb_restart"
    # Recorded: a reply takes about 0.07 s.
    follows_drag = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._link: _Link | None = None
        self._decoder = UsbDecoder()
        # The first status after opening, which shows whether it is the right device.
        self._first: asyncio.Future[DeviceStatus] | None = None
        self._again: asyncio.TimerHandle | None = None
        self._superseded = 0
        self._unreported: asyncio.TimerHandle | None = None
        # The reports that belong to the last change, and the control that made it.
        self._side: frozenset[int] = frozenset()
        self._side_of: object = None
        # The profiles that can be reported as active because of the last change.
        self._slots: set[int | None] = set()
        # Hands on a profile that was reported again.
        self._repeated: asyncio.TimerHandle | None = None
        self._heartbeat: asyncio.TimerHandle | None = None
        self._heartbeat_at: float | None = None
        # Get the next report about a preview, and that of the last written value.
        self._preview: asyncio.Future[None] | None = None
        self._accepted: asyncio.Future[None] | None = None
        self._echo: asyncio.Future[None] | None = None
        self._preview_at: float | None = None
        # The device did not answer, so it is not asked again on this connection.
        self._preview_silent = False
        # The interface is gone because of a change that is still to be completed.
        self._restarted = False

    def check_live(self) -> None:
        """Hand on what still waits before anybody relies on the present state."""
        self._hand_on_repeated()
        super().check_live()

    def _hand_on_repeated(self) -> None:
        """Pass on a profile that was reported again, and with which no upload began."""
        if self._repeated is not None:
            self._repeated.cancel()
            self._repeated = None
        if self._accepting and (event := self._decoder.take_pending()) is not None:
            self._dispatch([event])

    def _fail(self, failure: CommunicationError) -> None:
        if self._accepting:
            self._cancel_timers()
            self._stop_background()
            if self._link is not None:
                self._link.stop()
        super()._fail(failure)

    @property
    def is_open(self) -> bool:
        return self._link is not None and (self._link.is_open or self._restarted)

    @property
    def resolved(self) -> bool:
        return super().resolved and self._link is None

    def _missing_reply(self) -> str:
        return "superseded" if self._superseded else "deadline"

    async def _resolve(self, hass: HomeAssistant) -> tuple[bytes, list[UsbDevice]]:
        secret = await self._step(
            "resolution", async_fingerprint_key(hass), OPEN_TIMEOUT, self.lost
        )
        devices = await self._step(
            "resolution", async_devices(hass), OPEN_TIMEOUT, self.lost
        )
        return secret, devices

    async def connect(self, hass: HomeAssistant, key: str) -> None:
        """Open the device whose serial number has this fingerprint."""
        secret, devices = await self._resolve(hass)
        if not devices:
            raise DeviceUnavailable("device_unavailable", "resolution", "usb_not_found")
        problem: CommunicationError | None = None
        for device in devices:
            try:
                await self._identify(device, secret)
                if key and self._decoder.fingerprint == key:
                    # What an interrupted edit has left there is still known.
                    held = hass.data.setdefault(_HELD, {}).setdefault(key, set())
                    held |= self._decoder.held
                    self._decoder.held = held
                    self._check_levels()
                    return
            except CommunicationError as error:
                if self.failure is not None or len(devices) == 1:
                    raise
                # It can still be one of the others.
                problem = problem or error
            await self._release()
        raise problem or DeviceUnavailable(
            "device_unavailable", "resolution", "identity_mismatch"
        )

    async def _identify(self, device: UsbDevice, secret: bytes) -> DeviceStatus:
        """Open one device and read its first status, without passing it on."""
        self._decoder = UsbDecoder(secret)
        self._superseded = 0
        try:
            self._link = link = _Link(
                device, self._on_reports, self._on_end, self._on_level
            )
        except OSError:
            # Too many open files.
            raise CommunicationError(
                "transaction_failed", "connect", "backend_failure"
            ) from None
        self._first = self._loop.create_future()
        try:
            await self._step("connect", link.open(), OPEN_TIMEOUT, self.lost)
            await self._step(
                "write_status",
                asyncio.wrap_future(link.write((self._decoder.request_status(), 0))),
                transport.WRITE_TIMEOUT,
                self.lost,
            )
            status = await self._step(
                "response", self._first, transport.RESPONSE_TIMEOUT, self.lost
            )
        finally:
            if self._first.done() and not self._first.cancelled():
                # An error that a failed write has overtaken needs no report.
                self._first.exception()
            self._first.cancel()
            self._first = None
        if status.raw["device_name"] != _PRODUCT_NAME:
            raise IncompatibleDevice("unexpected_model", "response", "model_mismatch")
        return status

    async def _transmit(self, request: transport._Request) -> None:
        link = self._link
        assert link is not None
        # All waits together. After this, the status is too old for the write anyway.
        until = self._loop.time() + transport.CONTROL_STATUS_MAX_AGE
        while True:
            # What has already arrived counts for the change and the checks before the
            # write.
            while link.deliver():
                pass
            change = self._build(request)
            if change is None or len(change.frames) == 1 or not self.peq_busy:
                break
            await self._until_peq_ready(until)
        self.check_live()
        self._submit(request)
        self._superseded = 0
        if change is None:
            data = (
                self._decoder.request_status()
                if request.command == CMD_STATUS
                else self._decoder.request_profiles()
            )
            await asyncio.wrap_future(link.write((data, 0)))
            return
        self._expect(request.command, change)
        if request.command in (CMD_PEQ_FILTER, CMD_PEQ_PREAMP):
            # Until the device reports the on value, a part of it may be held back.
            self._decoder.held.update(edit_groups(request.command, request.arguments))
        # The writing thread has nothing else to do, so it begins at once.
        await asyncio.wrap_future(link.write(*change.frames))
        if (
            change.read_back or change.register in UNREPORTED or self._moving
        ) and not request.response.done():
            wait = (
                PROFILE_WAIT if request.command == CMD_PEQ_PROFILE else UNREPORTED_WAIT
            )
            timer = self._unreported = self._loop.call_later(
                MOVE_WAIT if self._moving else wait,
                self._assume_written,
                request.response,
            )
            request.response.add_done_callback(lambda _: timer.cancel())

    def _build(self, request: transport._Request) -> UsbWrite | None:
        """Return the frames of a change, or None for a request to read."""
        if request.command in (CMD_STATUS, CMD_PEQ_STATE):
            return None
        try:
            return build_change(
                request.command,
                request.arguments,
                self._decoder.held,
                None if self.peq is None else self.peq.shown,
            )
        except ProtocolError as error:
            # A lost connection is the better reason.
            self.check_live()
            _LOGGER.debug("Transaction %d: %s", self.number, error)
            raise ControlRejected(
                ErrorText("control_unavailable"), "control", "not_ready"
            ) from None

    @property
    def peq_busy(self) -> bool:
        return self._decoder.uploading

    async def _until_peq_ready(self, until: float | None = None) -> None:
        """Wait for the end of every upload, also of those that nobody here wants.

        The device loses some of the values that are written during one. Mute and
        standby do not wait for this: the edit is given up, and nothing was written.
        """
        assert self.peq is not None
        seen = self._decoder.upload_reports
        changed_at = self._loop.time()
        if until is None:
            until = changed_at + UPLOAD_LIMIT
        while self.peq_busy:
            if self.peq.control_waiting.is_set():
                raise ControlRejected(
                    "mute_or_standby_requested", "control", "not_ready"
                )
            now = self._loop.time()
            if self._decoder.upload_reports != seen:
                seen, changed_at = self._decoder.upload_reports, now
            elif now - changed_at >= UPLOAD_LOST:
                # A profile that was just reported again still needs its timer, so this
                # must not go on without the sleep.
                self._decoder.forget_uploads()
            if now >= until:
                raise ControlRejected(ErrorText("control_busy"), "control", "not_ready")
            await asyncio.sleep(UPLOAD_CHECK)
            if self.failure is not None:
                raise self.failure

    def _expect(self, command: int, change: UsbWrite) -> None:
        """Note which reports belong to a change that is written now."""
        self._side = SIDE_REPORTS.get(change.register, frozenset())
        self._slots = set()
        if command == CMD_INPUT and self._decoder.value(0x7122) == 0:
            # Inferred: the PEQ follows the input, as it does with the output.
            self._side = SIDE_REPORTS[0x7105]
        elif change.read_back:
            # The profiles are read after it, and all of them are compared.
            self._slots = {self._decoder.active_slot}
            if command in PROFILE_COMMANDS:
                # Recorded: besides the values, at most the profile that is active then,
                # maybe late. A reading that began before that still has the old one.
                self._slots.add(change.value + 1)
            else:
                self._side = PEQ_REPORTS
        if self.peq is not None and self.peq.preview and self.peq.preview.active:
            # It can end now, and the device then also reports the active profile.
            self._side |= PREVIEW_REPORTS
            self._slots.add(self._decoder.active_slot)
        self._side_of = self._control_events
        self._decoder.expect(change.register, change.value, change.before)

    def _assume_written(self, response: asyncio.Future[Any]) -> None:
        """Go on without a report. What is read next decides."""
        self._unreported = None
        if self._accepting and not response.done():
            self._assumed = True
            response.set_result(CommandAcknowledgement(self._command, 1))

    def _accompanies(self, message: StatusEvent | UnrecognisedEvent) -> bool:
        ours = self._side_of is self._control_events
        if isinstance(message, StatusEvent):
            return (
                ours and message.field == "peq_index" and message.value in self._slots
            )
        # The sampling rate changes with the music, whatever is being controlled.
        return message.command == SAMPLING or (ours and message.command in self._side)

    def _abandon_query(self) -> None:
        self._decoder.abandon_profiles()
        self._cancel_timers()

    # The preview of the PEQ. PeqPreview decides about it, and holds the connection.

    def _note_preview(self, message: PreviewReport) -> bool:
        """Store a report, and return whether it makes a running edit unsafe."""
        state = message.state
        if self.peq is not None:
            self.peq.note_preview(state)
        self._preview_at = self._loop.time()
        if self._preview is not None and not self._preview.done():
            self._preview.set_result(None)
        accepted = self._accepted if message.accepted else None
        if accepted is not None and not accepted.done():
            accepted.set_result(None)
        return (
            self._control_events is not None
            and self._command in (CMD_PEQ_FILTER, CMD_PEQ_PREAMP)
            and (state is None or state.active)
        )

    async def _arrived(self, report: asyncio.Future[None], timeout: float) -> bool:
        """Wait for a report, which may be missing. A lost connection is an error.

        A change that does not need the PEQ, for example mute, ends the wait.
        """
        assert self.peq is not None
        waiting = self._loop.create_task(self.peq.control_waiting.wait())
        try:
            await asyncio.wait(
                (report, self.lost, waiting),
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            waiting.cancel()
        self.check_live()
        return report.done()

    async def _send_frames(self, *frames: tuple[bytes, float]) -> None:
        assert self._link is not None
        await self._step(
            "write_control",
            asyncio.wrap_future(self._link.write(*frames)),
            transport.WRITE_TIMEOUT,
            self.lost,
        )

    async def ask_preview(self) -> bool:
        """Ask whether a preview plays, and return whether the device has answered."""
        for _ in range(2):
            self.check_live()
            self._preview = self._loop.create_future()
            try:
                await self._send_frames((PREVIEW_REQUEST, 0))
                if await self._arrived(self._preview, PREVIEW_WAIT):
                    return True
            finally:
                self._preview = None
            assert self.peq is not None
            if self.peq.control_waiting.is_set():
                break
        return False

    async def write_preview_state(
        self,
        state: PreviewState,
        check: Callable[[], None],
        *,
        repeated: bool = False,
    ) -> None:
        """Start or end a preview, and ask for the result.

        A start that is repeated must also be accepted. The device repeats its state in
        any case, but otherwise ends the preview soon.
        """
        # The pause is that of the web tool.
        frames = [(frame, 0.003) for frame in build_preview(state)]
        self.check_live()
        check()
        # The device reports what was written, which must not be taken for the answer.
        answer = self._loop.create_future()
        if repeated:
            self._accepted = answer
        else:
            self._preview = answer
        try:
            await self._send_frames(*frames)
            arrived = await self._arrived(
                answer, ACCEPT_WAIT if repeated else UNREPORTED_WAIT
            )
        finally:
            self._preview = self._accepted = None
        # A start that is not reported may be missing, and the answer cannot tell that
        # the second one is.
        if repeated and not arrived:
            raise ControlRejected(ErrorText("peq_preview_ended"), "control", "deadline")
        if (state.active and not arrived) or not await self.ask_preview():
            raise ControlRejected(
                ErrorText("peq_preview_unknown"), "control", "deadline"
            )

    async def fill_preview(
        self, writes: Sequence[UsbWrite], check: Callable[[], None]
    ) -> None:
        """Write a whole profile into a preview that has just begun.

        The device ends it after 2 s, unless the start is repeated before that. So the
        values are not confirmed one by one, but sent as fast as was tested, and must
        all have been reported in the end.
        """
        link = self._link
        assert link is not None
        values = [
            value
            for change in writes
            for value in (*change.before, (change.register, change.value))
        ]
        frames = [frame for change in writes for frame, _ in change.frames]
        self._decoder.expect(*values[-1], values[:-1])
        self._decoder.fills_preview = True
        self._echo = self._loop.create_future()
        try:
            for frame, (register, _) in zip(frames, values, strict=True):
                self._check_preview(link, check)
                if self.peq_busy:
                    # A part would be lost, and there is no time to wait.
                    raise ControlRejected(ErrorText("control_busy"), "control", "busy")
                if (group := self._group_of(register))[0] != LAST_BAND:
                    self._decoder.held.add(group)
                await self._send_frames((frame, PREVIEW_PACE))
            if not await self._arrived(self._echo, PREVIEW_WAIT) or (
                self._decoder.unreported
            ):
                raise ControlRejected(
                    ErrorText("peq_preview_unknown"), "control", "deadline"
                )
        finally:
            self._echo = None
        self._check_preview(link, check)

    async def write_preview_values(
        self, writes: Sequence[UsbWrite], check: Callable[[], None]
    ) -> None:
        """Write filters into a preview, which the check must find active each time.

        Without an active preview, the device stores the same values, and reports them
        in the same way. So it is asked before every filter and after the last one.
        Every frame waits for the report of the one before: reports come in order, so
        an end before that is known by then.
        """
        link = self._link
        assert link is not None
        # For all uploads together, so that they cannot go on forever.
        until = self._loop.time() + UPLOAD_LIMIT
        remaining = deque(writes)
        while remaining:
            # The device can lose a part of what is written during an upload.
            await self._until_peq_ready(until)
            await self._ask_or_refuse()
            change, uploads = remaining[0], self._decoder.upload_reports
            values = (*change.before, (change.register, change.value))
            for (frame, _), value in zip(change.frames, values, strict=True):
                self._check_preview(link, check)
                if self.peq_busy:
                    break
                # Without the on value, which is the last one, the device may hold it
                # back.
                self._decoder.held.add(self._group_of(value[0]))
                self._decoder.expect(*value)
                self._echo = self._loop.create_future()
                try:
                    await self._send_frames((frame, 0))
                    if not await self._arrived(self._echo, UPLOAD_LOST):
                        raise ControlRejected(
                            ErrorText("peq_preview_unknown"), "control", "deadline"
                        )
                finally:
                    self._echo = None
            else:
                if self._decoder.upload_reports == uploads:
                    remaining.popleft()
            # Otherwise it is written again after the upload. The device also reports a
            # value that it has lost, and a preview cannot be read back.
        await self._ask_or_refuse()
        check()

    def _check_preview(self, link: _Link, check: Callable[[], None]) -> None:
        """Take everything into account that has arrived."""
        while link.deliver():
            pass
        self.check_live()
        check()

    @staticmethod
    def _group_of(register: int) -> tuple[int, int]:
        """Return the filter or preamp and the channel of a register."""
        size = 2 if register >> 8 == 0x9C else 5
        return register >> 8, ((register & 0xFF) - 1) // size

    async def _ask_or_refuse(self) -> None:
        if not await self.ask_preview():
            raise ControlRejected(
                ErrorText("peq_preview_unknown"), "control", "deadline"
            )

    def preview_changes(
        self, heard: PeqState, requests: Iterable[tuple[int, Mapping[str, Any]]]
    ) -> list[UsbWrite]:
        """Encode changes of a preview that plays this now."""
        return [
            build_change(command, data, self._decoder.held, heard)
            for command, data in requests
        ]

    async def wait_for_profiles(self) -> None:
        """Wait until the device sends no profiles."""
        await self._until_peq_ready()

    async def _look_for_preview(self) -> None:
        """Learn about a preview, also of another program, without relying on it."""
        assert self.peq is not None
        if self._preview_silent or self.peq.control_waiting.is_set():
            return
        answered = await self.ask_preview()
        self._preview_silent = not (answered or self.peq.control_waiting.is_set())

    async def read_peq(self, *, required: bool = False) -> bool:
        """Also ask whether something else than the profile plays."""
        answered = await super().read_peq(required=required)
        if answered:
            await self._look_for_preview()
        return answered

    async def edit_peq(self, *args: Any, **kwargs: Any) -> DeviceStatus:
        """Refuse an edit during a preview, in which it would not be stored."""
        assert self.peq is not None
        if (
            self._preview_at is None
            or self._loop.time() - self._preview_at > transport.CONTROL_STATUS_MAX_AGE
        ):
            await self._look_for_preview()
        preview = self.peq.preview
        if self.peq.previews and (preview is None or preview.active):
            raise ControlRejected(
                ErrorText("peq_preview_other"), "control", "not_ready"
            )
        return await super().edit_peq(*args, **kwargs)

    # The input levels, which the device sends only while it is asked for them.

    def _check_levels(self) -> None:
        """Ask for more levels in time, but only while somebody looks at them."""
        self._heartbeat = self._loop.call_later(LEVEL_CHECK, self._check_levels)
        now = self._loop.time()
        if (
            self._link is not None
            and self.levels is not None
            and self.levels.answers
            # A change comes first.
            and not self._request_active
            and (
                self._heartbeat_at is None
                or now - self._heartbeat_at >= HEARTBEAT_INTERVAL
            )
        ):
            self._heartbeat_at = now
            # A lost device is noticed by the reader, and a lost heartbeat is harmless.
            self._link.write((HEARTBEAT, 0))

    def _stop_background(self) -> None:
        for timer in (self._heartbeat, self._repeated):
            if timer is not None:
                timer.cancel()
        self._heartbeat = self._repeated = None

    def _on_level(self, level: InputLevel) -> None:
        if self._accepting and self.levels is not None:
            self.levels.receive(level)

    def _on_reports(self, link: _Link, reports: list[bytes], gap: bool) -> None:
        if link is not self._link or not self._accepting:
            return
        first = self._first
        if first is None:
            with self._validating():
                self._dispatch(self._with_reply(self._decode(link, reports, gap)))
            if self._decoder.has_pending and self._repeated is None:
                self._repeated = self._loop.call_later(
                    UPLOAD_FOLLOWS, self._hand_on_repeated
                )
            return
        # Before the device is known to be the right one, only its status matters.
        try:
            messages = self._decode(link, reports, gap)
        except ProtocolError as error:
            self._fail_first("invalid_response", "response", error.reason)
            return
        for message in messages:
            if isinstance(message, DeviceStatus) and not first.done():
                first.set_result(message)

    def _fail_first(self, message: str, stage: str, reason: str) -> None:
        """End only the attempt with this device, because another can be the right one."""
        assert self._first is not None
        self._cancel_timers()
        if not self._first.done():
            self._first.set_exception(CommunicationError(message, stage, reason))

    def _decode(self, link: _Link, reports: list[bytes], gap: bool) -> list[_Message]:
        """Decode reports, and repeat a request whose reply is of no use.

        Something has overtaken it, or a part of it may be in the gap after the reports.
        """
        decoded: list[UsbMessage | None] = []
        for report in reports:
            decoded += self._decoder.receive(report)
        if gap:
            decoded += self._decoder.note_gap()
            decoded.append(self._decoder.note_profile_change())
        messages: list[_Message] = []
        for message in decoded:
            if isinstance(message, SupersededReply):
                self._superseded += 1
                self._cancel_timers()
                self._again = self._loop.call_later(
                    SUPERSEDED_DELAY,
                    self._request_again,
                    link,
                    self._decoder.request_status,
                )
            elif isinstance(message, SupersededProfiles):
                self._cancel_timers()
                self._again = self._loop.call_later(
                    SUPERSEDED_DELAY,
                    self._request_profiles_again,
                    link,
                    self._decoder.upload_reports if message.lost else None,
                )
            elif isinstance(message, PreviewReport):
                if self._note_preview(message):
                    messages.append(UnrecognisedEvent(0))
            elif isinstance(message, StatusEvent | UnrecognisedEvent):
                messages.append(_for_session(message))
            elif message is not None:
                messages.append(message)
        return messages

    def _with_reply(
        self,
        messages: list[_Message],
    ) -> list[transport._Message]:
        """Take the report of the written value for the reply to the change.

        The device sends no other reply. The full status that follows confirms it.
        """
        result: list[transport._Message] = []
        for message in messages:
            if isinstance(message, DeviceStatus):
                self._note_enabled()
            if isinstance(message, WriteReport) and self._echo is not None:
                if not self._echo.done():
                    self._echo.set_result(None)
            elif not isinstance(message, WriteReport):
                result.append(message)
            elif self.awaiting_response and self._command not in (
                CMD_STATUS,
                CMD_PEQ_STATE,
            ):
                result.append(CommandAcknowledgement(self._command, 1))
            elif message.event is not None:
                # Too late for a reply, or somebody else has made the same change.
                result.append(_for_session(message.event))
        return result

    def _note_enabled(self) -> None:
        """Take from a status whether the PEQ is on, which Bluetooth does not tell."""
        value = self._decoder.value(PEQ_ENABLED)
        if self.peq is not None and value in (0, 1):
            self.peq.report("enable", value)

    def _request_again(self, link: _Link, request: Callable[[], bytes]) -> None:
        """Repeat a request. The time limit of the first one still applies."""
        self._again = None
        if link is not self._link or not self._accepting:
            return

        def written(result: Future[None]) -> None:
            if not result.cancelled() and result.exception() is not None:
                self._loop.call_soon_threadsafe(self._on_end, link, "backend_failure")

        link.write((request(), 0)).add_done_callback(written)

    def _request_profiles_again(self, link: _Link, seen: int | None) -> None:
        """Repeat the request, but not while the rest of a damaged upload arrives.

        It is unknown what the device does with a request then.
        """
        now = self._decoder.upload_reports
        if seen not in (None, now) and self._decoder.arriving:
            self._again = self._loop.call_later(
                SUPERSEDED_DELAY, self._request_profiles_again, link, now
            )
            return
        self._request_again(link, self._decoder.request_profiles)

    def _cancel_timers(self) -> None:
        for timer in (self._again, self._unreported):
            if timer is not None:
                timer.cancel()
        self._again = self._unreported = None

    def _on_end(self, link: _Link, reason: str) -> None:
        if link is not self._link:
            return
        if (
            reason == "disconnected"
            and self._command in self.capabilities.ended_by
            and self._response is not None
        ):
            # The change ends the session itself, and the device does not report it. The
            # status on the next connection shows the result.
            self._restarted = True
            if self.awaiting_response:
                self._response.set_result(CommandAcknowledgement(self._command, 1))
            return
        if self._first is not None:
            message = "transaction_failed"
            if reason == "disconnected":
                message = "device_disconnected"
            self._fail_first(message, "session", reason)
        elif reason == "disconnected":
            self._fail(
                CommunicationError("device_disconnected", "session", "disconnected")
            )
        else:
            self.invalidate(reason)

    async def _release(self) -> None:
        """Close one device before the next one is opened."""
        if not await self._close(transport.DISCONNECT_TIMEOUT):
            raise CommunicationError("transaction_failed", "disconnect", "deadline")

    async def _close(self, timeout: float) -> bool:
        self._cancel_timers()
        self._stop_background()
        if self._link is None:
            return True
        if not await self._link.close(timeout):
            return False
        self._link = None
        return True

    async def _cleanup(self) -> bool:
        started = self._loop.time()
        # The closing waits for a write that is still running.
        settled = await self._settle_pending(transport.DISCONNECT_TIMEOUT)
        remaining = max(0, transport.DISCONNECT_TIMEOUT - (self._loop.time() - started))
        return await self._close(remaining) and settled


# Identity


class _OnlyDevice(UsbSession):
    """Open the only DX5 II, to find out which one it is."""

    def __init__(self) -> None:
        super().__init__(lambda _: None, lambda: None)
        self.purpose = "validation"
        self.identity: tuple[str, DeviceStatus] | None = None

    async def connect(self, hass: HomeAssistant, key: str) -> None:
        secret, devices = await self._resolve(hass)
        if len(devices) != 1:
            reason = "usb_several" if devices else "usb_not_found"
            raise DeviceUnavailable("device_unavailable", "resolution", reason)
        status = await self._identify(devices[0], secret)
        if self._decoder.fingerprint is None:
            # Without a serial number it could not be found again.
            raise IncompatibleDevice(
                "unexpected_model", "response", "identity_mismatch"
            )
        self.identity = self._decoder.fingerprint, status


async def async_identify(hass: HomeAssistant) -> tuple[str, DeviceStatus]:
    """Read the only DX5 II once, and return its fingerprint and status."""
    session = _OnlyDevice()
    async with async_persistent_session(
        hass, Target(USB, "identification"), session, strict_cleanup=True
    ):
        assert session.identity is not None
        return session.identity


@dataclass(frozen=True)
class _FingerprintKey:
    """Keeps the key out of the representation of the task that has loaded it."""

    value: bytes = field(repr=False)


_KEY: HassKey[asyncio.Task[_FingerprintKey]] = HassKey(f"{DOMAIN}_usb_key")


async def async_fingerprint_key(hass: HomeAssistant) -> bytes:
    """Return the key of this installation, which is created once.

    It is not derived from the instance ID, which Home Assistant announces in the
    local network.
    """
    if (task := hass.data.get(_KEY)) is None or (
        task.done() and (task.cancelled() or task.exception() is not None)
    ):
        task = hass.data[_KEY] = hass.async_create_task(
            _load_key(hass), f"{DOMAIN} USB key"
        )
    # One caller that gives up must not stop the others.
    return (await asyncio.shield(task)).value


async def async_preview_marks(hass: HomeAssistant, identity: str) -> tuple[int, int]:
    """Return two numbers by which this installation knows its own previews.

    They stay the same after a restart, so that a preview can be ended which a crash
    has left. Neither the key nor the device can be found out from them.
    """
    key = await async_fingerprint_key(hass)
    text = hmac.new(key, f"PEQ preview {identity}".encode(), hashlib.sha256).digest()
    # Without a preview, both are 0.
    return int.from_bytes(text[:4], "big") | 1, int.from_bytes(text[4:8], "big") | 1


async def _load_key(hass: HomeAssistant) -> _FingerprintKey:
    store: Store[dict[str, str]] = Store(
        hass, 1, f"{DOMAIN}.usb", private=True, atomic_writes=True
    )
    data = await store.async_load()
    if data is not None:
        try:
            key = bytes.fromhex(data["key"])
        except KeyError, TypeError, ValueError:
            key = b""
        if len(key) == 32:
            return _FingerprintKey(key)
        _LOGGER.warning("The key for USB devices was damaged and is replaced")
    text = token_hex(32)
    await store.async_save({"key": text})
    return _FingerprintKey(bytes.fromhex(text))


transport._SESSIONS[USB] = UsbSession
