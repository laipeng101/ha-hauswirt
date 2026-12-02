"""Account discovery, per-device polling and serialized device writes."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Self

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AuthenticationExpired, CloudClient, CloudError, RateLimited, Rejected
from .bread import BREAD_MENUS
from .coffee import reported_properties_match
from .const import CONF_ALLOW_HEATING, CONF_ENABLE_CAMERA, DOMAIN, UPDATE_INTERVAL
from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Reading,
    Request,
    Value,
    as_id,
    as_int,
    as_object,
    as_text,
)
from .i7 import PROGRAMS as I7_PROGRAMS
from .i9 import PROGRAMS as I9_PROGRAMS
from .i9 import (
    baking_history_request,
    live_stream_request,
    preheat_cycle,
    read_baking_history,
    read_live_stream,
    skip_preheat_recipe_id,
)
from .profiles import PROFILES

_LOGGER = logging.getLogger(__name__)
type HauswirtConfigEntry = ConfigEntry[HauswirtCoordinator]


@dataclass(frozen=True, slots=True)
class _PendingTransition:
    states: frozenset[str]
    field: str | None = None
    previous: Value = None
    awaiting_off: bool = False
    last_on_at: int | None = None

    def observe(self, reading: Reading) -> Self | None:
        current = reading.values.get(self.field) if self.field else None
        if self.awaiting_off:
            reported_at = as_int(reading.raw.get("statusUpdateTime"))
            newer = self.last_on_at is None or (
                reported_at is not None and reported_at > self.last_on_at
            )
            if current is True:
                if newer:
                    return replace(self, previous=True, last_on_at=reported_at)
            # The timestamp orders reports. It does not acknowledge an Off
            # command when a snapshot still has the same value as before it.
            elif current is False and self.previous is True and newer:
                return None
        elif reading.status not in self.states or (
            current is not None and current != self.previous
        ):
            return None
        return self


class HauswirtCoordinator(DataUpdateCoordinator[dict[str, Reading | None]]):
    """Keep the devices of a single account on the same cloud session."""

    config_entry: HauswirtConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: HauswirtConfigEntry, client: CloudClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self.devices: tuple[Device, ...] = ()
        self.camera_enabled = False
        self._lock = asyncio.Lock()
        # A successful POST can precede device delivery. Keep a second
        # transition from reusing the same starting state.
        self._pending: dict[str, _PendingTransition] = {}
        self._retained_properties: dict[str, Mapping[str, int]] = {}

    @property
    def heating_allowed(self) -> bool:
        """Read the integration option for heating and extraction commands."""
        return self.config_entry.options.get(CONF_ALLOW_HEATING, False) is True

    @property
    def _entry_loaded(self) -> bool:
        return (
            self.config_entry.state is ConfigEntryState.LOADED
            and self.config_entry.disabled_by is None
            and self.config_entry.runtime_data is self
        )

    async def _async_setup(self) -> None:
        try:
            self.devices = await self.client.async_devices(PROFILES)
        except AuthenticationExpired as err:
            raise ConfigEntryAuthFailed from err
        except CloudError as err:
            raise ConfigEntryNotReady("Unable to load Hauswirt devices") from err
        self.camera_enabled = self.config_entry.options.get(
            CONF_ENABLE_CAMERA, False
        ) is True and any(device.product_id == 6 for device in self.devices)

    async def _async_read(self, device: Device) -> Reading:
        profile = PROFILES[device.product_id]
        raw = await self.client.async_read(f"/{profile.endpoint}/{device.id}")
        reading = profile.read(raw)
        if reading.online and reading.status:
            if (pending := self._pending.get(device.id)) is not None:
                if (remaining := pending.observe(reading)) is None:
                    self._pending.pop(device.id)
                else:
                    self._pending[device.id] = remaining
            if (retained := self._retained_properties.get(device.id)) and (
                reported_properties_match(device, reading, retained)
            ):
                self._retained_properties.pop(device.id)
        return reading

    async def _async_update_data(self) -> dict[str, Reading | None]:
        async with self._lock:
            results = await asyncio.gather(
                *(self._async_read(device) for device in self.devices),
                return_exceptions=True,
            )
            readings: dict[str, Reading | None] = {}
            for device, result in zip(self.devices, results, strict=True):
                if isinstance(result, AuthenticationExpired):
                    raise ConfigEntryAuthFailed from result
                if isinstance(result, CloudError):
                    _LOGGER.debug(
                        "Hauswirt device detail unavailable for product %s",
                        device.product_id,
                    )
                    readings[device.id] = None
                elif isinstance(result, BaseException):
                    raise result
                else:
                    readings[device.id] = result
            if readings and not any(readings.values()):
                raise UpdateFailed("Unable to refresh Hauswirt devices")
            return readings

    def control_available(
        self, control: Control, reading: Reading | None, data: JsonObject | None = None
    ) -> bool:
        """Check whether a control can be offered for the snapshot."""
        return (
            reading is not None
            and reading.online is True
            and reading.status is not None
            and (control.states is None or reading.status in control.states)
            and (
                not control.requires_heating(data)
                or self.heating_allowed
                and not reading.faults
            )
        )

    def _validate_control(
        self, device: Device, control: Control, reading: Reading, data: JsonObject
    ) -> None:
        if not self._entry_loaded:
            raise ControlError("entry_unavailable")
        requires_heating = control.requires_heating(data)
        if requires_heating:
            if not self.heating_allowed:
                raise ControlError("heating_disabled")
            if reading.faults:
                raise ControlError("active_fault")
        if not self.control_available(control, reading, data):
            raise ControlError("invalid_state")
        if requires_heating and (
            device.id in self._pending or device.id in self._retained_properties
        ):
            raise ControlError("transition_pending")

    async def async_execute(
        self, device: Device, action: str, data: JsonObject
    ) -> None:
        """Refresh the control preconditions and dispatch one explicit command."""
        control = PROFILES[device.product_id].controls.get(action)
        if control is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unsupported_action"
            )
        if control.requires_heating(data) and not self.heating_allowed:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="heating_disabled"
            )
        attempted = False
        try:
            async with self._lock:
                if not self._entry_loaded:
                    raise ControlError("entry_unavailable")
                reading = await self._async_read(device)
                self._validate_control(device, control, reading, data)
                inputs = await self._async_command_inputs(device, reading, action, data)
                if inputs is not data:
                    # A cloud program lookup can take time. Recheck the
                    # device and ensure the adapter sees its latest state.
                    latest = await self._async_read(device)
                    self._validate_control(device, control, latest, data)
                    if (
                        action == "skip_preheat"
                        and device.product_id == 6
                        and preheat_cycle(latest) != preheat_cycle(reading)
                    ):
                        raise ControlError("invalid_state")
                    reading = latest
                pending = self._pending.get(device.id)
                switching_off = None
                for switch in PROFILES[device.product_id].switches:
                    current = reading.values.get(switch.key)
                    if action == switch.on and current is True:
                        return
                    if action == switch.off:
                        same_pending = (
                            pending is not None and pending.field == switch.key
                        )
                        if current is False and not same_pending:
                            return
                        if control.transition or same_pending:
                            switching_off = switch.key
                command = control.build(device, reading, inputs)
                if (
                    action == "preheat_oven"
                    and reading.status == "preheating"
                    and reading.values.get("top_temperature")
                    == command.body.get("preHeatTemperature")
                ):
                    return
                transition = None
                if reading.status is not None:
                    states = frozenset({reading.status})
                    if action == "stop" and control.states:
                        transition = _PendingTransition(control.states)
                    elif switching_off is not None and not (
                        pending is not None
                        and pending.field == switching_off
                        and pending.awaiting_off
                    ):
                        current = reading.values.get(switching_off)
                        transition = _PendingTransition(
                            states,
                            switching_off,
                            current,
                            awaiting_off=True,
                            last_on_at=as_int(reading.raw.get("statusUpdateTime"))
                            if current is True
                            else None,
                        )
                    elif control.transition and (
                        pending is None or control.transition_key is None
                    ):
                        field = control.transition_key
                        transition = _PendingTransition(
                            states,
                            field,
                            reading.values.get(field) if field else None,
                        )
                attempted = True
                await self._async_write(device, command, transition)
        except AuthenticationExpired:
            if self._entry_loaded:
                self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authentication_expired"
            ) from None
        except ControlError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=str(err)
            ) from None
        except (Rejected, RateLimited):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cloud_rejected"
            ) from None
        except CloudError:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_unconfirmed"
                if attempted
                else "cloud_unavailable",
            ) from None
        finally:
            if attempted and self._entry_loaded:
                await self.async_request_refresh()

    async def _async_write(
        self, device: Device, command: Request, transition: _PendingTransition | None
    ) -> None:
        previous = self._pending.get(device.id)
        retained = self._retained_properties.get(device.id)
        protected = {**(retained or {}), **command.retained_properties}
        if protected:
            command = replace(
                command,
                body=command.body
                | {k: v for k, v in protected.items() if k in command.body},
            )
        if command.retained_properties:
            self._retained_properties[device.id] = protected
        if transition is not None:
            self._pending[device.id] = transition
        try:
            await self.client.async_write(command)
        except (AuthenticationExpired, Rejected, RateLimited):
            # A definitive rejection cannot erase an earlier command's effect.
            if transition is not None:
                if previous is None:
                    self._pending.pop(device.id)
                else:
                    self._pending[device.id] = previous
            if command.retained_properties:
                if retained is None:
                    self._retained_properties.pop(device.id)
                else:
                    self._retained_properties[device.id] = retained
            raise

    async def _async_command_inputs(
        self, device: Device, reading: Reading, action: str, data: JsonObject
    ) -> JsonObject:
        if action == "start_multi_program":
            if not (program_id := as_id(data.get("multi_bake_id"))):
                raise ControlError("invalid_parameters")
            return {
                **data,
                "multi_program": await self.client.async_read(
                    f"/multiBake/{program_id}"
                ),
            }
        if action == "start_custom_bread":
            index = as_int(data.get("custom_slot"))
            if index is None or not 1 <= index <= 10:
                raise ControlError("invalid_parameters")
            records = await self._async_bread_programs(device)
            for row in records:
                if as_int(row.get("code")) == 34 + index and (
                    custom_id := as_id(row.get("id"))
                ):
                    return {**data, "custom_id": custom_id, "custom_program": row}
            raise ControlError("invalid_parameters")

        if action == "start_recipe":
            recipe_id = as_id(data.get("recipe_id"))
        elif action == "skip_preheat" and device.product_id == 6:
            recipe_id = skip_preheat_recipe_id(reading, data)
            if recipe_id is None:
                return data
        else:
            return data
        if not recipe_id:
            raise ControlError("invalid_recipe")
        recipe = await self.client.async_read(f"/recipe/{recipe_id}")
        program = await self.client.async_read(
            f"/recipe/{recipe_id}/bakeParam/{device.product_id}"
        )
        return {
            **data,
            "recipe_id": recipe_id,
            "recipe": recipe,
            "recipe_program": program,
        }

    async def _async_bread_programs(self, device: Device) -> list[JsonObject]:
        rows = await self.client.async_read_list(
            f"/bread/a7/custom/list/{device.id}",
            {"pageNo": "1", "pageSize": "30", "deviceId": device.id},
        )
        return [row for row in rows if isinstance(row, dict)]

    async def async_list_programs(
        self, device: Device, source: str, page: int
    ) -> JsonObject:
        """List a device's App recipes or its saved programs on demand."""
        async with self._lock:
            try:
                return await self._async_list_programs(device, source, page)
            except AuthenticationExpired:
                self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="authentication_expired"
                ) from None
            except CloudError:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="cloud_unavailable"
                ) from None

    async def _async_list_programs(
        self, device: Device, source: str, page: int
    ) -> JsonObject:
        if source == "built_in" and device.product_id in BREAD_MENUS:
            return {
                "programs": [
                    {
                        "id": menu_id,
                        "name": menu.title,
                        "duration_minutes": menu.duration,
                        "schedulable": menu.schedulable,
                        "adjustable_duration": menu.adjustable is not None,
                    }
                    for menu_id, menu in BREAD_MENUS[device.product_id].items()
                ]
            }
        if source == "built_in" and device.product_id in (5, 6):
            programs = I7_PROGRAMS if device.product_id == 5 else I9_PROGRAMS
            return {
                "programs": [
                    {
                        "id": program.id,
                        "program": program.key,
                        "name": program.name,
                        "default_temperature_c": program.temperature,
                        "duration_minutes": program.duration,
                        "zones": program.zones,
                        "preheat": program.preheat,
                    }
                    for program in programs
                ]
            }
        if source == "recipes" and device.product_id in (5, 6):
            data = await self.client.async_read(
                f"/recipe/product/{device.product_id}",
                {"page": str(page), "pageSize": "6"},
            )
            rows = data.get("records")
        elif source == "saved" and device.product_id == 6:
            data = await self.client.async_read(
                "/multiBake/",
                {"deviceId": device.id, "pageNo": str(page), "pageSize": "4"},
            )
            rows = data.get("records")
        elif source == "saved" and device.product_id == 65:
            rows = await self._async_bread_programs(device)
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unsupported_action"
            )

        programs = []
        for item in rows if isinstance(rows, list) else ():
            row = as_object(item)
            if not (record_id := as_id(row.get("id"))):
                continue
            program = {
                "id": record_id,
                "name": as_text(row.get("title")) or as_text(row.get("name")),
            }
            if source == "saved" and device.product_id == 65:
                if (code := as_int(row.get("code"))) is None or not 35 <= code <= 44:
                    continue
                program["slot"] = code - 34
            programs.append(program)
        return {"programs": programs}

    async def async_baking_history(self, device: Device, page: int) -> JsonObject:
        """Fetch one page of the oven history without private media sources."""
        async with self._lock:
            try:
                path, query = baking_history_request(device, page)
                data = await self.client.async_read(path, query)
                reading = (
                    self.data.get(device.id)
                    if self.data and self.last_update_success
                    else None
                )
                return {"records": read_baking_history(data, reading)}
            except AuthenticationExpired:
                self.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="authentication_expired"
                ) from None
            except CloudError:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="cloud_unavailable"
                ) from None

    async def async_camera_source(
        self, device: Device, can_open: Callable[[], bool]
    ) -> str | None:
        """Open the vendor stream only on demand during a bake."""

        def permitted() -> bool:
            return (
                self.camera_enabled
                and self.config_entry.options.get(CONF_ENABLE_CAMERA) is True
                and self._entry_loaded
                and can_open()
            )

        try:
            async with self._lock:
                if not permitted():
                    return None
                reading = await self._async_read(device)
                if not permitted():
                    return None
                path, query = live_stream_request(device, reading)
            # The live endpoint can stall while other operations update the bake.
            source = await self.client.async_read(path, query)
            async with self._lock:
                if not permitted():
                    return None
                live_stream_request(device, await self._async_read(device))
                if permitted():
                    return read_live_stream(source)
        except AuthenticationExpired:
            if self._entry_loaded:
                self.config_entry.async_start_reauth(self.hass)
        except (CloudError, ControlError):
            pass
        return None
