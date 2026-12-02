"""Immediate Hauswirt device commands."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import HauswirtEntity
from .profiles import PROFILES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HauswirtConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up no-parameter actions supported by a model."""
    coordinator = entry.runtime_data
    async_add_entities(
        HauswirtButton(coordinator, device, action)
        for device in coordinator.devices
        for action, control in PROFILES[device.product_id].controls.items()
        if control.button
    )


class HauswirtButton(HauswirtEntity, ButtonEntity):
    """A command that is offered in the permitted appliance states."""

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, action: str
    ) -> None:
        super().__init__(coordinator, device, action)
        self._action = action
        self._control = self.profile.controls[action]

    @property
    def available(self) -> bool:
        return self.coordinator.control_available(self._control, self.reading)

    async def async_press(self) -> None:
        """Send the command after revalidating the device state."""
        await self.coordinator.async_execute(self.device, self._action, {})
