"""Which connections an entry has, and which of them it may use."""

import re
from typing import TYPE_CHECKING

from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .const import (
    CONF_CONNECTION,
    CONF_CONNECTION_MODE,
    CONF_USB,
    CONNECTION_AUTO,
    CONNECTION_PERSISTENT,
    DEFAULT_CONNECTION_MODE,
)
from .errors import ErrorText, translated
from .transport import (
    BLUETOOTH,
    USB,
    CommunicationError,
    Target,
    async_settle,
    bluetooth_target,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

# USB answers also after the DAC was without power, and faster.
PREFERENCE = (USB, BLUETOOTH)
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def linked_targets(entry: ConfigEntry) -> tuple[Target, ...]:
    """Return every connection of the device, also one that the options exclude."""
    address, fingerprint = entry.data.get(CONF_ADDRESS), entry.data.get(CONF_USB)
    linked = []
    if isinstance(address, str) and address:
        linked.append(bluetooth_target(address))
    if isinstance(fingerprint, str) and _FINGERPRINT.fullmatch(fingerprint):
        linked.append(Target(USB, fingerprint))
    return tuple(sorted(linked, key=lambda target: PREFERENCE.index(target.kind)))


def entry_targets(entry: ConfigEntry) -> tuple[Target, ...]:
    """Return the connections that the options allow, the preferred one first."""
    linked = linked_targets(entry)
    has_bluetooth = any(target.kind == BLUETOOTH for target in linked)
    choice = entry.options.get(CONF_CONNECTION, BLUETOOTH if has_bluetooth else USB)
    mode = entry.options.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE)
    if choice == CONNECTION_AUTO and has_bluetooth and mode != CONNECTION_PERSISTENT:
        # Only an open connection can notice that it is lost.
        choice = BLUETOOTH
    return tuple(
        target for target in linked if choice in (CONNECTION_AUTO, target.kind)
    )


def check_entry(entry: ConfigEntry) -> None:
    """Refuse an entry whose identity and connections do not belong together."""
    linked = linked_targets(entry)
    # Never leave out a connection silently because its key is invalid.
    stored = sum(key in entry.data for key in (CONF_ADDRESS, CONF_USB))
    if not linked:
        raise translated(ConfigEntryError, ErrorText("missing_address"))
    if len(linked) != stored or entry.unique_id not in {
        # The identity is that of the connection which created the entry.
        target.owner
        for target in linked
    }:
        raise translated(ConfigEntryError, ErrorText("inconsistent_identity"))
    if not entry_targets(entry):
        raise translated(ConfigEntryError, ErrorText("missing_address"))


async def async_presence(hass: HomeAssistant, target: Target) -> object:
    """Return a false value if there is nothing to connect to.

    On USB it can still be another DAC. A different value means that something was
    connected again, but a quick replug can also give the same one. For Bluetooth,
    only an attempt to connect shows whether the device is there.
    """
    if target.kind != USB:
        return True
    from .usb_link import async_devices  # type: ignore[import-not-found]

    return await async_devices(hass)


async def async_settle_others(
    hass: HomeAssistant, linked: tuple[Target, ...], target: Target
) -> None:
    """Make sure that no other connection to the device is open before a new one."""
    for other in linked:
        if other != target and not await async_settle(hass, other):
            raise CommunicationError(
                "previous_cleanup_failed", "cleanup", "previous_cleanup"
            )
