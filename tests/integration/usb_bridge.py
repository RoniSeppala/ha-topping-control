"""Connect the simulated device of the Bluetooth tests by USB instead.

The behaviour of the device stays that of the test. Only the messages are translated,
as docs/usb-protocol.md describes them, so the shared session gets the same safety
tests over both connections.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import struct
import zlib
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from bleak.exc import BleakError
from homeassistant.core import HomeAssistant

from custom_components.topping_control import transport, usb_link, usb_protocol
from custom_components.topping_control.protocol import (
    CONTROL_ARGUMENTS,
    SETTING_SWITCHES,
    DeviceStatus,
)

from .usb_dac import (
    ACTIONS,
    ACTIVE,
    ADD,
    EMPTY,
    GET_PROFILES,
    HEARTBEAT,
    PEQ_ON,
    PROFILES,
    REGISTERS,
    RENAME_INDEX,
    RENAME_NAME,
    REQUEST,
    SELECT,
    UsbDac,
    UsbPorts,
    profile,
    report,
)

if TYPE_CHECKING:
    from .conftest import Simulation

MODULES = (
    "test_control",
    "test_interrupted",
    "test_peq",
    "test_peq_edit",
    "test_peq_profiles",
    "test_persistent",
    "test_queue",
    "test_recall",
    "test_requests",
    "test_save_scene",
)
# What cannot be tested over USB, by the reason. An entry with [text] is about the
# variants with this text in their name.
SKIPPED: dict[str, tuple[str, ...]] = {
    "The format and the numbers of Bluetooth messages. test_usb_link.py has the same "
    "tests for damaged, missing and foreign reports": (
        "test_meter_stream_and_assembly_deadlines",
        "test_meter_stream_does_not_hide_a_missing_reply",
        "test_meter_stream_keeps_the_session_and_publishes_nothing",
        "test_partial_deadline_restarts_for_new_message",
        "test_pre_request_status_rejected",
        "test_reusable_volume_status_expires_during_partial_message_wait",
        "test_timeout_reason_describes_only_the_current_request",
        "test_an_unknown_result_is_reported_and_never_sent_again[reply2]",
        "test_an_unknown_result_is_reported_and_never_sent_again[reply3]",
        "test_an_unknown_result_is_reported_and_never_sent_again[reply6]",
        "test_invalid_or_missing_status_recovery[duplicate]",
        "test_invalid_or_missing_status_recovery[errmsg]",
        "test_invalid_or_missing_status_recovery[partial]",
        "test_invalid_unsolicited_data_reconnects",
        "test_mute_behind_a_failed_save_is_reported_as_not_sent",
        "test_uncertain_control_recovers_read_only[boolean_ack]",
        "test_uncertain_control_recovers_read_only[wrong_command]",
        "test_uncertain_control_recovers_read_only[wrong_session]",
    ),
    "Over USB, no status arrives without a request": (
        "test_connection_lost_while_awaiting_the_late_status_is_not_confirmed",
        "test_unsolicited_status_after_the_reply_is_reconciled",
        "test_unsolicited_status_before_every_reply_does_not_loop",
        "test_unsolicited_status_during_control_reconciliation_fences_control",
        "test_persistent_dirty_session_reconciles_before_control[events5]",
        "test_unexpected_level_setting_result_stops_control[unsolicited_status]",
        "test_unreconcilable_event_during_volume_preflight_fences_control[command 278]",
        "test_unsolicited_status_before_acknowledgement_fences_control",
    ),
    "Over USB, no command joins or separates the channels, and the device does not tell "
    "whether they are joined. test_usb_peq.py changes one channel and both": (
        "test_a_channel_reply_after_the_status_expired_and_the_next_edit",
        "test_a_lost_connection_is_an_error_and_nothing_is_repeated[342]",
        "test_a_missing_reply_is_an_error[342]",
        "test_an_edit_that_ends_between_both_commands",
        "test_another_slot_between_both_commands_is_refused",
        "test_channels_are_separated_and_joined_again",
        "test_every_difference_of_a_new_profile_is_an_error[other_channel]",
    ),
    "Over USB, reading the profiles decides whether a change was made, also without a "
    "report. test_usb_peq.py has the tests": (
        "test_a_missing_reply_is_an_error[326]",
        "test_a_missing_reply_is_uncertain_and_nothing_is_repeated[silent-]",
    ),
    "Sends a new profile in two Bluetooth frames, or lets something arrive between "
    "them. test_usb_peq.py interrupts an edit, a new profile and a new name over USB": (
        "test_a_connection_that_cannot_carry_a_profile",
        "test_a_failed_second_frame_ends_the_connection",
        "test_a_message_that_begins_while_the_write_waits",
        "test_an_end_between_both_frames",
        "test_no_answer_goes_between_the_frames",
    ),
    "Names that a profile over USB cannot have, because each one is stored within its "
    "profile and has at most 15 bytes": (
        "test_doubtful_names_are_refused",
        "test_names_follow_the_last_read",
    ),
    "Over USB, the status tells whether the PEQ is on, and only the number of a "
    "selected profile is reported. test_usb_peq.py has the tests": (
        "test_control_right_after_a_peq_slot_change_survives_the_late_state",
        "test_front_panel_messages_update_the_filters",
        "test_peq_and_crossfeed_changes_are_confirmed",
        "test_slot_boost_and_filters_are_read_without_any_setter",
    ),
    "A reply over USB does not name its request. Profiles that begin to arrive after a "
    "request are the present ones, which test_usb_peq.py checks": (
        "test_a_late_reply_does_not_answer_the_next_query",
    ),
    "Over USB, aptX does not end the connection. test_failover.py has the tests": (
        "test_aptx_recovery_read_outlasts_a_failing_poll",
        "test_aptx_confirmation_survives_a_reload",
        "test_aptx_is_confirmed_on_a_new_connection_and_never_resent",
        "test_aptx_restart_is_neither_a_failure_nor_unsubscribed",
    ),
    "Changes the USB mode too, which ends the connection. test_usb_mode.py has the "
    "tests, and test_usb_link.py tries every other setting": (
        "test_settings_are_confirmed_and_repeats_write_nothing",
        "test_settings_work_under_mute_but_not_in_standby",
    ),
    "Starts from a status without a volume step, which a USB status always has": (
        "test_internal_error_recovers_without_reload",
        "test_push_updates_and_output_reconciliation",
        "test_standby_lifecycle",
        "test_standby_connection_failure_recovery",
        "test_unsafe_control_unavailable[options4]",
    ),
    "Changes the line mode, whose register is not proven": (
        "test_headphone_output_in_dac_mode_only_offers_the_way_back",
        "test_line_out_mode_is_refused_without_a_zero_limit",
        "test_line_out_mode_needs_a_zero_limit_and_returns",
        "test_the_route_change_after_dac_mode_recalls_a_level",
    ),
    "Simulates how a Bluetooth connection is made or written to. test_usb_link.py has "
    "the same for the device file": (
        "test_cleanup_only_retry_while_paused",
        "test_no_recovery_read_after_a_failed_cleanup",
        "test_failed_setup_is_translated",
        "test_pause_fences_late_backend_write",
        "test_persistent_session_endurance",
        "test_persistent_session_rejects_overlapping_requests",
        "test_cancellation_resistant_setter_fences_replacement_connection",
        "test_connection_error_is_translated",
        "test_no_connection",
        "test_setter_capacity_is_checked_independently",
    ),
    "Stops the clock, and does not wait for the threads that open and close a device. "
    "The delays between two attempts are the same code for both connections": (
        "test_reconnect_backoff_sequence_and_stability",
        "test_repeated_internal_errors_grow_the_delay",
    ),
    "The bridge has only one device": (
        "test_every_device_is_checked_before_the_first_save",
    ),
    "Over USB, an event and the reply to a change are the same report, so the reply is "
    "not lost when the event arrives": (
        "test_a_failed_step_stops_the_sequence_and_is_never_repeated[ignored2-]",
        "test_a_failed_step_stops_the_sequence_and_is_never_repeated[ignored7-]",
    ),
    "Expects a reply to saving a scene. Over USB there is none, and a status follows": (
        "test_a_change_at_the_device_during_a_save_is_shown",
        "test_a_device_saves_once_and_nothing_changes",
        "test_an_unknown_result_is_reported_and_never_sent_again[reply0]",
    ),
    "Over USB, a status that contradicts a report is read a second time before it "
    "counts. The rest is in test_usb_link.py": (
        "test_output_change_during_status_request",
        "test_fresh_post_ack_mismatch_fences_and_recovers_read_only[silent_mute]",
        "test_mute_during_volume_preflight_prevents_volume_write[event]",
        "test_periodic_reconciliation_with_push_traffic",
        "test_persistent_dirty_session_reconciles_before_control[events3]",
    ),
    "Over USB, the whole status is read for a new sampling rate or an unknown value": (
        "test_front_panel_display_changes_update_the_controls",
        "test_sampling_report_updates_the_sensor_without_a_refresh",
        "test_sampling_reports_do_not_block_control[True]",
    ),
    "Only the logged number or the reason in the text is another one over USB": (
        "test_an_unnamed_slot_is_the_one_that_was_shown",
        "test_change_just_before_the_write_is_translated",
        "test_lost_and_recovered_connections_are_logged_once",
        "test_uncertain_control_recovers_read_only[missing]",
        "test_unreconcilable_event_during_volume_preflight_fences_control[command 390]",
        "test_unreconcilable_event_during_volume_preflight_fences_control[event 2, ]",
    ),
}
# The Bluetooth commands with the same meaning as the registers.
COMMANDS = {
    **{
        field: command
        for command, (field, _) in CONTROL_ARGUMENTS.items()
        if field in REGISTERS
    },
    **dict(zip(ACTIONS, (302, 304, 384, 386, 401, 402), strict=True)),
}
SCENES = {COMMANDS[name]: ACTIONS[name] for name in ("scene_1", "scene_2")}
# Reported under this name in toppingctl, and only used to ask for the status.
OTHER = {
    "mode": 0x710E,
    "sampling": 0x710F,
    "dc_detection_sensitivity": 0x712A,
}
# Stands for every setting whose register is not known.
UNKNOWN = 0x71F0


def skipped(item: pytest.Item) -> bool:
    """Whether SKIPPED has a reason for this test."""
    test, _, variant = item.name.partition("[")
    for entry in (entry for entries in SKIPPED.values() for entry in entries):
        name, _, part = entry.removesuffix("]").partition("[")
        if name == test and part in variant:
            return True
    return False


def select(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Leave out what does not exist over USB."""
    kept, left_out = [], []
    for item in items:
        parameters = getattr(item, "callspec", None)
        values = {} if parameters is None else parameters.params
        if values.get("connection") == "usb" and (
            values.get("mode") == "fresh"
            or "simulation" not in getattr(item, "fixturenames", ())
            or skipped(item)
        ):
            # Fresh connections stay on Bluetooth, and some tests need no device.
            left_out.append(item)
        else:
            kept.append(item)
    if left_out:
        config.hook.pytest_deselected(items=left_out)
        items[:] = kept


class BridgedDac(UsbDac):
    """Pass every request to the simulated device of the test."""

    def __init__(self, ports: UsbPorts, simulation: Simulation) -> None:
        super().__init__(ports, "hidraw0", b"INVENTED-BRIDGE".ljust(48, b"\0"))
        self.simulation = simulation
        self.usb: usb_link.UsbSession | None = None
        self.session = 0
        self.requests: asyncio.Queue[tuple[int, dict[str, Any]]] = asyncio.Queue()
        self.work: asyncio.Task[None] | None = None
        self.received = b""
        # Reported since the last request, because a change has only one report.
        self.reported: dict[str, int] = {}
        self.volume: int | None = None
        self.on_request = self.identify
        # The names that do not fit into a profile over USB, by a shorter one.
        self.names: dict[str, str] = {}
        # One channel of an edit, which the other one may follow at once.
        self.first: tuple[int, dict[str, int]] | None = None
        self.timer: asyncio.TimerHandle | None = None
        # The reports of a change that the device of the test has not answered yet.
        self.confirms: list[bytes] = []

    def identify(self) -> None:
        """Answer the first request, which a Bluetooth connection does not need."""
        self.on_request = lambda: self.requests.put_nowait((278, {}))
        self.on_change = self.pass_change
        gatt = self.simulation.clients[-1]
        self.session = 0
        self.received = b""
        self.requests = asyncio.Queue()
        self.work = self.ports.loop.create_task(self.forward(gatt))
        self.answer()

    def pass_change(self, name: str, value: int) -> None:
        command = COMMANDS[name]
        # Over Bluetooth, two switches have another name in the request.
        key = "enable" if command in SETTING_SWITCHES else name
        data = {} if name in ACTIONS else {key: value}
        self.requests.put_nowait((command, data))

    def change_peq(self, register: int, value: int, count: int, index: int) -> None:
        """Turn the writes to the registers of the PEQ into commands."""
        if register == HEARTBEAT:
            return
        if register == GET_PROFILES:
            self.requests.put_nowait((334, {}))
        elif register == PEQ_ON:
            self.requests.put_nowait((336, {"enable": value}))
        elif register == SELECT:
            self.requests.put_nowait((330, {"peq_index": value + 1}))
        elif register == RENAME_INDEX:
            self.send(report(register, value, count, index))
            self.renamed = value
        elif register in (RENAME_NAME, ADD):
            self.send(report(register, value, count, index))
            if index == 0:
                self.parts = []
            assert index == len(self.parts)
            self.parts.append(value & 0xFFFFFFFF)
            if len(self.parts) == count:
                self.whole(count)
        else:
            self.hold(register, value)

    def whole(self, count: int) -> None:
        text = struct.pack("<4I", *self.parts[:4])[:15].rstrip(b"\0").decode()
        if count == 4:
            data = {"index": self.renamed, "name": text}
            self.requests.put_nowait((340, data))
            return
        # The device selects the new profile, so it is the next one.
        data = {"index": len(self.profiles), "name": text, "channel": 2}
        data["filter_num"] = 10
        for side, at in (("left", 4), ("right", 6)):
            data[f"{side}_gain"] = {
                "peq_index": len(self.profiles),
                "l_or_r": (at - 4) // 2,
                "enable": self.parts[at],
                "gain": self.parts[at + 1],
            }
        for channel, (side, at) in enumerate((("left", 8), ("right", 41))):
            data[f"{side}_filters"] = [
                {
                    "peq_index": len(self.profiles),
                    "fir_index": number,
                    "l_or_r": channel,
                    **read_filter(self.parts[at + 3 * number : at + 3 * number + 3]),
                }
                for number in range(10)
            ]
        self.requests.put_nowait((332, data))

    def hold(self, register: int, value: int) -> None:
        """Collect the values of a channel, and join both channels if they are equal."""
        self.held[register] = value
        preamp = register > 0x9C00
        if (register % 2) if preamp else (register & 0xFF) % 5:
            self.send(report(register, value))
            return
        size = 2 if preamp else 5
        start = register - size + 1
        values = [self.held.pop(start + number) for number in range(size)]
        channel = ((start & 0xFF) - 1) // size
        data = {"peq_index": self.active, "l_or_r": channel}
        if preamp:
            data = {**data, "enable": values[1], "gain": values[0]}
        else:
            band, (kind, frequency, gain, quality, on) = (start >> 8) - 0x91, values
            data = {"peq_index": self.active, "fir_index": band, "l_or_r": channel}
            data |= {"enable": on, "type": kind, "frequency": frequency}
            data |= {"gain": gain, "q_val": quality}
        command = 328 if preamp else 326
        first, self.first = self.first, None
        if self.timer is not None:
            self.timer.cancel()
        self.confirms.append(report(register, value))
        if channel == 1 and first == (command, {**data, "l_or_r": 0}):
            self.edit(command, {**data, "l_or_r": 2})
            return
        assert first is None
        if channel == 0:
            self.first = command, data
            self.timer = self.ports.loop.call_later(0.02, self.edit_first)
        else:
            self.edit(command, data)

    def edit_first(self) -> None:
        assert self.first is not None
        first, self.first = self.first, None
        self.edit(*first)

    def edit(self, command: int, data: dict[str, int]) -> None:
        if data["l_or_r"] != 2:
            # Over USB, every channel has its own registers.
            self.requests.put_nowait((342, {"channel": data["l_or_r"]}))
        self.requests.put_nowait((command, data))

    def send_profiles(self, content: dict[str, Any]) -> None:
        """Send the content of a PEQ message like an upload."""
        peq = content["peq"]
        readable = peq["index"] in range(10)
        self.profiles = []
        for name in content["names"]:
            short = name
            if len(name.encode()) > 15:
                short = f"Long {zlib.crc32(name.encode()):08x}"
                self.names[short] = name
            self.profiles.append(profile(short))
        if readable:
            self.active = peq["index"]
        numbers = self.profiles[self.active]
        for number, side in enumerate(("left", "right")):
            gain = peq["gain"][side]
            numbers[4 + 2 * number : 6 + 2 * number] = [gain["enable"], gain["gain"]]
            for place, item in enumerate(peq["filters"][side]):
                at = (8, 41)[number] + 3 * place
                numbers[at : at + 3] = [
                    item["enable"] + 256 * item["type"] + 65536 * (item["gain"] % 256),
                    item["frequency"] if readable else 0,
                    item["q_val"],
                ]
        reports = self.upload_reports()
        assert reports[1][5:7] == PROFILES.to_bytes(2, "big")
        self.send(*reports)

    async def forward(self, gatt: Any) -> None:
        try:
            await gatt.client.start_notify(gatt.notify, self.translate)
            while True:
                command, data = await self.requests.get()
                self.session += 1
                self.reported.clear()
                await gatt.client.write_gatt_char(
                    gatt.write, self.request(command, data), response=False
                )
        finally:
            if gatt.client.is_connected:
                await gatt.client.stop_notify(gatt.notify)
                gatt.disconnected = None
                await gatt.client.disconnect()

    def request(self, command: int, data: dict[str, Any]) -> bytes:
        from .conftest import REQUEST as FIRST
        from .conftest import response_frame

        if command == 278 and self.session == 1:
            return FIRST
        return response_frame(
            {
                "cmd": command,
                "type": 0,
                "session_id": self.session,
                "errcode": 0,
                "errmsg": "",
                "data": data,
            }
        )

    def translate(self, _: Any, data: bytearray) -> None:
        """Turn complete messages into the reports that stand for them."""
        self.received += bytes(data)
        while len(self.received) >= 6:
            size = 6 + int(struct.unpack(">H", self.received[4:6])[0])
            if len(self.received) < size:
                return
            frame, self.received = self.received[:size], self.received[size:]
            if frame[2:4] == b"\xff\xfe":
                self.pass_on(json.loads(zlib.decompress(frame[6:-4], wbits=-15)))

    def pass_on(self, message: dict[str, Any]) -> None:
        command, data = message["cmd"], message["data"]
        if command == 278:
            if message["session_id"]:
                self.settings |= {
                    name: int(value)
                    for name, value in data.items()
                    if name in self.settings
                }
                self.volume = self.settings["volume"]
                self.answer()
            return
        if message["session_id"] and message["errcode"]:
            # There is no report that refuses a change.
            return
        if command in SCENES and message["session_id"]:
            self.send(report(SCENES[command], 1))
        if command == 413:
            # test_usb_peq.py has the tests of the input levels.
            return
        if self.pass_on_peq(command, data, bool(message["session_id"])):
            return
        for field, value in data.items():
            if field == "volume" and command in (262, 264):
                # Only a new volume is reported.
                if value == self.volume:
                    continue
            elif field == "step" and command in (262, 264):
                continue
            if message["session_id"] and self.reported.get(field) == value:
                continue
            self.reported[field] = value
            if field == "volume":
                self.volume = value
            register = REGISTERS.get(field, OTHER.get(field, UNKNOWN))
            self.send(EMPTY, report(register, int(value)))

    def pass_on_peq(self, command: int, data: dict[str, Any], answers: bool) -> bool:
        """Report what a message about the PEQ says, if it is one."""
        if command == 330:
            if answers:
                self.send(report(SELECT, data["peq_index"] - 1))
            else:
                self.active = data["peq_index"] - 1
                self.send(report(ACTIVE, self.active, index=1))
        elif command == 336:
            self.peq_on = int(data["enable"])
            self.send(report(PEQ_ON, self.peq_on))
        elif command == 334 and answers:
            self.send_profiles(data)
        elif command == 334:
            # Only the number of the profile is reported by itself.
            if data["peq"]["index"] in range(10):
                self.active = data["peq"]["index"]
            self.send(report(ACTIVE, self.active, index=1))
        elif command in (326, 328, 342):
            if command != 342:
                confirms, self.confirms = self.confirms, []
                self.send(*confirms)
        elif command == 340:
            if answers:
                self.report_active()
        elif command != 332:
            return False
        return True

    def send(self, *reports: bytes) -> None:
        """Hand over at once, as the tests expect it, and without the thread.

        That has its own tests in test_usb_link.py.
        """
        link = None if self.usb is None else self.usb._link
        if link is None or not self.programs:
            return
        link._hand_over([item for item in reports if item != EMPTY])
        while link.deliver():
            pass

    def unplug_and_plug(self) -> None:
        """Lose the connection, like a cable that is put back at once."""
        self.stop()
        link = None if self.usb is None else self.usb._link
        if link is not None:
            # At once, as the tests expect it. The thread notices it a little later.
            link._hand_over([], ended="disconnected")
            while link.deliver():
                pass
        for queue in self.programs.values():
            queue.put_nowait(None)

    def _connect(self, ours: Any) -> None:
        self.on_request = self.identify
        super()._connect(ours)

    def _receive(self, ours: Any) -> None:
        super()._receive(ours)
        if ours not in self.programs:
            self.stop()

    def stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
        self.first = None
        self.held.clear()
        self.confirms.clear()
        if self.work is not None:
            self.work.cancel()

    def receive(self, data: bytes) -> None:
        if data != REQUEST:
            assert self.on_request != self.identify, "Written to an unknown device"
        super().receive(data)


def read_filter(numbers: list[int]) -> dict[str, int]:
    settings, frequency, quality = numbers
    gain = settings >> 16
    return {
        "enable": settings & 0xFF,
        "type": settings >> 8 & 0xFF,
        "frequency": frequency,
        "gain": gain - 256 if gain > 127 else gain,
        "q_val": quality,
    }


@contextmanager
def through_usb(
    hass: HomeAssistant, ports: UsbPorts, simulation: Simulation
) -> Iterator[None]:
    """Use the USB session for the address of the entry."""
    dac = BridgedDac(ports, simulation)
    ports.all.append(dac)
    ports.plug(dac)

    class ThroughUsb(usb_link.UsbSession):
        async def connect(self, hass: HomeAssistant, key: str) -> None:
            dac.usb = self
            try:
                # The tests count these, and let some of them fail.
                await simulation.connect(
                    None,
                    SimpleNamespace(address="AA:BB:CC:DD:EE:01"),
                    "",
                    pair=False,
                    use_services_cache=False,
                    disconnected_callback=lambda _: dac.unplug_and_plug(),
                )
            except BleakError, TimeoutError:
                ports.remove(dac)
            else:
                if dac.name not in ports.plugged:
                    ports.plug(dac)
            secret = await usb_link.async_fingerprint_key(hass)
            await super().connect(
                hass, hmac.new(secret, dac.serial, hashlib.sha256).hexdigest()
            )

        async def read_status(self) -> DeviceStatus:
            # Some tests replace this method of the Bluetooth session.
            session: Any = transport.PersistentSession
            result: DeviceStatus = await session.read_status(self)
            return result

    read_name = usb_protocol._read_name
    ranges: dict[int, Collection[int]] = {
        **usb_protocol.WRITABLE,
        **{
            REGISTERS[field]: values
            for field, values in CONTROL_ARGUMENTS.values()
            if field in REGISTERS
        },
    }
    with (
        patch.dict(transport._SESSIONS, {transport.BLUETOOTH: ThroughUsb}),
        # The tests check the rules with all values that Bluetooth accepts. Which of
        # them may be written to a real device is checked in test_usb_protocol.py.
        patch.object(usb_protocol, "WRITABLE", ranges),
        # The names of the tests are longer than a name over USB can be.
        patch.object(
            usb_protocol,
            "_read_name",
            lambda numbers: dac.names.get(name := read_name(numbers), name),
        ),
        patch.object(usb_link, "PROFILE_WAIT", 0.3),
    ):
        yield
    # No connection was made by Bluetooth.
    assert all(call.args[0] is None for call in simulation.connect.call_args_list)
    dac.stop()
