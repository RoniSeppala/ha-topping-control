"""Set up a simulated DX5 II over USB, and add or remove its second connection."""

import asyncio
import errno
import hashlib
import hmac
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiousbwatcher import impl
from bleak.exc import BleakError
from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.usb import USBDiscovery
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry, issue_registry
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry  # type: ignore[import-untyped]
from pytest_homeassistant.typing import (  # type: ignore[import-untyped]
    ClientSessionGenerator,
)

from custom_components.topping_control import (
    config_flow,
    peq_preview,
    persistent,
    transport,
    usb_link,
)
from custom_components.topping_control.const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODE,
    CONF_CONTROL_ENABLED,
    CONF_MONITORING_ENABLED,
    CONF_USB,
    CONNECTION_AUTO,
    CONNECTION_FRESH,
    CONNECTION_PERSISTENT,
    DOMAIN,
)
from custom_components.topping_control.control import LIMIT_KEYS
from custom_components.topping_control.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.topping_control.issues import (
    async_note_adapter,
    async_note_usb_access,
)
from custom_components.topping_control.transport import BLUETOOTH, USB

from .conftest import (
    ADDRESS,
    SECOND,
    UNSOLICITED,
    SimulatedGatt,
    Simulation,
    advertise,
    create_entry,
    entity_ids,
    reached,
    status_frame,
    wait_until,
)
from .test_peq_edit import EditDevice, attributes, set_filter
from .test_usb_gaps import Loser, lose_once
from .test_usb_gaps import lose as lose
from .usb_dac import (
    GET_PROFILES,
    OTHER_SERIAL,
    REQUEST,
    SERIAL,
    UsbDac,
    UsbPorts,
    write_frame,
)

LIMITS = dict.fromkeys(LIMIT_KEYS, 80)
# Invented, like the serial numbers.
UNKNOWN = "cd" * 32
FLOW = "custom_components.topping_control"


@pytest.fixture
def dac(usb_ports: UsbPorts, simulation: Simulation) -> UsbDac:
    """One DAC whose status is the same over both connections."""
    dac = usb_ports.add()
    same_status(simulation, dac)
    return dac


def same_status(simulation: Simulation, dac: UsbDac, **other: int) -> None:
    """Answer over Bluetooth with the settings of the DAC on USB, except these."""

    def configure(gatt: SimulatedGatt) -> None:
        gatt.persistent = True
        gatt.pre_request = UNSOLICITED

        async def transmit(*args: Any, **kwargs: Any) -> None:
            gatt.emit_status(status_frame(**{**dac.settings, **other}))

        gatt.client.write_gatt_char.side_effect = transmit

    simulation.configure = configure


async def fingerprint(hass: HomeAssistant, serial: bytes = SERIAL) -> str:
    """Calculate it independently of the code under test."""
    key = await usb_link.async_fingerprint_key(hass)
    return hmac.new(key, serial, hashlib.sha256).hexdigest()


async def start(
    hass: HomeAssistant, choice: str, step: str | None = None
) -> ConfigFlowResult:
    """Choose a connection in the menu, and expect the step with this name."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": choice}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == (step or choice)
    assert not result["errors"]
    return result


async def start_usb(hass: HomeAssistant) -> ConfigFlowResult:
    return await start(hass, "usb_device")


async def reconfigure(
    hass: HomeAssistant, entry: ConfigEntry, step: str
) -> ConfigFlowResult:
    result: ConfigFlowResult = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    return result


async def submit(
    hass: HomeAssistant, result: ConfigFlowResult, **values: str
) -> ConfigFlowResult:
    result = await hass.config_entries.flow.async_configure(result["flow_id"], values)
    await hass.async_block_till_done()
    return result


def refused(hass: HomeAssistant, result: ConfigFlowResult, error: str) -> None:
    """The form is shown again with a reason that has a text."""
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def usb_entry(
    hass: HomeAssistant, *, address: str | None = None, **options: object
) -> ConfigEntry:
    """Create an entry that was set up over USB."""
    key = await fingerprint(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TOPPING DX5 II",
        unique_id=f"usb:{key}",
        data={CONF_USB: key, **({CONF_ADDRESS: address} if address else {})},
        options={CONF_CONNECTION_MODE: CONNECTION_PERSISTENT, **LIMITS, **options},
    )
    entry.add_to_hass(hass)
    result: ConfigEntry = entry
    return result


async def linked_entry(hass: HomeAssistant, **options: object) -> ConfigEntry:
    """Create an entry that was set up over Bluetooth, and has USB as well."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="TOPPING DX5 II",
        unique_id=ADDRESS,
        data={CONF_ADDRESS: ADDRESS, CONF_USB: await fingerprint(hass)},
        options={
            CONF_CONNECTION_MODE: CONNECTION_PERSISTENT,
            CONF_CONNECTION: CONNECTION_AUTO,
            **LIMITS,
            **options,
        },
    )
    entry.add_to_hass(hass)
    result: ConfigEntry = entry
    return result


def shown_connection(hass: HomeAssistant, entry: ConfigEntry) -> str:
    state = hass.states.get(entity_ids(hass, entry)["connection"])
    assert state is not None
    return state.state


# This computer


async def test_usb_events_of_this_computer_do_not_reach_the_tests(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Home Assistant would start a timer, which can outlast a test."""
    bus = tmp_path / "bus"
    bus.mkdir()
    with (
        patch.object(impl, "_PATH", str(bus)),
        patch.object(USBDiscovery, "async_delayed_add_remove_scan") as changed,
    ):
        assert await async_setup_component(hass, "usb", {})
        # More than one, because the watcher needs a moment to begin.
        for number in range(20):
            (bus / f"{number:03}").touch()
            await asyncio.sleep(0.01)
    changed.assert_not_called()


# A new entry


async def test_new_entry_over_usb(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    result = await start_usb(hass)
    assert not dac.opened
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    key = await fingerprint(hass)
    assert entry.unique_id == f"usb:{key}"
    assert entry.data == {CONF_USB: key}
    # The same quiet limits as over Bluetooth, and no control.
    assert entry.options == {
        CONF_CONNECTION_MODE: CONNECTION_PERSISTENT,
        **dict.fromkeys(LIMIT_KEYS, 100),
    }
    assert entry.state is ConfigEntryState.LOADED
    assert shown_connection(hass, entry) == USB
    assert not dac.changes
    simulation.connect.assert_not_called()

    result = await submit(hass, await start_usb(hass))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_usb_needs_no_bluetooth(hass: HomeAssistant, usb_ports: UsbPorts) -> None:
    """A computer without a Bluetooth adapter can use USB."""
    usb_ports.add()
    with patch.object(bluetooth, "async_scanner_count", return_value=0):
        result = await submit(hass, await start_usb(hass))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_new_entry_is_refused_if_usb_was_added_to_another(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    await linked_entry(hass)
    result = await submit(hass, await start_usb(hass))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def discover(hass: HomeAssistant) -> ConfigFlowResult:
    """Return the dialog of the discovered DAC."""
    advertise(hass, name="TOPPING DX5 II")
    await wait_until(lambda: hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]
    result: ConfigFlowResult = await hass.config_entries.flow.async_configure(
        flow["flow_id"]
    )
    return result


@pytest.mark.parametrize("moment", ["before", "open", "validating"])
async def test_a_discovery_warns_of_a_second_entry_for_one_dac(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, moment: str
) -> None:
    """Nobody can tell whether it is the DAC on USB, so the user has to confirm it."""
    if moment == "before":
        await usb_entry(hass)
        result = await discover(hass)
    elif moment == "open":
        result = await discover(hass)
        assert result["step_id"] == "bluetooth_confirm"
        await usb_entry(hass)
        # This was confirmed without the warning.
        result = await submit(hass, result)
        simulation.connect.assert_not_called()
    else:
        result = await discover(hass)
        entered, go_on = asyncio.Event(), asyncio.Event()

        async def validate(*_: Any) -> None:
            entered.set()
            await go_on.wait()

        flow = config_flow.ToppingControlConfigFlow
        with patch.object(flow, "_validate", validate):
            task = asyncio.create_task(
                hass.config_entries.flow.async_configure(result["flow_id"], {})
            )
            await reached(entered)
        await usb_entry(hass)
        go_on.set()
        result = await task
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm_usb"
    assert result["description_placeholders"] == {"address": ADDRESS}
    assert not result["errors"]
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    # It is another DAC, or the user wants two entries.
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == {CONF_ADDRESS: ADDRESS}
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_discovery_needs_no_warning_if_the_address_is_known(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    await usb_entry(hass, address=SECOND)
    result = await discover(hass)
    assert result["step_id"] == "bluetooth_confirm"


@pytest.mark.parametrize("moment", ["before", "open", "validating"])
@pytest.mark.parametrize("new", [BLUETOOTH, USB])
async def test_the_setup_warns_of_a_second_entry_for_one_dac(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, new: str, moment: str
) -> None:
    """The DAC that is set up over the other connection can be the same one."""
    advertise(hass)
    if new == USB:
        step, warned, values = "usb_device", "usb_device_bluetooth", {}
        check = patch.object(config_flow, "async_identify")
        answer: object = (await fingerprint(hass), None)
        data = {CONF_USB: await fingerprint(hass)}
    else:
        step, warned = "bluetooth_device", "bluetooth_device_usb"
        values = data = {CONF_ADDRESS: ADDRESS}
        check = patch.object(config_flow.ToppingControlConfigFlow, "_validate")
        answer = None

    async def other_entry() -> None:
        if new == USB:
            create_entry(hass, SECOND)
        else:
            await usb_entry(hass)

    if moment == "before":
        await other_entry()
        result = await start(hass, step, warned)
    elif moment == "open":
        result = await start(hass, step)
        await other_entry()
        # This was confirmed without the warning.
        result = await submit(hass, result, **values)
    else:
        result = await start(hass, step)
        entered, go_on = asyncio.Event(), asyncio.Event()

        async def validate(*_: Any) -> object:
            entered.set()
            await go_on.wait()
            return answer

        with check as checked:
            checked.side_effect = validate
            task = asyncio.create_task(
                hass.config_entries.flow.async_configure(result["flow_id"], values)
            )
            await reached(entered)
            await other_entry()
            go_on.set()
            result = await task
        # An open dialog must not block another one for the same device.
        flow = hass.config_entries.flow.async_get(result["flow_id"])
        assert flow["context"].get("unique_id") is None
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == warned
    assert not result["errors"]
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert not dac.opened
    simulation.connect.assert_not_called()

    # A failed attempt keeps the warning.
    dac.open_error = errno.EACCES
    simulation.connect.side_effect = BleakError("synthetic")
    result = await submit(hass, result, **values)
    refused(hass, result, "usb_no_access" if new == USB else "cannot_connect")
    assert result["step_id"] == warned

    # It is another DAC, or the user wants two entries.
    dac.open_error = None
    simulation.connect.side_effect = simulation.establish
    result = await submit(hass, result, **values)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data == data
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("other", "warned"), [("complete", True), ("disabled", True), ("ignored", False)]
)
@pytest.mark.parametrize("new", [BLUETOOTH, USB])
async def test_which_entries_cause_the_warning(
    hass: HomeAssistant, simulation: Simulation, new: str, other: str, warned: bool
) -> None:
    """One entry without the new connection is enough, if it can be used again."""
    advertise(hass)
    if other == "complete":
        await linked_entry(hass)
    if other == "ignored":
        entry = MockConfigEntry(domain=DOMAIN, source=config_entries.SOURCE_IGNORE)
    else:
        data = {CONF_ADDRESS: SECOND} if new == USB else {CONF_USB: UNKNOWN}
        disabled = config_entries.ConfigEntryDisabler.USER
        entry = MockConfigEntry(
            domain=DOMAIN,
            data=data,
            disabled_by=disabled if other == "disabled" else None,
        )
    entry.add_to_hass(hass)
    if new == USB:
        await start(hass, "usb_device", "usb_device_bluetooth" if warned else None)
    else:
        await start(
            hass, "bluetooth_device", "bluetooth_device_usb" if warned else None
        )


async def test_the_setup_needs_no_warning_if_both_connections_are_known(
    hass: HomeAssistant, usb_ports: UsbPorts, simulation: Simulation
) -> None:
    """The DAC of such an entry is recognised over both, so this is another one."""
    await linked_entry(hass)
    usb_ports.add(OTHER_SERIAL)
    result = await submit(hass, await start(hass, "usb_device"))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert await hass.config_entries.async_unload(result["result"].entry_id)

    for entry in hass.config_entries.async_entries(DOMAIN):
        if CONF_ADDRESS not in entry.data:
            await hass.config_entries.async_remove(entry.entry_id)
    advertise(hass)
    advertise(hass, SECOND)
    await start(hass, "bluetooth_device")


async def test_setup_problems_can_be_solved_in_the_same_dialog(
    hass: HomeAssistant, usb_ports: UsbPorts, simulation: Simulation, dac: UsbDac
) -> None:
    result = await start_usb(hass)
    dac.unplug()
    refused(hass, result := await submit(hass, result), "usb_not_found")

    usb_ports.plug(dac)
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    refused(hass, result := await submit(hass, result), "usb_several")
    assert not dac.opened and not second.opened

    second.unplug()
    dac.open_error = errno.EACCES
    refused(hass, result := await submit(hass, result), "usb_no_access")

    dac.open_error = None
    dac.reported_name = b"DX5 III"
    refused(hass, result := await submit(hass, result), "usb_failed")
    assert not hass.config_entries.async_entries(DOMAIN)

    dac.reported_name = b"DX5 II"
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_closing_the_dialog_ends_the_attempt(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    entered = asyncio.Event()
    dac.on_request = entered.set
    result = await start_usb(hass)
    task = asyncio.create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {})
    )
    await reached(entered)
    refused(
        hass,
        await hass.config_entries.flow.async_configure(result["flow_id"], {}),
        "validation_in_progress",
    )
    hass.config_entries.flow.async_abort(result["flow_id"])
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()
    assert dac.opened == 1 and not dac.programs


# Add the other connection


@pytest.mark.parametrize("state", ["persistent", "fresh", "paused", "not loaded"])
async def test_add_usb(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, state: str
) -> None:
    advertise(hass)
    mode = CONNECTION_FRESH if state == "fresh" else CONNECTION_PERSISTENT
    before: dict[str, object] = {
        CONF_CONNECTION_MODE: mode,
        CONF_CONTROL_ENABLED: True,
        CONF_MONITORING_ENABLED: state != "paused",
        **LIMITS,
    }
    entry = create_entry(hass, options=before)
    if state != "not loaded":
        assert await hass.config_entries.async_setup(entry.entry_id)
        ids = entity_ids(hass, entry)
    # The source can change between the two reads.
    dac.settings["sampling"] += 1
    result = await submit(hass, await reconfigure(hass, entry, "add_usb"))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "usb_added"
    assert entry.unique_id == ADDRESS
    assert entry.data == {CONF_ADDRESS: ADDRESS, CONF_USB: await fingerprint(hass)}
    assert entry.options == {**before, CONF_CONNECTION: CONNECTION_AUTO}
    if state != "not loaded":
        assert entity_ids(hass, entry) == ids
    if state == "persistent":
        assert shown_connection(hass, entry) == USB
    if state == "fresh":
        assert shown_connection(hass, entry) == BLUETOOTH
    # Reading is enough to compare.
    assert not dac.changes
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
    for gatt in simulation.clients:
        gatt.assert_released()


async def test_add_bluetooth(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    entry = await usb_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    ids = entity_ids(hass, entry)
    unique_id = entry.unique_id
    # Its discovery offers it as a new device, which must end.
    advertise(hass, name="TOPPING DX5 II")
    await wait_until(lambda: hass.config_entries.flow.async_progress_by_handler(DOMAIN))
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1
    result = await reconfigure(hass, entry, "add_bluetooth")
    result = await submit(hass, result, **{CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "bluetooth_added"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert entry.unique_id == unique_id
    assert entry.data == {CONF_USB: await fingerprint(hass), CONF_ADDRESS: ADDRESS}
    assert entry.options[CONF_CONNECTION] == CONNECTION_AUTO
    assert entity_ids(hass, entry) == ids
    assert shown_connection(hass, entry) == USB
    assert not dac.changes

    # The address now belongs to this entry, so nothing offers it again.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_BLUETOOTH},
        data=next(
            info
            for info in bluetooth.async_discovered_service_info(hass, connectable=True)
            if info.address == ADDRESS
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_add_bluetooth_to_a_device_that_does_not_answer(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    entry = await usb_entry(hass)
    data = dict(entry.data)
    advertise(hass)
    simulation.connect.side_effect = BleakError("synthetic")
    result = await reconfigure(hass, entry, "add_bluetooth")
    result = await submit(hass, result, **{CONF_ADDRESS: ADDRESS})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data == data
    simulation.connect.side_effect = simulation.establish
    result = await submit(hass, result, **{CONF_ADDRESS: ADDRESS})
    assert result["reason"] == "bluetooth_added"
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("first", [BLUETOOTH, USB])
async def test_different_settings_are_refused(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, first: str
) -> None:
    """Every field that both connections report must match, except the source's."""
    advertise(hass)
    if first == BLUETOOTH:
        entry = create_entry(hass, options={**LIMITS})
        result = await reconfigure(hass, entry, "add_usb")
        values = {}
    else:
        entry = await usb_entry(hass)
        result = await reconfigure(hass, entry, "add_bluetooth")
        values = {CONF_ADDRESS: ADDRESS}
    data, options = dict(entry.data), dict(entry.options)
    for field in dac.settings.keys() - {"sampling"}:
        same_status(simulation, dac, **{field: dac.settings[field] ^ 1})
        with patch.object(config_flow, "_LOGGER"):
            result = await submit(hass, result, **values)
        errors = result["errors"]
        # Some values are refused before they are compared, which is as good.
        assert errors in (
            {"base": "settings_differ"},
            {"base": "invalid_response"},
        ), field
        if field in ("volume", "is_mute", "input_type", "xmos_version"):
            assert errors == {"base": "settings_differ"}
    assert (dict(entry.data), dict(entry.options)) == (data, options)
    same_status(simulation, dac)
    result = await submit(hass, result, **values)
    assert result["type"] is FlowResultType.ABORT
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("first", [BLUETOOTH, USB])
async def test_a_running_entry_compares_its_present_settings(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, first: str
) -> None:
    """Neither its last status nor that of the new connection may be compared twice."""
    advertise(hass)
    if first == BLUETOOTH:
        entry = create_entry(
            hass, options={CONF_CONNECTION_MODE: CONNECTION_PERSISTENT, **LIMITS}
        )
        step, values = "add_usb", {}
    else:
        entry = await usb_entry(hass)
        step, values = "add_bluetooth", {CONF_ADDRESS: ADDRESS}
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await reconfigure(hass, entry, step)
    # The DAC of the entry changes without an event, and the other one does not. So the
    # last status of the entry would still be equal to that of the other one.
    volume = dac.settings["volume"]
    if first == BLUETOOTH:
        gatt = simulation.clients[0]
        frame = status_frame(**{**dac.settings, "volume": volume + 2})

        async def transmit(*args: Any, **kwargs: Any) -> None:
            gatt.emit_status(frame)

        gatt.client.write_gatt_char.side_effect = transmit
    else:
        same_status(simulation, dac, volume=volume)
        dac.settings["volume"] = volume + 2
    result = await submit(hass, result, **values)
    refused(hass, result, "settings_differ")
    assert CONF_CONNECTION not in entry.options
    hass.config_entries.flow.async_abort(result["flow_id"])
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("mode", [CONNECTION_FRESH, CONNECTION_PERSISTENT])
async def test_an_entry_that_stops_during_the_comparison(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, mode: str, deleted: bool
) -> None:
    advertise(hass)
    entry = create_entry(hass, options={CONF_CONNECTION_MODE: mode, **LIMITS})
    assert await hass.config_entries.async_setup(entry.entry_id)
    entered = asyncio.Event()

    async def silent(*args: Any, **kwargs: Any) -> None:
        entered.set()

    def configure(gatt: SimulatedGatt) -> None:
        gatt.persistent = True
        gatt.pre_request = b""
        gatt.client.write_gatt_char.side_effect = silent

    simulation.configure = configure
    simulation.clients[0].client.write_gatt_char.side_effect = silent
    result = await reconfigure(hass, entry, "add_usb")
    task = asyncio.create_task(
        hass.config_entries.flow.async_configure(result["flow_id"], {})
    )
    await reached(entered)
    if deleted:
        await hass.config_entries.async_remove(entry.entry_id)
    else:
        assert await hass.config_entries.async_unload(entry.entry_id)
    # Not after the full waiting time.
    async with asyncio.timeout(5):
        result = await task
    if deleted:
        if result["type"] is FlowResultType.FORM:
            # The comparison ended while the entry was only unloaded.
            refused(hass, result, "cannot_connect")
            await hass.async_block_till_done()
            result = await submit(hass, result)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "entry_removed"
        return
    refused(hass, result, "cannot_connect")
    assert CONF_USB not in entry.data
    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_closing_the_dialog_while_usb_is_searched(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = await usb_entry(hass)
    entered = asyncio.Event()

    async def search(_: HomeAssistant) -> list[Any]:
        entered.set()
        await asyncio.Future[None]()
        return []

    result = await reconfigure(hass, entry, "add_bluetooth")
    flow, values = result["flow_id"], {CONF_ADDRESS: ADDRESS}
    with patch.object(config_flow, "async_devices", search):
        task = asyncio.create_task(
            hass.config_entries.flow.async_configure(flow, values)
        )
        await reached(entered)
        async with asyncio.timeout(5):
            again = await hass.config_entries.flow.async_configure(flow, values)
        refused(hass, again, "validation_in_progress")
        hass.config_entries.flow.async_abort(flow)
        with pytest.raises(asyncio.CancelledError):
            await task
    simulation.connect.assert_not_called()
    assert CONF_ADDRESS not in entry.data


async def pending_comparison(
    hass: HomeAssistant, entry: ConfigEntry, step: str, **values: str
) -> tuple[asyncio.Task[ConfigFlowResult], asyncio.Event]:
    """Submit a dialog whose comparison ends only when the test says so."""
    entered, go_on = asyncio.Event(), asyncio.Event()

    async def compare(*_: Any) -> None:
        entered.set()
        await go_on.wait()

    result = await reconfigure(hass, entry, step)
    with patch.object(config_flow.ToppingControlConfigFlow, "_compare", compare):
        task = asyncio.create_task(
            hass.config_entries.flow.async_configure(result["flow_id"], values)
        )
        await reached(entered)
    return task, go_on


@pytest.mark.parametrize("first", [BLUETOOTH, USB])
async def test_an_entry_that_is_deleted_during_the_comparison(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, first: str
) -> None:
    advertise(hass)
    if first == BLUETOOTH:
        entry = create_entry(hass, options={**LIMITS})
        task, go_on = await pending_comparison(hass, entry, "add_usb")
    else:
        entry = await usb_entry(hass)
        task, go_on = await pending_comparison(
            hass, entry, "add_bluetooth", **{CONF_ADDRESS: ADDRESS}
        )
    await hass.config_entries.async_remove(entry.entry_id)
    go_on.set()
    result = await task
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize("step", ["add_usb", "remove_usb", "remove_bluetooth"])
async def test_an_entry_that_is_deleted_while_the_dialog_is_open(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, step: str
) -> None:
    if step == "add_usb":
        entry = create_entry(hass, options={**LIMITS})
    elif step == "remove_usb":
        entry = await linked_entry(hass)
    else:
        entry = await usb_entry(hass, address=ADDRESS)
    result = await reconfigure(hass, entry, step)
    await hass.config_entries.async_remove(entry.entry_id)
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entry_removed"
    assert not dac.opened


@pytest.mark.parametrize("moment", ["before", "during"])
async def test_a_second_dialog_does_not_replace_the_added_usb(
    hass: HomeAssistant,
    usb_ports: UsbPorts,
    simulation: Simulation,
    dac: UsbDac,
    moment: str,
) -> None:
    advertise(hass)
    entry = create_entry(hass, options={**LIMITS})
    await changed_by_a_second_dialog(hass, entry, "add_usb", moment, {}, {})
    assert entry.data == {CONF_ADDRESS: ADDRESS, CONF_USB: await fingerprint(hass)}
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("moment", ["before", "during"])
async def test_a_second_dialog_does_not_replace_the_added_bluetooth(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, moment: str
) -> None:
    advertise(hass)
    advertise(hass, SECOND)
    entry = await usb_entry(hass)
    await changed_by_a_second_dialog(
        hass,
        entry,
        "add_bluetooth",
        moment,
        {CONF_ADDRESS: ADDRESS},
        {CONF_ADDRESS: SECOND},
    )
    assert entry.data[CONF_ADDRESS] == ADDRESS
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)


async def changed_by_a_second_dialog(
    hass: HomeAssistant,
    entry: ConfigEntry,
    step: str,
    moment: str,
    first: dict[str, str],
    second: dict[str, str],
) -> None:
    """Submit the first dialog before or while the second one is being compared."""
    earlier = await reconfigure(hass, entry, step)
    if moment == "before":
        later = await reconfigure(hass, entry, step)
        done = await submit(hass, earlier, **first)
        data = dict(entry.data)
        result = await submit(hass, later, **second)
    else:
        task, go_on = await pending_comparison(hass, entry, step, **second)
        # Without waiting for everything, because the other dialog is still busy.
        done = await hass.config_entries.flow.async_configure(earlier["flow_id"], first)
        data = dict(entry.data)
        go_on.set()
        result = await task
        await hass.async_block_till_done()
    assert done["type"] is FlowResultType.ABORT
    assert done["reason"] in ("usb_added", "bluetooth_added")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "connection_changed"
    assert entry.data == data


async def test_a_second_dialog_finds_the_connection_already_removed(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    for entry, step, removed in (
        (await linked_entry(hass), "remove_usb", "usb_removed"),
        (
            await usb_entry(hass, address=SECOND),
            "remove_bluetooth",
            "bluetooth_removed",
        ),
    ):
        first = await reconfigure(hass, entry, step)
        second = await reconfigure(hass, entry, step)
        assert (await submit(hass, first))["reason"] == removed
        assert (await submit(hass, second))["reason"] == "connection_changed"
        await hass.config_entries.async_remove(entry.entry_id)


async def test_a_dialog_does_not_remove_what_was_added_later(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    """The user has confirmed the removal of another connection."""
    entry = await usb_entry(hass, address=ADDRESS)
    result = await reconfigure(hass, entry, "remove_bluetooth")
    data = {**entry.data, CONF_ADDRESS: SECOND}
    hass.config_entries.async_update_entry(entry, data=data)
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "connection_changed"
    assert entry.data == data


async def test_a_lost_answer_of_the_running_entry_adds_nothing(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = create_entry(
        hass, options={CONF_CONNECTION_MODE: CONNECTION_PERSISTENT, **LIMITS}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    simulation.connect.side_effect = TimeoutError
    await simulation.clients[0].disconnect()
    with patch.object(config_flow, "STATUS_TIMEOUT", 0.3):
        result = await submit(hass, await reconfigure(hass, entry, "add_usb"))
    refused(hass, result, "cannot_connect")
    assert CONF_USB not in entry.data
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_problems_while_adding_usb(
    hass: HomeAssistant, usb_ports: UsbPorts, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = create_entry(hass, options={**LIMITS})
    result = await reconfigure(hass, entry, "add_usb")
    # The cable is pulled out while the user reads the text.
    dac.unplug()
    refused(hass, result := await submit(hass, result), "usb_not_found")
    usb_ports.plug(dac)
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    refused(hass, result := await submit(hass, result), "usb_several")
    second.unplug()
    dac.open_error = errno.EACCES
    refused(hass, result := await submit(hass, result), "usb_no_access")
    dac.open_error = None
    simulation.connect.side_effect = TimeoutError
    refused(hass, result := await submit(hass, result), "cannot_connect")
    assert entry.data == {CONF_ADDRESS: ADDRESS}
    assert CONF_CONNECTION not in entry.options
    hass.config_entries.flow.async_abort(result["flow_id"])


async def test_problems_while_adding_bluetooth(
    hass: HomeAssistant, usb_ports: UsbPorts, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = await usb_entry(hass)
    result = await reconfigure(hass, entry, "add_bluetooth")
    values = {CONF_ADDRESS: ADDRESS}
    second = usb_ports.add(OTHER_SERIAL, "hidraw1")
    refused(hass, result := await submit(hass, result, **values), "usb_several")
    dac.unplug()
    # Only another DAC is left on USB, although it shows the same settings.
    refused(hass, result := await submit(hass, result, **values), "usb_failed")
    second.unplug()
    refused(hass, result := await submit(hass, result, **values), "usb_not_found")
    usb_ports.plug(dac)
    with patch.object(bluetooth, "async_discovered_service_info", return_value=[]):
        result = await submit(hass, result, **values)
    refused(hass, result, "device_unavailable")
    assert CONF_ADDRESS not in entry.data
    hass.config_entries.flow.async_abort(result["flow_id"])


@pytest.mark.parametrize("first", [BLUETOOTH, USB])
async def test_two_entries_of_one_dac_are_never_combined(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, first: str
) -> None:
    advertise(hass)
    over_usb = await usb_entry(hass)
    over_bluetooth = create_entry(hass, options={**LIMITS})
    if first == BLUETOOTH:
        result = await reconfigure(hass, over_bluetooth, "add_usb")
        result = await submit(hass, result)
        assert result["reason"] == "usb_other_entry"
    else:
        result = await reconfigure(hass, over_usb, "add_bluetooth")
        result = await submit(hass, result, **{CONF_ADDRESS: ADDRESS})
        assert result["reason"] == "bluetooth_other_entry"
    assert result["type"] is FlowResultType.ABORT
    assert over_usb.data == {CONF_USB: await fingerprint(hass)}
    assert over_bluetooth.data == {CONF_ADDRESS: ADDRESS}
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


# Remove it again


@pytest.mark.parametrize("first", [BLUETOOTH, USB])
async def test_remove_the_added_connection(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, first: str
) -> None:
    advertise(hass)
    if first == BLUETOOTH:
        entry = await linked_entry(hass)
        step, reason = "remove_usb", "usb_removed"
        remaining = {CONF_ADDRESS: ADDRESS}
    else:
        entry = await usb_entry(
            hass, address=ADDRESS, **{CONF_CONNECTION: CONNECTION_AUTO}
        )
        step, reason = "remove_bluetooth", "bluetooth_removed"
        remaining = {CONF_USB: await fingerprint(hass)}
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert shown_connection(hass, entry) == USB
    ids, unique_id = entity_ids(hass, entry), entry.unique_id
    # Nothing is removed before the user confirms it.
    result = await reconfigure(hass, entry, step)
    assert CONF_ADDRESS in entry.data and CONF_USB in entry.data
    result = await submit(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data == remaining
    assert entry.options == {CONF_CONNECTION_MODE: CONNECTION_PERSISTENT, **LIMITS}
    assert entry.unique_id == unique_id
    assert entity_ids(hass, entry) == ids
    assert shown_connection(hass, entry) == first
    (device,) = device_registry.async_entries_for_config_entry(
        device_registry.async_get(hass), entry.entry_id
    )
    assert device.connections == (
        {(device_registry.CONNECTION_BLUETOOTH, ADDRESS)}
        if first == BLUETOOTH
        else set()
    )
    assert not dac.changes
    # It can be added again.
    again = "add_usb" if first == BLUETOOTH else "add_bluetooth"
    result = await reconfigure(hass, entry, again)
    hass.config_entries.flow.async_abort(result["flow_id"])
    assert await hass.config_entries.async_unload(entry.entry_id)


# The options


async def options_form(hass: HomeAssistant, entry: ConfigEntry) -> tuple[Any, set[str]]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"]
    assert schema is not None
    return result, {str(key) for key in schema.schema}


async def save_options(
    hass: HomeAssistant, entry: ConfigEntry, **changed: object
) -> Any:
    result, _ = await options_form(hass, entry)
    values = {
        str(key): key.default()
        for key in result["data_schema"].schema
        if type(key).__name__ == "Required"
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**values, "max_volume_hpa_bal": "-40", **changed}
    )
    await hass.async_block_till_done()
    return result


async def test_connection_option(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = await linked_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    for choice, connection in ((BLUETOOTH, BLUETOOTH), (USB, USB), ("auto", USB)):
        result = await save_options(hass, entry, **{CONF_CONNECTION: choice})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[CONF_CONNECTION] == choice
        assert shown_connection(hass, entry) == connection

    fresh = {CONF_CONNECTION_MODE: CONNECTION_FRESH}
    result = await save_options(hass, entry, **{CONF_CONNECTION: USB}, **fresh)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_CONNECTION: "usb_needs_persistent"}
    assert entry.options[CONF_CONNECTION] == CONNECTION_AUTO
    result = await save_options(hass, entry, **fresh)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert shown_connection(hass, entry) == BLUETOOTH
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_of_an_entry_with_one_connection(
    hass: HomeAssistant, dac: UsbDac
) -> None:
    _, over_usb = await options_form(hass, await usb_entry(hass))
    assert not over_usb & {CONF_CONNECTION, CONF_CONNECTION_MODE}
    _, over_bluetooth = await options_form(hass, create_entry(hass, SECOND))
    assert CONF_CONNECTION not in over_bluetooth
    assert CONF_CONNECTION_MODE in over_bluetooth


async def test_a_connection_is_removed_while_the_options_are_open(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = await linked_entry(hass)
    form, _ = await options_form(hass, entry)
    values = {
        str(key): key.default()
        for key in form["data_schema"].schema
        if type(key).__name__ == "Required"
    }
    await submit(hass, await reconfigure(hass, entry, "remove_usb"))
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {**values, CONF_CONNECTION: USB}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_CONNECTION not in entry.options
    if entry.state is not ConfigEntryState.LOADED:
        assert await hass.config_entries.async_setup(entry.entry_id)
    assert shown_connection(hass, entry) == BLUETOOTH
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_bluetooth_is_removed_while_the_options_are_open(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    """USB cannot use fresh connections, so an old form must not store them."""
    advertise(hass)
    entry = await usb_entry(hass, address=ADDRESS)
    form, _ = await options_form(hass, entry)
    values = {
        str(key): key.default()
        for key in form["data_schema"].schema
        if type(key).__name__ == "Required"
    }
    await submit(hass, await reconfigure(hass, entry, "remove_bluetooth"))
    result = await hass.config_entries.options.async_configure(
        form["flow_id"], {**values, CONF_CONNECTION_MODE: CONNECTION_FRESH}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_CONNECTION not in entry.options
    assert entry.options[CONF_CONNECTION_MODE] == CONNECTION_PERSISTENT
    if entry.state is not ConfigEntryState.LOADED:
        assert await hass.config_entries.async_setup(entry.entry_id)
    assert shown_connection(hass, entry) == USB
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_entry_from_v110_does_not_change(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    """USB is never looked for, opened or used until the user adds it."""
    advertise(hass)
    options: dict[str, object] = {CONF_CONNECTION_MODE: CONNECTION_PERSISTENT, **LIMITS}
    entry = create_entry(hass, options=options)
    before = entry.as_dict()
    with patch.object(usb_link, "async_devices") as devices:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        devices.assert_not_called()
    assert shown_connection(hass, entry) == BLUETOOTH
    after = entry.as_dict()
    assert {**after, "modified_at": 0} == {**before, "modified_at": 0}
    assert not dac.opened
    assert await hass.config_entries.async_unload(entry.entry_id)


# Access and privacy


def usb_issue(
    hass: HomeAssistant, entry: ConfigEntry
) -> issue_registry.IssueEntry | None:
    return issue_registry.async_get(hass).async_get_issue(
        DOMAIN, f"usb_no_access_{entry.entry_id}"
    )


@pytest.mark.parametrize("change", ["bluetooth_removed", "entry_removed"])
async def test_the_adapter_message_ends_with_the_last_use_of_bluetooth(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, change: str
) -> None:
    advertise(hass)
    entry = await usb_entry(hass, address=ADDRESS)
    other = create_entry(hass, SECOND)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async_note_adapter(hass, permitted=False)

    def reported() -> bool:
        return (DOMAIN, "adapter_permissions") in issue_registry.async_get(hass).issues

    if change == "entry_removed":
        await submit(hass, await reconfigure(hass, entry, "remove_bluetooth"))
        # The other entry still uses Bluetooth.
        assert reported()
        await hass.config_entries.async_remove(other.entry_id)
    else:
        await hass.config_entries.async_remove(other.entry_id)
        assert reported()
        await submit(hass, await reconfigure(hass, entry, "remove_bluetooth"))
    assert not reported()
    assert await hass.config_entries.async_unload(entry.entry_id)


SOLUTIONS = ["access", "unplugged", "removed", "bluetooth", "fresh", "paused"]


@pytest.mark.parametrize("solution", SOLUTIONS)
async def test_missing_access_is_reported_until_it_is_solved(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, solution: str
) -> None:
    advertise(hass)
    entry = await linked_entry(hass)
    dac.open_error = errno.EACCES
    # Bluetooth works meanwhile, so the message must not depend on a failed setup.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert shown_connection(hass, entry) == BLUETOOTH
    issue = usb_issue(hass, entry)
    assert issue is not None
    assert issue.translation_key == "usb_no_access"
    assert issue.translation_placeholders == {"name": entry.title}

    if solution in ("access", "unplugged"):
        # Without a reload, and without anything that the user does in Home Assistant.
        with (
            patch.object(persistent, "RETURN_AFTER", 0.01),
            patch.object(persistent, "PRESENCE_INTERVAL", 0.01),
        ):
            if solution == "access":
                dac.open_error = None
            else:
                dac.unplug()
            await wait_until(lambda: usb_issue(hass, entry) is None)
            if solution == "access":
                assert shown_connection(hass, entry) == USB
    elif solution == "removed":
        await submit(hass, await reconfigure(hass, entry, "remove_usb"))
    else:
        choices: dict[str, dict[str, object]] = {
            "bluetooth": {CONF_CONNECTION: BLUETOOTH},
            "fresh": {CONF_CONNECTION_MODE: CONNECTION_FRESH},
            "paused": {CONF_MONITORING_ENABLED: False},
        }
        await save_options(hass, entry, **choices[solution])
    await hass.async_block_till_done()
    assert usb_issue(hass, entry) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_missing_bluetooth_does_not_solve_missing_access(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    """The message stays while USB is what lacks access."""
    advertise(hass)
    entry = await linked_entry(hass)
    dac.open_error = errno.EACCES
    assert await hass.config_entries.async_setup(entry.entry_id)
    monitor = entry.runtime_data.monitor
    assert usb_issue(hass, entry) is not None
    with patch.object(persistent, "async_look_at_usb", return_value=[]):
        await monitor._look_for(transport.bluetooth_target(ADDRESS))
        assert usb_issue(hass, entry) is not None
        await monitor._look_for(transport.Target(USB, entry.data[CONF_USB]))
        assert usb_issue(hass, entry) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_failure_over_bluetooth_does_not_solve_missing_access(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac
) -> None:
    advertise(hass)
    entry = await linked_entry(hass)
    dac.open_error = errno.EACCES
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.runtime_data.target.kind == BLUETOOTH
    for stage, reason in (
        ("session", "disconnected"),
        ("response", "no_response"),
        ("write_status", "backend_timeout"),
        ("resolution", "identity_mismatch"),
    ):
        error = transport.CommunicationError("transaction_failed", stage, reason)
        entry.runtime_data.note_failure(error)
        assert usb_issue(hass, entry) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("problem", ["other DAC", "no reply", "invalid reply"])
async def test_a_later_problem_shows_that_access_works(
    hass: HomeAssistant, usb_ports: UsbPorts, dac: UsbDac, problem: str
) -> None:
    """The setup still fails, but the message would now blame the wrong thing."""
    entry = await usb_entry(hass)
    dac.open_error = errno.EACCES
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert usb_issue(hass, entry) is not None
    # Another reason that says nothing about the access.
    dac.open_error = errno.EMFILE
    assert not await hass.config_entries.async_reload(entry.entry_id)
    assert usb_issue(hass, entry) is not None

    dac.open_error = None
    if problem == "other DAC":
        dac.unplug()
        usb_ports.add(OTHER_SERIAL)
    elif problem == "no reply":
        dac.on_request = lambda: None
    else:
        dac.reported_name = b"DX5 III"
    with patch.object(transport, "RESPONSE_TIMEOUT", 0.1):
        assert not await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert usb_issue(hass, entry) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("change", ["bluetooth", "fresh", "paused", "unlinked"])
async def test_a_message_from_the_time_before_the_reload_goes(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, change: str
) -> None:
    """An attempt can still fail between the change of the entry and its reload."""
    advertise(hass)
    entry = await linked_entry(hass)
    async_note_usb_access(hass, entry, permitted=False)
    data, options = dict(entry.data), dict(entry.options)
    if change == "bluetooth":
        options[CONF_CONNECTION] = BLUETOOTH
    elif change == "fresh":
        options[CONF_CONNECTION_MODE] = CONNECTION_FRESH
    elif change == "paused":
        options[CONF_MONITORING_ENABLED] = False
    else:
        del data[CONF_USB], options[CONF_CONNECTION]
    hass.config_entries.async_update_entry(entry, data=data, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert usb_issue(hass, entry) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("origin", [BLUETOOTH, USB])
@pytest.mark.parametrize(
    "state", ["usb", "bluetooth", "no access", "paused", "not loaded"]
)
async def test_the_downloaded_diagnostics_never_identify_the_dac(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    simulation: Simulation,
    dac: UsbDac,
    origin: str,
    state: str,
) -> None:
    """Search the complete file, whatever has the fingerprint in it."""
    advertise(hass)
    options: dict[str, object] = {CONF_CONNECTION: CONNECTION_AUTO}
    if state == "bluetooth":
        options[CONF_CONNECTION] = BLUETOOTH
    if state == "no access":
        dac.open_error = errno.EACCES
    if state == "paused":
        options[CONF_MONITORING_ENABLED] = False
    key = await fingerprint(hass)
    # Users and later versions can put it anywhere, also inside another text.
    options |= {"later": [{f"target {key}": f"usb:{key.upper()}"}]}
    if origin == BLUETOOTH:
        entry = await linked_entry(hass, **options)
    else:
        entry = await usb_entry(hass, address=ADDRESS, **options)
    if state != "not loaded":
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        expected = USB if state in ("usb", "paused") else BLUETOOTH
        assert entry.runtime_data.target.kind == expected
        assert (usb_issue(hass, entry) is not None) == (state == "no access")
        # The registry has it if USB gave the entry its identity.
        devices = device_registry.async_get(hass)
        registered = str(
            device_registry.async_entries_for_config_entry(devices, entry.entry_id)
        )
        assert (key in registered) == (origin == USB)
    else:
        assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "diagnostics", {})
    await hass.async_block_till_done()

    client = await hass_client()
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    assert response.status == 200
    text = (await response.text()).lower()
    data = json.loads(text)["data"]
    assert data["entry"]["data"] == {
        CONF_ADDRESS: "**redacted**",
        CONF_USB: "**redacted**",
    }
    if state != "not loaded":
        assert data["coordinator"]["usb_linked"] is True
    # A part of the fingerprint would identify the DAC as well.
    parts = [key[start : start + 8] for start in range(len(key) - 7)]
    assert not [part for part in parts if part in text]
    for private in (ADDRESS, ADDRESS.replace(":", ""), SERIAL.rstrip(b"\0").decode()):
        assert private.lower() not in text
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_of_an_entry_without_its_fingerprint(
    hass: HomeAssistant,
) -> None:
    """The unique ID still has it, and it can then be in a text without the prefix."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"DAC {UNKNOWN}",
        unique_id=f"usb:{UNKNOWN}",
        data={},
        options={"later": UNKNOWN},
    )
    entry.add_to_hass(hass)
    text = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert UNKNOWN not in text


async def test_identifiers_stay_private(
    hass: HomeAssistant,
    simulation: Simulation,
    dac: UsbDac,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The serial number is nowhere, and its fingerprint only in the entry."""
    caplog.set_level(logging.DEBUG)
    advertise(hass)
    serial = SERIAL.rstrip(b"\0").decode()
    result = await submit(hass, await start_usb(hass))
    entry = result["result"]
    result = await reconfigure(hass, entry, "add_bluetooth")
    result = await submit(hass, result, **{CONF_ADDRESS: ADDRESS})
    assert result["reason"] == "bluetooth_added"
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["coordinator"]["connection"] == USB
    assert diagnostics["coordinator"]["connection_switches"] == 0
    assert diagnostics["coordinator"]["usb_linked"] is True
    # A failure has more to say.
    dac.open_error = errno.EACCES
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert usb_issue(hass, entry) is not None
    later = await async_get_config_entry_diagnostics(hass, entry)

    key = await fingerprint(hass)
    secret = (await usb_link.async_fingerprint_key(hass)).hex()
    public = {
        "diagnostics": json.dumps([diagnostics, later]),
        "log": "\n".join(
            record.getMessage() + (record.exc_text or "")
            for record in caplog.records
            if record.name.startswith(FLOW)
        ),
        "repairs": str(list(issue_registry.async_get(hass).issues.values())),
        "states": str([state.as_dict() for state in hass.states.async_all()]),
    }
    assert public["log"]
    for place, text in public.items():
        for private in (serial, serial.encode().hex(), key, secret, "hidraw"):
            assert private.lower() not in text.lower(), f"{private} in {place}"
    stored = json.dumps(entry.as_dict(), default=str)
    assert key in stored
    for private in (serial, serial.encode().hex(), secret, "hidraw"):
        assert private.lower() not in stored.lower()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (
        transport._TRANSACTIONS not in hass.data
        or not hass.data[transport._TRANSACTIONS]
    )


# The PEQ over both connections


def written(dac: UsbDac) -> list[tuple[int, int]]:
    """Return what was written over USB, without the requests for the profiles."""
    return [change for change in dac.changes if change[0] != GET_PROFILES]


async def test_each_connection_edits_the_profile_that_it_has_read(
    hass: HomeAssistant, dac: UsbDac, simulation: Simulation
) -> None:
    """The names and filters differ here, so that it shows where they come from."""
    device = EditDevice()
    # It has its own record of the mute.
    device.settings |= {
        field: value for field, value in dac.settings.items() if field != "is_mute"
    }
    simulation.configure = device.configure
    advertise(hass)
    entry = await linked_entry(
        hass, **{CONF_CONTROL_ENABLED: True, "max_peq_boost": 24}
    )
    with (
        patch.object(transport, "PEQ_ATTEMPTS", 3),
        patch.multiple(
            persistent, BACKOFF=(0.05, 0.1), PRESENCE_INTERVAL=0.01, RETURN_AFTER=0.05
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        peq = entry.runtime_data.peq
        sensor = entity_ids(hass, entry)["peq_boost"]

        async def shows(kind: str, name: str) -> None:
            await wait_until(
                lambda: (
                    shown_connection(hass, entry) == kind
                    and peq.shown is not None
                    and not peq.stale
                )
            )
            await hass.async_block_till_done()
            assert attributes(hass, sensor)["names"]["EQ1"] == name

        await shows("usb", "Invented")
        await set_filter(hass, sensor, filter=1, channel="left", gain=1)
        assert [register for register, _ in written(dac)][-1] == 0x9105
        assert not device.edits
        count = len(written(dac))

        dac.unplug()
        await shows("bluetooth", device.names[0])
        assert attributes(hass, sensor)["channels"] == "together"
        await set_filter(hass, sensor, filter=1, channel="left", gain=-2)
        # Over Bluetooth, the channel is selected first.
        assert [command for command, _ in device.edits] == [342, 326]
        assert len(written(dac)) == count

        dac.ports.plug(dac)
        await shows("usb", "Invented")
        assert attributes(hass, sensor)["left"]["filters"][0]["gain"] == 1
        await set_filter(hass, sensor, filter=1, channel="right", gain=2)
        assert [register for register, _ in written(dac)][-1] == 0x910A
        assert len(device.edits) == 2
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_preview_that_only_usb_can_end(
    hass: HomeAssistant, dac: UsbDac, simulation: Simulation
) -> None:
    """Its start was interrupted, so nobody knows what is heard without the mute."""
    device = EditDevice()
    dac.settings |= {"output_type": 6, "volume": 151, "is_mute": 0}
    # It has its own record of the mute.
    device.settings |= {
        field: value for field, value in dac.settings.items() if field != "is_mute"
    }
    simulation.configure = device.configure
    advertise(hass)
    entry = await linked_entry(
        hass,
        **{
            CONF_CONTROL_ENABLED: True,
            "max_peq_boost": 24,
            "max_volume_lo_bal": 99,
            "max_volume_lo_se": 99,
        },
    )
    with (
        patch.object(transport, "PEQ_ATTEMPTS", 3),
        patch.multiple(
            persistent, BACKOFF=(0.05, 0.1), PRESENCE_INTERVAL=0.01, RETURN_AFTER=0.05
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        coordinator = entry.runtime_data
        preview, peq = coordinator.preview, coordinator.peq
        await wait_until(lambda: peq.previews and not peq.stale)
        starting = asyncio.create_task(
            preview.async_start(peq_preview.Playing(lambda _: None))
        )
        await wait_until(lambda: dac.previewing)
        dac.unplug()
        with pytest.raises(HomeAssistantError):
            await starting
        await wait_until(
            lambda: (
                shown_connection(hass, entry) == "bluetooth"
                and peq.shown is not None
                and not peq.stale
            )
        )
        sensor = entity_ids(hass, entry)["peq_boost"]
        assert attributes(hass, sensor)["preview"] == "own"
        sent = len(device.edits)
        with pytest.raises(HomeAssistantError) as error:
            await coordinator.async_set_mute(0)
        assert error.value.translation_key == "peq_preview_unfinished"
        with pytest.raises(HomeAssistantError) as error:
            await set_filter(hass, sensor, filter=1, channel="left", gain=-2)
        assert error.value.translation_key == "peq_preview_unfinished"
        assert len(device.edits) == sent
        # Mute is never refused.
        await coordinator.async_set_mute(1)

        dac.ports.plug(dac)
        await wait_until(lambda: not dac.previewing and preview.state == "off")
        assert dac.settings["is_mute"] == 1
        await wait_until(lambda: not peq.stale)
        await coordinator.async_set_mute(0)
        assert dac.settings["is_mute"] == 0
        assert await hass.config_entries.async_unload(entry.entry_id)


# Lost reports


async def test_a_loss_at_the_start_does_not_change_to_bluetooth(
    hass: HomeAssistant, simulation: Simulation, dac: UsbDac, lose: Loser
) -> None:
    lose_once(dac, lose, 35, 1)
    entry = await linked_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await wait_until(lambda: shown_connection(hass, entry) == USB)
    simulation.connect.assert_not_called()
    assert dac.opened == 1 and set(dac.written) <= {
        REQUEST,
        write_frame(GET_PROFILES, 1),
    }
    assert await hass.config_entries.async_unload(entry.entry_id)
