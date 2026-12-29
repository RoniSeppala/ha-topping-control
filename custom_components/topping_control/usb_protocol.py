"""Decode the USB messages of a TOPPING DX5 II without a device.

usb_link.py uses it, and no entry uses that yet; see docs/usb-connection.md. The facts
and their evidence are in docs/usb-protocol.md. The names of the registers come from
toppingctl (https://github.com/gjcourt/toppingctl).
"""

import hashlib
import hmac
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from types import MappingProxyType
from typing import Any

from .peq import FILTERS, SLOTS, PeqState, PreviewState, parse_peq
from .protocol import (
    _EVENT_FIELDS,
    CMD_BALANCE,
    CMD_BUTTON_A,
    CMD_BUTTON_B,
    CMD_PEQ_FILTER,
    CMD_PEQ_PREAMP,
    CMD_PEQ_PROFILE,
    CMD_PEQ_RENAME,
    CMD_PEQ_SLOT,
    CMD_SAVE_SCENE_1,
    CMD_SAVE_SCENE_2,
    CMD_SCENE_1,
    CMD_SCENE_2,
    CMD_VOLUME,
    CONTROL_ARGUMENTS,
    LEVEL_MINIMUM,
    ROUTING_FIELDS,
    DeviceStatus,
    InputLevel,
    PeqReply,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
    _parse_status_message,
    build_request,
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
# Input level and spectrum, about 48 groups a second. They are no settings, so they must
# not cause a status request.
_METERS = {0x7130: 2, 0x7131: 8}
LEVEL_REPORTS = sum(_METERS.values())
# Recorded: goes to 0 and back to 1 by itself around a restart of Bluetooth. Inferred:
# Bluetooth of the device is ready. It is no setting.
BLUETOOTH_READY = 0x7138
# Requests that change nothing: more input levels, and the PEQ profiles.
_HEARTBEAT, _GET_PROFILES = 0x7134, 0x1120

PEQ_ENABLED = 0x7132
# The preview of the PEQ. Everything about its frames is here and in build_preview() and
# read_preview(). Recorded with the web tool of TOPPING. The start, the
# end, and that the values are not stored meanwhile, were tested.
_PREVIEW = 0x7137
_PREVIEW_SIZE = 3
# The source of a preview of single filters.
AUDITION = 2
PREVIEW_REQUEST = _REPORT_NUMBER + bytes.fromhex("22331001017137000000000000667700")
_PROFILES = 0x1106
_ACTIVE_PROFILE = 0x1206
_SELECT_PROFILE = 0x110E
_ADD_PROFILE = 0x110B
_RENAME_INDEX, _RENAME_NAME = 0x110C, 0x110D
_PREAMP = 0x9C00
# Reported when a program, also this one, changes a profile. Deleting is 110a, and is
# never sent.
_PROFILE_CHANGES = frozenset((*range(0x110A, 0x110E), *range(0x9101, _PREAMP + 5)))
# The numbers of one profile in an upload, and how many of them a new one has.
_PROFILE_SIZE, _NEW_PROFILE_SIZE = 78, 74
_NAME_BYTES = 15
_LEFT_FILTERS, _RIGHT_FILTERS = 8, 41
_FIR = 3
# The registers of the eleventh filter begin with this.
LAST_BAND = 0x91 + FILTERS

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
# Registers that follow with one record each. Whether the PEQ is on is no part of a status
# over Bluetooth, and neither is the last one.
_FOLLOWING_FIELDS = {
    0x713E: "remote_mute",
    0x713F: "peq_options",
    0x7140: "pcm_options",
    0x7141: "crossfeed_options",
    PEQ_ENABLED: None,
    BLUETOOTH_READY: None,
}
_COUNTS = {SETTINGS: 52, SERIAL_NUMBER: 12}
# Register, count and index of every report of a reply, in the recorded order.
_REPLY = [
    (register, _COUNTS.get(register, 1), index)
    for register in (
        SETTINGS,
        *list(_FOLLOWING_FIELDS)[:-1],
        SERIAL_NUMBER,
        BLUETOOTH_READY,
    )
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
# The registers in which the device reports a change. An inferred one never becomes an
# event with a value: it only makes the integration read the status.
CHANGES: Mapping[int, tuple[str, Evidence]] = MappingProxyType(
    {
        0x7101: ("is_on", Evidence.VERIFIED),
        0x7102: ("volume", Evidence.VERIFIED),
        0x7103: ("is_mute", Evidence.VERIFIED),
        0x7104: ("input_type", Evidence.VERIFIED),
        0x7105: ("output_type", Evidence.VERIFIED),
        0x7106: ("audio_bt_enable", Evidence.VERIFIED),
        0x7107: ("aptx_enable", Evidence.VERIFIED),
        0x7108: ("remote_enable", Evidence.VERIFIED),
        0x7109: ("usb_mode", Evidence.VERIFIED),
        0x710A: ("brightness_type", Evidence.VERIFIED),
        0x710D: ("filter", Evidence.VERIFIED),
        LINE_MODE: ("mode", Evidence.VERIFIED),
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
        PEQ_ENABLED: ("enable", Evidence.VERIFIED),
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
# may be released without a test, even if the same value works over Bluetooth.
WRITABLE: Mapping[int, Collection[int]] = MappingProxyType(
    {
        0x7101: (0, 1),
        0x7102: _numbers(CMD_VOLUME),
        0x7103: (0, 1),
        0x7104: range(4),
        0x7105: range(7),
        0x7106: range(3),
        0x7108: (0, 1),
        # Restarts the USB interface, which ends this connection.
        0x7109: (0, 1),
        0x710A: range(3),
        # Restarts Bluetooth, but not this connection.
        0x7107: (0, 1),
        0x710D: range(8),
        # DAC mode plays at the full level on the line outputs.
        LINE_MODE: (0, 1),
        # Scenes C1 and C2.
        0x7111: (1,),
        0x7112: (1,),
        0x7113: range(3),
        0x7114: range(9),
        0x7115: range(3),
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
        PEQ_ENABLED: (0, 1),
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
# The commands of the PEQ that build_change() sends besides those above. Selecting one
# channel (342) is not among them: over USB, every channel has its own registers.
PEQ_CHANGES = frozenset(
    {CMD_PEQ_SLOT, CMD_PEQ_FILTER, CMD_PEQ_PREAMP, CMD_PEQ_PROFILE, CMD_PEQ_RENAME}
)
# Recorded reports of registers that are no known setting, or whose meaning is only
# inferred, and that belong to the change of another one. The slot, and whether the PEQ
# is on, are events with a value, which the shared session allows.
PEQ_REPORTS = frozenset({0x1204})
# Recorded with the end of a preview, which standby causes, and which can happen at any
# time. They contain no setting: the first one only tells which channels are edited.
PREVIEW_REPORTS = PEQ_REPORTS | {0x1112}
# Recorded: the device reports these before the state of a preview when it has accepted the
# repeated start, 14 of 14 times. The end of a preview has the same reports, but the active
# profile comes before them, 17 of 17 times.
_ACCEPTED = (0x1112, 0x1204)
SIDE_REPORTS: Mapping[int, frozenset[int]] = MappingProxyType(
    {
        0x7101: frozenset({0x1114, 0x712A}),
        0x7105: PEQ_REPORTS,
        0x7122: PEQ_REPORTS,
        PEQ_ENABLED: PEQ_REPORTS,
        _SELECT_PROFILE: PEQ_REPORTS,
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
    """A change overtook the reply, or a part is lost: the status must be read again."""


@dataclass(frozen=True)
class WriteReport:
    """The report of the value that was written, which is the reply to the change."""

    # What the report means if no reply is awaited.
    event: StatusEvent | UnrecognisedEvent | None = field(default=None, compare=False)


@dataclass(frozen=True)
class SupersededProfiles:
    """The profiles must be requested again.

    Somebody else's upload ended, which may have replaced the requested one, or a part
    was lost. Then the rest may still arrive.
    """

    lost: bool = False


@dataclass(frozen=True)
class PreviewReport:
    """What the device says about a preview, or None if that cannot be read."""

    state: PreviewState | None
    # Whether it plays from now on until it is ended.
    accepted: bool = False


type UsbMessage = (
    DeviceStatus
    | SupersededReply
    | PeqReply
    | SupersededProfiles
    | WriteReport
    | PreviewReport
    | StatusEvent
    | UnrecognisedEvent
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


def _frame(register: int, value: int, count: int = 1, index: int = 1) -> bytes:
    """Encode one number for the device, with a checksum where it needs one."""
    checked = register in _CHECKED
    contents = (
        bytes((_FROM_DEVICE, count, 0 if checked else index))
        + register.to_bytes(2, "big")
        + (value & 0xFFFFFFFF).to_bytes(4, "big")
    )
    checksum = _checksum(contents) if checked else bytes(2)
    return _REPORT_NUMBER + _START + contents + checksum + _END


HEARTBEAT = _frame(_HEARTBEAT, 1)
PROFILES_REQUEST = _frame(_GET_PROFILES, 1)


def build_write(register: int, value: int) -> bytes:
    """Encode a change of a register, and refuse everything that is not WRITABLE."""
    if (
        type(register) is not int
        or type(value) is not int
        or register not in WRITABLE
        or value not in WRITABLE[register]
    ):
        raise ProtocolError("invalid_command", "Unsupported USB register or value")
    return _frame(register, value)


# A filter (91 is the first one) or the preamp (9c) of one channel (0 is the left one).
type Group = tuple[int, int]


@dataclass(frozen=True)
class UsbWrite:
    """The frames of one change, which must be written together and in this order."""

    # Each with the pause after it in seconds.
    frames: tuple[tuple[bytes, float], ...] = field(repr=False)
    # The report that stands for the reply.
    register: int
    # It can be a part of a name.
    value: int = field(repr=False)
    # What the device can report before it. These reports prove nothing.
    before: tuple[tuple[int, int], ...] = field(default=(), repr=False)
    # Whether the change is confirmed only by reading the profiles, so that a missing
    # report does not matter.
    read_back: bool = False


def _group(register: int) -> tuple[Group, bool] | None:
    """Return what a register of an edit belongs to, and whether it is the on value."""
    band, sub = register >> 8, (register & 0xFF) - 1
    size = 2 if band == _PREAMP >> 8 else 5
    if band not in range(0x91, (_PREAMP >> 8) + 1) or sub not in range(2 * size):
        return None
    return (band, sub // size), sub % size == size - 1


def edit_groups(command: int, data: Mapping[str, Any]) -> list[Group]:
    """Return the filters or preamps that an edit writes, one for each channel."""
    band = _PREAMP >> 8
    if command == CMD_PEQ_FILTER:
        band = 0x91 + data["fir_index"]
    sides = (0, 1) if data["l_or_r"] == 2 else (data["l_or_r"],)
    return [(band, side) for side in sides]


def _group_values(group: Group, data: Mapping[str, Any]) -> list[tuple[int, int]]:
    """Return all registers and values of a filter or preamp, with the on value last."""
    band, side = group
    fields = ["gain", "enable"]
    if band != _PREAMP >> 8:
        fields = ["type", "frequency", "gain", "q_val", "enable"]
    first = (band << 8) + side * len(fields)
    return [(first + place, data[name]) for place, name in enumerate(fields, 1)]


def _present(group: Group, state: PeqState | None) -> dict[str, int]:
    """Return the values that a filter or preamp has now, as checked arguments."""
    band, side = group
    if state is None or band == LAST_BAND:
        # The eleventh filter is never written to a stored profile.
        raise ProtocolError("invalid_command", "Unknown value held by the device")
    channel = state.right if side else state.left
    data = {"peq_index": state.slot - 1}
    if band == _PREAMP >> 8:
        command = CMD_PEQ_PREAMP
        data |= {"l_or_r": side, "enable": channel.enabled, "gain": channel.gain}
    else:
        command = CMD_PEQ_FILTER
        item = channel.filters[band - 0x91]
        data |= {"fir_index": band - 0x91, "l_or_r": side, "enable": item.enabled}
        data |= {"type": item.type, "frequency": item.frequency_hz}
        data |= {"gain": item.gain, "q_val": item.q_val}
    data["enable"] = int(data["enable"])
    build_request(command, 1, data)
    return data


def _edit(
    command: int,
    data: Mapping[str, Any],
    held: Collection[Group],
    state: PeqState | None,
) -> UsbWrite:
    """Write a whole filter or preamp of the active profile, for one or both channels.

    The device holds every value back until the on value of the same channel, which is
    therefore the last one. All values are written, also those that stay the same: a
    value that somebody else has left there would otherwise take effect with ours.

    What is held for another filter did not take effect in one test of each case. As a
    precaution, those filters still get their present values again, before the first on
    value.
    """
    values: list[tuple[int, int]] = []
    groups = edit_groups(command, data)
    for group in groups:
        others = sorted(
            other for other in held if other[1] == group[1] and other not in groups
        )
        parts = [_group_values(other, _present(other, state)) for other in others]
        parts.append(_group_values(group, data))
        values += [item for part in parts for item in part[:-1]]
        values += [part[-1] for part in parts]
    return UsbWrite(
        tuple((_frame(register, value), 0) for register, value in values),
        *values[-1],
        tuple(values[:-1]),
        read_back=True,
    )


def _name_numbers(name: object, last: int) -> list[int]:
    """Return a name as 4 numbers, whose 16th byte has another meaning."""
    assert isinstance(name, str)
    text = name.encode()
    # A letter with an accent takes 2 bytes, so a valid name may still not fit.
    if len(text) > _NAME_BYTES:
        raise ProtocolError("invalid_command", "Too long name of a USB profile")
    text = text.ljust(_NAME_BYTES, b"\0") + bytes((last,))
    return [int.from_bytes(text[at : at + 4], "little") for at in range(0, 16, 4)]


def _filter_numbers(item: Mapping[str, int]) -> tuple[int, int, int]:
    settings = item["enable"] | item["type"] << 8 | (item["gain"] & 0xFF) << 16
    return settings, item["frequency"], item["q_val"]


# The filter 11, which the device does not use, as it was written.
_LAST_FILTER = {"enable": 0, "type": 1, "gain": 0, "frequency": 1000, "q_val": 7070}
# The same in a preview, as the web tool of TOPPING was recorded.
_LAST_PREVIEW_FILTER = {**_LAST_FILTER, "frequency": 632}
# If a start is interrupted, these change nothing that can be heard. No edit replaces
# them, so they would otherwise prevent all of them.
_HARMLESS = frozenset(
    value
    for side in (0, 1)
    for value in _group_values((LAST_BAND, side), _LAST_PREVIEW_FILTER)
)


def _new_profile(data: Mapping[str, Any]) -> UsbWrite:
    """Write a whole profile. The device selects it and reports its number."""
    numbers = _name_numbers(data["name"], FILTERS)
    for side in ("left", "right"):
        gain = data[f"{side}_gain"]
        numbers += [gain["enable"], gain["gain"]]
    for side in ("left", "right"):
        for item in (*data[f"{side}_filters"], _LAST_FILTER):
            numbers += _filter_numbers(item)
    assert len(numbers) == _NEW_PROFILE_SIZE
    return UsbWrite(
        tuple(
            # As recorded: a pause after every 10th.
            (_frame(_ADD_PROFILE, number, len(numbers), at), 0.02 * (at % 10 == 9))
            for at, number in enumerate(numbers)
        ),
        _ACTIVE_PROFILE,
        data["index"],
        tuple((_ADD_PROFILE, number) for number in numbers),
        read_back=True,
    )


def _rename(data: Mapping[str, Any], state: PeqState | None) -> UsbWrite:
    """Write a name. After its values, the device may report the active profile again.

    Nothing else ends the wait early, because every value is reported at once. If that
    report arrives later, among the profiles, they are read once more.
    """
    if state is None:
        raise ProtocolError("invalid_command", "Unknown active USB profile")
    numbers = _name_numbers(data["name"], 0)
    return UsbWrite(
        (
            (_frame(_RENAME_INDEX, data["index"]), 0.05),
            *(
                (_frame(_RENAME_NAME, number, len(numbers), at), 0)
                for at, number in enumerate(numbers)
            ),
        ),
        _ACTIVE_PROFILE,
        state.slot - 1,
        (
            (_RENAME_INDEX, data["index"]),
            *((_RENAME_NAME, number) for number in numbers),
        ),
        read_back=True,
    )


def build_change(
    command: int,
    arguments: Mapping[str, Any],
    held: Collection[Group] = (),
    state: PeqState | None = None,
) -> UsbWrite:
    """Encode a command of the shared session, and refuse what has no evidence.

    An edit also needs what the device may still hold back. An edit and a new name need
    the present profile.
    """
    if command in PEQ_CHANGES:
        # The same limits as over Bluetooth.
        build_request(command, 1, arguments)
        if command == CMD_PEQ_PROFILE:
            return _new_profile(arguments)
        if command == CMD_PEQ_RENAME:
            return _rename(arguments, state)
        if command == CMD_PEQ_SLOT:
            # Counted from 0 here.
            index = arguments["peq_index"] - 1
            return UsbWrite(
                ((_frame(_SELECT_PROFILE, index), 0),), _SELECT_PROFILE, index
            )
        return _edit(command, arguments, held, state)
    if (register := COMMAND_REGISTERS.get(command)) is None:
        raise ProtocolError("invalid_command", "Unsupported USB command")
    # An action has no argument.
    value = next(iter(arguments.values()), 1)
    return UsbWrite(((build_write(register, value), 0),), register, value)


def build_preview(state: PreviewState) -> list[bytes]:
    """Encode the start or the end of a preview, which has three numbers."""
    marks = state.marks
    if (
        state.slot not in range(SLOTS)
        or state.source not in range(256)
        or any(type(mark) is not int or not 0 <= mark < 2**32 for mark in marks)
    ):
        raise ProtocolError("invalid_command", "Unsupported USB preview")
    # The end has no slot and no marks.
    word = 1 << 24 | state.source << 16 | state.slot << 8
    return [
        _frame(_PREVIEW, number, _PREVIEW_SIZE, at)
        for at, number in enumerate((word, *marks) if state.active else (0, 0, 0))
    ]


def read_preview(numbers: Sequence[int]) -> PreviewState | None:
    """Read the three numbers of a preview, or return None if they mean something else."""
    word, *marks = numbers
    active, slot = word >> 24, word >> 8 & 0xFF
    if active not in (0, 1) or slot not in range(SLOTS) or word & 0xFF:
        return None
    return PreviewState(active == 1, slot, (marks[0], marks[1]), word >> 16 & 0xFF)


def preview_writes(state: PeqState) -> list[UsbWrite]:
    """Return all filters and preamps of a profile, with the preamps first.

    They go into the preview only while one is active. Otherwise they are stored. The
    eleventh filter, which is off, is written nowhere else. Without it, the device did
    not accept the start.
    """
    groups = [(band, side) for band in (0x9C, *range(0x91, 0x9C)) for side in (0, 1)]
    result = []
    for group in groups:
        last = group[0] == LAST_BAND
        values = _group_values(
            group, _LAST_PREVIEW_FILTER if last else _present(group, state)
        )
        result.append(
            UsbWrite(
                # As verified for the filters of a stored profile.
                tuple((_frame(*value), 0.01) for value in values),
                *values[-1],
                tuple(values[:-1]),
                read_back=True,
            )
        )
    return result


def _register(report: bytes) -> int:
    return int.from_bytes(report[5:7], "big")


def is_level_report(report: bytes) -> bool:
    """Whether a report is part of an input level, without checking it."""
    return _register(report) in _METERS


def parse_level(reports: Sequence[bytes]) -> InputLevel | None:
    """Read one group of level reports, or return None if it is not complete."""
    try:
        records = [parse_report(report) for report in reports]
    except ProtocolError:
        # Nothing depends on a level, and the next one follows at once.
        return None
    if [
        (item.opcode, item.register, item.count, item.index)
        for item in records
        if item is not None
    ] != [
        (_FROM_DEVICE, register, count, index)
        for register, count in _METERS.items()
        for index in range(count)
    ]:
        return None
    values = [item.value for item in records if item is not None]
    # The right channel comes first. The next number has no known meaning.
    right, left = (
        int.from_bytes(values[0][at : at + 2], "big", signed=True) for at in (0, 2)
    )
    # Inferred: the bands begin with the low byte, because the unused bytes of the last
    # number are the high ones.
    bands = b"".join(value[::-1] for value in values[_METERS[0x7130] :])[:30]
    left, right, *rest = (
        max(LEVEL_MINIMUM, min(0, value))
        for value in (left, right, *(byte - 256 * (byte > 127) for byte in bands))
    )
    return InputLevel(left, right, tuple(rest))


def _read_filters(numbers: Sequence[int]) -> list[dict[str, int | None]]:
    """Read the filters of one channel, with unknown content as it is."""
    result = []
    for at in range(0, len(numbers), _FIR):
        settings, frequency, quality = numbers[at : at + _FIR]
        gain = settings >> 16
        result.append(
            {
                "enable": settings & 0xFF,
                "type": settings >> 8 & 0xFF,
                # The fourth byte is always 0. Otherwise the filter is not understood.
                "gain": None if gain > 0xFF else gain - 0x100 * (gain > 0x7F),
                "frequency": frequency,
                "q_val": quality,
            }
        )
    return result


def _read_name(numbers: Iterable[int]) -> str:
    """Read a name, which the device cuts after 15 bytes, even within a letter."""
    text = b"".join(number.to_bytes(4, "little") for number in numbers)[:_NAME_BYTES]
    return text.partition(b"\0")[0].decode("utf-8", errors="ignore")


def read_profiles(profiles: Sequence[Sequence[int]], active: int) -> PeqState | None:
    """Return the active profile and all names, checked like those over Bluetooth."""
    if active not in range(len(profiles)):
        return None
    numbers = profiles[active]
    names = [_read_name(profile[:4]) for profile in profiles]
    left = _read_filters(numbers[_LEFT_FILTERS:_RIGHT_FILTERS])
    right = _read_filters(numbers[_RIGHT_FILTERS:_NEW_PROFILE_SIZE])
    state = parse_peq(
        {
            "names": names,
            "peq": {
                "index": active,
                "name": names[active],
                "gain": {
                    "left": {"enable": numbers[4], "gain": numbers[5]},
                    "right": {"enable": numbers[6], "gain": numbers[7]},
                },
                "filters": {"left": left[:FILTERS], "right": right[:FILTERS]},
            },
        }
    )
    if state is None:
        return None
    return replace(
        state,
        by_channel=True,
        # Only a value of 0 is known to mean that it is not used.
        more_filters=any(side[FILTERS]["enable"] for side in (left, right)),
    )


@dataclass
class _Upload:
    """The profiles that are arriving."""

    # Whether it began after our request, so that it shows the present.
    requested: bool
    numbers: list[int] = field(default_factory=list, repr=False)

    @property
    def place(self) -> tuple[int, int]:
        """The count and index of the next report."""
        if (at := len(self.numbers)) < 2:
            return 2, at
        return _PROFILE_SIZE, (at - 2) % _PROFILE_SIZE

    @property
    def complete(self) -> bool:
        return (
            len(self.numbers) > 1
            and len(self.numbers) == 2 + self.numbers[0] * _PROFILE_SIZE
        )

    @property
    def profiles(self) -> list[list[int]]:
        return [
            self.numbers[at : at + _PROFILE_SIZE]
            for at in range(2, len(self.numbers), _PROFILE_SIZE)
        ]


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
        # Values of the same change, whose reports mean nothing.
        self._written_before: Counter[tuple[int, int]] = Counter()
        # The active profile from 0, as last reported.
        self._active: int | None = None
        # It was reported again, which is an event unless an upload follows.
        self._active_again = False
        # The profiles were requested, and have changed since then.
        self._wanted = False
        self._torn = False
        self._upload: _Upload | None = None
        # The profiles have changed since the last request, and an event has said so.
        self._outdated = False
        # Uploads that were requested here and have not begun, whether or not anybody
        # still wants them, and whether one is arriving, whoever asked for it.
        self._expected = 0
        self._arriving = False
        # Counts everything that shows that an upload is still going on.
        self.upload_reports = 0
        # The active profile can follow a selection by somebody else this many times.
        self._following = 0
        # The numbers of a preview that are arriving, and what was reported since the last
        # ones that can tell why they are.
        self._preview: list[int] = []
        self._before_preview: list[int] = []
        # The filters and preamps with a value that the device may still hold back. The
        # caller keeps them for the next connection.
        self.held: set[Group] = set()
        # The start of a preview was written on this connection.
        self.fills_preview = False

    def expect(
        self, register: int, value: int, before: Iterable[tuple[int, int]] = ()
    ) -> None:
        """Take the next report of this value for the reply. Call it at the write.

        If the change was refused after that, the report of somebody else's change would
        be taken for ours.
        """
        self._written = register, value
        self._written_before = Counter(before)

    @property
    def unreported(self) -> bool:
        """Whether a report is missing that was expected before the last value."""
        return bool(self._written_before)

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

    @property
    def active_slot(self) -> int | None:
        """Return the slot that was last reported as the active one, from 1."""
        return None if self._active is None else self._active + 1

    def request_profiles(self) -> bytes:
        """Expect all profiles from now on, and return the request to write."""
        if self._failed:
            raise ProtocolError("invalid_command", "USB profiles not available")
        self._wanted = True
        if self._upload is None or not self._upload.requested:
            # A repeated request does not make an upload better that is arriving.
            self._torn = False
        self._outdated = False
        self._expected += 1
        return PROFILES_REQUEST

    @property
    def uploading(self) -> bool:
        """Whether the device sends its profiles or is about to, for anybody.

        It loses values that are written meanwhile, although it reports them.
        """
        return self._arriving or self._expected > 0 or self._active_again

    @property
    def arriving(self) -> bool:
        """Whether an upload has begun and its end has not been seen."""
        return self._arriving

    def forget_uploads(self) -> None:
        """Expect no more of any upload, because none has been arriving for long."""
        self._arriving = False
        self._expected = 0

    def abandon_profiles(self) -> None:
        """Ignore the profiles that were requested, also if they are arriving."""
        self._wanted = False
        if self._upload is not None:
            self._upload.requested = False

    def note_profile_change(self) -> StatusEvent | None:
        """Tell once that the profiles have changed or may have."""
        self._torn = True
        if self._outdated or self._active is None or not self._synchronised:
            return None
        self._outdated = True
        return self._active_event()

    @property
    def has_pending(self) -> bool:
        """Whether an event waits until it is clear that no upload follows."""
        return self._active_again

    def take_pending(self) -> StatusEvent | None:
        """Return the event for a profile that was reported again, if there is one."""
        pending, self._active_again = self._active_again, False
        return self._active_event() if pending else None

    def _active_event(self) -> StatusEvent:
        assert self._active is not None
        # The same number can stand for another profile, so it is always passed on.
        return StatusEvent("peq_index", self._active + 1, True)

    def note_gap(self) -> list[UsbMessage]:
        """Reports may have been lost here, so any setting can have changed unnoticed.

        Any part of a reply can be missing, also its end, which nothing would show. So
        the rest of it is ignored, and the caller asks again.
        """
        messages: list[UsbMessage] = []
        self._preview = []
        # The report that tells an end from a start may be missing.
        self._before_preview = [0]
        if self._position is not None:
            self._position = None
            self._records.clear()
            messages.append(SupersededReply())
        self._upload = None
        if self._wanted:
            # An upload that begins before the next request is not used either: the
            # report before it, of the active profile, may be missing.
            self._wanted = False
            messages.append(SupersededProfiles(lost=True))
        if self._synchronised:
            messages.append(UnrecognisedEvent(0))
        return messages

    def receive(self, report: bytes) -> list[UsbMessage]:
        """Decode one report, and add an event that has waited for it."""
        pending, self._active_again = self._active_again, False
        message = self.feed(report)
        messages: list[UsbMessage] = []
        if pending and self._upload is None:
            # Otherwise the report was only the beginning of an upload.
            if _register(report) == _PREVIEW or (
                message is None and _register(report) == BLUETOOTH_READY
            ):
                # It says nothing, so the upload can still follow.
                self._active_again = True
            else:
                messages.append(self._active_event())
        if message is not None:
            messages.append(message)
        return messages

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
        if record.register in (_ACTIVE_PROFILE, *_ACCEPTED):
            # One more than an accepted start has, so that more never look like it.
            self._before_preview = [*self._before_preview, record.register][-3:]
        place = (record.register, record.count, record.index)
        if self._position is not None and place == _REPLY[self._position]:
            return self._add(record, self._position)
        if (count := _COUNTS.get(record.register)) is not None:
            if self._position or (self._position == 0 and record.count != count):
                raise ProtocolError("invalid_reply", "Unexpected USB status record")
            # Part of a reply that another program asked for.
            return None
        if record.register in (*_METERS, _HEARTBEAT, _GET_PROFILES):
            return None
        if record.register == _PROFILES:
            return self._add_profile(record)
        if record.register == _ACTIVE_PROFILE:
            return self._activate(record.number)
        if record.register == _SELECT_PROFILE or record.register in _PROFILE_CHANGES:
            return self._change_profile(record)
        if record.register == _PREVIEW:
            return self._add_preview(record)
        if record.register == BLUETOOTH_READY:
            # Outside its place in a reply it says nothing about a setting.
            return None
        return self._change(record)

    def _add_preview(self, record: Record) -> PreviewReport | None:
        """Collect the three numbers of a preview, which count only together."""
        if record.count != _PREVIEW_SIZE:
            self._preview = []
            return PreviewReport(None)
        if record.index == 0:
            self._preview = []
        if record.index != len(self._preview):
            # A part is missing, so this answers nothing.
            self._preview = []
            return None
        self._preview.append(record.number)
        if len(self._preview) < _PREVIEW_SIZE:
            return None
        numbers, self._preview = self._preview, []
        before, self._before_preview = self._before_preview, []
        state = read_preview(numbers)
        return PreviewReport(
            state, state is not None and state.active and before == [*_ACCEPTED]
        )

    def _add_profile(self, record: Record) -> PeqReply | SupersededProfiles | None:
        """Collect an upload, which is complete and in order, or is none."""
        place = (record.count, record.index)
        self._arriving = True
        self.upload_reports += 1
        if place == (2, 0):
            self._expected = max(0, self._expected - 1)
            self._following = 0
            # A second request can start it again.
            self._upload = _Upload(self._wanted)
        if (upload := self._upload) is None:
            # The rest of one that began before.
            return None
        if place != upload.place or (place == (2, 0) and record.number > SLOTS):
            self._upload = None
            if upload.requested:
                raise ProtocolError("invalid_reply", "Unexpected USB profile record")
            return None
        upload.numbers.append(record.number)
        if not upload.complete:
            return None
        self._upload = None
        self._arriving = False
        if not upload.requested:
            # The device may have dropped our request because of it.
            return SupersededProfiles() if self._wanted else None
        self._wanted = False
        # What was written before the request has been reported by now, or never will be.
        self._written_before.clear()
        if self._written is not None and self._written[0] in (
            _ACTIVE_PROFILE,
            *_PROFILE_CHANGES,
        ):
            self._written = None
        if self._torn or self._active is None:
            # Some profiles can be from before a change and others from after it.
            return PeqReply(None)
        return PeqReply(read_profiles(upload.profiles, self._active))

    def _activate(
        self, active: int
    ) -> WriteReport | StatusEvent | UnrecognisedEvent | None:
        """Note which profile is active. An upload begins with the same report."""
        if active not in range(SLOTS):
            self._active = None
            return UnrecognisedEvent(_ACTIVE_PROFILE) if self._synchronised else None
        known, self._active = self._active, active
        if self._upload is not None and known != active:
            self._torn = True
        if not self._synchronised:
            return None
        event = self._active_event()
        if self._written == (_ACTIVE_PROFILE, active):
            self._written = None
            return WriteReport(event)
        if known not in (None, active):
            self._following = 0
            return event
        if self._following:
            # The selection was the news.
            self._following -= 1
            return None
        if self._wanted and (self._upload is None or not self._upload.requested):
            return None
        if self._upload is not None:
            self._torn = True
            return event
        if known is None:
            return event
        self._active_again = True
        return None

    def _change_profile(self, record: Record) -> UsbMessage | None:
        """Tell our own change of a profile from somebody else's."""
        change = record.register, record.number
        if (found := _group(record.register)) is not None:
            group, on = found
            # During an upload, it is reported but perhaps not stored.
            if on and not self._arriving:
                self.held.discard(group)
            elif not (self.fills_preview and change in _HARMLESS):
                self.held.add(group)
        if self._matches(self._written, change):
            self._written = None
            if record.register == _SELECT_PROFILE:
                self._active = record.number
            return WriteReport()
        for written in self._written_before:
            if self._matches(written, change):
                self._written_before -= Counter([written])
                return None
        if record.register == _SELECT_PROFILE:
            return self._select(record.number)
        return self.note_profile_change()

    def _select(self, active: int) -> UsbMessage | None:
        """Note that somebody else has selected a profile.

        The report of the active profile may follow twice, or not at all.
        """
        if active not in range(SLOTS):
            return self._activate(active)
        self._active = active
        if self._upload is not None:
            self._torn = True
        if not self._synchronised:
            return None
        self._following = 2
        return self._active_event()

    @staticmethod
    def _matches(written: tuple[int, int] | None, change: tuple[int, int]) -> bool:
        """Compare a value that can be negative with a report."""
        return written is not None and ((written[0], written[1] & 0xFFFFFFFF) == change)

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
