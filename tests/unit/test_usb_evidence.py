"""Check what the recorded USB reports of a DX5 II say.

The integration does not use USB. See docs/usb-protocol.md.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

EVIDENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures/dx5_ii_usb_evidence.json").read_bytes()
)
REPLY = [bytes.fromhex(report) for _, report in EVIDENCE["reply_without_bluetooth"]]
CHANGES = [bytes.fromhex(report) for _, report in EVIDENCE["changes_over_bluetooth"]]
STATUS: dict[str, Any] = EVIDENCE["bluetooth_status"]

SETTINGS = 0x710C
SERIAL_NUMBER = 0x7133
# The records of the settings that are numbers, by their name over Bluetooth.
FIELDS = {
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
    43: "convolution",
    44: "simple",
    45: "xmos_version",
    46: "mcu_version",
    47: "bt_version",
    48: "dim_screen_timeout",
    49: "dim_screen_type",
    50: "trigger_out",
    51: "multifunction_double_key",
}


class Record(NamedTuple):
    """The parts of a report that differ."""

    total: int
    position: int
    register: int
    value: bytes

    @property
    def number(self) -> int:
        """The value as a number."""
        return int.from_bytes(self.value, "big")


def crc16_modbus(data: bytes) -> int:
    """Return the checksum that the device uses."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def decode(report: bytes) -> Record:
    """Check the fixed parts of a report of the device and return the others."""
    assert len(report) == 16
    assert report[:3] == b"\x22\x33\x20"
    assert report[13:] == b"\x66\x77\x00"
    return Record(
        report[3], report[4], int.from_bytes(report[5:7], "big"), report[7:11]
    )


def records(register: int) -> list[Record]:
    """Return the records of one register in the reply, in their order."""
    return [record for record in map(decode, REPLY) if record.register == register]


def test_the_checksum_is_crc16_modbus() -> None:
    # The published check value of CRC-16/Modbus.
    assert crc16_modbus(b"123456789") == 0x4B37


@pytest.mark.parametrize("report", REPLY + CHANGES, ids=lambda report: report.hex())
def test_every_report_has_a_correct_checksum(report: bytes) -> None:
    decode(report)
    assert crc16_modbus(report[2:11]) == int.from_bytes(report[11:13], "big")


def test_the_request_has_no_checksum() -> None:
    assert bytes.fromhex(EVIDENCE["request"]) == (
        b"\x22\x33\x10\x01\x01\x71\x0c" + bytes(6) + b"\x66\x77\x00"
    )


def test_the_reply_is_complete() -> None:
    expected = {
        SETTINGS: 52,
        0x713E: 1,
        0x713F: 1,
        0x7140: 1,
        0x7141: 1,
        0x7132: 1,
        SERIAL_NUMBER: 12,
        0x7138: 1,
    }
    # In the order of the reply, without a gap, a repetition or another register.
    assert [(r.register, r.total, r.position) for r in map(decode, REPLY)] == [
        (register, count, index)
        for register, count in expected.items()
        for index in range(count)
    ]


def test_the_settings_equal_the_bluetooth_status() -> None:
    settings = records(SETTINGS)
    reported = {name: settings[index].number for index, name in FIELDS.items()}
    different = {
        name: (value, STATUS[name])
        for name, value in reported.items()
        if value != STATUS[name]
    }
    assert len(reported) == 44
    assert different == {"convolution": (1, 0), "simple": (1, 0)}


def test_the_device_name_is_text_in_reversed_records() -> None:
    name = b"".join(record.value[::-1] for record in records(SETTINGS)[1:9])
    assert name.rstrip(b"\0").decode("ascii") == STATUS["device_name"] == "DX5 II"


@pytest.mark.parametrize(
    ("register", "name"),
    [
        (0x713F, "peq_options"),
        (0x7140, "pcm_options"),
        (0x7141, "crossfeed_options"),
    ],
)
def test_the_enabled_choices_equal_the_bluetooth_status(
    register: int, name: str
) -> None:
    assert [record.number for record in records(register)] == [STATUS[name]]


def test_changes_are_reported_in_the_same_format() -> None:
    changes = [decode(report) for report in CHANGES]
    assert {(change.total, change.position) for change in changes} == {(1, 0)}
    assert [(change.register, change.number) for change in changes] == [
        (0x7103, 1),
        (0x710A, 2),
        (0x710A, 1),
        (0x7103, 0),
        (0x7102, 180),
    ]


def test_the_serial_number_is_removed() -> None:
    assert [record.value for record in records(SERIAL_NUMBER)] == [bytes(4)] * 12
    # Nothing else was recorded that could contain it.
    assert set(EVIDENCE) == {
        "device",
        "request",
        "reply_without_bluetooth",
        "changes_over_bluetooth",
        "bluetooth_status",
        "note",
        "checksum",
        "requests_answered_completely",
    }
    assert SERIAL_NUMBER not in {decode(report).register for report in CHANGES}
