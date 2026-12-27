"""Verify the commands that overwrite a scene, and that nothing else can send them."""

import json
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from custom_components.topping_control.control import (
    is_recall,
    mutes_first,
    recalls_peq,
    validate_policy,
    validate_request,
)
from custom_components.topping_control.protocol import (
    ACTION_COMMANDS,
    CONTROL_ARGUMENTS,
    SAVE_COMMANDS,
    CommandAcknowledgement,
    DeviceStatus,
    PersistentDecoder,
    ProtocolError,
    build_request,
)
from tests.unit.test_recall_policy import supported

EVIDENCE: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures/dx5_ii_scene_save_evidence.json").read_bytes()
)
REPLIES = {item["cmd"]: item["reply"] for item in EVIDENCE["app"]["setters"]}
EACH = pytest.mark.parametrize("command", [401, 402])


def frame(message: dict[str, Any]) -> bytes:
    """Build a frame without the production encoder."""
    compressed = zlib.compress(json.dumps(message).encode(), wbits=-15)
    body = compressed + zlib.crc32(compressed).to_bytes(4, "big")
    return struct.pack(">2sHH", b"\x5e\xc7", 0xFFFE, len(body)) + body


def test_the_commands_are_the_recorded_ones() -> None:
    assert set(SAVE_COMMANDS) == set(REPLIES) == {401, 402}


@EACH
def test_the_request_has_no_data(command: int) -> None:
    raw = build_request(command, 7, {})
    assert raw[:4] == b"\x5e\xc7\xff\xfe"
    assert int.from_bytes(raw[4:6], "big") == len(raw) - 6
    assert zlib.crc32(raw[6:-4]) == int.from_bytes(raw[-4:], "big")
    # The exact text, because the order of the fields is the one of the app.
    assert zlib.decompress(raw[6:-4], -15).decode() == (
        f'{{"cmd":{command},"type":0,"session_id":7,"errcode":0,"errmsg":"","data":{{}}}}'
    )


@EACH
@pytest.mark.parametrize("data", [{"scene": 1}, {"index": 0}, {"volume": 0}])
def test_any_data_is_refused(command: int, data: dict[str, int]) -> None:
    with pytest.raises(ProtocolError):
        build_request(command, 7, data)


@EACH
def test_the_recorded_reply_is_accepted(command: int) -> None:
    reply = {**REPLIES[command], "session_id": 7}
    received = PersistentDecoder().feed_messages(
        frame(reply), session_id=7, command=command, arguments={}, strict=True
    )
    assert received == [CommandAcknowledgement(command, 7)]


@EACH
@pytest.mark.parametrize(
    "change",
    [
        {"cmd": 302},
        {"cmd": 403},
        {"session_id": 8},
        {"errcode": 1},
        {"errmsg": "full"},
        {"data": {"scene": 1}},
        {"data": []},
        {"type": 0},
    ],
)
def test_any_other_reply_is_refused(command: int, change: dict[str, object]) -> None:
    reply = {**REPLIES[command], "session_id": 7, **change}
    with pytest.raises(ProtocolError):
        PersistentDecoder().feed_messages(
            frame(reply), session_id=7, command=command, arguments={}, strict=True
        )


@EACH
def test_it_is_neither_a_setting_nor_an_action(command: int) -> None:
    assert command not in CONTROL_ARGUMENTS
    assert command not in ACTION_COMMANDS
    validate_request(command, 0)
    for value in (1, -1, False, None):
        with pytest.raises(ProtocolError):
            validate_request(command, value)  # type: ignore[arg-type]


@EACH
@pytest.mark.parametrize("mute", [0, 1])
@pytest.mark.parametrize("loud", ["muted", "limits", "any"])
def test_it_recalls_nothing_and_needs_no_limit(
    command: int, mute: int, loud: str
) -> None:
    # The loudest level at high gain, without any configured limit.
    status = supported(volume=0, headphone_gain=1, is_mute=mute)
    options = {"loud_changes": loud}
    validate_policy(status, command, 0, options)
    assert not is_recall(status, command, 0, left_dac=True)
    assert not mutes_first(status, command, options)
    assert not recalls_peq(status, command)


@EACH
@pytest.mark.parametrize(
    "change",
    [
        {"is_on": 0},
        {"mode": 1, "output_type": 6, "volume": 0},
        {"xmos_version": 612},
        {"mcu_version": 612},
        {"bt_version": 261},
        {"device_name": "DX9"},
        {"volume": None},
    ],
)
def test_untested_states_are_refused(command: int, change: dict[str, object]) -> None:
    status: DeviceStatus = supported(**change)
    with pytest.raises(ProtocolError):
        validate_policy(status, command, 0, {"loud_changes": "any"})
