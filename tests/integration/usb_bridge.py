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

from .usb_dac import ACTIONS, EMPTY, REGISTERS, REQUEST, UsbDac, UsbPorts, report

if TYPE_CHECKING:
    from .conftest import Simulation

MODULES = (
    "test_control",
    "test_interrupted",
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
    "Reads or changes the PEQ, or begins with one of its events": (
        "test_a_volume_revoked_by_the_device_ends_what_relies_on_it",
        "test_merged_edits_are_all_answered",
        "test_peq_notifications_update_and_expire",
        "test_peq_range_uses_the_reported_slot",
        "test_persistent_rapid_mute_toggles_reconcile_before_unmute",
        "test_a_merged_edit_that_was_sent_answers_both_calls",
        "test_an_interrupted_edit_is_answered",
        "test_cancelled_service_call_releases_control[260-preflight]",
        "test_control_right_after_a_peq_slot_change_survives_the_late_state",
        "test_effects_need_a_limit_that_the_volume_respects[330-]",
        "test_effects_need_a_limit_that_the_volume_respects[336-]",
        "test_home_assistant_does_not_hold_mute_back",
        "test_peq_and_crossfeed_changes_are_confirmed",
        "test_persistent_dirty_session_reconciles_before_control[events2]",
        "test_routing_unexpected_result_stops_control[input_peq_event]",
        "test_sound_memory_modes_follow_the_rules_of_sound_effects[378-]",
        "test_unexpected_peq_result_stops_control",
        "test_unload_fences_pending_control_before_setter",
        "test_unreconcilable_event_during_volume_preflight_fences_control[peq_index]",
    ),
    "Changes a setting whose register is not proven, such as aptX or the line mode. "
    "test_usb_link.py tries every other one": (
        "test_aptx_recovery_read_outlasts_a_failing_poll",
        "test_headphone_output_in_dac_mode_only_offers_the_way_back",
        "test_line_out_mode_is_refused_without_a_zero_limit",
        "test_aptx_confirmation_survives_a_reload",
        "test_aptx_is_confirmed_on_a_new_connection_and_never_resent",
        "test_aptx_restart_is_neither_a_failure_nor_unsubscribed",
        "test_line_out_mode_needs_a_zero_limit_and_returns",
        "test_settings_are_confirmed_and_repeats_write_nothing",
        "test_settings_work_under_mute_but_not_in_standby",
        "test_the_route_change_after_dac_mode_recalls_a_level",
    ),
    "Starts from a status without a volume step, which a USB status always has": (
        "test_internal_error_recovers_without_reload",
        "test_push_updates_and_output_reconciliation",
        "test_standby_lifecycle",
        "test_standby_connection_failure_recovery",
        "test_unsafe_control_unavailable[options4]",
    ),
    "Simulates how a Bluetooth connection is made or written to. test_usb_link.py has "
    "the same for the device file": (
        "test_cleanup_only_retry_while_paused",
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
    ),
    "Only the logged number or the reason in the text is another one over USB": (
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
        if command in (330, 334, 336, 413):
            # The PEQ and the input levels are not read over USB.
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
        if self.work is not None:
            self.work.cancel()

    def receive(self, data: bytes) -> None:
        if data != REQUEST:
            assert self.on_request != self.identify, "Written to an unknown device"
        super().receive(data)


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
    ):
        yield
    # No connection was made by Bluetooth.
    assert all(call.args[0] is None for call in simulation.connect.call_args_list)
    dac.stop()
