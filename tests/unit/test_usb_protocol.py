"""Decode USB reports of a DX5 II without a device.

The recorded reports are the independent truth. Changed ones get their checksum from
a separate calculation in this file, which is tested with its published check value.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import random
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import pytest

from custom_components.topping_control.control import validate_setting_context
from custom_components.topping_control.peq import PreviewState
from custom_components.topping_control.protocol import (
    CMD_CROSSFEED_CONVOLUTION,
    CMD_CROSSFEED_SIMPLE,
    CONTROL_ARGUMENTS,
    DeviceStatus,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
    validate_control_status,
)
from custom_components.topping_control.usb_protocol import (
    CHANGES,
    COMMAND_REGISTERS,
    EMPTY_REPORT,
    PREVIEW_REQUEST,
    STATUS_REQUEST,
    UNREPORTED,
    WRITABLE,
    Evidence,
    PreviewReport,
    Record,
    SupersededReply,
    UsbDecoder,
    WriteReport,
    build_preview,
    build_write,
    parse_report,
    read_preview,
    serial_fingerprint,
)

EVIDENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures/dx5_ii_usb_evidence.json").read_bytes()
)
REPLY = [bytes.fromhex(report) for _, report in EVIDENCE["reply_without_bluetooth"]]
RECORDED_CHANGES = [
    bytes.fromhex(report) for _, report in EVIDENCE["changes_over_bluetooth"]
]
# The status of the same device over Bluetooth.
STATUS = EVIDENCE["bluetooth_status"]
KEY = b"an invented key"
# Invented, with the length of the 12 records.
SERIAL = b"INVENTED-0123456789".ljust(48, b"\0")


def crc16_modbus(data: bytes) -> int:
    """Calculate the checksum by its definition, one bit after the other."""
    crc = 0xFFFF
    for byte in data:
        for bit in range(8):
            carry = (crc ^ (byte >> bit)) & 1
            crc >>= 1
            if carry:
                crc ^= 0xA001
    return crc


def report(
    register: int, value: int | bytes, count: int = 1, index: int = 0, opcode: int = 32
) -> bytes:
    """Build a report of the device."""
    if isinstance(value, int):
        value = (value & 0xFFFFFFFF).to_bytes(4, "big")
    middle = bytes((opcode, count, index)) + register.to_bytes(2, "big") + value
    return (
        b"\x22\x33" + middle + crc16_modbus(middle).to_bytes(2, "big") + b"\x66\x77\x00"
    )


def setting(index: int, value: int | bytes) -> bytes:
    """Build one of the 52 records."""
    return report(0x710C, value, 52, index)


def replaced(*changed: bytes) -> list[bytes]:
    """Return the recorded reply with other values in some of its records."""
    places = {item[3:7]: item for item in changed}
    assert places.keys() <= {item[3:7] for item in REPLY}
    return [places.get(item[3:7], item) for item in REPLY]


def named(name: bytes) -> list[bytes]:
    """Return the recorded reply with another device name."""
    padded = name.ljust(32, b"\0")
    return replaced(
        *(setting(1 + part, padded[4 * part : 4 * part + 4][::-1]) for part in range(8))
    )


def with_serial(serial: bytes) -> list[bytes]:
    return replaced(
        *(report(0x7133, serial[4 * i : 4 * i + 4], 12, i) for i in range(12))
    )


def feed(decoder: UsbDecoder, reports: Iterable[bytes]) -> list[object]:
    """Return everything that the reports resulted in."""
    return [message for message in map(decoder.feed, reports) if message is not None]


def read(decoder: UsbDecoder, reports: Iterable[bytes] = REPLY) -> object:
    """Request a status and return the only message."""
    assert decoder.request_status() == STATUS_REQUEST
    [message] = feed(decoder, reports)
    return message


def ready() -> UsbDecoder:
    """Return a decoder that has read the recorded status."""
    decoder = UsbDecoder()
    assert isinstance(read(decoder), DeviceStatus)
    return decoder


def raw(message: object) -> dict[str, object]:
    assert isinstance(message, DeviceStatus)
    return dict(message.raw)


def statuses(reports: Iterable[bytes]) -> tuple[list[object], bool]:
    """Return the statuses after one request, and whether the decoder gave up."""
    decoder = UsbDecoder()
    decoder.request_status()
    found: list[object] = []
    for item in reports:
        try:
            message = decoder.feed(item)
        except ProtocolError:
            return found, True
        if isinstance(message, DeviceStatus):
            found.append(message)
    return found, False


# Frames


def test_the_checksum_of_these_tests_is_crc16_modbus() -> None:
    # The published check value, and reports as the device sent them.
    assert crc16_modbus(b"123456789") == 0x4B37
    assert report(0x7103, 1) == RECORDED_CHANGES[0]
    assert setting(9, 180) == REPLY[9]


def test_the_request_is_the_recorded_one_after_the_report_number() -> None:
    assert bytes(1) + bytes.fromhex(EVIDENCE["request"]) == STATUS_REQUEST
    assert len(STATUS_REQUEST) == 17


@pytest.mark.parametrize("data", REPLY + RECORDED_CHANGES, ids=bytes.hex)
def test_a_recorded_report_is_parsed(data: bytes) -> None:
    record = parse_report(data)
    assert record == Record(0x20, data[3], data[4], data[5] * 256 + data[6], data[7:11])
    assert record.number == int(data[7:11].hex(), 16)


@pytest.mark.parametrize("position", range(16))
def test_damage_at_every_position_is_found(position: int) -> None:
    for original in (REPLY[9], RECORDED_CHANGES[0]):
        for bits in range(1, 256):
            data = bytearray(original)
            data[position] ^= bits
            with pytest.raises(ProtocolError):
                parse_report(bytes(data))


@pytest.mark.parametrize("length", [0, 1, 15, 17, 32])
def test_another_length_is_refused(length: int) -> None:
    for data in (REPLY[0] * 2, bytes(32)):
        with pytest.raises(ProtocolError):
            parse_report(data[:length])


def test_an_empty_report_is_nothing() -> None:
    assert bytes(16) == EMPTY_REPORT
    assert parse_report(EMPTY_REPORT) is None
    decoder = UsbDecoder()
    decoder.request_status()
    mixed = [
        item for pair in zip(REPLY, [EMPTY_REPORT] * 70, strict=True) for item in pair
    ]
    assert [raw(message) for message in feed(decoder, mixed)] == [STATUS]


# The status


def test_the_recorded_reply_equals_the_bluetooth_status() -> None:
    status = read(UsbDecoder())
    assert raw(status) == STATUS
    assert {type(value) for value in raw(status).values()} == {int, str}
    # Enough for the safety checks before a change.
    assert isinstance(status, DeviceStatus)
    validate_control_status(status)


@pytest.mark.parametrize(
    ("index", "record", "name", "value"),
    [
        # As recorded after each choice.
        *((43, 1, "convolution", 0), (43, 2, "convolution", 1)),
        *((44, 1, "simple", 0), (44, 2, "simple", 1)),
        *((44, 4, "simple", 2), (44, 8, "simple", 3)),
    ],
)
def test_a_selected_preset_is_the_only_bit(
    index: int, record: int, name: str, value: int
) -> None:
    status = read(UsbDecoder(), replaced(setting(index, record)))
    assert raw(status) == {**STATUS, name: value}


@pytest.mark.parametrize(
    ("index", "kind", "command", "name"),
    [
        (43, 0, CMD_CROSSFEED_CONVOLUTION, "convolution"),
        (44, 1, CMD_CROSSFEED_SIMPLE, "simple"),
    ],
)
@pytest.mark.parametrize("record", [0, 3, 5, 16, 2**31, 2**32 - 1])
def test_an_unclear_preset_is_unknown(
    index: int, kind: int, command: int, name: str, record: int
) -> None:
    """No bit, several bits, or an unknown one."""
    status = read(UsbDecoder(), replaced(setting(42, kind), setting(index, record)))
    expected = {**STATUS, "crossfeed_type": kind}
    del expected[name]
    assert raw(status) == expected
    assert isinstance(status, DeviceStatus)
    # The existing check then refuses to change it.
    with pytest.raises(ProtocolError) as error:
        validate_setting_context(status, command)
    assert error.value.message.key == "unknown_setting"


def test_every_record_has_its_own_field() -> None:
    # Many recorded values are equal, so give each record a different one.
    changed = [setting(0, 1000)]
    changed += [setting(index, 1000 + index) for index in range(9, 52)]
    changed += [report(0x713E + index, 2000 + index) for index in range(4)]
    status = raw(read(UsbDecoder(), replaced(*changed)))
    # The recorded status has the fields in the order of the records.
    names = [name for name in EVIDENCE["bluetooth_status"] if name != "device_name"]
    expected = dict(
        zip(names, [1000, *range(1009, 1052), *range(2000, 2004)], strict=True)
    )
    del expected["convolution"], expected["simple"]
    assert status == {**expected, "device_name": "DX5 II"}


@pytest.mark.parametrize(
    ("index", "value", "name", "expected"),
    [
        (17, -95, "balance", -95),
        (17, 95, "balance", 95),
        (9, 0, "volume", 0),
        (9, 0xFFFFFFFF, "volume", 0xFFFFFFFF),
        (0, 7, "is_on", 7),
        (11, 200, "input_type", 200),
    ],
)
def test_a_value_out_of_range_stays_visible_but_blocks_control(
    index: int, value: int, name: str, expected: int
) -> None:
    status = read(UsbDecoder(), replaced(setting(index, value)))
    assert raw(status)[name] == expected
    assert isinstance(status, DeviceStatus)
    if name == "balance" or value == 0:
        validate_control_status(status)
    else:
        with pytest.raises(ProtocolError):
            validate_control_status(status)


@pytest.mark.parametrize("length", range(1, 33))
def test_a_name_can_have_up_to_32_characters(length: int) -> None:
    name = "ABCDEFGHIJKLMNOPQRSTUVWXYZ 01234"[:length]
    assert raw(read(UsbDecoder(), named(name.encode())))["device_name"] == name


def test_another_device_name_is_not_hidden() -> None:
    # The session compares it, as over Bluetooth.
    status = read(UsbDecoder(), named(b"DX1 II"))
    assert raw(status)["device_name"] == "DX1 II"
    assert isinstance(status, DeviceStatus)
    with pytest.raises(ProtocolError):
        validate_control_status(status)


@pytest.mark.parametrize(
    "name", [b"", b"DX5\0II", b"DX5\nII", b"DX5 \xff", b"\0DX5 II"]
)
def test_an_invalid_name_gives_no_status(name: bytes) -> None:
    assert statuses(named(name)) == ([], True)


@pytest.mark.parametrize("missing", range(len(REPLY)))
def test_a_missing_record_gives_no_status(missing: int) -> None:
    found, _ = statuses(REPLY[:missing] + REPLY[missing + 1 :])
    assert found == []


@pytest.mark.parametrize("twice", range(len(REPLY)))
@pytest.mark.parametrize("other", [False, True])
def test_a_repeated_record_never_gives_a_wrong_status(twice: int, other: bool) -> None:
    data = REPLY[twice]
    again = report(data[5] * 256 + data[6], 99, data[3], data[4]) if other else data
    found, _ = statuses([*REPLY[: twice + 1], again, *REPLY[twice + 1 :]])
    # After the last record the status is complete, and it is the right one.
    assert [raw(status) for status in found] in ([], [STATUS])
    if twice < len(REPLY) - 1:
        assert found == []


@pytest.mark.parametrize("first", range(len(REPLY) - 1))
def test_records_in_another_order_give_no_status(first: int) -> None:
    order = [*REPLY]
    order[first], order[first + 1] = order[first + 1], order[first]
    found, _ = statuses(order)
    assert found == []


@pytest.mark.parametrize("count", [0, 1, 48, 51, 53, 255])
def test_another_number_of_records_is_an_error(count: int) -> None:
    decoder = UsbDecoder()
    decoder.request_status()
    with pytest.raises(ProtocolError):
        decoder.feed(report(0x710C, 1, count, 0))


@pytest.mark.parametrize("cut", range(1, len(REPLY)))
def test_two_replies_are_never_mixed(cut: int) -> None:
    second = replaced(setting(9, 40), setting(12, 6), report(0x713F, 1))
    # The first one stops, and the second one starts.
    assert statuses(REPLY[:cut] + second)[0] == []
    # The rest of an earlier reply is skipped.
    assert [raw(item) for item in statuses(REPLY[cut:] + second)[0]] in (
        [],
        [raw(read(UsbDecoder(), second))],
    )


def test_a_reply_without_a_request_is_ignored() -> None:
    decoder = ready()
    other = replaced(setting(9, 40))
    # Another program asked. Its records 713e to 7138 repeat what is known.
    assert feed(decoder, other) == []
    assert raw(read(decoder)) == STATUS


def test_only_one_request_at_a_time() -> None:
    decoder = UsbDecoder()
    decoder.request_status()
    with pytest.raises(ProtocolError):
        decoder.request_status()
    # The first one is still answered.
    assert [raw(status) for status in feed(decoder, REPLY)] == [STATUS]


def test_nothing_is_decoded_after_an_error() -> None:
    decoder = UsbDecoder()
    decoder.request_status()
    with pytest.raises(ProtocolError):
        decoder.feed(REPLY[0][:-1] + b"\x01")
    for item in REPLY:
        with pytest.raises(ProtocolError):
            decoder.feed(item)
    with pytest.raises(ProtocolError):
        decoder.request_status()


# Changes


def test_the_recorded_changes_are_events() -> None:
    assert feed(ready(), RECORDED_CHANGES) == [
        StatusEvent("is_mute", 1),
        StatusEvent("brightness_type", 2),
        StatusEvent("brightness_type", 1),
        StatusEvent("is_mute", 0),
        StatusEvent("volume", 180),
    ]


def test_old_changes_are_dropped_until_the_first_status() -> None:
    decoder = UsbDecoder()
    # Before and after the request, with the present value as the last one.
    assert feed(decoder, [report(0x7102, 20), report(0x7103, 1)]) == []
    old = [
        report(0x7102, 60),
        report(0x7103, 1),
        report(0x7103, 0),
        report(0x7102, 180),
    ]
    assert raw(read(decoder, old + REPLY)) == STATUS
    assert feed(decoder, [report(0x7102, 60)]) == [StatusEvent("volume", 60)]


@pytest.mark.parametrize("place", range(len(REPLY)))
@pytest.mark.parametrize("synchronised", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        report(0x7102, 60),
        report(0x7105, 6),
        report(0x713F, 1),
        # A name alone is enough to doubt the reply.
        report(0x710E, 1),
        # An unknown register can stand for a change of everything.
        report(0x7111, 1),
        report(0x1114, 1, 2, 1),
    ],
    ids=bytes.hex,
)
def test_a_change_during_a_reply_supersedes_it(
    place: int, synchronised: bool, change: bytes
) -> None:
    decoder = ready() if synchronised else UsbDecoder()
    decoder.request_status()
    messages = feed(decoder, [*REPLY[:place], change, *REPLY[place:]])
    results = [
        item
        for item in messages
        if not isinstance(item, (StatusEvent, UnrecognisedEvent))
    ]
    unmapped = change[5:7] in (b"\x71\x11", b"\x11\x14")
    if place == 0 and unmapped:
        # Before the first record. The event itself asks for another status.
        assert [raw(item) for item in results] == [STATUS]
    else:
        assert results == [SupersededReply()]
    # In the place of its own record it is taken for that, and the next status shows it.
    events = synchronised and (place != 53 or change[5:7] != b"\x71\x3f")
    assert len(messages) == len(results) + events
    # The next one is right.
    changed = replaced(setting(9, 60))
    assert raw(read(decoder, changed)) == {**STATUS, "volume": 60}


def test_a_change_with_its_new_value_in_the_reply() -> None:
    # Reported before the first record, and the reply already contains it.
    decoder = ready()
    decoder.request_status()
    messages = feed(decoder, [report(0x7102, 60), *replaced(setting(9, 60))])
    assert messages[0] == StatusEvent("volume", 60)
    assert [raw(item) for item in messages[1:]] == [{**STATUS, "volume": 60}]


def test_a_repeated_report_during_a_reply_changes_nothing() -> None:
    decoder = ready()
    decoder.request_status()
    repeated = [report(0x7102, 180)] * 3
    messages = feed(decoder, REPLY[:30] + repeated + REPLY[30:])
    assert messages[:-1] == [StatusEvent("volume", 180)] * 3
    assert raw(messages[-1]) == STATUS


def test_a_reply_from_before_a_change_is_superseded() -> None:
    # The change came before the request, and another program asked even earlier.
    decoder = ready()
    assert decoder.feed(report(0x7102, 60)) == StatusEvent("volume", 60)
    assert read(decoder) == SupersededReply()
    # Without another change, the next one counts whatever it says.
    assert raw(read(decoder)) == STATUS


def test_the_end_of_an_older_reply_asks_for_a_status() -> None:
    decoder = ready()
    old = [*REPLY[:20], report(0x713F, 1), *REPLY[20:]]
    assert feed(decoder, old) == [
        StatusEvent("peq_options", 1, True),
        StatusEvent("peq_options", 2047, True),
    ]


@pytest.mark.parametrize("twice", range(len(REPLY) - 1))
def test_a_repeated_record_after_the_first_status(twice: int) -> None:
    decoder = ready()
    decoder.request_status()
    reports = [*REPLY[: twice + 1], *REPLY[twice:]]
    if 52 <= twice < 57:
        # It looks like a report of a change, with the value that is known.
        assert [raw(item) for item in feed(decoder, reports)] == [STATUS]
    else:
        with pytest.raises(ProtocolError):
            feed(decoder, reports)


# Written by hand from docs/usb-protocol.md, not taken from the module.
EVENTS = {
    0x7101: ("is_on", 0),
    0x7102: ("volume", 198),
    0x7103: ("is_mute", 1),
    0x7104: ("input_type", 3),
    0x7105: ("output_type", 6),
    0x710A: ("brightness_type", 0),
    # Only a reason for more caution, because the name is not verified.
    0x710E: ("mode", 1),
    0x7113: ("display_mode", 1),
    0x7117: ("headphone_gain", 1),
    0x711E: ("step", 1),
    0x711F: ("vu_meter_level", 1),
    0x7121: ("volume_memory_mode", 1),
    0x712B: ("crossfeed_type", 1),
    0x712C: ("convolution", 1),
    0x712D: ("simple", 3),
    0x713F: ("peq_options", 3),
    0x7140: ("pcm_options", 1),
    0x7141: ("crossfeed_options", 7),
}


def test_only_some_registers_become_events() -> None:
    """For the others the whole status is read, because checks can depend on them."""
    decoder = ready()
    for register in range(0x7100, 0x7200):
        name, value = EVENTS.get(register, ("", 1))
        expected: object = UnrecognisedEvent(register)
        if register in (0x710C, 0x7130, 0x7131, 0x7132, 0x7133, 0x7134, 0x7138):
            # Parts of a reply with the known value, levels and the request for them,
            # and the serial number.
            expected = None
        elif register == 0x7137:
            # A preview has three numbers, so this one means something unknown.
            expected = PreviewReport(None)
        elif name:
            expected = StatusEvent(
                name,
                value,
                register in (0x7105, 0x710E, 0x711E, 0x7121, 0x713F, 0x7140, 0x7141),
            )
        assert decoder.feed(report(register, value)) == expected, hex(register)


BLUETOOTH_READY = 0x7138


def test_the_recorded_order_around_a_restart_of_bluetooth() -> None:
    """7138 goes to 0 by itself, stays 0 in the statuses, and goes back to 1 later."""
    decoder = ready()
    decoder.expect(0x7107, 0)
    assert decoder.feed(report(0x7107, 0)) == WriteReport()
    decoder.request_status()
    changed = replaced(setting(21, 0), report(BLUETOOTH_READY, 0))
    # 0.14 or 0.30 s after the request.
    [status] = feed(decoder, [*changed[:40], report(BLUETOOTH_READY, 0), *changed[40:]])
    assert raw(status) == {**STATUS, "aptx_enable": 0}
    assert raw(read(decoder, changed)) == {**STATUS, "aptx_enable": 0}
    # About 10 s later.
    assert decoder.feed(report(BLUETOOTH_READY, 1)) is None
    last = replaced(setting(21, 0))
    assert raw(read(decoder, last)) == {**STATUS, "aptx_enable": 0}


@pytest.mark.parametrize("place", range(len(REPLY) + 1))
@pytest.mark.parametrize("alone", [0, 1])
@pytest.mark.parametrize("last", [0, 1])
def test_a_spontaneous_bluetooth_report_is_ignored(
    place: int, alone: int, last: int
) -> None:
    """Directly before the last record of a reply it is taken for that one."""
    decoder = ready()
    reply = replaced(report(BLUETOOTH_READY, last))
    mixed = [*reply[:place], report(BLUETOOTH_READY, alone), *reply[place:]]
    assert raw(read(decoder, mixed)) == STATUS
    # Nothing is left of it for the next reply, or for a change.
    decoder.expect(0x7102, 182)
    assert decoder.feed(report(0x7102, 182)) == WriteReport()
    status = read(decoder, replaced(setting(9, 182), report(BLUETOOTH_READY, last)))
    assert raw(status) == {**STATUS, "volume": 182}


def test_a_bluetooth_report_between_the_last_records_is_harmless() -> None:
    """The real last record then follows after the next request."""
    decoder = ready()
    decoder.request_status()
    [status] = feed(decoder, [*REPLY[:-1], report(BLUETOOTH_READY, 0)])
    assert raw(status) == STATUS
    assert raw(read(decoder, [REPLY[-1], *REPLY])) == STATUS


def test_a_new_value_of_an_unknown_register_of_the_reply_is_reported() -> None:
    decoder = ready()
    for register, known in ((0x7132, 1), (0x713E, 0)):
        assert decoder.feed(report(register, known)) is None
        assert decoder.feed(report(register, 5)) == UnrecognisedEvent(register)
        assert decoder.feed(report(register, 5)) is None


@pytest.mark.parametrize(
    ("register", "value"),
    [
        *((0x7101, 2), (0x7102, 199), (0x7102, -1), (0x7103, 2), (0x7104, 4)),
        *((0x7105, 7), (0x710A, 3), (0x7117, 2), (0x713F, 0), (0x713F, 4096)),
        *((0x7140, 256), (0x7141, 128)),
    ],
)
def test_an_unknown_value_is_not_published(register: int, value: int) -> None:
    assert ready().feed(report(register, value)) == UnrecognisedEvent(register)


def test_a_change_with_several_records_is_not_understood() -> None:
    decoder = ready()
    assert decoder.feed(report(0x7102, 60, 2, 0)) == UnrecognisedEvent(0x7102)
    assert decoder.feed(report(0x7102, 60, 1, 1)) == UnrecognisedEvent(0x7102)


def test_reports_with_another_opcode_are_ignored() -> None:
    # The device repeats a read request of another program with a checksum. This is
    # the example in the notes of the author of toppingctl.
    echo = bytes.fromhex("22 33 10 01 01 91 02 00 00 00 00 7d 73 66 77 00")
    assert parse_report(echo) == Record(0x10, 1, 1, 0x9102, bytes(4))
    decoder = ready()
    assert decoder.feed(echo) is None
    assert decoder.feed(report(0x7102, 60, opcode=0x10)) is None


# The serial number


def serial_records(serial: bytes = SERIAL) -> list[Record]:
    records = [parse_report(item) for item in with_serial(serial)]
    return [item for item in records if item is not None and item.register == 0x7133]


def test_the_fingerprint_is_a_keyed_hash() -> None:
    expected = hmac.new(KEY, SERIAL, hashlib.sha256).hexdigest()
    assert serial_fingerprint(serial_records(), KEY) == expected
    assert serial_fingerprint(serial_records(), b"another key") != expected
    decoder = UsbDecoder(KEY)
    assert decoder.fingerprint is None
    assert raw(read(decoder, with_serial(SERIAL))) == STATUS
    assert decoder.fingerprint == expected


def test_every_part_of_the_serial_number_counts() -> None:
    found = {serial_fingerprint(serial_records(), KEY)}
    for position in range(48):
        changed = bytearray(SERIAL)
        changed[position] ^= 1
        found.add(serial_fingerprint(serial_records(bytes(changed)), KEY))
    assert len(found) == 49


def test_a_device_without_a_serial_number_has_no_fingerprint() -> None:
    # The records in the fixture are zero.
    assert serial_fingerprint(serial_records(bytes(48)), KEY) is None
    decoder = UsbDecoder(KEY)
    assert raw(read(decoder)) == STATUS
    assert decoder.fingerprint is None


def test_the_serial_number_never_appears() -> None:
    records = serial_records()
    decoder = UsbDecoder(KEY)
    plain = UsbDecoder()
    texts = [repr(records), str(records), repr(raw(read(decoder, with_serial(SERIAL))))]
    texts += [repr(raw(read(plain, with_serial(SERIAL)))), repr(vars(decoder))]
    for wrong in (records[1:], records[::-1], [*records, records[0]], []):
        with pytest.raises(ProtocolError) as error:
            serial_fingerprint(wrong, KEY)
        texts += [repr(error.value), str(error.value), repr(error.value.__context__)]
    with pytest.raises(ProtocolError):
        serial_fingerprint(records, b"")
    with pytest.raises(ProtocolError):
        UsbDecoder(b"")
    decoder.request_status()
    for item in with_serial(SERIAL)[:60]:
        assert decoder.feed(item) is None
    texts.append(repr(vars(decoder)))
    plain.request_status()
    for item in with_serial(SERIAL)[:60]:
        plain.feed(item)
    # Without a key it is not even kept.
    assert 0x7133 not in {item.register for item in plain._records}
    for start in range(0, 16, 4):
        part = SERIAL[start : start + 4]
        for form in (part.decode(), part.hex(), str(int.from_bytes(part, "big"))):
            assert not [text for text in texts if form in text]


# Writing


BUTTONS = [*range(10), 11, 13, 14, 15]
# Written by hand from docs/usb-protocol.md and docs/control-protocol.md, not taken
# from the module: the Bluetooth command, and the values.
WRITES: dict[int, tuple[int, Sequence[int]]] = {
    0x7101: (256, [0, 1]),
    0x7102: (258, range(199)),
    0x7103: (260, [0, 1]),
    0x7104: (262, [0, 1, 2, 3]),
    0x7105: (264, [0, 1, 2, 3, 4, 5, 6]),
    0x7106: (266, [1]),
    0x7108: (270, [0, 1]),
    0x710A: (274, [0, 1, 2]),
    0x710D: (284, [0, 1, 2, 3, 4, 5, 6, 7]),
    0x7111: (302, [1]),
    0x7112: (304, [1]),
    0x7113: (344, [0, 1, 2]),
    0x7114: (346, [0, 1, 2, 3, 4, 5, 6, 7, 8]),
    0x7115: (348, [0, 2]),
    0x7116: (350, range(-95, 96, 5)),
    0x7117: (354, [0, 1]),
    0x7118: (356, BUTTONS),
    0x7119: (358, [0, 1, 2, 3]),
    0x711A: (362, [0, 1]),
    0x711B: (364, range(1, 16)),
    0x711C: (366, range(1, 128)),
    0x711D: (368, [0, 1]),
    0x711E: (370, [0, 1]),
    0x711F: (372, [0, 1]),
    0x7120: (374, [0, 1, 2, 3]),
    0x7121: (376, [0, 1, 2]),
    0x7122: (378, [0, 1, 2]),
    0x7123: (380, BUTTONS),
    0x7124: (382, BUTTONS),
    0x7125: (384, [1]),
    0x7126: (386, [1]),
    0x7128: (390, [0, 1]),
    0x7129: (392, [0, 1, 2]),
    0x712B: (396, [0, 1, 2]),
    0x712C: (398, [0, 1]),
    0x712D: (400, [0, 1, 2, 3]),
    0x7132: (336, [0, 1]),
    0x7135: (401, [1]),
    0x7136: (402, [1]),
    0x713A: (403, [0, 10, 30, 60]),
    0x713B: (404, [0, 1]),
    0x713C: (405, [0, 1]),
    0x713D: (406, BUTTONS),
    0x713E: (408, [0, 1]),
    0x713F: (409, range(1, 2048, 2)),
    0x7140: (410, range(1, 256)),
    0x7141: (411, range(1, 128, 2)),
}
RECORDED: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures/dx5_ii_usb_write_evidence.json").read_bytes()
)["writes"]
# Recorded, but not allowed: the device replaced 10 and 12 with another function.
REFUSED = {
    *((register, 10) for register in (0x7118, 0x7123, 0x7124, 0x713D)),
    *((register, 12) for register in (0x7118, 0x7123, 0x7124, 0x713D)),
}
# Numbers: samples of them were recorded, and they have the range that Bluetooth has.
RANGES = {0x7102, 0x7116, 0x711B, 0x711C, 0x713F, 0x7140, 0x7141}
# Tested in the same session, but not in the recording.
UNRECORDED = {(0x7121, 0), (0x7121, 1)}
# Tested in a later session, which is not in the recording either.
LATER: dict[int, tuple[int, list[int]]] = {
    # Bluetooth audio.
    0x7106: (266, [0, 2]),
    # aptX.
    0x7107: (268, [0, 1]),
    # USB mode.
    0x7109: (272, [0, 1]),
    # Line mode.
    0x710E: (288, [0, 1]),
    # Power trigger, 12 V.
    0x7115: (348, [1]),
}
# Everything that can be written, as register and value.
ALLOWED = {
    (register, value)
    for table in (WRITES, LATER)
    for register, (_, values) in table.items()
    for value in values
}


def written(item: dict[str, Any]) -> tuple[int, int]:
    """Return the register and value of a recorded change."""
    data = bytes.fromhex(item["sent"])
    return data[5] * 256 + data[6], int.from_bytes(data[7:11], "big", signed=True)


def test_only_tested_changes_can_be_written() -> None:
    later = {(key, value) for key, (_, values) in LATER.items() for value in values}
    recorded = {written(item) for item in RECORDED}
    assert recorded - ALLOWED == REFUSED
    # Every choice was tested, and at least two values of every number.
    assert not later & (recorded | UNRECORDED)
    assert {
        item for item in ALLOWED - recorded if item[0] not in RANGES
    } == UNRECORDED | later
    for register in RANGES:
        assert len({value for number, value in recorded if number == register}) >= 2
    assert not ALLOWED & REFUSED
    assert {(key, value) for key in WRITABLE for value in WRITABLE[key]} == ALLOWED
    assert dict(COMMAND_REGISTERS) == {
        command: register
        for table in (WRITES, LATER)
        for register, (command, _) in table.items()
    }


@pytest.mark.parametrize("item", RECORDED, ids=lambda item: item["sent"][10:22])
def test_a_change_is_written_as_recorded(item: dict[str, Any]) -> None:
    if written(item) in REFUSED:
        with pytest.raises(ProtocolError):
            build_write(*written(item))
    else:
        assert build_write(*written(item)).hex() == "00" + item["sent"]


def test_nothing_else_can_be_written() -> None:
    for register in (*range(0x7000, 0x7300), 0x110A, 0x1120, 0x1206, 0x9101, -1):
        for value in (*range(-100, 260), 1023, 2047, 4095, 2**31, -(2**31) - 1):
            if (register, value) not in ALLOWED:
                with pytest.raises(ProtocolError):
                    build_write(register, value)
    invalid: list[Any] = [True, 180.0, "180", None]
    for item in invalid:
        with pytest.raises(ProtocolError):
            build_write(0x7102, item)
        with pytest.raises(ProtocolError):
            build_write(item, 1)


def test_the_name_of_a_setting_that_can_be_written_is_verified() -> None:
    for command, register in COMMAND_REGISTERS.items():
        if command in CONTROL_ARGUMENTS:
            assert CHANGES[register][1] is Evidence.VERIFIED


@pytest.mark.parametrize("item", RECORDED, ids=lambda item: item["sent"][10:22])
def test_the_reply_to_a_change_is_the_report_of_its_value(item: dict[str, Any]) -> None:
    register, value = written(item)
    if (register, value) in REFUSED:
        return
    decoder = ready()
    decoder.expect(register, value)
    messages = feed(decoder, [bytes.fromhex(data) for _, data in item["reports"]])
    if register in UNREPORTED and value != 2:
        assert WriteReport() not in messages
    else:
        assert messages.count(WriteReport()) == 1
    # Without a change of ours, it is somebody else's.
    assert WriteReport() not in feed(
        ready(), [bytes.fromhex(data) for _, data in item["reports"]]
    )


def test_a_report_of_another_value_is_no_reply() -> None:
    decoder = ready()
    decoder.expect(0x7102, 182)
    assert feed(
        decoder, [report(0x7102, 181), report(0x7103, 0), report(0x7102, 182)]
    ) == [StatusEvent("volume", 181), StatusEvent("is_mute", 0), WriteReport()]
    # Only the first one is.
    assert decoder.feed(report(0x7102, 182)) == StatusEvent("volume", 182)


def test_a_reply_that_nobody_awaits_is_still_an_event() -> None:
    decoder = ready()
    for register, event in (
        (0x7103, StatusEvent("is_mute", 1)),
        (0x7116, UnrecognisedEvent(0x7116)),
    ):
        decoder.expect(register, 1)
        message = decoder.feed(report(register, 1))
        assert isinstance(message, WriteReport) and message.event == event


def test_a_new_step_forgets_the_reported_number_of_the_volume() -> None:
    # The number changes with it, from 180 to 90, and is not reported.
    decoder = ready()
    feed(decoder, [report(0x7102, 182), report(0x7102, 180), report(0x711E, 1)])
    changed = read(decoder, replaced(setting(9, 90), setting(32, 1)))
    assert raw(changed) == {**STATUS, "volume": 90, "step": 1}


def test_lost_reports_supersede_a_reply() -> None:
    decoder = UsbDecoder()
    # Nothing is known yet that could be wrong.
    assert decoder.note_gap() == []
    assert raw(read(decoder)) == STATUS
    assert decoder.note_gap() == [UnrecognisedEvent(0)]
    for place in range(len(REPLY)):
        for lost in (0, 1, 5, len(REPLY)):
            decoder.request_status()
            assert feed(decoder, REPLY[:place]) == []
            assert decoder.note_gap() == [SupersededReply(), UnrecognisedEvent(0)]
            # Only once, and the rest is no reply, also not to the next request.
            assert decoder.note_gap() == [UnrecognisedEvent(0)]
            rest = REPLY[place + lost :]
            assert feed(decoder, rest[:10]) == []
            if len(rest) < len(REPLY):
                decoder.request_status()
                assert feed(decoder, rest[10:]) == []
                assert [raw(item) for item in feed(decoder, REPLY)] == [STATUS]
    assert raw(read(decoder)) == STATUS


# Anything


@pytest.mark.parametrize("seed", range(20))
def test_random_input_raises_nothing_else(seed: int) -> None:
    source = random.Random(seed)
    for _ in range(100):
        decoder = UsbDecoder(KEY if source.random() < 0.5 else None)
        for _ in range(source.randrange(1, 200)):
            kind = source.randrange(6)
            if kind == 0:
                data = source.randbytes(source.randrange(33))
            elif kind == 1:
                data = report(
                    source.choice([*CHANGES, 0x710C, 0x7133, 0x7138, 0x1114]),
                    source.randbytes(4),
                    source.choice([0, 1, 12, 52, 255]),
                    source.choice([0, 1, 51]),
                )
            else:
                data = source.choice(REPLY + RECORDED_CHANGES)
            try:
                if source.random() < 0.05:
                    decoder.request_status()
                decoder.feed(data)
            except ProtocolError:
                if source.random() < 0.5:
                    break


@pytest.mark.parametrize("seed", range(10))
def test_random_values_in_whole_replies(seed: int) -> None:
    source = random.Random(seed)
    results: list[object] = []
    failed = 0
    for _ in range(40):
        decoder = UsbDecoder(KEY)
        try:
            for _ in range(3):
                decoder.request_status()
                for item in REPLY:
                    data = item
                    # A random name is nearly always invalid, so change it less often.
                    if source.random() < (0.01 if 1 <= item[4] <= 8 else 0.3):
                        data = report(
                            item[5] * 256 + item[6],
                            source.randbytes(4),
                            item[3],
                            item[4],
                        )
                    if source.random() < 0.005:
                        change = report(source.choice([*CHANGES]), source.randbytes(4))
                        results.append(decoder.feed(change))
                    results.append(decoder.feed(data))
        except ProtocolError:
            failed += 1
    # Every kind of result was reached.
    assert failed
    for kind in (DeviceStatus, SupersededReply, UnrecognisedEvent):
        assert any(isinstance(item, kind) for item in results)


@pytest.mark.parametrize("seed", range(10))
def test_random_changes_never_give_an_old_status(seed: int) -> None:
    """Simulate a device that sends each record with the value of that moment."""
    source = random.Random(seed)
    decoder = ready()
    accepted = 0
    for _ in range(300):
        level, brightness = source.randrange(199), source.randrange(3)
        decoder.request_status()
        result: object = None
        for item in replaced(setting(9, level), setting(25, brightness)):
            if source.random() < 0.01:
                level = source.randrange(199)
                decoder.feed(report(0x7102, level))
            if item[3:7] == b"\x34\x09\x71\x0c":
                item = setting(9, level)
            result = decoder.feed(item)
        if isinstance(result, DeviceStatus):
            accepted += 1
            assert raw(result) == {
                **STATUS,
                "volume": level,
                "brightness_type": brightness,
            }
        else:
            assert result == SupersededReply()
    assert 0 < accepted < 300


# The preview of the PEQ


def test_the_question_for_a_preview_as_recorded() -> None:
    """Request 10 with one record, number 1, the value 0 and a checksum of 0."""
    assert PREVIEW_REQUEST[1:] == (
        b"\x22\x33\x10\x01\x01\x71\x37" + bytes(4) + bytes(2) + b"\x66\x77\x00"
    )
    assert PREVIEW_REQUEST[:1] == STATUS_REQUEST[:1]


@pytest.mark.parametrize("slot", range(10))
def test_the_numbers_of_a_preview(slot: int) -> None:
    marks = (0x01020304, 0xFFFFFFFF)
    started = build_preview(PreviewState(True, slot, marks, 2))
    word = int(f"0102{slot:02x}00", 16)
    ended = build_preview(PreviewState(False, slot, (0, 0)))
    for frames, expected in (
        (started, (word, *marks)),
        # The end has no slot, whichever one is active.
        (ended, (0, 0, 0)),
    ):
        # After the report number and the beginning: opcode, count, number, register.
        assert [frame[3:8] for frame in frames] == [
            bytes((0x20, 3, index, 0x71, 0x37)) for index in range(3)
        ]
        assert [int.from_bytes(frame[8:12], "big") for frame in frames] == [*expected]


@pytest.mark.parametrize(
    ("slot", "marks"), [(-1, (1, 1)), (10, (1, 1)), (0, (-1, 0)), (0, (0, 2**32))]
)
def test_a_preview_that_cannot_be_encoded(slot: int, marks: tuple[int, int]) -> None:
    with pytest.raises(ProtocolError):
        build_preview(PreviewState(True, slot, marks, 2))


def test_the_recorded_answers_without_a_preview() -> None:
    """The eighth slot was active, which is counted from 0. After an end it is 0."""
    assert read_preview((0x00000700, 0, 0)) == PreviewState(False, 7, (0, 0))
    assert read_preview((0, 0, 0)) == PreviewState(False, 0, (0, 0))


def test_the_recorded_start_of_a_preview() -> None:
    """With the first slot. The marks here are invented."""
    assert read_preview((0x01020000, 5, 6)) == PreviewState(True, 0, (5, 6), 2)


def test_the_source_of_a_preview() -> None:
    """The cloud of the web tool is another source than an audition."""
    assert read_preview((0x01010000, 5, 6)) == PreviewState(True, 0, (5, 6), 1)


@pytest.mark.parametrize("word", [0x02000000, 0xFF000000, 0x01020A00, 0x01020001])
def test_an_answer_with_another_meaning(word: int) -> None:
    assert read_preview((word, 1, 2)) is None


ACCEPTED = [(0x1112, 0, 1, 1), (0x1204, 0xC1, 1, 1), (0x7132, 1, 1, 0)]
PROFILE = (0x1206, 0, 1, 1)
STARTED = [(0x7137, value, 3, at) for at, value in enumerate((0x01020000, 5, 6))]
ENDED = [(0x7137, 0, 3, at) for at in range(3)]


@pytest.mark.parametrize(
    ("reports", "accepted"),
    [
        # As recorded: the second start, and only its repetition by the device.
        ([*ACCEPTED, *STARTED], [True]),
        (STARTED, [False]),
        # An answer that follows says nothing about it.
        ([*ACCEPTED, *STARTED, *STARTED], [True, False]),
        # The end, also if the state in its last report were one of a new start.
        ([PROFILE, *ACCEPTED, *ENDED], [False]),
        ([PROFILE, *ACCEPTED, *STARTED], [False]),
        ([ACCEPTED[0], PROFILE, *ACCEPTED[1:], *STARTED], [False]),
        ([*ACCEPTED, *ENDED], [False]),
        # A part of it.
        ([ACCEPTED[0], *STARTED], [False]),
        ([*ACCEPTED[1:], *STARTED], [False]),
        ([*ACCEPTED[:1:-1], *ACCEPTED[1::-1], *STARTED], [False]),
        ([*ACCEPTED, *STARTED[:2]], []),
    ],
)
def test_whether_a_repeated_start_was_accepted(
    reports: list[tuple[int, int, int, int]], accepted: list[bool]
) -> None:
    decoder = UsbDecoder()
    messages = [decoder.feed(report(*item)) for item in reports]
    found = [item for item in messages if isinstance(item, PreviewReport)]
    assert [item.accepted for item in found] == accepted


def test_the_eleventh_filter_of_a_preview_is_not_held() -> None:
    """No edit could replace it. What has a gain is another matter."""
    decoder = UsbDecoder()
    decoder.fills_preview = True
    for side in (0, 5):
        for sub, value in ((1, 1), (2, 632), (3, 0), (4, 7070)):
            decoder.feed(report(0x9B00 + side + sub, value))
    assert decoder.held == set()
    decoder.feed(report(0x9B03, 120))
    assert decoder.held == {(0x9B, 0)}


def test_a_gap_before_the_reports_of_a_start() -> None:
    """What tells an end from a start may have been in it."""
    decoder = UsbDecoder()
    decoder.note_gap()
    messages = [decoder.feed(report(*item)) for item in [*ACCEPTED, *STARTED]]
    assert messages[-1] == PreviewReport(PreviewState(True, 0, (5, 6), 2))


def test_only_a_whole_answer_counts() -> None:
    def read(*places: tuple[int, int]) -> list[object]:
        reports = [report(0x7137, number, 3, index) for index, number in places]
        return feed(UsbDecoder(), reports)

    whole = [(0, 0x01020300), (1, 5), (2, 6)]
    expected = [PreviewReport(PreviewState(True, 3, (5, 6), 2))]
    assert read(*whole) == expected
    for missing in range(3):
        assert read(*whole[:missing], *whole[missing + 1 :]) == []
        assert read(*whole[:missing], *whole[missing + 1 :], *whole) == expected
    # A second beginning replaces the first one.
    assert read(whole[0], *whole) == expected
    assert UsbDecoder().feed(report(0x7137, 0)) == PreviewReport(None)
