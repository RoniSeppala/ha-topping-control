"""Find a DX5 II on the USB ports of this computer, and connect to it through hidraw.

The rules and their reasons are in docs/usb-connection.md.
"""

import asyncio
import errno
import logging
import os
import select
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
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
from .protocol import (
    CMD_BALANCE,
    CMD_INPUT,
    CMD_STATUS,
    CommandAcknowledgement,
    DeviceStatus,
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
    SAMPLING,
    SIDE_REPORTS,
    UNREPORTED,
    SupersededReply,
    UsbDecoder,
    UsbMessage,
    WriteReport,
    build_write,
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
# Reports that are handled at once, before the event loop can do something else.
BATCH = 128
# How long to wait before a status that a change has overtaken is read again.
SUPERSEDED_DELAY = 0.1
# How long to wait for the reports of a change that the device does not always report.
UNREPORTED_WAIT = 0.25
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
    ) -> None:
        self._loop = asyncio.get_running_loop()
        self._device = device
        self._on_reports = on_reports
        self._on_end = on_end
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
        self._gap = False
        self._ended: str | None = None
        self._scheduled = False
        self.is_open = False

    async def open(self) -> None:
        """Open the device and start to read."""
        await asyncio.wrap_future(self._worker.submit(self._open))
        self.is_open = not self._stopped

    def write(self, data: bytes) -> Future[None]:
        """Write at once. If this is cancelled before it has begun, nothing is sent."""
        return self._worker.submit(self._write, data)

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

    def _write(self, data: bytes) -> None:
        if self._stopped or self._file is None:
            raise OSError(errno.ENODEV, "Not open")
        if os.write(self._file, data) != len(data):
            raise OSError(errno.EIO, "Incomplete write")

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
                    if report != EMPTY_REPORT:
                        reports.append(report)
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
        with self._lock:
            if len(self._waiting) + len(reports) > MAX_WAITING:
                return False
            self._waiting.extend(reports)
            self._gap |= gap
            self._ended = ended
            if self._scheduled or not (reports or gap or ended):
                return True
            self._scheduled = True
        try:
            self._loop.call_soon_threadsafe(self._deliver)
        except RuntimeError:
            # The event loop is closed, so nobody is left.
            return False
        return True

    # In the event loop.

    def _deliver(self) -> None:
        if self.deliver():
            self._loop.call_soon(self._deliver)

    def deliver(self) -> bool:
        """Handle what has arrived, and return whether there is more."""
        with self._lock:
            count = min(BATCH, len(self._waiting))
            reports = [self._waiting.popleft() for _ in range(count)]
            gap, self._gap = self._gap, False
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


class UsbSession(DeviceSession):
    """A connection to a DX5 II on the USB ports of this computer."""

    capabilities = Capabilities(
        commands=frozenset(COMMAND_REGISTERS),
        peq=False,
        levels=False,
        plain_replies=True,
        unreported=frozenset(
            command
            for command, register in COMMAND_REGISTERS.items()
            if register in UNREPORTED
        ),
    )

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

    def _fail(self, failure: CommunicationError) -> None:
        if self._accepting:
            self._cancel_timers()
            if self._link is not None:
                self._link.stop()
        super()._fail(failure)

    @property
    def is_open(self) -> bool:
        return self._link is not None and self._link.is_open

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
            self._link = link = _Link(device, self._on_reports, self._on_end)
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
                asyncio.wrap_future(link.write(self._decoder.request_status())),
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
        payload, register, value = b"", 0, 0
        if request.command != CMD_STATUS:
            register = COMMAND_REGISTERS[request.command]
            # An action has no argument.
            argument = next(iter(request.arguments.values()), 1)
            assert type(argument) is int
            value = argument
            try:
                payload = build_write(register, value)
            except ProtocolError as error:
                _LOGGER.debug("Transaction %d: %s", self.number, error)
                raise ControlRejected(
                    ErrorText("control_unavailable"), "control", "not_ready"
                ) from None
        # What has already arrived counts for the checks before the write.
        while link.deliver():
            pass
        self.check_live()
        self._submit(request)
        self._superseded = 0
        if register:
            self._side = SIDE_REPORTS.get(register, frozenset())
            if request.command == CMD_INPUT and self._decoder.value(0x7122) == 0:
                # Inferred: the PEQ follows the input, as it does with the output.
                self._side = SIDE_REPORTS[0x7105]
            self._side_of = self._control_events
            self._decoder.expect(register, value)
        else:
            payload = self._decoder.request_status()
        # The writing thread has nothing else to do, so it begins at once.
        await asyncio.wrap_future(link.write(payload))
        if register in UNREPORTED and not request.response.done():
            self._unreported = self._loop.call_later(
                UNREPORTED_WAIT, self._assume_written, request.response
            )

    def _assume_written(self, response: asyncio.Future[Any]) -> None:
        """Go on without a report. The status that is read next decides."""
        self._unreported = None
        if self._accepting and not response.done():
            response.set_result(CommandAcknowledgement(self._command, 1))

    def _accompanies(self, message: StatusEvent | UnrecognisedEvent) -> bool:
        if not isinstance(message, UnrecognisedEvent):
            return False
        # The sampling rate changes with the music, whatever is being controlled.
        return message.command == SAMPLING or (
            self._side_of is self._control_events and message.command in self._side
        )

    def _on_reports(self, link: _Link, reports: list[bytes], gap: bool) -> None:
        if link is not self._link or not self._accepting:
            return
        first = self._first
        if first is None:
            with self._validating():
                self._dispatch(self._with_reply(self._decode(link, reports, gap)))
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

    def _decode(
        self, link: _Link, reports: list[bytes], gap: bool
    ) -> list[DeviceStatus | WriteReport | StatusEvent | UnrecognisedEvent]:
        """Decode reports, and repeat a status request that a change has overtaken."""
        decoded: list[UsbMessage | None] = []
        if gap:
            decoded.append(self._decoder.note_gap())
        decoded += [self._decoder.feed(report) for report in reports]
        messages: list[
            DeviceStatus | WriteReport | StatusEvent | UnrecognisedEvent
        ] = []
        for message in decoded:
            if isinstance(message, SupersededReply):
                self._superseded += 1
                self._cancel_timers()
                self._again = self._loop.call_later(
                    SUPERSEDED_DELAY, self._request_again, link
                )
            elif isinstance(message, StatusEvent | UnrecognisedEvent):
                messages.append(_for_session(message))
            elif message is not None:
                messages.append(message)
        return messages

    def _with_reply(
        self,
        messages: list[DeviceStatus | WriteReport | StatusEvent | UnrecognisedEvent],
    ) -> list[transport._Message]:
        """Take the report of the written value for the reply to the change.

        The device sends no other reply. The full status that follows confirms it.
        """
        result: list[transport._Message] = []
        for message in messages:
            if not isinstance(message, WriteReport):
                result.append(message)
            elif self.awaiting_response and self._command != CMD_STATUS:
                result.append(CommandAcknowledgement(self._command, 1))
            elif message.event is not None:
                # Too late for a reply, or somebody else has made the same change.
                result.append(_for_session(message.event))
        return result

    def _request_again(self, link: _Link) -> None:
        """Repeat a status request. The time limit of the first one still applies."""
        self._again = None
        if link is not self._link or not self._accepting:
            return

        def written(result: Future[None]) -> None:
            if not result.cancelled() and result.exception() is not None:
                self._loop.call_soon_threadsafe(self._on_end, link, "backend_failure")

        link.write(self._decoder.request_status()).add_done_callback(written)

    def _cancel_timers(self) -> None:
        for timer in (self._again, self._unreported):
            if timer is not None:
                timer.cancel()
        self._again = self._unreported = None

    def _on_end(self, link: _Link, reason: str) -> None:
        if link is not self._link:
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
