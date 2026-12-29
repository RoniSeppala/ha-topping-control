"""Configuration flow for TOPPING Control."""

import asyncio
import logging
import re
from collections.abc import Coroutine, Mapping
from typing import Any

import probatio
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
    UnknownEntry,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
)

from .const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODE,
    CONF_CONTROL_ENABLED,
    CONF_LOUD_CHANGES,
    CONF_MAX_PEQ_BOOST,
    CONF_MEDIA_BUTTON,
    CONF_MONITORING_ENABLED,
    CONF_POLLING_MODE,
    CONF_USB,
    CONNECTION_AUTO,
    CONNECTION_FRESH,
    CONNECTION_PERSISTENT,
    DEFAULT_CONNECTION_MODE,
    DEFAULT_CONTROL_ENABLED,
    DEFAULT_LOUD_CHANGES,
    DEFAULT_MAX_PEQ_BOOST,
    DEFAULT_MONITORING_ENABLED,
    DEFAULT_POLLING_MODE,
    DOMAIN,
    LOUD_ANY,
    LOUD_LIMITS,
    LOUD_MUTED,
    MEDIA_BUTTON_A,
    MEDIA_BUTTON_B,
    MEDIA_OFF,
    PEQ_BOOST_LIMITS,
    POLLING_INTERVALS,
)
from .control import DEFAULT_VOLUME_LIMIT, LIMIT_KEYS, volume_to_raw
from .peq_edit import maximum_boost
from .protocol import DeviceStatus, ProtocolError
from .transport import (
    BLUETOOTH,
    USB,
    CommunicationError,
    DeviceUnavailable,
    IncompatibleDevice,
    Target,
    async_get_status,
    bluetooth_target,
)
from .usb_link import async_devices, async_identify

_LOGGER = logging.getLogger(__name__)
# Connecting again, and one status.
STATUS_TIMEOUT = 40
# The audio source changes it at any time, so it says nothing about the device.
MAY_DIFFER = frozenset({"sampling"})
USB_ERRORS = ("usb_not_found", "usb_several", "usb_no_access")


def _matches_name(name: str | None) -> bool:
    """Use the experimentally established probe's advertised-name rule."""
    return (
        re.fullmatch(
            r"(TOPPING)?DX5(II|2)", re.sub("[^A-Z0-9]", "", (name or "").upper())
        )
        is not None
    )


def _choice(option: str, values: list[str]) -> SelectSelector:
    """Offer the stored values of an option with translated texts."""
    return SelectSelector(SelectSelectorConfig(options=values, translation_key=option))


def created_over_usb(entry: ConfigEntry) -> bool:
    """Whether USB gives the entry its identity, so that it cannot be removed."""
    return (entry.unique_id or "").startswith(f"{USB}:")


def _different_fields(first: DeviceStatus, second: DeviceStatus) -> list[str]:
    """Name the settings which both connections report, but not with the same value."""
    return sorted(
        field
        for field in (first.raw.keys() & second.raw.keys()) - MAY_DIFFER
        if first.raw[field] != second.raw[field]
    )


def _usb_error(error: CommunicationError) -> str:
    """Return the key of the text for a failure over USB."""
    return error.reason if error.reason in USB_ERRORS else "usb_failed"


def _bluetooth_error(error: CommunicationError) -> str:
    """Return the key of the text for a failure over Bluetooth."""
    if error.cleanup_failed:
        return "cleanup_failed"
    if isinstance(error, DeviceUnavailable):
        return "device_unavailable"
    if isinstance(error, IncompatibleDevice):
        return "incompatible_device"
    if error.stage != "response":
        return "cannot_connect"
    if error.reason == "unsupported_sequence":
        return "unsupported_fragmentation"
    if error.reason in (
        "no_response",
        "no_matching_response",
        "incomplete_header",
        "incomplete_body",
        "incomplete_fragments",
    ):
        return "response_timeout"
    if error.reason in (
        "disconnected",
        "backend_failure",
        "backend_cancelled",
        "backend_timeout",
    ):
        return "cannot_connect"
    return "invalid_response"


class ToppingControlConfigFlow(ConfigFlow, domain=DOMAIN):
    """Allow explicit selection of a connectable DX5 II candidate."""

    def __init__(self) -> None:
        self._candidates: dict[str, str] = {}
        self._validation: asyncio.Task[Any] | None = None
        self._discovered_address: str | None = None
        # The connections of an entry when its dialog was opened.
        self._linked: Mapping[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the monitoring options flow."""
        return ToppingOptionsFlow()

    @callback
    def async_remove(self) -> None:
        """Cancel an active validation when Home Assistant removes the flow."""
        if self._validation is not None:
            self._validation.cancel()

    def _show_selection(self, step: str, errors: dict[str, str]) -> ConfigFlowResult:
        return self.async_show_form(
            step_id=step,
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ADDRESS): probatio.In(self._candidates)}
            ),
            errors=errors,
        )

    def _connectable_candidates(self) -> dict[str, str]:
        return {
            info.address.upper(): f"DX5 II ({info.address.upper()})"
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=True
            )
            if info.connectable
            and (_matches_name(info.name) or _matches_name(info.device.name))
        }

    def _is_connectable(self, address: str) -> bool:
        """Check a device that was already recognised, whatever its name is now.

        Just after power-on the DX5 II advertises as QCC5125. Home Assistant 2026.12
        then keeps that name, because it keeps the longer of two names.
        """
        return any(
            info.connectable and info.address.upper() == address
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=True
            )
        )

    def _refuse_known(self, key: str, value: str, reason: str) -> None:
        """Stop if another entry already uses this connection.

        The unique ID is not enough, because it names only the first connection.
        """
        own = self.context.get("entry_id")
        for entry in self._async_current_entries(include_ignore=False):
            known = entry.data.get(key)
            if (
                entry.entry_id != own
                and isinstance(known, str)
                and known.casefold() == value.casefold()
            ):
                raise AbortFlow(reason)

    async def _track[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Run everything that follows a confirmation, so that a closed flow ends it."""
        _LOGGER.debug("Confirmed device: starting validation")
        self._validation = self.hass.async_create_task(
            work, "TOPPING Control device validation"
        )
        try:
            result: T = await self._validation
        except asyncio.CancelledError:
            _LOGGER.debug("Configuration validation cancelled")
            raise
        finally:
            self._validation = None
        return result

    async def _attempt[T](
        self, work: Coroutine[Any, Any, T], kind: str = BLUETOOTH
    ) -> T | str:
        """Read from a confirmed device, and translate a failure to its key."""
        try:
            result = await work
        except CommunicationError as error:
            reason = _usb_error(error) if kind == USB else _bluetooth_error(error)
            _LOGGER.debug("Configuration validation failed: %s (%s)", reason, error)
            return reason
        _LOGGER.debug("Configuration validation succeeded")
        return result

    async def _validate(self, address: str) -> DeviceStatus | str:
        """Read the status of only the confirmed address."""
        return await self._attempt(
            async_get_status(self.hass, bluetooth_target(address), purpose="validation")
        )

    async def _read_entry(self, entry: ConfigEntry, target: Target) -> DeviceStatus:
        """Read a status over the connection that an entry already has.

        A running entry owns the only connection, so it reads the status itself.
        """
        if (
            entry.state is not ConfigEntryState.LOADED
            or not entry.runtime_data.manual_available
        ):
            return await async_get_status(self.hass, target, purpose="validation")
        coordinator = entry.runtime_data
        earlier = coordinator.last_success
        try:
            async with asyncio.timeout(STATUS_TIMEOUT):
                if not coordinator.persistent:
                    await coordinator.async_request_refresh()
                while coordinator.last_success == earlier:
                    if not coordinator.manual_available:
                        # The entry was reloaded, paused or removed meanwhile.
                        raise TimeoutError
                    # Again each time, because a lost connection forgets the request.
                    if coordinator.persistent:
                        coordinator.monitor.request_refresh()
                    elif not coordinator.last_update_success:
                        raise TimeoutError
                    await asyncio.sleep(0.1)
        except TimeoutError, HomeAssistantError:
            raise CommunicationError("status_deadline", "session", "deadline") from None
        status: DeviceStatus = coordinator.data
        return status

    async def _compare(
        self, entry: ConfigEntry, target: Target, new: DeviceStatus
    ) -> str | None:
        """Check that the present connection shows the same settings as the new one."""
        present = await self._attempt(self._read_entry(entry, target), target.kind)
        if isinstance(present, str):
            return present
        if different := _different_fields(new, present):
            _LOGGER.debug("The connections differ in %s", ", ".join(different))
            return "settings_differ"
        return None

    def _create_entry(self, data: dict[str, str]) -> ConfigFlowResult:
        # New entries start with a visible, editable quiet limit on every
        # output so that enabling control never leaves volume uncapped. The mode is
        # stored, because entries without one were created with the fresh mode.
        return self.async_create_entry(
            title="TOPPING DX5 II",
            data=data,
            options={
                CONF_CONNECTION_MODE: CONNECTION_PERSISTENT,
                **dict.fromkeys(LIMIT_KEYS, DEFAULT_VOLUME_LIMIT),
            },
        )

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Offer a discovered device without connecting or transmitting."""
        if not (
            _matches_name(discovery_info.name)
            or _matches_name(discovery_info.device.name)
        ):
            _LOGGER.debug("Discovery rejected: incompatible advertised model")
            return self.async_abort(reason="incompatible_device")
        address = discovery_info.address.upper()
        if not discovery_info.connectable:
            _LOGGER.debug("Discovery rejected: no connectable path")
            return self.async_abort(reason="no_connectable_path")
        await self.async_set_unique_id(address)
        self._abort_if_unique_id_configured()
        self._refuse_known(CONF_ADDRESS, address, "already_configured")
        _LOGGER.debug("Discovery accepted: awaiting confirmation")
        self._discovered_address = address
        self.context["title_placeholders"] = {"name": f"DX5 II ({address})"}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the displayed address before making any connection."""
        return await self._confirm_discovery(user_input, warned=False)

    async def async_step_bluetooth_confirm_usb(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm it although it can be the DAC that is already set up over USB."""
        return await self._confirm_discovery(user_input, warned=True)

    def _may_be_known(self, key: str) -> bool:
        """Whether a DAC is set up without this connection, so that it can be the same.

        Nothing that both connections report identifies the DAC.
        """
        return any(
            key not in entry.data
            for entry in self._async_current_entries(include_ignore=False)
        )

    async def _confirm_discovery(
        self, user_input: dict[str, Any] | None, *, warned: bool
    ) -> ConfigFlowResult:
        address = self._discovered_address
        assert address is not None
        errors: dict[str, str] = {}
        if self._validation is not None:
            errors["base"] = "validation_in_progress"
        elif user_input is not None:
            self._abort_if_unique_id_configured()
            self._refuse_known(CONF_ADDRESS, address, "already_configured")
            if self._may_be_known(CONF_ADDRESS) and not warned:
                _LOGGER.debug("A device was set up over USB meanwhile")
            elif not self._is_connectable(address):
                _LOGGER.debug("Confirmed discovery no longer connectable")
                errors["base"] = "device_unavailable"
            elif isinstance(result := await self._track(self._validate(address)), str):
                errors["base"] = result
            else:
                self._refuse_known(CONF_ADDRESS, address, "already_configured")
                if warned or not self._may_be_known(CONF_ADDRESS):
                    return self._create_entry({CONF_ADDRESS: address})
        self._set_confirm_only()
        step = (
            "bluetooth_confirm_usb"
            if self._may_be_known(CONF_ADDRESS)
            else "bluetooth_confirm"
        )
        return self.async_show_form(
            step_id=step,
            description_placeholders={"address": address},
            errors=errors,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user choose the connection of a new device."""
        return self.async_show_menu(
            step_id="user", menu_options=["bluetooth_device", "usb_device"]
        )

    def _find_candidates(self) -> None:
        """Look for devices to select, or stop if there is none."""
        if not bluetooth.async_scanner_count(self.hass, connectable=True):
            _LOGGER.debug("Manual selection: no connectable adapters")
            raise AbortFlow("no_adapters")
        candidates = self._connectable_candidates()
        _LOGGER.debug("Manual selection: connectable candidates=%d", len(candidates))
        if candidates or not self._candidates:
            self._candidates = dict(sorted(candidates.items()))
        if not self._candidates:
            raise AbortFlow("no_devices")

    def _selected_address(self, user_input: dict[str, Any]) -> str | None:
        """Return the selected address if it was offered and is still in range."""
        address = user_input.get(CONF_ADDRESS)
        if (
            not isinstance(address, str)
            or address not in self._candidates
            or not self._is_connectable(address)
        ):
            _LOGGER.debug("Manual selection unavailable or invalid")
            return None
        return address

    async def async_step_bluetooth_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select and validate a device with a read-only status transaction."""
        return await self._set_up_bluetooth(user_input, warned=False)

    async def async_step_bluetooth_device_usb(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select it although it can be the DAC that is already set up over USB."""
        return await self._set_up_bluetooth(user_input, warned=True)

    async def _set_up_bluetooth(
        self, user_input: dict[str, Any] | None, *, warned: bool
    ) -> ConfigFlowResult:
        def step() -> str:
            known = self._may_be_known(CONF_ADDRESS)
            return "bluetooth_device_usb" if known else "bluetooth_device"

        if self._validation is not None:
            return self._show_selection(step(), {"base": "validation_in_progress"})
        errors: dict[str, str] = {}
        if user_input is not None:
            if self._may_be_known(CONF_ADDRESS) and not warned:
                _LOGGER.debug("A device was set up over USB meanwhile")
            elif (address := self._selected_address(user_input)) is None:
                errors["base"] = "device_unavailable"
            else:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                self._refuse_known(CONF_ADDRESS, address, "already_configured")
                result = await self._track(self._validate(address))
                if isinstance(result, str):
                    errors["base"] = result
                else:
                    self._refuse_known(CONF_ADDRESS, address, "already_configured")
                    if warned or not self._may_be_known(CONF_ADDRESS):
                        return self._create_entry({CONF_ADDRESS: address})
                await self.async_set_unique_id(None)
        self._find_candidates()
        return self._show_selection(step(), errors)

    async def async_step_usb_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up the only device on USB, which needs no selection."""
        return await self._set_up_usb(user_input, warned=False)

    async def async_step_usb_device_bluetooth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set it up although it can be the DAC that is set up over Bluetooth."""
        return await self._set_up_usb(user_input, warned=True)

    async def _set_up_usb(
        self, user_input: dict[str, Any] | None, *, warned: bool
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if self._validation is not None:
            errors["base"] = "validation_in_progress"
        elif user_input is not None:
            if self._may_be_known(CONF_USB) and not warned:
                _LOGGER.debug("A device was set up over Bluetooth meanwhile")
            elif isinstance(
                found := await self._track(
                    self._attempt(async_identify(self.hass), USB)
                ),
                str,
            ):
                errors["base"] = found
            else:
                fingerprint, _ = found
                await self.async_set_unique_id(f"{USB}:{fingerprint}")
                self._abort_if_unique_id_configured()
                self._refuse_known(CONF_USB, fingerprint, "already_configured")
                if warned or not self._may_be_known(CONF_USB):
                    return self._create_entry({CONF_USB: fingerprint})
                await self.async_set_unique_id(None)
        step = "usb_device_bluetooth" if self._may_be_known(CONF_USB) else "usb_device"
        return self.async_show_form(step_id=step, errors=errors)

    def _own_entry(self) -> ConfigEntry:
        """Return the entry, which can be deleted while its dialog is open."""
        try:
            return self._get_reconfigure_entry()
        except UnknownEntry:
            raise AbortFlow("entry_removed") from None

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the other connection to an entry, or remove it again."""
        entry = self._own_entry()
        self._linked = dict(entry.data)
        if created_over_usb(entry):
            if CONF_ADDRESS in entry.data:
                return await self.async_step_remove_bluetooth()
            return await self.async_step_add_bluetooth()
        if CONF_USB in entry.data:
            return await self.async_step_remove_usb()
        return await self.async_step_add_usb()

    async def async_step_add_usb(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add USB to an entry with Bluetooth, after the user has confirmed the DAC."""
        entry = self._own_entry()
        errors: dict[str, str] = {}
        if self._validation is not None:
            errors["base"] = "validation_in_progress"
        elif user_input is not None:
            self._require_unchanged(CONF_USB)
            fingerprint, error = await self._track(self._check_usb(entry))
            self._require_unchanged(CONF_USB)
            if error is None:
                self._refuse_known(CONF_USB, fingerprint, "usb_other_entry")
                return self._link(entry, {CONF_USB: fingerprint}, "usb_added")
            errors["base"] = error
        return self.async_show_form(step_id="add_usb", errors=errors)

    async def _check_usb(self, entry: ConfigEntry) -> tuple[str, str | None]:
        """Compare the only device on USB with that of the entry."""
        found = await self._attempt(async_identify(self.hass), USB)
        if isinstance(found, str):
            return "", found
        fingerprint, status = found
        self._refuse_known(CONF_USB, fingerprint, "usb_other_entry")
        present = bluetooth_target(entry.data[CONF_ADDRESS])
        return fingerprint, await self._compare(entry, present, status)

    async def async_step_add_bluetooth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add Bluetooth to an entry with USB, after the user has selected the DAC."""
        entry = self._own_entry()
        step = "add_bluetooth"
        if self._validation is not None:
            return self._show_selection(step, {"base": "validation_in_progress"})
        errors: dict[str, str] = {}
        if user_input is not None:
            self._require_unchanged(CONF_ADDRESS)
            if (address := self._selected_address(user_input)) is None:
                errors["base"] = "device_unavailable"
            else:
                self._refuse_known(CONF_ADDRESS, address, "bluetooth_other_entry")
                error = await self._track(self._check_bluetooth(entry, address))
                self._require_unchanged(CONF_ADDRESS)
                if error is None:
                    self._refuse_known(CONF_ADDRESS, address, "bluetooth_other_entry")
                    self._end_discovery(address)
                    return self._link(entry, {CONF_ADDRESS: address}, "bluetooth_added")
                errors["base"] = error
        self._find_candidates()
        return self._show_selection(step, errors)

    async def _check_bluetooth(self, entry: ConfigEntry, address: str) -> str | None:
        """Compare a selected device with the only one on USB."""
        devices = await async_devices(self.hass)
        if len(devices) != 1:
            return "usb_several" if devices else "usb_not_found"
        status = await self._validate(address)
        if isinstance(status, str):
            return status
        return await self._compare(entry, Target(USB, entry.data[CONF_USB]), status)

    def _end_discovery(self, address: str) -> None:
        """Take back the offer to add the device as a new one."""
        flows = self.hass.config_entries.flow
        for flow in flows.async_progress_by_handler(
            DOMAIN, include_uninitialized=True, match_context={"unique_id": address}
        ):
            flows.async_abort(flow["flow_id"])

    def _require_unchanged(self, key: str) -> None:
        """Stop if the entry has gone, or another dialog has changed this connection."""
        if self._own_entry().data.get(key) != self._linked.get(key):
            raise AbortFlow("connection_changed")

    def _link(
        self, entry: ConfigEntry, data: Mapping[str, str], reason: str
    ) -> ConfigFlowResult:
        """Store the second connection. The identity and all other options stay."""
        return self.async_update_reload_and_abort(
            entry,
            data_updates=data,
            options={**entry.options, CONF_CONNECTION: CONNECTION_AUTO},
            reason=reason,
        )

    def _unlink(
        self,
        entry: ConfigEntry,
        key: str,
        reason: str,
        changed: Mapping[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Forget the second connection, and with it the choice between the two."""
        return self.async_update_reload_and_abort(
            entry,
            data={name: entry.data[name] for name in entry.data if name != key},
            options={
                name: value
                for name, value in entry.options.items()
                if name != CONF_CONNECTION
            }
            | dict(changed or {}),
            reason=reason,
        )

    async def async_step_remove_usb(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove the USB connection that was added to an entry."""
        entry = self._own_entry()
        if user_input is None:
            return self.async_show_form(step_id="remove_usb")
        self._require_unchanged(CONF_USB)
        return self._unlink(entry, CONF_USB, "usb_removed")

    async def async_step_remove_bluetooth(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove the Bluetooth connection that was added to an entry."""
        entry = self._own_entry()
        if user_input is None:
            return self.async_show_form(step_id="remove_bluetooth")
        self._require_unchanged(CONF_ADDRESS)
        registry = device_registry.async_get(self.hass)
        for device in device_registry.async_entries_for_config_entry(
            registry, entry.entry_id
        ):
            # Home Assistant only adds connections to a device by itself.
            registry.async_update_device(device.id, new_connections=set())
        # The other mode exists only for Bluetooth.
        return self._unlink(
            entry,
            CONF_ADDRESS,
            "bluetooth_removed",
            {CONF_CONNECTION_MODE: CONNECTION_PERSISTENT},
        )


class ToppingOptionsFlow(OptionsFlowWithReload):
    """Configure the monitoring schedule and temporary pause."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Apply changed settings through the native entry reload lifecycle."""
        options = self.config_entry.options
        data = self.config_entry.data
        both = CONF_ADDRESS in data and CONF_USB in data
        current = {
            CONF_CONTROL_ENABLED: options.get(
                CONF_CONTROL_ENABLED, DEFAULT_CONTROL_ENABLED
            ),
            CONF_CONNECTION_MODE: options.get(
                CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE
            ),
            CONF_POLLING_MODE: options.get(CONF_POLLING_MODE, DEFAULT_POLLING_MODE),
            CONF_MONITORING_ENABLED: options.get(
                CONF_MONITORING_ENABLED, DEFAULT_MONITORING_ENABLED
            ),
            CONF_LOUD_CHANGES: options.get(CONF_LOUD_CHANGES, DEFAULT_LOUD_CHANGES),
            CONF_MAX_PEQ_BOOST: maximum_boost(options),
            CONF_MEDIA_BUTTON: options.get(CONF_MEDIA_BUTTON, MEDIA_OFF),
        }
        choices: dict[probatio.Marker, Any] = {}
        if both:
            current[CONF_CONNECTION] = options.get(CONF_CONNECTION, BLUETOOTH)
            choices[
                probatio.Required(CONF_CONNECTION, default=current[CONF_CONNECTION])
            ] = _choice(CONF_CONNECTION, [CONNECTION_AUTO, BLUETOOTH, USB])
        if CONF_ADDRESS in data:
            # USB always stays connected, so there is nothing to choose.
            choices[
                probatio.Required(
                    CONF_CONNECTION_MODE, default=current[CONF_CONNECTION_MODE]
                )
            ] = _choice(CONF_CONNECTION_MODE, [CONNECTION_FRESH, CONNECTION_PERSISTENT])
        schema = probatio.Schema(
            {
                probatio.Required(
                    CONF_MONITORING_ENABLED, default=current[CONF_MONITORING_ENABLED]
                ): bool,
                **choices,
                probatio.Required(
                    CONF_POLLING_MODE, default=current[CONF_POLLING_MODE]
                ): _choice(CONF_POLLING_MODE, list(POLLING_INTERVALS)),
                probatio.Required(
                    CONF_CONTROL_ENABLED, default=current[CONF_CONTROL_ENABLED]
                ): bool,
                probatio.Required(
                    CONF_LOUD_CHANGES, default=current[CONF_LOUD_CHANGES]
                ): _choice(CONF_LOUD_CHANGES, [LOUD_MUTED, LOUD_LIMITS, LOUD_ANY]),
                # Suggested rather than default values: the frontend omits a
                # cleared field, which must unset the limit, not restore it.
                **{probatio.Optional(key): str for key in LIMIT_KEYS},
                # Without a default for the same reason: a cleared field allows no boost.
                probatio.Optional(CONF_MAX_PEQ_BOOST): NumberSelector(
                    NumberSelectorConfig(
                        min=PEQ_BOOST_LIMITS[0],
                        max=PEQ_BOOST_LIMITS[1],
                        step=0.5,
                        unit_of_measurement="dB",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                probatio.Required(
                    CONF_MEDIA_BUTTON, default=current[CONF_MEDIA_BUTTON]
                ): _choice(
                    CONF_MEDIA_BUTTON, [MEDIA_OFF, MEDIA_BUTTON_A, MEDIA_BUTTON_B]
                ),
            }
        )
        schema = self.add_suggested_values_to_schema(
            schema,
            {
                CONF_MAX_PEQ_BOOST: current[CONF_MAX_PEQ_BOOST],
                **{
                    key: str(-options[key] / 2)
                    for key in LIMIT_KEYS
                    if type(options.get(key)) is int and 0 <= options[key] <= 198
                },
            },
        )
        if user_input is not None:
            updated = {
                **options,
                CONF_MAX_PEQ_BOOST: DEFAULT_MAX_PEQ_BOOST,
                **user_input,
            }
            if not both:
                # A connection can be removed while this form is open.
                updated.pop(CONF_CONNECTION, None)
                if CONF_ADDRESS not in data:
                    # The other mode exists only for Bluetooth.
                    updated[CONF_CONNECTION_MODE] = CONNECTION_PERSISTENT
            errors: dict[str, str] = {}
            for key in LIMIT_KEYS:
                if user_input.get(key, "").strip() == "":
                    updated.pop(key, None)
                else:
                    try:
                        updated[key] = volume_to_raw(user_input[key])
                    except ProtocolError:
                        errors[key] = "invalid_volume_limit"
            if (
                both
                and updated[CONF_CONNECTION] == USB
                and updated[CONF_CONNECTION_MODE] != CONNECTION_PERSISTENT
            ):
                errors[CONF_CONNECTION] = "usb_needs_persistent"
            if errors:
                return self.async_show_form(
                    step_id="init", data_schema=schema, errors=errors
                )
            if all(updated.get(key) == value for key, value in current.items()) and all(
                updated.get(key) == options.get(key) for key in LIMIT_KEYS
            ):
                return self.async_create_entry(data=dict(options))
            return self.async_create_entry(data=updated)
        return self.async_show_form(step_id="init", data_schema=schema)
