"""Home Assistant support for Hauswirt appliances."""

import logging

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_setup_component

from .actions import async_register_actions
from .api import Account, CloudClient
from .const import CONF_USER_ID, DOMAIN, PLATFORMS
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .panel import async_link_device_panels, async_setup_panel

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register device actions and the optional frontend panel."""
    async_register_actions(hass)
    await async_setup_panel(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HauswirtConfigEntry) -> bool:
    """Load the account and its currently paired appliances."""
    account = Account(entry.data[CONF_USER_ID], entry.data[CONF_TOKEN])
    client = CloudClient(async_get_clientsession(hass), account)
    coordinator = HauswirtCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    if coordinator.camera_enabled and not (
        await async_setup_component(hass, "stream", {})
        and await async_setup_component(hass, Platform.CAMERA, {})
    ):
        _LOGGER.warning("Unable to load Home Assistant's oven camera dependencies")
        coordinator.camera_enabled = False
    entry.runtime_data = coordinator
    async_link_device_panels(coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, _entry_platforms(entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HauswirtConfigEntry) -> bool:
    """Unload Home Assistant entities for the account."""
    return await hass.config_entries.async_unload_platforms(
        entry, _entry_platforms(entry)
    )


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HauswirtConfigEntry, device_entry: DeviceEntry
) -> bool:
    """Let the user remove an appliance after reloading the account's device list."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    return device_entry.identifiers.isdisjoint(
        (DOMAIN, device.id) for device in entry.runtime_data.devices
    )


def _entry_platforms(entry: HauswirtConfigEntry) -> tuple[Platform, ...]:
    if entry.runtime_data.camera_enabled:
        return (*PLATFORMS, Platform.CAMERA)
    return PLATFORMS
