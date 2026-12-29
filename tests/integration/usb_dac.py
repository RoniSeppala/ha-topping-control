"""Simulate DX5 II devices on the USB ports, behind the function that opens them.

Everything here comes from docs/usb-protocol.md and its recordings, not from the code
under test. A socket that keeps the boundaries of messages stands for the hidraw file:
like that, it has an end, can be read without waiting, and reports a lost device.
"""

import asyncio
import errno
import fcntl
import json
import os
import socket
import struct
import sys
import termios
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

EVIDENCE: dict[str, Any] = json.loads(
    (Path(__file__).parents[1] / "unit/fixtures/dx5_ii_usb_evidence.json").read_bytes()
)
REQUEST = bytes(1) + bytes.fromhex(EVIDENCE["request"])
REPLY = [bytes.fromhex(report) for _, report in EVIDENCE["reply_without_bluetooth"]]
# The fields in the order of the records, like in the status over Bluetooth.
FIELDS = [name for name in EVIDENCE["bluetooth_status"] if name != "device_name"]
RECORDS = dict(zip(FIELDS, [0, *range(9, 52)], strict=False))
FOLLOWING = {
    "remote_mute": 0x713E,
    "peq_options": 0x713F,
    "pcm_options": 0x7140,
    "crossfeed_options": 0x7141,
}
# The registers which the hardware sessions have written, by the name of the setting.
REGISTERS = {
    "is_on": 0x7101,
    "volume": 0x7102,
    "is_mute": 0x7103,
    "input_type": 0x7104,
    "output_type": 0x7105,
    "audio_bt_enable": 0x7106,
    "remote_enable": 0x7108,
    # Not reported: the interface restarts at once, see restart().
    "usb_mode": 0x7109,
    "brightness_type": 0x710A,
    # Only Bluetooth restarts.
    "aptx_enable": 0x7107,
    "filter": 0x710D,
    # It changes the volume too, see recall_level().
    "mode": 0x710E,
    "display_mode": 0x7113,
    "theme": 0x7114,
    "power_trigger": 0x7115,
    "balance": 0x7116,
    "headphone_gain": 0x7117,
    "multifunction_key": 0x7118,
    "language": 0x7119,
    "input_option": 0x711A,
    "input_options": 0x711B,
    "output_options": 0x711C,
    "polarity": 0x711D,
    "step": 0x711E,
    "vu_meter_level": 0x711F,
    "vu_display_mode": 0x7120,
    "volume_memory_mode": 0x7121,
    "peq_memory_mode": 0x7122,
    "remote_a_key_function": 0x7123,
    "remote_b_key_function": 0x7124,
    "spdif_select": 0x7128,
    "crossfeed_memory_mode": 0x7129,
    "crossfeed_type": 0x712B,
    "convolution": 0x712C,
    "simple": 0x712D,
    "dim_screen_timeout": 0x713A,
    "dim_screen_type": 0x713B,
    "trigger_out": 0x713C,
    "multifunction_double_key": 0x713D,
    "remote_mute": 0x713E,
    "peq_options": 0x713F,
    "pcm_options": 0x7140,
    "crossfeed_options": 0x7141,
}
# They change no setting by themselves, and only 1 was written.
ACTIONS = {
    "scene_1": 0x7111,
    "scene_2": 0x7112,
    "button_a": 0x7125,
    "button_b": 0x7126,
    "save_1": 0x7135,
    "save_2": 0x7136,
}
NAMES = {register: name for name, register in (REGISTERS | ACTIONS).items()}
# The settings and other registers that the device reports before the changed one.
# These records have one bit for the chosen value.
CHOICES = {"convolution": 43, "simple": 44}
CROSSFEED = ("convolution", "simple", "crossfeed_type")
PEQ = ((0x1206, 0, 1), (0x1204, 192, 1), (0x7132, 1, 0))
BEFORE: dict[str, tuple[str | tuple[int, int, int], ...]] = {
    "input_type": CROSSFEED,
    "output_type": ("vu_meter_level", *CROSSFEED, *PEQ),
    "display_mode": ("vu_meter_level",),
    "simple": ("convolution",),
    "peq_memory_mode": PEQ,
}
# Invented, with the length of the 12 records.
# Without digits, which can also be part of a time or an address in a representation.
SERIAL = b"INVENTED-KLMNOPQRST".ljust(48, b"\0")
OTHER_SERIAL = b"INVENTED-9876543210".ljust(48, b"\0")
EMPTY = bytes(16)
# Eleven filters with five values for each channel, and the preamp. The device needs all
# of them for a preview (inferred).
PROFILE_VALUES = frozenset(
    {
        *(256 * band + sub for band in range(0x91, 0x9C) for sub in range(1, 11)),
        *range(0x9C01, 0x9C05),
    }
)
PEQ_REGISTERS = PROFILE_VALUES | {
    *(0x1120, 0x110B, 0x110C, 0x110D, 0x110E, 0x7132, 0x7134, 0x7137)
}
# The real device sends a report every 2 ms, so a program has read the old ones long
# before 63 are waiting. This one is faster, and waits for the program instead.
BURST = 30
# Reads and changes of the PEQ, with the names of docs/usb-protocol.md.
GET_PROFILES, PROFILES, ACTIVE, SELECT = 0x1120, 0x1106, 0x1206, 0x110E
ADD, RENAME_INDEX, RENAME_NAME = 0x110B, 0x110C, 0x110D
PEQ_ON, HEARTBEAT = 0x7132, 0x7134
# The preview, as verified. That the filters of an earlier one remain in it is an
# assumption for the worst case.
PREVIEW = 0x7137
# Verified: how long a preview lasts whose start is not repeated, in seconds.
START_ALONE = 2.04
# Verified: how long after the second start the device reports that it has accepted it, in
# two parts.
ACCEPTED_AFTER = (0.02, 0.09)
# Verified: how long after these the end of a preview is reported.
ENDED_BY_PEQ = 0.086
ENDED_BY_SLOT = 0.142
ENDED_BY_STANDBY = 2.7
ASK_PREVIEW = bytes.fromhex("00 22 33 10 01 01 71 37 00 00 00 00 00 00 66 77 00")
UNITY = 2**25
# Recorded: how long after the last echo the active profile is reported, in seconds,
# and the time between two reports of an upload (627 in 1.53 s).
RENAMED_AFTER, ADDED_AFTER = 0.035, 0.06
UPLOAD_PACE = 0.00244
# Of 100 values that were written during uploads, the real device stored the first 21,
# lost the next two and stored the others. In another test it reported every value during
# uploads. That a queue was full is inferred.
QUEUE, LOST = 21, 2


def profile(name: str, *filters: tuple[int, int, int, int, int]) -> list[int]:
    """Build the 78 numbers of a profile, with the same filters on both channels.

    A filter is on, type, frequency, gain and Q in the units of the device.
    """
    text = name.encode()[:15].ljust(15, b"\0") + bytes((10,))
    numbers = list(struct.unpack("<4I", text))
    numbers += [1, UNITY, 1, UNITY]
    unused = (0, 1, 1000, 0, 7070)
    side: list[int] = []
    for on, kind, frequency, gain, quality in (*filters, *[unused] * 11)[:11]:
        side += [on + 256 * kind + 65536 * (gain % 256), frequency, quality]
    return [*numbers, *side, *side, 0, 0, 0, 0]


def place_of(register: int) -> tuple[int, str]:
    """Return where an edit register is in a profile, and which value it has there."""
    if register > 0x9C00:
        # Preamp left, on, right, on.
        number = register - 0x9C01
        return 4 + (number ^ 1), "whole"
    band, sub = (register >> 8) - 0x91, (register & 0xFF) - 1
    side, value = divmod(sub, 5)
    first = (8, 41)[side] + 3 * band
    return {
        0: (first, "type"),
        1: (first + 1, "whole"),
        2: (first, "gain"),
        3: (first + 2, "whole"),
        4: (first, "on"),
    }[value]


def checksum(data: bytes) -> bytes:
    """Calculate the CRC-16/Modbus by its definition, one bit after the other."""
    crc = 0xFFFF
    for byte in data:
        for bit in range(8):
            carry = (crc ^ (byte >> bit)) & 1
            crc >>= 1
            if carry:
                crc ^= 0xA001
    return crc.to_bytes(2, "big")


def report(register: int, value: int | bytes, count: int = 1, index: int = 0) -> bytes:
    """Build a report of the device."""
    if isinstance(value, int):
        value = (value & 0xFFFFFFFF).to_bytes(4, "big")
    middle = bytes((0x20, count, index)) + register.to_bytes(2, "big") + value
    return b"\x22\x33" + middle + checksum(middle) + b"\x66\x77\x00"


def write_frame(register: int, value: int, count: int = 1, index: int = 1) -> bytes:
    """Build the only accepted form of a change."""
    if register == 0x7101:
        return bytes(1) + report(register, value)
    return (
        bytes.fromhex("00 22 33 20")
        + bytes((count, index))
        + struct.pack(">Hi", register, value)
        + bytes.fromhex("00 00 66 77 00")
    )


def unread(end: socket.socket) -> int:
    """Return how much the other end has not read yet."""
    size = fcntl.ioctl(end, termios.TIOCOUTQ, bytes(4))
    return int.from_bytes(size, sys.byteorder)


# Sends several reports in its own way.
type Sender = Callable[[socket.socket], Awaitable[None]]


class UsbDac:
    """One device, which keeps its state while it is not connected."""

    def __init__(self, ports: UsbPorts, name: str, serial: bytes) -> None:
        self.ports = ports
        self.name = name
        self.serial = serial
        self.product = "DX5 II"
        # The name in its records.
        self.reported_name = b"DX5 II"
        self.settings: dict[str, int] = {
            name: value
            for name, value in EVIDENCE["bluetooth_status"].items()
            if name != "device_name"
        }
        # What a scene sets.
        self.scene: dict[str, int] = {}
        # The volume that the device recalls when it leaves DAC mode, which is not the one
        # of before, and the one of the next input or output, which counts only then.
        self.preamp_level = 70
        self.next_level = 198
        self.left_dac = False
        # Every program that has opened it, each with its reports.
        self.programs: dict[socket.socket, asyncio.Queue[bytes | Sender | None]] = {}
        self.tasks: list[asyncio.Task[None]] = []
        self.written: list[bytes] = []
        self.opened = 0
        # Sent to a program as soon as it opens the device.
        self.old_changes: list[bytes] = []
        self.open_error: int | None = None
        # After it was plugged in, the system needs 0.1 s to allow programs to open it.
        # Only the tests about that set it.
        self.ready_time = 0.0
        self.ready_at = 0.0
        # Between the end of a mute and the new volume that has ended it. Recorded: 0.09 s.
        self.mute_pause = 0.02
        # The value of 7138, and how long it is 0 when Bluetooth restarts. Recorded: 10 s.
        self.bluetooth_ready = 1
        self.bluetooth_restart = 0.1
        self.timers: list[asyncio.TimerHandle] = []
        self.on_open: Callable[[], None] = lambda: None
        # How long the interface is away after a new USB mode, or None if it stays.
        self.restart_time: float | None = 0.05
        # Replaces the answer to a change or to a request for the settings.
        self.on_change: Callable[[str, int], None] = self.change
        self.on_request: Callable[[], None] = self.answer
        # The PEQ. The values of an edit are held until the on value of their channel.
        self.peq_on = 1
        self.active = 0
        self.profiles = [
            profile("Invented", (1, 1, 1000, 30, 7070)),
            profile("Other", (1, 4, 105, -20, 7071)),
        ]
        self.held: dict[int, int] = {}
        # Whether an on value applies everything that is held for its channel. The real
        # device did not, with one sample for each case.
        self.whole_channel = False
        self.renamed = 0
        # How much later than recorded the active profile is reported after a new name
        # or a new profile. None if it is not, as after most names of the real device.
        self.late: float | None = 0
        self.parts: list[int] = []
        # Whether edits, names and new profiles have an effect, which only reading shows.
        self.effective = True
        self.on_get_profiles: Callable[[], None] = self.upload
        # Whether an upload takes as long as recorded, so that others get in between.
        self.slow_upload = False
        # The uploads that are running, and what was written to the PEQ during them.
        self.uploading = 0
        self.upload_lock = asyncio.Lock()
        self.queue = QUEUE
        self.queued = 0
        # What a new name or profile has in the place of a lost value. For the real
        # device this is unknown.
        self.instead = 0
        # Whether a selection is followed by the active profile. When another program
        # made it, the real device did not do that in 6 of 6 cases.
        self.reports_selected = True
        self.heartbeats = 0
        # The preview: its three numbers, and the filters that are heard instead of the
        # active profile.
        self.preview = (0, 0, 0)
        self.scratch = profile("", (1, 1, 60, 120, 7070))
        self.preview_parts: list[int] = []
        self.preview_questions = 0
        # What was written since the first start.
        self.filled: set[int] = set()
        # Ends a preview that was not started twice, with all values in between.
        self.alone: asyncio.TimerHandle | None = None
        # Whether the preview has turned the PEQ on.
        self.turned_on = False
        # Replaces the answer to the question for a preview.
        self.on_ask_preview: Callable[[], None] = self.report_preview

    # What happens at the device

    @property
    def previewing(self) -> bool:
        return self.preview[0] >> 24 == 1

    @property
    def heard(self) -> list[int]:
        """Return the preamps and filters that are heard."""
        return (self.scratch if self.previewing else self.profiles[self.active])[4:]

    def report_preview(self) -> None:
        self.send(*self.preview_reports())

    def preview_reports(self) -> list[bytes]:
        """Describe the preview, with the slot that is active now if nothing plays."""
        word, *marks = self.preview
        if not self.previewing:
            word = self.active << 8
        return [report(PREVIEW, item, 3, at) for at, item in enumerate((word, *marks))]

    def play_foreign(self, *filters: tuple[int, int, int, int, int]) -> None:
        """Let another program play a preview."""
        self.scratch = profile("", *filters)
        self.preview = (0x01020000 | self.active << 8, 0x11111111, 0x22222222)
        self.report_preview()

    def change(self, field: str, value: int) -> None:
        """Do what was recorded: change a setting, and report in the same order."""
        if field in ACTIONS:
            self.act(field)
            return
        old = self.settings[field]
        if field in ("aptx_enable", "audio_bt_enable") and old != value:
            # Directly after the report of the change.
            self.later(0, self.restart_bluetooth)
        if field == "volume" and self.settings["is_mute"]:
            # Until the new volume follows, a status shows the old one without a mute.
            self.settings["is_mute"] = 0
            self.report_setting("is_mute")
            self.later(self.mute_pause, self.change, field, value)
            return
        self.settings[field] = value
        if field == "mode" and value == old == 0:
            # Not reported.
            return
        if field == "is_on":
            self.send(report(0x1114, 1 - value, index=1))
            self.report_setting("is_on")
            if not value:
                self.end_later(ENDED_BY_STANDBY)
            if value and not old:
                # Not reported.
                self.settings["is_mute"] = 0
                self.report_setting("vu_meter_level")
                self.send(report(0x712A, self.settings["dc_detection_sensitivity"]))
                self.report_setting("vu_meter_level")
                self.report_setting("display_mode")
            return
        if field == "step" and old != value:
            # Not reported.
            volume = self.settings["volume"]
            self.settings["volume"] = volume // 2 if value else volume * 2
        elif field in ("mode", "input_type", "output_type") and old != value:
            self.recall_level(field, value)
        elif field == "crossfeed_type":
            if value == 2 and old != value:
                for name in CROSSFEED:
                    self.report_setting(name)
            return
        elif field == "usb_mode":
            # Also with the value that it already has.
            if self.restart_time is not None:
                self.restart(self.restart_time)
            return
        for item in BEFORE.get(field, ()):
            if isinstance(item, str):
                self.report_setting(item)
            else:
                register, number, index = item
                self.send(report(register, number, index=index))
        self.report_setting(field)
        if field == "mode" and value:
            self.report_setting("vu_meter_level")

    def restart_bluetooth(self) -> None:
        """Report 7138 without a request, as recorded: 0, and later 1."""
        self.set_bluetooth_ready(0)
        self.later(self.bluetooth_restart, self.set_bluetooth_ready, 1)

    def set_bluetooth_ready(self, value: int) -> None:
        self.bluetooth_ready = value
        self.send(report(0x7138, value))

    def later(self, delay: float, action: Callable[..., None], *args: Any) -> None:
        self.timers.append(self.ports.loop.call_later(delay, action, *args))

    def recall_level(self, field: str, value: int) -> None:
        """Change the volume with the line mode, or with the first route after it.

        The volume is not reported, so that only a status shows it. The one of the next
        route was only recorded over Bluetooth.
        """
        if field != "mode":
            if self.left_dac:
                self.settings["volume"] = self.next_level
            self.left_dac = False
        elif value:
            self.settings["volume"] = 0
        else:
            self.settings["volume"] = self.preamp_level
            self.left_dac = True

    def act(self, action: str) -> None:
        """Recall a scene, press a button that sets the brightness, or save a scene."""
        if action.startswith("scene"):
            self.settings |= self.scene
            for name in self.scene:
                self.report_setting(name)
            self.send(report(ACTIONS[action], 1))
        elif action.startswith("button"):
            self.settings["brightness_type"] = 2
            self.report_setting("brightness_type")

    def upload(self) -> None:
        """Send all profiles, as was recorded."""
        if self.slow_upload:
            self.tasks.append(self.ports.loop.create_task(self.upload_slowly()))
        else:
            self.send(*self.upload_reports())

    async def upload_slowly(self) -> None:
        """Send all profiles after those of an earlier request.

        What the real device does with a request during an upload is unknown.
        """
        self.uploading += 1
        try:
            async with self.upload_lock:
                reports = self.upload_reports()
                for at in range(0, len(reports), 4):
                    if at:
                        await asyncio.sleep(4 * UPLOAD_PACE)
                    self.send(*reports[at : at + 4])
        finally:
            self.uploading -= 1
            if not self.uploading:
                self.queued = 0

    def end_preview(self) -> list[bytes]:
        """End a preview that plays, and return what the device reports then.

        Verified for an end by a program and by the device itself. What it only holds is
        dropped.
        """
        if not self.previewing:
            return self.preview_reports()
        self.preview = (0, 0, 0)
        self.held.clear()
        if self.turned_on:
            self.turned_on = False
            self.peq_on = 0
        return [report(ACTIVE, self.active, index=1), *self.after_preview_change()]

    def after_preview_change(self) -> list[bytes]:
        return [
            # The value was not recorded.
            report(0x1112, 0),
            report(0x1204, 0xC0 + self.peq_on, index=1),
            report(PEQ_ON, self.peq_on),
            *(report(PREVIEW, item, 3, at) for at, item in enumerate(self.preview)),
        ]

    def start_preview(self, numbers: tuple[int, int, int]) -> None:
        """Start a preview, which lasts only if this is done twice.

        Verified: with 104 values in between, the device only repeats the second start,
        and ends the preview as if there had been none. With 114 it accepts it. Seen
        once: a start turns the PEQ on, and the end turns it off again.
        """
        if not self.peq_on:
            self.peq_on = 1
            self.turned_on = True
        again, self.preview = self.preview == numbers, numbers
        if again and not self.filled >= PROFILE_VALUES:
            self.report_preview()
            return
        if self.alone is not None:
            self.alone.cancel()
            self.alone = None
        if again:
            first, *others = self.after_preview_change()
            self.later(ACCEPTED_AFTER[0], self.send, first)

            def accepted() -> None:
                # Otherwise the reports of the end have come instead.
                if self.preview == numbers:
                    self.send(*others)

            self.later(ACCEPTED_AFTER[1], accepted)
            return
        self.filled = set()
        self.send(report(PEQ_ON, self.peq_on), *self.preview_reports())

        def end() -> None:
            self.alone = None
            if self.preview == numbers:
                self.send(*self.end_preview())

        self.alone = self.ports.loop.call_later(START_ALONE, end)
        self.timers.append(self.alone)

    def stores(self) -> bool:
        """Whether a value that is written now is stored. It is reported in any case."""
        if not self.uploading:
            return True
        self.queued += 1
        return not self.queue < self.queued <= self.queue + LOST

    def report_active(self) -> None:
        """Report the active profile once, as after a new name or a new profile."""
        self.send(report(ACTIVE, self.active, index=1))

    def report_active_later(self, delay: float) -> None:
        if (late := self.late) is None:
            return

        async def later() -> None:
            await asyncio.sleep(delay + late)
            self.report_active()

        self.tasks.append(self.ports.loop.create_task(later()))

    def upload_reports(self) -> list[bytes]:
        result = [report(ACTIVE, self.active, index=1)]
        # The second number is always the same.
        for index, number in enumerate((len(self.profiles), 1)):
            result.append(report(PROFILES, number, 2, index))
        for numbers in self.profiles:
            result += [
                report(PROFILES, number, 78, index)
                for index, number in enumerate(numbers)
            ]
        return result

    def select(self, index: int) -> None:
        """Select a profile, also for another program, which ends a preview."""
        self.active = index
        active = [report(ACTIVE, index, index=1)] if self.reports_selected else []
        self.send(report(SELECT, index), *active, report(PEQ_ON, self.peq_on), *active)
        self.end_later(ENDED_BY_SLOT)

    def end_later(self, delay: float) -> None:
        """End a preview because of something else. The report comes later."""
        if self.previewing:
            reports = self.end_preview()
            self.later(delay, lambda: self.send(*reports))

    def change_peq(self, register: int, value: int, count: int, index: int) -> None:
        """Do what was recorded for a write to a register of the PEQ."""
        if register == GET_PROFILES:
            assert value == 1
            self.on_get_profiles()
        elif register == HEARTBEAT:
            assert value == 1
            self.heartbeats += 1
        elif register == PREVIEW:
            assert count == 3
            if index == 0:
                self.preview_parts = []
            assert index == len(self.preview_parts)
            self.preview_parts.append(value & 0xFFFFFFFF)
            if len(self.preview_parts) == 3:
                word, one, two = self.preview_parts
                assert word == 0 == one == two or (
                    word & 0xFF == 0 and word >> 16 == 0x0102
                )
                if word == 0:
                    self.send(*self.end_preview())
                else:
                    self.start_preview((word, one, two))
        elif register == PEQ_ON:
            self.peq_on = value
            self.turned_on = False
            self.send(report(0x1204, 0xC0 + value, index=1), report(PEQ_ON, value))
            self.end_later(ENDED_BY_PEQ)
        elif register == SELECT:
            self.select(value)
        elif register == RENAME_INDEX:
            self.send(report(register, value, count, index))
            if self.stores():
                self.renamed = value
        elif register == RENAME_NAME:
            assert count == 4
            self.send(report(register, value, count, index))
            if index == 0:
                self.parts = []
            assert index == len(self.parts)
            self.parts.append(value & 0xFFFFFFFF if self.stores() else self.instead)
            if len(self.parts) == 4:
                self.report_active_later(RENAMED_AFTER)
            if len(self.parts) == 4 and self.effective:
                # The 16th byte is the number of filters, which stays.
                number = self.profiles[self.renamed][3] & 0xFF000000
                last = self.parts[3] | number
                self.profiles[self.renamed][:4] = [*self.parts[:3], last]
        elif register == ADD:
            assert count == 74
            self.send(report(register, value, count, index))
            if index == 0:
                self.parts = []
            assert index == len(self.parts)
            self.parts.append(value & 0xFFFFFFFF if self.stores() else self.instead)
            if len(self.parts) == 74 and self.effective:
                self.profiles.append([*self.parts, 0, 0, 0, 0])
                self.active = len(self.profiles) - 1
                self.report_active_later(ADDED_AFTER)
        else:
            self.hold(register, value)

    def hold(self, register: int, value: int) -> None:
        """Report a value of an edit at once, and apply it with the on value."""
        self.send(report(register, value))
        if not self.stores():
            return
        if self.previewing:
            self.filled.add(register)
        self.held[register] = value
        if register > 0x9C00:
            if register % 2:
                return
            group = [register - 1, register]
        else:
            if (register & 0xFF) % 5:
                return
            group = [register - 4 + number for number in range(5)]
        if self.whole_channel:
            side = self.side_of(register)
            group = [item for item in self.held if self.side_of(item) == side]
        for item in group:
            if item not in self.held:
                continue
            new = self.held.pop(item)
            if not self.effective:
                continue
            place, kind = place_of(item)
            numbers = self.scratch if self.previewing else self.profiles[self.active]
            shift = {"on": 0, "type": 8, "gain": 16}.get(kind)
            if shift is None:
                numbers[place] = new
            else:
                numbers[place] &= ~(0xFF << shift)
                numbers[place] |= (new & 0xFF) << shift

    @staticmethod
    def side_of(register: int) -> int:
        return (register & 0xFF) > (2 if register > 0x9C00 else 5)

    def send_level(self, left: int, right: int, bands: bytes = b"\xc4" * 30) -> None:
        """Send one group of level reports."""
        first = struct.pack(">hh", right, left)
        self.send(report(0x7130, first, 2, 0), report(0x7130, 0, 2, 1))
        padded = bands + bytes(2)
        for index in range(8):
            part = padded[4 * index : 4 * index + 4][::-1]
            self.send(report(0x7131, part, 8, index))

    def report_setting(self, field: str) -> None:
        self.send(report(REGISTERS[field], self.settings[field]))

    def reply(self) -> list[bytes]:
        """Return the recorded reply with the present values."""
        name = self.reported_name.ljust(32, b"\0")
        records = {
            (0x710C, 1 + part): name[4 * part : 4 * part + 4][::-1] for part in range(8)
        }
        records |= {
            (0x7133, part): self.serial[4 * part : 4 * part + 4] for part in range(12)
        }
        values: dict[tuple[int, int], int | bytes] = {**records}
        values[0x7138, 0] = self.bluetooth_ready
        values[PEQ_ON, 0] = self.peq_on
        for field, value in self.settings.items():
            if field in FOLLOWING:
                values[FOLLOWING[field], 0] = value
            elif field in CHOICES:
                values[0x710C, CHOICES[field]] = 2**value
            else:
                values[0x710C, RECORDS[field]] = value
        result = []
        for item in REPLY:
            register = int.from_bytes(item[5:7], "big")
            present = values.get((register, item[4]), item[7:11])
            result.append(report(register, present, item[3], item[4]))
        return result

    def answer(self) -> None:
        # The device sends empty reports whenever it has nothing else.
        self.send(EMPTY, *self.reply(), EMPTY)

    def send(self, *reports: bytes) -> None:
        for queue in self.programs.values():
            for item in reports:
                queue.put_nowait(item)

    def send_with(self, sender: Sender) -> None:
        """Let a function send when its turn comes. What follows waits for its end.

        So replies never mix. What the real device does with a request during a reply is
        unknown, but its next one begins only 0.13 s after the request.
        """
        for queue in self.programs.values():
            queue.put_nowait(sender)

    def unplug(self) -> None:
        """Pull out the cable: what was sent before still arrives."""
        self.ports.remove(self)
        for queue in self.programs.values():
            queue.put_nowait(None)

    def restart(self, away: float) -> None:
        """Leave USB and come back with the same name and numbers, as after a replug."""
        self.unplug()
        self.later(away, self.ports.plug, self)

    # The file

    def open(self) -> int:
        """Return the file of a program that opens the device."""
        if self.open_error is not None:
            raise OSError(self.open_error, os.strerror(self.open_error))
        if self.ports.loop.time() < self.ready_at:
            raise OSError(errno.EACCES, os.strerror(errno.EACCES))
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        for end in (ours, theirs):
            end.setblocking(False)
        self.opened += 1
        self.ports.loop.call_soon_threadsafe(self._connect, ours)
        self.on_open()
        return theirs.detach()

    def _connect(self, ours: socket.socket) -> None:
        queue = self.programs[ours] = asyncio.Queue()
        for item in self.old_changes:
            queue.put_nowait(item)
        self.ports.loop.add_reader(ours, self._receive, ours)
        self.tasks.append(self.ports.loop.create_task(self._pump(ours, queue)))

    def _receive(self, ours: socket.socket) -> None:
        try:
            data = ours.recv(64)
        except BlockingIOError:
            return
        except ConnectionResetError:
            data = b""
        if not data:
            # The program has closed the device.
            self.programs.pop(ours).put_nowait(None)
            self.ports.loop.remove_reader(ours)
            return
        if data == ASK_PREVIEW:
            # Apart from the rest, because every reading of the profiles adds one.
            self.preview_questions += 1
        else:
            self.written.append(data)
        self.receive(data)

    def receive(self, data: bytes) -> None:
        """Accept only the request and the changes with the recorded form."""
        if data == REQUEST:
            self.on_request()
            return
        if data == ASK_PREVIEW:
            self.on_ask_preview()
            return
        assert len(data) == 17
        register, value = struct.unpack(">Hi", data[6:12])
        if register not in NAMES:
            count, index = data[4], data[5]
            assert data == write_frame(register, value, count, index)
            # Never written: delete a profile, and select one channel.
            assert register in PEQ_REGISTERS
            if register not in (ADD, RENAME_NAME, PREVIEW):
                assert (count, index) == (1, 1)
            self.change_peq(register, value, count, index)
            return
        assert data == write_frame(register, value)
        self.on_change(NAMES[register], value)

    async def _pump(self, ours: socket.socket, queue: asyncio.Queue[Any]) -> None:
        """Send in the order in which it happened."""
        sent = 0
        try:
            while (item := await queue.get()) is not None:
                if sent == BURST:
                    # The system has no event for this.
                    while unread(ours):  # noqa: ASYNC110
                        await asyncio.sleep(0.0005)
                    sent = 0
                if not isinstance(item, bytes):
                    await item(ours)
                    continue
                await self.ports.loop.sock_sendall(ours, item)
                sent += 1
        except BrokenPipeError, ConnectionResetError:
            # The program has closed the device, the second one with unread reports.
            pass
        finally:
            if self.programs.pop(ours, None) is not None:
                self.ports.loop.remove_reader(ours)
            ours.close()

    @property
    def changes(self) -> list[tuple[int, int]]:
        """Return the changes that were written, as register and value."""
        return [
            struct.unpack(">Hi", data[6:12]) for data in self.written if data != REQUEST
        ]


class UsbPorts:
    """The files of the operating system about its hidraw devices."""

    def __init__(self, root: Path) -> None:
        self.loop = asyncio.get_running_loop()
        self.sysfs = root / "class"
        self.devices = root / "devices"
        self.sysfs.mkdir(parents=True)
        self.plugged: dict[str, UsbDac] = {}
        self.all: list[UsbDac] = []
        # Linux gives every new connection the next number on its bus.
        self.connections = 0

    def add(self, serial: bytes = SERIAL, name: str = "hidraw0") -> UsbDac:
        dac = UsbDac(self, name, serial)
        self.all.append(dac)
        self.plug(dac)
        return dac

    def plug(self, dac: UsbDac, interface: str = "02") -> None:
        """Create the files, with the serial number where Linux shows it."""
        self.connections += 1
        port = self.devices / f"1-{dac.name[-1]}"
        hid = port / f"1-{dac.name[-1]}:1.{int(interface, 16)}" / "0003:152A:8750.0001"
        hid.mkdir(parents=True)
        serial = dac.serial.rstrip(b"\0").decode()
        for path, text in (
            (port / "idVendor", "152a"),
            (port / "idProduct", "8750"),
            (port / "product", dac.product),
            (port / "serial", serial),
            (port / "busnum", "1"),
            (port / "devnum", str(self.connections)),
            (hid.parent / "bInterfaceNumber", interface),
            (hid / "uevent", f"HID_NAME=TOPPING {dac.product}\nHID_UNIQ={serial}"),
        ):
            path.write_text(f"{text}\n")
        entry = self.sysfs / dac.name
        entry.mkdir()
        (entry / "device").symlink_to(hid)
        # The numbers of a socket.
        (entry / "dev").write_text("0:0\n")
        dac.ready_at = self.loop.time() + dac.ready_time
        self.plugged[dac.name] = dac

    def remove(self, dac: UsbDac) -> None:
        if self.plugged.pop(dac.name, None) is None:
            return
        entry = self.sysfs / dac.name
        for path in entry.iterdir():
            path.unlink()
        entry.rmdir()
        port = self.devices / f"1-{dac.name[-1]}"
        for folder, folders, files in os.walk(port, topdown=False):
            for item in files:
                (Path(folder) / item).unlink()
            for item in folders:
                (Path(folder) / item).rmdir()
        port.rmdir()

    def open(self, path: str) -> int:
        """Replace the function that opens a device file."""
        if (dac := self.plugged.get(Path(path).name)) is None:
            raise OSError(errno.ENOENT, os.strerror(errno.ENOENT))
        return dac.open()

    async def close(self) -> None:
        for dac in self.all:
            for timer in dac.timers:
                timer.cancel()
            for queue in dac.programs.values():
                queue.put_nowait(None)
            await asyncio.gather(*dac.tasks)
