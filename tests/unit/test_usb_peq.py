"""Encode and decode the PEQ and the input level of a DX5 II over USB.

The expected frames are written out by hand from docs/usb-protocol.md. The levels are
recorded ones.
"""

from __future__ import annotations

import json
import random
import struct
from pathlib import Path
from typing import Any

import pytest

from custom_components.topping_control.peq import UNITY_GAIN
from custom_components.topping_control.protocol import (
    CMD_PEQ_CHANNEL,
    CMD_PEQ_ENABLE,
    CMD_PEQ_FILTER,
    CMD_PEQ_PREAMP,
    CMD_PEQ_PROFILE,
    CMD_PEQ_RENAME,
    CMD_PEQ_SLOT,
    InputLevel,
    PeqReply,
    ProtocolError,
    StatusEvent,
    UnrecognisedEvent,
)
from custom_components.topping_control.usb_protocol import (
    HEARTBEAT,
    PROFILES_REQUEST,
    SupersededProfiles,
    UsbDecoder,
    UsbMessage,
    WriteReport,
    build_change,
    is_level_report,
    parse_level,
    read_profiles,
)
from tests.unit.test_usb_protocol import REPLY, report

LEVELS: list[bytes] = [
    bytes.fromhex(item)
    for item in json.loads(
        (Path(__file__).parent / "fixtures/dx5_ii_usb_write_evidence.json").read_bytes()
    )["levels"]
]
FILTER = {
    **{"peq_index": 0, "fir_index": 1, "l_or_r": 2, "enable": 1, "type": 4},
    **{"frequency": 105, "gain": -35, "q_val": 7071},
}
PREAMP = {"peq_index": 0, "l_or_r": 2, "enable": 0, "gain": 16_817_010}


def frames(command: int, data: dict[str, Any]) -> list[str]:
    return [frame.hex() for frame, _ in build_change(command, data).frames]


def one(middle: str) -> str:
    return f"0022332001 01{middle}0000667700".replace(" ", "")


def numbers(name: bytes = b"Invented", *, count: int = 10) -> list[int]:
    """Return a profile with 78 numbers, whose filters all differ."""
    text = name.ljust(15, b"\0") + bytes((count,))
    result = [*struct.unpack("<4I", text), 1, UNITY_GAIN, 0, UNITY_GAIN // 2]
    for side in (0, 100):
        for at in range(11):
            on = at % 2 if at < 10 else 0
            gain = (at - 5) & 0xFF
            result += [on | 1 << 8 | gain << 16, 1000 + side + at, 7000 + side + at]
    return [*result, 0, 0, 0, 0]


def upload(*profiles: list[int], active: int = 0) -> list[bytes]:
    """Return the reports of all profiles."""
    result = [report(0x1206, active, 1, 1)]
    result += [report(0x1106, len(profiles), 2, 0), report(0x1106, 1, 2, 1)]
    for item in profiles:
        result += [report(0x1106, value, 78, at) for at, value in enumerate(item)]
    return result


def ready() -> UsbDecoder:
    decoder = UsbDecoder()
    decoder.request_status()
    for item in REPLY:
        decoder.feed(item)
    return decoder


def decoded(decoder: UsbDecoder, *reports: bytes) -> list[UsbMessage]:
    return [message for item in reports for message in decoder.receive(item)]


# Writing


def test_a_filter_is_written_value_by_value() -> None:
    left = ["920100000004", "920200000069", "9203ffffffdd", "920400001b9f"]
    right = ["920600000004", "920700000069", "9208ffffffdd", "920900001b9f"]
    on_left, on_right = "920500000001", "920a00000001"
    write = build_change(CMD_PEQ_FILTER, FILTER)
    assert frames(CMD_PEQ_FILTER, FILTER) == [
        one(item) for item in (*left, on_left, *right, on_right)
    ]
    # The reply is the last value, and none of the reports is a proof.
    assert (write.register, write.value, write.read_back) == (0x920A, 1, True)
    for channel, expected in ((0, [*left, on_left]), (1, [*right, on_right])):
        assert frames(CMD_PEQ_FILTER, {**FILTER, "l_or_r": channel}) == [
            one(item) for item in expected
        ]


def test_what_is_held_elsewhere_gets_its_present_values_first() -> None:
    state = read_profiles([numbers()], 0)
    data = {**FILTER, "l_or_r": 0}
    # The third filter and the preamp of the left channel, and one of the right.
    held = {(0x93, 0), (0x9C, 0), (0x94, 1), (0x92, 0)}
    write = build_change(CMD_PEQ_FILTER, data, held, state)
    assert [frame.hex() for frame, _ in write.frames] == [
        one(item)
        for item in (
            *("930100000001", "9302000003ea", "9303fffffffd", "930400001b5a"),
            "9c0102000000",
            *("920100000004", "920200000069", "9203ffffffdd", "920400001b9f"),
            *("930500000000", "9c0200000001", "920500000001"),
        )
    ]
    for wrong in ({(0x9B, 0)}, {(0x93, 0)}):
        with pytest.raises(ProtocolError):
            build_change(
                CMD_PEQ_FILTER, data, wrong, None if (0x93, 0) in wrong else state
            )


def test_what_the_device_holds_is_known_from_its_reports() -> None:
    decoder = ready()
    for register in (0x9103, 0x9108, 0x9C03, 0x9B01):
        decoder.feed(report(register, 1))
    assert decoder.held == {(0x91, 0), (0x91, 1), (0x9C, 1), (0x9B, 0)}
    for register in (0x9105, 0x9C04, 0x920A):
        decoder.feed(report(register, 1))
    assert decoder.held == {(0x91, 1), (0x9B, 0)}


def test_the_preamp_is_written_with_its_on_value_last() -> None:
    left, right = (
        [f"9c0{first}01009b72", f"9c0{first + 1}00000000"] for first in (1, 3)
    )
    assert frames(CMD_PEQ_PREAMP, PREAMP) == [one(item) for item in (*left, *right)]
    for channel, expected in enumerate((left, right)):
        data = {**PREAMP, "l_or_r": channel}
        assert frames(CMD_PEQ_PREAMP, data) == [one(item) for item in expected]


def test_a_profile_is_selected_and_the_peq_turned_on_or_off() -> None:
    assert frames(CMD_PEQ_SLOT, {"peq_index": 3}) == [one("110e00000002")]
    for value in (0, 1):
        assert frames(CMD_PEQ_ENABLE, {"enable": value}) == [one(f"71320000000{value}")]


def test_a_profile_gets_another_name() -> None:
    state = read_profiles([numbers()] * 3, 1)
    data = {"index": 2, "name": "AbcdefghijkLmn"}
    write = build_change(CMD_PEQ_RENAME, data, (), state)
    # The active profile is reported after all values, and only that is the reply.
    assert (write.register, write.value, len(write.before)) == (0x1206, 1, 5)
    with pytest.raises(ProtocolError):
        build_change(CMD_PEQ_RENAME, data)
    assert [(frame.hex(), pause) for frame, pause in write.frames] == [
        (one("110c00000002"), 0.05),
        *(
            (f"00223320040{at}110d{part}0000667700", 0)
            for at, part in enumerate(("64636241", "68676665", "4c6b6a69", "00006e6d"))
        ),
    ]


def new_profile(name: str = "Invented") -> dict[str, Any]:
    gains = [
        {"peq_index": 1, "l_or_r": side, "enable": 1, "gain": UNITY_GAIN}
        for side in (0, 1)
    ]
    filters = [
        [
            {**FILTER, "peq_index": 1, "fir_index": at, "l_or_r": side, "gain": at - 5}
            for at in range(10)
        ]
        for side in (0, 1)
    ]
    return {
        **{"index": 1, "name": name, "channel": 2, "filter_num": 10},
        **{"left_gain": gains[0], "right_gain": gains[1]},
        **{"left_filters": filters[0], "right_filters": filters[1]},
    }


def test_a_new_profile_has_the_form_of_a_read_one() -> None:
    write = build_change(CMD_PEQ_PROFILE, new_profile())
    assert len(write.frames) == 74
    values = []
    for at, (frame, pause) in enumerate(write.frames):
        assert frame[:8] == bytes.fromhex(f"002233204a{at:02x}110b")
        assert frame[12:] == bytes.fromhex("0000667700")
        assert pause == (0.02 if at in (9, 19, 29, 39, 49, 59, 69) else 0)
        values.append(int.from_bytes(frame[8:12], "big"))
    text = b"Invented".ljust(15, b"\0") + b"\x0a"
    assert values[:4] == [*struct.unpack("<4I", text)]
    assert values[4:8] == [1, 2**25, 1, 2**25]
    side = [
        number
        for at in range(10)
        for number in (0x0401 | ((at - 5) & 0xFF) << 16, 105, 7071)
    ]
    # The eleventh one is off, as it was recorded.
    assert values[8:] == [*side, 0x0100, 1000, 7070] * 2
    # What is written can be read again.
    state = read_profiles([numbers(), [*values, 0, 0, 0, 0]], 1)
    assert state is not None and state.slot == 2
    assert [item.gain for item in state.right.filters] == list(range(-5, 5))


@pytest.mark.parametrize(
    ("command", "data"),
    [
        *(
            (CMD_PEQ_FILTER, {**FILTER, **wrong})
            for wrong in (
                *({"fir_index": 10}, {"fir_index": -1}, {"l_or_r": 3}, {"enable": 2}),
                *({"type": 0}, {"type": 6}, {"frequency": 19}, {"gain": 121}),
                *({"gain": -121}, {"q_val": 0}, {"gain": True}, {"enable": 1.0}),
            )
        ),
        (CMD_PEQ_PREAMP, {**PREAMP, "gain": -1}),
        (CMD_PEQ_PREAMP, {**PREAMP, "gain": 2**31}),
        (CMD_PEQ_SLOT, {"peq_index": 0}),
        (CMD_PEQ_SLOT, {"peq_index": 11}),
        (CMD_PEQ_ENABLE, {"enable": 2}),
        # One channel is never selected: that was not tested.
        *((CMD_PEQ_CHANNEL, {"channel": value}) for value in range(3)),
        *(
            (CMD_PEQ_RENAME, {"index": 0, "name": name})
            for name in ("", "ä" * 8, "x" * 16, "a\nb")
        ),
        (CMD_PEQ_RENAME, {"index": 10, "name": "Invented"}),
        (CMD_PEQ_PROFILE, new_profile("ä" * 8)),
    ],
)
def test_what_has_no_evidence_is_not_written(
    command: int, data: dict[str, Any]
) -> None:
    with pytest.raises(ProtocolError):
        build_change(command, data, (), read_profiles([numbers()] * 2, 0))


def test_no_command_deletes_a_profile() -> None:
    state = read_profiles([numbers()], 0)
    written = {
        int.from_bytes(frame[6:8], "big")
        for command, data in (
            (CMD_PEQ_FILTER, FILTER),
            (CMD_PEQ_PREAMP, PREAMP),
            (CMD_PEQ_PROFILE, new_profile()),
            (CMD_PEQ_RENAME, {"index": 0, "name": "Invented"}),
            (CMD_PEQ_SLOT, {"peq_index": 1}),
            (CMD_PEQ_ENABLE, {"enable": 1}),
        )
        for frame, _ in build_change(command, data, (), state).frames
    }
    assert not written & {0x110A, 0x1112}


def test_the_requests() -> None:
    assert PROFILES_REQUEST.hex() == one("112000000001")
    assert HEARTBEAT.hex() == one("713400000001")


# Reading


def test_a_profile_is_read() -> None:
    state = read_profiles([numbers(), numbers(b"Other")], 0)
    assert state is not None
    assert (state.slot, state.slots, state.raw_names) == (1, 2, ("Invented", "Other"))
    assert (state.left.enabled, state.left.gain) == (True, 2**25)
    assert (state.right.enabled, state.right.gain) == (False, 2**24)
    for side, first in ((state.left, 0), (state.right, 100)):
        assert [item.frequency_hz for item in side.filters] == [
            1000 + first + at for at in range(10)
        ]
        assert [item.q_val for item in side.filters] == [
            7000 + first + at for at in range(10)
        ]
        assert [item.gain for item in side.filters] == list(range(-5, 5))
        assert [item.enabled for item in side.filters] == [False, True] * 5
    assert state.together is None and state.by_channel and not state.more_filters


@pytest.mark.parametrize("at", [8 + 30, 41 + 30])
@pytest.mark.parametrize("on", [1, 2, 255])
def test_an_eleventh_filter_in_use_makes_the_boost_unknown(at: int, on: int) -> None:
    profile = numbers()
    profile[at] |= on
    state = read_profiles([profile], 0)
    assert state is not None and state.more_filters and state.boost is None


def test_an_unknown_filter_type_is_kept() -> None:
    profile = numbers()
    profile[11] = 1 | 9 << 8
    state = read_profiles([profile], 0)
    assert state is not None and state.left.filters[1].type == 9
    assert state.boost is None


@pytest.mark.parametrize(
    ("at", "value"),
    [(8, 2), (8, 1 << 24), (4, 2), (5, 2**31), (9, 0), (10, 0), (9, 2**32 - 1)],
)
def test_numbers_that_make_no_sense_give_no_profile(at: int, value: int) -> None:
    profile = numbers()
    profile[at] = value
    assert read_profiles([profile], 0) is None


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        (b"", ""),
        (b"x" * 15, "x" * 15),
        (b"ab\0cd", "ab"),
        ("Höhen".encode(), "Höhen"),
        # The device cuts a name within a letter.
        (b"x" * 14 + "ö".encode()[:1], "x" * 14),
    ],
)
def test_names(raw: bytes, name: str) -> None:
    state = read_profiles([numbers(raw)], 0)
    assert state is not None and state.raw_names == (name,)


def test_an_upload_in_order() -> None:
    decoder = ready()
    decoder.request_profiles()
    messages = decoded(decoder, *upload(numbers(), numbers(b"Other"), active=1))
    (reply,) = messages
    assert isinstance(reply, PeqReply) and reply.state is not None
    assert reply.state.slot == 2 and decoder.active_slot == 2


def test_uploads_that_nobody_here_requested() -> None:
    decoder = ready()
    first, *rest = upload(numbers())
    # Before the active profile is known, its number is news.
    assert decoded(decoder, first) == [StatusEvent("peq_index", 1, True)]
    assert decoded(decoder, *rest, *upload(numbers()), *upload(numbers())) == []
    decoder.request_profiles()
    # The end of one that began before the request.
    late = ready()
    decoded(late, *upload(numbers())[:40])
    late.request_profiles()
    assert decoded(late, *upload(numbers())[40:]) == [SupersededProfiles()]


def test_every_missing_report_is_noticed() -> None:
    whole = upload(numbers(), numbers(b"Other"))
    for missing in range(1, len(whole)):
        decoder = ready()
        decoder.request_profiles()
        reports = [item for at, item in enumerate(whole) if at != missing]
        try:
            messages = decoded(decoder, *reports)
        except ProtocolError:
            continue
        assert not [item for item in messages if isinstance(item, PeqReply)], missing


def test_a_profile_that_is_reported_again() -> None:
    """Either the beginning of an upload, or another profile with the same number."""
    decoder = ready()
    decoded(decoder, *upload(numbers()))
    active = report(0x1206, 0, 1, 1)
    assert decoded(decoder, active) == [] and decoder.has_pending
    assert decoded(decoder, report(0x7132, 1)) == [StatusEvent("peq_index", 1, True)]
    assert decoded(decoder, active) == []
    assert decoder.take_pending() == StatusEvent("peq_index", 1, True)
    assert decoder.take_pending() is None and not decoder.has_pending


def test_reports_of_our_own_edit() -> None:
    decoder = ready()
    decoder.request_profiles()
    decoded(decoder, *upload(numbers()))
    write = build_change(CMD_PEQ_FILTER, FILTER)
    decoder.expect(write.register, write.value, write.before)
    reports = [report(item, value) for item, value in write.before]
    assert decoded(decoder, *reports) == []
    assert decoded(decoder, report(write.register, write.value)) == [WriteReport()]
    # The same once more is not ours.
    assert decoded(decoder, reports[0]) == [StatusEvent("peq_index", 1, True)]


def test_a_repeated_request_does_not_repair_an_upload() -> None:
    decoder = ready()
    decoded(decoder, *upload(numbers()))
    decoder.request_profiles()
    whole = upload(numbers())
    decoded(decoder, *whole[:40], report(0x9103, 5))
    decoder.request_profiles()
    assert decoded(decoder, *whole[40:]) == [PeqReply(None)]


def test_another_active_profile_during_an_upload() -> None:
    decoder = ready()
    decoded(decoder, *upload(numbers()))
    decoder.request_profiles()
    whole = upload(numbers(), numbers(b"Other"))
    messages = decoded(decoder, *whole[:40], report(0x1206, 1, 1, 1), *whole[40:])
    assert messages == [StatusEvent("peq_index", 2, True), PeqReply(None)]


def test_a_missing_report_of_our_edit_is_not_awaited_for_ever() -> None:
    decoder = ready()
    write = build_change(CMD_PEQ_FILTER, FILTER)
    decoder.expect(write.register, write.value, write.before)
    decoder.request_profiles()
    decoded(decoder, *upload(numbers()))
    # So the same edit of somebody else is noticed.
    assert decoded(decoder, report(*write.before[0])) == [
        StatusEvent("peq_index", 1, True)
    ]


def test_an_upload_is_known_until_its_end() -> None:
    """Whether it was requested here or not, and also after it is no longer wanted."""
    decoder = ready()
    whole = upload(numbers())
    decoded(decoder, *whole)
    assert not decoder.uploading
    for item in whole[:-1]:
        decoded(decoder, item)
        assert decoder.uploading
    decoded(decoder, whole[-1])
    assert not decoder.uploading
    decoder.request_profiles()
    decoder.abandon_profiles()
    assert decoder.uploading
    decoded(decoder, *whole[:-1])
    decoder.abandon_profiles()
    assert decoder.uploading
    decoded(decoder, whole[-1])
    assert not decoder.uploading


def test_a_request_during_an_upload_can_give_another_one() -> None:
    decoder = ready()
    whole = upload(numbers())
    decoded(decoder, *whole[:40])
    decoder.request_profiles()
    assert decoded(decoder, *whole[40:]) == [SupersededProfiles()]
    decoder.request_profiles()
    (reply,) = decoded(decoder, *whole)
    # The device may still answer the other request.
    assert isinstance(reply, PeqReply) and decoder.uploading
    decoded(decoder, *whole)
    assert not decoder.uploading


def test_the_rest_of_an_upload_that_nobody_saw_begin() -> None:
    decoder = ready()
    decoded(decoder, *upload(numbers())[40:50])
    assert decoder.uploading
    decoder.forget_uploads()
    assert not decoder.uploading


@pytest.mark.parametrize("uploading", [False, True])
def test_an_on_value_during_an_upload_may_not_be_stored(uploading: bool) -> None:
    """Its report does not tell. So what was held before may still be held."""
    decoder = ready()
    if uploading:
        decoded(decoder, *upload(numbers())[:40])
    decoded(decoder, report(0x9103, 5), report(0x9105, 1))
    assert bool(decoder.held) == uploading


@pytest.mark.parametrize("follow", [0, 1, 2])
def test_a_selection_by_another_program(follow: int) -> None:
    """The active profile that follows, or does not, is no further news."""
    decoder = ready()
    whole = upload(numbers(), numbers(b"Other"))
    decoded(decoder, *whole)
    active = report(0x1206, 1, 1, 1)
    selected = StatusEvent("peq_index", 2, True)
    assert decoded(decoder, report(0x110E, 1), *[active] * follow) == [selected]
    assert decoder.active_slot == 2 and not decoder.has_pending
    # An upload ends that. After it, the same number is news again.
    decoded(decoder, *upload(numbers(), numbers(b"Other"), active=1))
    assert decoded(decoder, active) == []
    assert decoder.take_pending() == selected


def test_the_same_or_an_impossible_selection() -> None:
    decoder = ready()
    decoded(decoder, *upload(numbers()))
    same = StatusEvent("peq_index", 1, True)
    assert decoded(decoder, report(0x110E, 0)) == [same]
    assert decoded(decoder, report(0x110E, 10)) == [UnrecognisedEvent(0x1206)]
    assert decoder.active_slot is None


@pytest.mark.parametrize("follow", [0, 1, 2])
def test_a_selection_during_an_upload(follow: int) -> None:
    decoder = ready()
    decoded(decoder, *upload(numbers()))
    decoder.request_profiles()
    whole = upload(numbers(), numbers(b"Other"))
    selection = [report(0x110E, 1), *[report(0x1206, 1, 1, 1)] * follow]
    messages = decoded(decoder, *whole[:40], *selection, *whole[40:])
    assert messages == [StatusEvent("peq_index", 2, True), PeqReply(None)]


def test_no_part_of_a_name_is_in_a_representation() -> None:
    data = {"index": 0, "name": "x" * 14}
    write = build_change(CMD_PEQ_RENAME, data, (), read_profiles([numbers()], 0))
    assert str(int.from_bytes(b"xx", "little")) not in repr(write)


def test_random_uploads_give_all_or_nothing() -> None:
    generator = random.Random(268)
    whole = upload(numbers(), numbers(b"Other"))
    expected = read_profiles([numbers(), numbers(b"Other")], 0)
    for _ in range(300):
        reports = whole.copy()
        for _ in range(generator.randint(1, 3)):
            at = generator.randrange(1, len(reports))
            match generator.randrange(3):
                case 0:
                    del reports[at]
                case 1:
                    reports.insert(at, reports[at])
                case _:
                    other = generator.randrange(1, len(reports))
                    reports[at], reports[other] = reports[other], reports[at]
        decoder = ready()
        decoder.request_profiles()
        try:
            messages = decoded(decoder, *reports)
        except ProtocolError:
            continue
        states = [item.state for item in messages if isinstance(item, PeqReply)]
        assert states in ([], [expected])


# Levels


def test_the_recorded_levels() -> None:
    assert all(is_level_report(item) for item in LEVELS)
    assert not is_level_report(REPLY[0])
    for start in range(0, len(LEVELS), 10):
        level = parse_level(LEVELS[start : start + 10])
        assert level == InputLevel(-60, -60, (-60,) * 30)


def test_the_channels_of_a_level() -> None:
    """Recorded with a tone of -30 dBFS on the left and -50 dBFS on the right."""
    group = [report(0x7130, bytes.fromhex("ffceffe2"), 2, 0), report(0x7130, 0, 2, 1)]
    group += [report(0x7131, 0xC4C4C4C4 + at, 8, at) for at in range(8)]
    level = parse_level(group)
    assert level is not None and (level.left, level.right) == (-30, -50)
    # The low byte is the first band of each report.
    assert level.bands[::4] == tuple(-60 + at for at in range(8))
    assert len(level.bands) == 30
    for at in range(10):
        assert parse_level([*group[:at], *group[at + 1 :]]) is None
        damaged = [*group[:at], group[at][:-1] + b"\x01", *group[at + 1 :]]
        assert parse_level(damaged) is None
    assert parse_level(group[::-1]) is None
