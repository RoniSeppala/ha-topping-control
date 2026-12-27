"""Decode the USB messages of a TOPPING DX5 II without a device.

usb_link.py uses it, and no entry uses that yet; see docs/usb-connection.md. The facts
and their evidence are in docs/usb-protocol.md. The names of the registers come from
toppingctl (https://github.com/gjcourt/toppingctl).
"""

import hashlib
import hmac
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType

from .protocol import (
    _EVENT_FIELDS,
    CMD_BALANCE,
    CMD_BUTTON_A,
    CMD_BUTTON_B,
    CMD_SAVE_SCENE_1,
    CMD_SAVE_SCENE_2,
    CMD_SCENE_1,
    CMD_SCENE_2,
    CMD_VOLUME,
    CONTROL_ARGUMENTS,
    ROUTING_FIELDS,
    DeviceStatus,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
    _parse_status_message,
)

REPORT_SIZE = 16
# Sent about 500 times a second when there is nothing to report.
EMPTY_REPORT = bytes(REPORT_SIZE)
_START = b"\x22\x33"
_END = b"\x66\x77\x00"
_FROM_DEVICE = 0x20
# hidraw expects the number of the report first, which is 0 for this device.
_REPORT_NUMBER = b"\x00"
# As recorded, without a checksum.
STATUS_REQUEST = _REPORT_NUMBER + bytes.fromhex("2233100101710c000000000000667700")

SETTINGS = 0x710C
SERIAL_NUMBER = 0x7133
# Input level and spectrum. The author of toppingctl recorded them as a constant
# stream. They are no settings, so they must not cause a status request.
_METERS = (0x7130, 0x7131)

_NAME_RECORDS = range(1, 9)
# The records of SETTINGS that are numbers, by their name over Bluetooth.
_SETTINGS_FIELDS = {
    0: "is_on",
    9: "volume",
    10: "is_mute",
    11: "input_type",
    12: "output_type",
    13: "headphone_gain",
    14: "display_mode",
    15: "theme",
    16: "power_trigger",
    17: "balance",
    18: "filter",
    19: "mode",
    20: "audio_bt_enable",
    21: "aptx_enable",
    22: "remote_enable",
    23: "multifunction_key",
    24: "usb_mode",
    25: "brightness_type",
    26: "language",
    27: "sampling",
    28: "input_option",
    29: "spdif_select",
    30: "input_options",
    31: "output_options",
    32: "step",
    33: "polarity",
    34: "volume_memory_mode",
    35: "peq_memory_mode",
    36: "crossfeed_memory_mode",
    37: "dc_detection_sensitivity",
    38: "vu_meter_level",
    39: "vu_display_mode",
    40: "remote_a_key_function",
    41: "remote_b_key_function",
    42: "crossfeed_type",
    45: "xmos_version",
    46: "mcu_version",
    47: "bt_version",
    48: "dim_screen_timeout",
    49: "dim_screen_type",
    50: "trigger_out",
    51: "multifunction_double_key",
}
# These records have one bit for the chosen value: 1 << value.
_CHOICE_FIELDS = {43: "convolution", 44: "simple"}
# Registers that follow with one record each. The meaning of the last two is unknown.
_FOLLOWING_FIELDS = {
    0x713E: "remote_mute",
    0x713F: "peq_options",
    0x7140: "pcm_options",
    0x7141: "crossfeed_options",
    0x7132: None,
    0x7138: None,
}
_COUNTS = {SETTINGS: 52, SERIAL_NUMBER: 12}
# Register, count and index of every report of a reply, in the recorded order.
_REPLY = [
    (register, _COUNTS.get(register, 1), index)
    for register in (SETTINGS, *list(_FOLLOWING_FIELDS)[:-1], SERIAL_NUMBER, 0x7138)
    for index in range(_COUNTS.get(register, 1))
]


class Evidence(Enum):
    """Why a register is taken for a setting."""

    # Compared with the same setting over Bluetooth on our device, for a change over
    # Bluetooth or over USB.
    VERIFIED = "verified (hardware)"
    # Only the name in toppingctl.
    INFERRED = "inferred"


LINE_MODE = 0x710E
SAMPLING = 0x710F
# The registers in which the device reports a change. An inferred one, except for the
# line mode, never becomes an event with a value: it only makes the integration read
# the status.
CHANGES: Mapping[int, tuple[str, Evidence]] = MappingProxyType(
    {
        0x7101: ("is_on", Evidence.VERIFIED),
        0x7102: ("volume", Evidence.VERIFIED),
        0x7103: ("is_mute", Evidence.VERIFIED),
        0x7104: ("input_type", Evidence.VERIFIED),
        0x7105: ("output_type", Evidence.VERIFIED),
        0x7106: ("audio_bt_enable", Evidence.INFERRED),
        0x7107: ("aptx_enable", Evidence.INFERRED),
        0x7108: ("remote_enable", Evidence.VERIFIED),
        0x7109: ("usb_mode", Evidence.INFERRED),
        0x710A: ("brightness_type", Evidence.VERIFIED),
        0x710D: ("filter", Evidence.VERIFIED),
        LINE_MODE: ("mode", Evidence.INFERRED),
        SAMPLING: ("sampling", Evidence.INFERRED),
        0x7113: ("display_mode", Evidence.VERIFIED),
        0x7114: ("theme", Evidence.VERIFIED),
        0x7115: ("power_trigger", Evidence.VERIFIED),
        0x7116: ("balance", Evidence.VERIFIED),
        0x7117: ("headphone_gain", Evidence.VERIFIED),
        0x7118: ("multifunction_key", Evidence.VERIFIED),
        0x7119: ("language", Evidence.VERIFIED),
        0x711A: ("input_option", Evidence.VERIFIED),
        0x711B: ("input_options", Evidence.VERIFIED),
        0x711C: ("output_options", Evidence.VERIFIED),
        0x711D: ("polarity", Evidence.VERIFIED),
        0x711E: ("step", Evidence.VERIFIED),
        0x711F: ("vu_meter_level", Evidence.VERIFIED),
        0x7120: ("vu_display_mode", Evidence.VERIFIED),
        0x7121: ("volume_memory_mode", Evidence.VERIFIED),
        0x7122: ("peq_memory_mode", Evidence.VERIFIED),
        0x7123: ("remote_a_key_function", Evidence.VERIFIED),
        0x7124: ("remote_b_key_function", Evidence.VERIFIED),
        0x7128: ("spdif_select", Evidence.VERIFIED),
        0x7129: ("crossfeed_memory_mode", Evidence.VERIFIED),
        0x712A: ("dc_detection_sensitivity", Evidence.INFERRED),
        0x712B: ("crossfeed_type", Evidence.VERIFIED),
        0x712C: ("convolution", Evidence.VERIFIED),
        0x712D: ("simple", Evidence.VERIFIED),
        0x713A: ("dim_screen_timeout", Evidence.VERIFIED),
        0x713B: ("dim_screen_type", Evidence.VERIFIED),
        0x713C: ("trigger_out", Evidence.VERIFIED),
        0x713D: ("multifunction_double_key", Evidence.VERIFIED),
        0x713E: ("remote_mute", Evidence.VERIFIED),
        0x713F: ("peq_options", Evidence.VERIFIED),
        0x7140: ("pcm_options", Evidence.VERIFIED),
        0x7141: ("crossfeed_options", Evidence.VERIFIED),
    }
)
# The known values of each setting. Another one is not published from an event.
_VALUES: dict[str, Collection[int]] = dict(CONTROL_ARGUMENTS.values())
# The settings whose new value is passed on. For every other one the whole status is
# read, as over Bluetooth, and a control in progress is not trusted: its checks can
# depend on the setting, for example on the balance or the function of a button.
_EVENTS = frozenset(_EVENT_FIELDS.values()) | {
    *("brightness_type", "peq_options", "pcm_options", "crossfeed_options")
}

_BUTTON_VALUES = (*range(10), 11, 13, 14, 15)


def _numbers(command: int) -> Collection[int]:
    """Return the range of a number over Bluetooth."""
    return CONTROL_ARGUMENTS[command][1]


# The registers that may be written, with their values. Each choice is verified
# (hardware): written to our device and read back over USB and Bluetooth. For numbers,
# that was done with samples, and they have the range that Bluetooth has. Nothing else
# may be added without a test, even if the same value works over Bluetooth.
WRITABLE: Mapping[int, Collection[int]] = MappingProxyType(
    {
        0x7101: (0, 1),
        0x7102: _numbers(CMD_VOLUME),
        0x7103: (0, 1),
        0x7104: range(4),
        0x7105: range(7),
        0x7108: (0, 1),
        0x710A: range(3),
        0x710D: range(8),
        # Scenes C1 and C2.
        0x7111: (1,),
        0x7112: (1,),
        0x7113: range(3),
        0x7114: range(9),
        # Without 1 (12 V), which could put the device into standby.
        0x7115: (0, 2),
        0x7116: _numbers(CMD_BALANCE),
        0x7117: (0, 1),
        # The device replaces 10 and 12 with another function.
        0x7118: _BUTTON_VALUES,
        0x7119: range(4),
        0x711A: (0, 1),
        0x711B: _numbers(364),
        0x711C: _numbers(366),
        0x711D: (0, 1),
        0x711E: (0, 1),
        0x711F: (0, 1),
        0x7120: range(4),
        # Can recall a much louder volume at once, as over Bluetooth.
        0x7121: range(3),
        0x7122: range(3),
        0x7123: _BUTTON_VALUES,
        0x7124: _BUTTON_VALUES,
        # Press the free buttons A and B.
        0x7125: (1,),
        0x7126: (1,),
        0x7128: (0, 1),
        0x7129: range(3),
        0x712B: range(3),
        0x712C: (0, 1),
        0x712D: range(4),
        # Save the scenes C1 and C2.
        0x7135: (1,),
        0x7136: (1,),
        0x713A: (0, 10, 30, 60),
        0x713B: (0, 1),
        0x713C: (0, 1),
        0x713D: _BUTTON_VALUES,
        0x713E: (0, 1),
        0x713F: _numbers(409),
        0x7140: _numbers(410),
        0x7141: _numbers(411),
    }
)
# These need the number 0 and a checksum. Every other register has the number 1.
_CHECKED = (0x7101,)
_ACTIONS = {
    CMD_SCENE_1: 0x7111,
    CMD_SCENE_2: 0x7112,
    CMD_BUTTON_A: 0x7125,
    CMD_BUTTON_B: 0x7126,
    CMD_SAVE_SCENE_1: 0x7135,
    CMD_SAVE_SCENE_2: 0x7136,
}
# The register for each command of the shared session that can be sent over USB. An
# action has no argument, and writes 1.
COMMAND_REGISTERS: Mapping[int, int] = MappingProxyType(
    {
        command: register
        for register, (name, _) in CHANGES.items()
        for command, (argument, _) in CONTROL_ARGUMENTS.items()
        if name == argument and register in WRITABLE
    }
    | _ACTIONS
)
# Recorded: the device does not report these, or only sometimes. Only a full status
# shows whether the setting was changed.
UNREPORTED = frozenset({0x7125, 0x7126, 0x712B, 0x7135, 0x7136})
# Recorded reports of registers that are no known setting, or whose meaning is only
# inferred, and that belong to the change of another one.
_PEQ_REPORTS = frozenset({0x1204, 0x1206, 0x7132})
SIDE_REPORTS: Mapping[int, frozenset[int]] = MappingProxyType(
    {
        0x7101: frozenset({0x1114, 0x712A}),
        0x7105: _PEQ_REPORTS,
        0x7122: _PEQ_REPORTS,
    }
)


@dataclass(frozen=True, slots=True)
class Record:
    """One report with a valid frame."""

    opcode: int
    count: int
    index: int
    register: int
    # Not in the representation, because it can be a part of the serial number.
    value: bytes = field(repr=False)

    @property
    def number(self) -> int:
        """The value as a number without a sign."""
        return int.from_bytes(self.value, "big")


@dataclass(frozen=True)
class SupersededReply:
    """A complete reply that a change overtook, so the status must be read again."""


@dataclass(frozen=True)
class WriteReport:
    """The report of the value that was written, which is the reply to the change."""

    # What the report means if no reply is awaited.
    event: StatusEvent | UnrecognisedEvent | None = field(default=None, compare=False)


type UsbMessage = (
    DeviceStatus | SupersededReply | WriteReport | StatusEvent | UnrecognisedEvent
)


def _checksum(data: bytes) -> bytes:
    """Return the CRC-16/Modbus with the high byte first."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc.to_bytes(2, "big")


def parse_report(report: bytes) -> Record | None:
    """Validate one report. Return None for an empty one."""
    if report == EMPTY_REPORT:
        return None
    if len(report) != REPORT_SIZE:
        raise ProtocolError("invalid_length", "Invalid USB report length")
    if not report.startswith(_START) or not report.endswith(_END):
        raise ProtocolError("invalid_magic", "Invalid USB report frame")
    if _checksum(report[2:11]) != report[11:13]:
        raise ProtocolError("checksum", "Invalid USB report checksum")
    return Record(
        opcode=report[2],
        count=report[3],
        index=report[4],
        register=int.from_bytes(report[5:7], "big"),
        value=bytes(report[7:11]),
    )


def _number(name: str | None, record: Record) -> int:
    """Return the value of a setting. Only the balance can be negative."""
    return int.from_bytes(record.value, "big", signed=name == "balance")


def _device_name(records: Sequence[Record]) -> str:
    """Join 4 characters of each record, which come last character first."""
    name = b"".join(record.value[::-1] for record in records).rstrip(b"\0")
    # Printable ASCII, so also without a zero in the middle.
    if not name or not all(0x20 <= byte < 0x7F for byte in name):
        raise ProtocolError("invalid_fields", "Invalid USB device name")
    return name.decode("ascii")


def serial_fingerprint(records: Sequence[Record], key: bytes) -> str | None:
    """Return a keyed hash of the serial number, or None if the device has none.

    The serial number is private, and no error contains it. The key keeps others from
    finding it by trying all numbers.
    """
    if not key:
        raise ProtocolError("invalid_command", "Missing key for the fingerprint")
    count = _COUNTS[SERIAL_NUMBER]
    if [(item.opcode, item.register, item.count, item.index) for item in records] != [
        (_FROM_DEVICE, SERIAL_NUMBER, count, index) for index in range(count)
    ]:
        raise ProtocolError("invalid_reply", "Invalid USB identity records")
    serial = b"".join(record.value for record in records)
    if not any(serial):
        return None
    return hmac.new(key, serial, hashlib.sha256).hexdigest()


def build_write(register: int, value: int) -> bytes:
    """Encode a change of a register, and refuse everything that is not WRITABLE."""
    if (
        type(register) is not int
        or type(value) is not int
        or register not in WRITABLE
        or value not in WRITABLE[register]
    ):
        raise ProtocolError("invalid_command", "Unsupported USB register or value")
    checked = register in _CHECKED
    contents = (
        bytes((_FROM_DEVICE, 1, 0 if checked else 1))
        + register.to_bytes(2, "big")
        + value.to_bytes(4, "big", signed=True)
    )
    checksum = _checksum(contents) if checked else bytes(2)
    return _REPORT_NUMBER + _START + contents + checksum + _END


class UsbDecoder:
    """Turn the reports of one opened device into messages.

    Use a new one each time the device is opened, and after an error or a reply that
    did not arrive in time. A reply does not say which request it answers, so a late
    one could be taken for the answer to the next request.
    """

    def __init__(self, serial_key: bytes | None = None) -> None:
        """Calculate the fingerprint of the serial number only with a key."""
        if serial_key is not None and not serial_key:
            raise ProtocolError("invalid_command", "Missing key for the fingerprint")
        self._serial_key = serial_key
        self.fingerprint: str | None = None
        self._failed = False
        # The first reports can be old changes, until a status has shown the present.
        self._synchronised = False
        # The next report of the reply, or None while no reply is expected.
        self._position: int | None = None
        self._records: list[Record] = []
        # The last value of each register, and those reported since the last complete
        # reply. The next one may be from before them, even if requested later.
        self._known: dict[int, int] = {}
        self._reported: dict[int, int] = {}
        self._superseded = False
        self._written: tuple[int, int] | None = None

    def expect(self, register: int, value: int) -> None:
        """Take the next report of this value for the reply. Call it at the write.

        If the change was refused after that, the report of somebody else's change would
        be taken for ours.
        """
        self._written = register, value

    def value(self, register: int) -> int | None:
        """Return the last known value of a register."""
        return self._known.get(register)

    def request_status(self) -> bytes:
        """Expect a reply from now on, and return the request to write."""
        if self._failed or self._position is not None:
            raise ProtocolError("invalid_command", "USB status not available")
        self._position = 0
        self._superseded = False
        return STATUS_REQUEST

    def note_gap(self) -> UnrecognisedEvent | None:
        """Reports may have been lost, so any setting can have changed unnoticed."""
        if self._position is not None:
            self._superseded = True
        return UnrecognisedEvent(0) if self._synchronised else None

    def feed(self, report: bytes) -> UsbMessage | None:
        """Decode one report. After an error, the decoder cannot be used again."""
        if self._failed:
            raise ProtocolError("invalid_reply", "USB decoder already failed")
        try:
            return self._decode(report)
        except ProtocolError:
            self._failed = True
            self._records.clear()
            raise

    def _decode(self, report: bytes) -> UsbMessage | None:
        record = parse_report(report)
        # Another program can make the device repeat a request, with its own opcode.
        if record is None or record.opcode != _FROM_DEVICE:
            return None
        place = (record.register, record.count, record.index)
        if self._position is not None and place == _REPLY[self._position]:
            return self._add(record, self._position)
        if (count := _COUNTS.get(record.register)) is not None:
            if self._position or (self._position == 0 and record.count != count):
                raise ProtocolError("invalid_reply", "Unexpected USB status record")
            # Part of a reply that another program asked for.
            return None
        if record.register in _METERS:
            return None
        return self._change(record)

    def _add(self, record: Record, position: int) -> UsbMessage | None:
        if record.register != SERIAL_NUMBER or self._serial_key is not None:
            self._records.append(record)
        if position + 1 < len(_REPLY):
            self._position = position + 1
            return None
        self._position = None
        records, self._records = self._records, []
        return self._complete(records)

    def _complete(self, records: list[Record]) -> DeviceStatus | SupersededReply:
        settings = records[: _COUNTS[SETTINGS]]
        raw: dict[str, object] = {
            "device_name": _device_name([settings[index] for index in _NAME_RECORDS])
        }
        numbers = {
            name: _number(name, settings[index])
            for index, name in _SETTINGS_FIELDS.items()
        }
        for index, choice in _CHOICE_FIELDS.items():
            bits = settings[index].number
            value = bits.bit_length() - 1
            # Otherwise the setting stays unknown, and a change of it is refused.
            if bits.bit_count() == 1 and value in _VALUES[choice]:
                numbers[choice] = value
        present: dict[int, int] = {}
        for record in records:
            if record.register in _FOLLOWING_FIELDS:
                name = _FOLLOWING_FIELDS[record.register]
                present[record.register] = _number(name, record)
                if name is not None:
                    numbers[name] = present[record.register]
        present |= {
            register: numbers[name]
            for register, (name, _) in CHANGES.items()
            if name in numbers
        }
        # The same validation as for a status over Bluetooth.
        status = _parse_status_message(
            {"session_id": 1, "errcode": 0, "errmsg": "", "data": raw | numbers}
        )
        reported, self._reported = self._reported, {}
        if self._superseded or any(
            present.get(register, value) != value
            for register, value in reported.items()
        ):
            return SupersededReply()
        self._known |= present
        self._synchronised = True
        if self._serial_key is not None:
            self.fingerprint = serial_fingerprint(
                [item for item in records if item.register == SERIAL_NUMBER],
                self._serial_key,
            )
        return status

    def _change(
        self, record: Record
    ) -> WriteReport | StatusEvent | UnrecognisedEvent | None:
        register = record.register
        name, evidence = CHANGES.get(register, (None, Evidence.INFERRED))
        value = _number(name, record)
        single = (record.count, record.index) == (1, 0)
        tracked = single and (name is not None or register in _FOLLOWING_FIELDS)
        repeated = tracked and self._known.get(register) == value
        if self._position and not repeated:
            # Some records can be from before this change and others from after it.
            self._superseded = True
        if tracked:
            self._known[register] = value
            self._reported[register] = value
            if register == 0x711E:
                # The number of the volume changes too, and is not reported.
                self._reported.pop(0x7102, None)
        if not self._synchronised:
            return None
        event = self._event(record, name, evidence, value, tracked, repeated)
        if single and self._written == (register, value):
            self._written = None
            return WriteReport(event)
        return event

    def _event(
        self,
        record: Record,
        name: str | None,
        evidence: Evidence,
        value: int,
        tracked: bool,
        repeated: bool,
    ) -> StatusEvent | UnrecognisedEvent | None:
        """Return what a change means if it is not ours."""
        register = record.register
        if repeated and register in _FOLLOWING_FIELDS:
            # Also part of every reply that another program asks for. Two programs
            # that react to it with a request would never stop.
            return None
        if register == LINE_MODE and tracked and value in _VALUES["mode"]:
            # An event only adds caution here: it is not shown before a status, and a
            # visit to DAC mode that is over by then is remembered.
            return StatusEvent("mode", value, True)
        if (
            not tracked
            or name is None
            or evidence is Evidence.INFERRED
            or name not in _EVENTS
            or value not in _VALUES[name]
        ):
            return UnrecognisedEvent(register)
        # A routing change can also change the volume. For the input, the caller decides.
        # The others may be the end of an older reply that another program asked for.
        reconcile = (
            name in ROUTING_FIELDS and name != "input_type"
        ) or register in _FOLLOWING_FIELDS
        return StatusEvent(name, value, reconcile)
