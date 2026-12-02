"""Discrete configuration for Hauswirt coffee machines."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coffee import coffee_selects
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import CoffeeSettingEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up choices for settings with discrete device values."""
    coordinator = entry.runtime_data
    async_add_entities(
        CoffeeSelect(coordinator, device, key, options)
        for device in coordinator.devices
        for key, options in coffee_selects(device.product_id).items()
    )


class CoffeeSelect(CoffeeSettingEntity, SelectEntity):
    """A coffee setting with an explicit list of choices."""

    def __init__(
        self,
        coordinator: HauswirtCoordinator,
        device: Device,
        key: str,
        options: tuple[str, ...],
    ) -> None:
        super().__init__(coordinator, device, key)
        self._attr_options = list(options)

    @property
    def current_option(self) -> str | None:
        """Return the reported setting when it is one of the choices."""
        option = str(self.reported_value)
        return option if option in self._attr_options else None

    async def async_select_option(self, option: str) -> None:
        """Write one of the supported options through the profile."""
        await self.async_set_setting(option)
