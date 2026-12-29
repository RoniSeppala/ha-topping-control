"""Home Assistant integration for TOPPING Control devices."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import Event, HomeAssistant
    from homeassistant.helpers.typing import ConfigType

    from .coordinator import ToppingConfigEntry

_LOGGER = logging.getLogger(__name__)
# Plain names: this module must import without Home Assistant.
PLATFORMS = ("sensor", "binary_sensor", "button", "switch", "number", "select")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions and commands, serve the dashboard card and load it in the frontend.

    This runs once per process and before any entry. Setting up an entry fails
    while the device is unreachable, and dashboards must still find the card.
    """
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.loader import async_get_integration

    from .const import CARD_TRANSLATIONS_URL, CARD_URL, DOMAIN
    from .services import async_setup_services
    from .websocket_api import async_setup_websocket

    async_setup_services(hass)
    async_setup_websocket(hass)
    files = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(CARD_URL, str(files / "topping-control-card.js"), False),
            StaticPathConfig(CARD_TRANSLATIONS_URL, str(files / "translations"), False),
        ]
    )
    # The version makes browsers load the new card after an update. The card asks
    # for its texts with the same version.
    integration = await async_get_integration(hass, DOMAIN)
    add_extra_js_url(hass, f"{CARD_URL}?v={integration.version}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ToppingConfigEntry) -> bool:
    """Require a successful status update and start entry-owned polling."""
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP
    from homeassistant.core import HassJob

    from .connection import check_entry
    from .coordinator import ToppingCoordinator
    from .issues import async_check_adapter_use, async_note_usb_access
    from .transport import USB

    check_entry(entry)
    async_check_adapter_use(hass)
    coordinator = ToppingCoordinator(hass, entry)
    if not coordinator.monitoring_enabled or all(
        target.kind != USB for target in coordinator.targets
    ):
        # USB is not used, so nothing else would take the message back.
        async_note_usb_access(hass, entry, permitted=True)

    await coordinator.media.async_load()
    await coordinator.preview.async_load()

    async def on_stop(_: Event) -> None:
        await coordinator.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_stop))
    # Both run before Home Assistant cancels the task that keeps the connection.
    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(coordinator.preview.async_stop))
    )
    entry.async_on_unload(
        hass.async_add_shutdown_job(HassJob(coordinator.media.async_stop))
    )
    # Changes over fresh connections are possible only once the entry is loaded.
    entry.async_on_unload(entry.async_on_state_change(coordinator.media.check))
    entry.async_on_unload(entry.async_on_state_change(coordinator.preview.check))
    try:
        if coordinator.monitoring_enabled:
            await coordinator.async_config_entry_first_refresh()
            _LOGGER.debug("Initial entry refresh succeeded")
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # A concurrent shutdown can be awaiting cancellation of this setup task.
        if not coordinator.stopping:
            await coordinator.async_shutdown()
        raise
    _LOGGER.debug("Entry platforms set up")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ToppingConfigEntry) -> bool:
    """Release the entry's active transaction and scheduled updates."""
    await entry.runtime_data.async_shutdown()
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    _LOGGER.debug("Entry unloaded")
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ToppingConfigEntry) -> None:
    """Retry any unresolved cleanup, including for entries already unloaded."""
    from .connection import linked_targets
    from .coordinator import LEFT_OPEN
    from .issues import async_check_adapter_use, async_note_answer
    from .media import async_remove_record
    from .transport import async_retry_cleanup

    await async_remove_record(hass, entry.entry_id)
    async_note_answer(hass, entry.entry_id)
    async_check_adapter_use(hass)
    hass.data.get(LEFT_OPEN, {}).pop(entry.entry_id, None)
    linked = linked_targets(entry)
    if entry.unique_id in {target.owner for target in linked}:
        for target in linked:
            await async_retry_cleanup(hass, target)
        _LOGGER.debug("Entry removal cleanup attempted")
