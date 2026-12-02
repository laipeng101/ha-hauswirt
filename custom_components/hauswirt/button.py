"""Immediate Hauswirt device commands."""

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import HauswirtEntity, I7ControlEntity
from .oven import oven_recipe_ready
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
    async_add_entities(
        I7ProgramButton(coordinator, device, action)
        for device in coordinator.devices
        if device.id in coordinator.i7_settings
        for action in (
            "start_oven_program",
            "skip_preheat",
            "adjust_oven_program",
            "start_recipe",
        )
    )
    async_add_entities(
        I7LoadRecipesButton(coordinator, device)
        for device in coordinator.devices
        if device.id in coordinator.i7_settings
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
        return self.coordinator.control_available(
            self.device, self._control, self.reading
        )

    async def async_press(self) -> None:
        """Send the command after revalidating the device state."""
        await self.coordinator.async_execute(self.device, self._action, {})


class I7ProgramButton(I7ControlEntity, ButtonEntity):
    """Apply the staged parameters through the same guarded HA action path."""

    def __init__(
        self, coordinator: HauswirtCoordinator, device: Device, action: str
    ) -> None:
        super().__init__(coordinator, device, action)
        self._action = action
        self._control = self.profile.controls[action]

    @property
    def available(self) -> bool:
        reading = self.reading
        return (
            self.coordinator.control_available(self.device, self._control, reading)
            and self.settings.parameters(self._action) is not None
            and (self._action != "start_recipe" or oven_recipe_ready(reading))
        )

    async def async_press(self) -> None:
        if (params := self.settings.parameters(self._action)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_parameters"
            )
        await self.coordinator.async_execute(self.device, self._action, params)


class I7LoadRecipesButton(I7ControlEntity, ButtonEntity):
    """Read the selected page without issuing a device command."""

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "load_oven_recipes")

    @property
    def available(self) -> bool:
        return not self.settings.loading_recipes

    async def async_press(self) -> None:
        if self.settings.loading_recipes:
            return
        self.settings.loading_recipes = True
        self.coordinator.async_update_listeners()
        try:
            result = await self.coordinator.async_list_programs(
                self.device, "recipes", self.settings.recipe_page
            )
            self.settings.load_recipes(result["programs"])
        finally:
            self.settings.loading_recipes = False
            self.coordinator.async_update_listeners()
