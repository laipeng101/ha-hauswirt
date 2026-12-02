"""Home Assistant support for Hauswirt appliances."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.typing import ConfigType

from .actions import async_register_actions
from .api import Account, CloudClient
from .const import CONF_USER_ID, DOMAIN, PLATFORMS
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register device actions at integration setup."""
    async_register_actions(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HauswirtConfigEntry) -> bool:
    """Load the account and its currently paired appliances."""
    account = Account(entry.data[CONF_USER_ID], entry.data[CONF_TOKEN])
    client = CloudClient(async_get_clientsession(hass), account)
    coordinator = HauswirtCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HauswirtConfigEntry) -> bool:
    """Unload Home Assistant entities for the account."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HauswirtConfigEntry, device_entry: DeviceEntry
) -> bool:
    """Let the user remove an appliance after reloading the account's device list."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    return device_entry.identifiers.isdisjoint(
        (DOMAIN, device.id) for device in entry.runtime_data.devices
    )
