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
from collections.abc import Callable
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
# The registers which the hardware session has written, by the name of the setting.
REGISTERS = {
    "is_on": 0x7101,
    "volume": 0x7102,
    "is_mute": 0x7103,
    "input_type": 0x7104,
    "output_type": 0x7105,
    "remote_enable": 0x7108,
    "brightness_type": 0x710A,
    "filter": 0x710D,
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
SERIAL = b"INVENTED-0123456789".ljust(48, b"\0")
OTHER_SERIAL = b"INVENTED-9876543210".ljust(48, b"\0")
EMPTY = bytes(16)
# The real device sends a report every 2 ms, so a program has read the old ones long
# before 63 are waiting. This one is faster, and waits for the program instead.
BURST = 30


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


def write_frame(register: int, value: int) -> bytes:
    """Build the only accepted form of a change."""
    if register == 0x7101:
        return bytes(1) + report(register, value)
    return (
        bytes.fromhex("00 22 33 20 01 01")
        + struct.pack(">Hi", register, value)
        + bytes.fromhex("00 00 66 77 00")
    )


def unread(end: socket.socket) -> int:
    """Return how much the other end has not read yet."""
    size = fcntl.ioctl(end, termios.TIOCOUTQ, bytes(4))
    return int.from_bytes(size, sys.byteorder)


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
        # Every program that has opened it, each with its reports.
        self.programs: dict[socket.socket, asyncio.Queue[bytes | None]] = {}
        self.tasks: list[asyncio.Task[None]] = []
        self.written: list[bytes] = []
        self.opened = 0
        # Sent to a program as soon as it opens the device.
        self.old_changes: list[bytes] = []
        self.open_error: int | None = None
        self.on_open: Callable[[], None] = lambda: None
        # Replaces the answer to a change or to a request for the settings.
        self.on_change: Callable[[str, int], None] = self.change
        self.on_request: Callable[[], None] = self.answer

    # What happens at the device

    def change(self, field: str, value: int) -> None:
        """Do what was recorded: change a setting, and report in the same order."""
        if field in ACTIONS:
            self.act(field)
            return
        old = self.settings[field]
        self.settings[field] = value
        if field == "is_on":
            self.send(report(0x1114, 1 - value, index=1))
            self.report_setting("is_on")
            if value and not old:
                # Not reported.
                self.settings["is_mute"] = 0
                self.report_setting("vu_meter_level")
                self.send(report(0x712A, self.settings["dc_detection_sensitivity"]))
                self.report_setting("vu_meter_level")
                self.report_setting("display_mode")
            return
        if field == "volume" and self.settings["is_mute"]:
            # Reported about 0.15 s before the volume.
            self.settings["is_mute"] = 0
            self.report_setting("is_mute")
        elif field == "step" and old != value:
            # Not reported.
            volume = self.settings["volume"]
            self.settings["volume"] = volume // 2 if value else volume * 2
        elif field == "crossfeed_type":
            if value == 2 and old != value:
                for name in CROSSFEED:
                    self.report_setting(name)
            return
        for item in BEFORE.get(field, ()):
            if isinstance(item, str):
                self.report_setting(item)
            else:
                register, number, index = item
                self.send(report(register, number, index=index))
        self.report_setting(field)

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

    def unplug(self) -> None:
        """Pull out the cable: what was sent before still arrives."""
        self.ports.remove(self)
        for queue in self.programs.values():
            queue.put_nowait(None)

    # The file

    def open(self) -> int:
        """Return the file of a program that opens the device."""
        if self.open_error is not None:
            raise OSError(self.open_error, os.strerror(self.open_error))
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
        self.written.append(data)
        self.receive(data)

    def receive(self, data: bytes) -> None:
        """Accept only the request and the changes with the recorded form."""
        if data == REQUEST:
            self.on_request()
            return
        assert len(data) == 17
        register, value = struct.unpack(">Hi", data[6:12])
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
            for queue in dac.programs.values():
                queue.put_nowait(None)
            await asyncio.gather(*dac.tasks)
