"""Discrete settings for Hauswirt appliances."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coffee import coffee_selects
from .const import DOMAIN
from .coordinator import HauswirtConfigEntry, HauswirtCoordinator
from .device import Device
from .entity import CoffeeSettingEntity, I7ControlEntity
from .i7 import PROGRAMS_BY_KEY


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
    async_add_entities(
        entity(coordinator, device)
        for device in coordinator.devices
        if device.id in coordinator.i7_settings
        for entity in (I7ProgramSelect, I7RecipeSelect)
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


class I7ProgramSelect(I7ControlEntity, SelectEntity):
    """Choose and stage an i7 program from the model's supported modes."""

    _attr_options = list(PROGRAMS_BY_KEY)

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "selected_oven_program")

    @property
    def available(self) -> bool:
        return self.can_select_program

    @property
    def current_option(self) -> str | None:
        return self.settings.program.key if self.settings.program else None

    async def async_select_option(self, option: str) -> None:
        if not self.available:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_state"
            )
        if (program := PROGRAMS_BY_KEY.get(option)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_parameters"
            )
        self.settings.select_program(program)
        self.coordinator.async_update_listeners()


class I7RecipeSelect(I7ControlEntity, SelectEntity):
    """Select one of the recipes from the page last loaded on this oven."""

    def __init__(self, coordinator: HauswirtCoordinator, device: Device) -> None:
        super().__init__(coordinator, device, "selected_oven_recipe")

    @property
    def available(self) -> bool:
        return not self.settings.loading_recipes and bool(self.settings.recipe_options)

    @property
    def options(self) -> list[str]:
        return list(self.settings.recipe_options)

    @property
    def current_option(self) -> str | None:
        return self.settings.recipe_option

    async def async_select_option(self, option: str) -> None:
        if not self.available or option not in self.settings.recipe_options:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_parameters"
            )
        self.settings.recipe_option = option
        self.coordinator.async_update_listeners()
