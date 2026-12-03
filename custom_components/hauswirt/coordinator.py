"""Account discovery, per-device polling and serialized device writes."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Self

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AuthenticationExpired,
    CloudClient,
    CloudError,
    InvalidResponse,
    RateLimited,
    Rejected,
)
from .bread import (
    BREAD_MENUS,
    bread_menu_catalog,
    custom_bread_slot,
    is_custom_bread_program,
)
from .coffee import (
    coffee_statistics_request,
    pending_shutdown_schedule,
    read_coffee_statistics,
    reported_properties_match,
    schedule_property_group,
)
from .const import (
    CONF_ALLOW_HEATING,
    CONF_CAMERA_RESOLUTION,
    CONF_DEVICE_HEATING,
    CONF_ENABLE_CAMERA,
    CONF_I7_HEATING,
    DOMAIN,
    UPDATE_INTERVAL,
)
from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Reading,
    Request,
    SwitchSpec,
    Value,
    as_id,
    as_int,
    as_object,
    as_text,
)
from .i7 import PROGRAMS as I7_PROGRAMS
from .i7_settings import I7Settings
from .i9 import (
    CAMERA_RESOLUTIONS,
    DEFAULT_CAMERA_RESOLUTION,
    baking_history_request,
    live_stream_request,
    preheat_cycle,
    read_baking_history,
    read_live_stream,
    skip_preheat_recipe_id,
)
from .i9 import PROGRAMS as I9_PROGRAMS
from .profiles import PROFILES, program_context

_LOGGER = logging.getLogger(__name__)
# Read promptly around the expected device report, then back off. Passive
# polling keeps its own interval and covers reports outside this window.
_READBACK_DELAYS = (0, 0.25, 0.25, 0.3, 0.33, 0.45, 0.68, 1.0, 1.4)
_SNAPSHOT_DELAYS = (0, 0.55, 0.75, 1.75)
_SNAPSHOT_WINDOW = sum(_SNAPSHOT_DELAYS)
_READBACK_WINDOW = 6.0
_READBACK_REQUEST_TIMEOUT = 1.5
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


@dataclass(frozen=True, slots=True)
class _SwitchReadback:
    spec: SwitchSpec
    target: bool
    confirm_after: float = 0.0


@dataclass(frozen=True, slots=True)
class _SettingsReadback:
    properties: Mapping[str, int]
    blocking_until: float

    def conflicts(self, key: str, value: int) -> bool:
        return key in self.properties and self.properties[key] != value


@dataclass(frozen=True, slots=True)
class _DeviceReadback:
    task: asyncio.Task[None]
    snapshot_until: float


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
        self.i7_settings: dict[str, I7Settings] = {}
        self.camera_enabled = False
        self._device_locks: dict[str, asyncio.Lock] = {}
        self._poll_readbacks: dict[str, Reading] | None = None
        self._auth_failed = False
        # A successful POST can precede device delivery. Keep a second
        # transition from reusing the same starting state.
        self._pending: dict[str, _PendingTransition] = {}
        self._retained_properties: dict[str, Mapping[str, int]] = {}
        self._pending_settings: dict[str, _SettingsReadback] = {}
        self._pending_activations: dict[str, dict[str, _SettingsReadback]] = {}
        self._unconfirmed_switches: dict[tuple[str, str], _SwitchReadback] = {}
        self._readback_tasks: dict[str, _DeviceReadback] = {}
        self._readback_generation = 0

    @property
    def heating_allowed(self) -> bool:
        """Read the integration option for heating and extraction commands."""
        return self.config_entry.options.get(CONF_ALLOW_HEATING, False) is True

    def device_heating_allowed(self, device: Device) -> bool:
        """Prefer the device override, including settings from the i7 preview."""
        options = self.config_entry.options
        overrides = as_object(options.get(CONF_DEVICE_HEATING))
        if device.id in overrides:
            return overrides[device.id] is True
        if device.product_id == 5:
            legacy = as_object(options.get(CONF_I7_HEATING))
            if device.id in legacy:
                return legacy[device.id] is True
        return self.heating_allowed

    @callback
    def async_set_device_heating(self, device: Device, allowed: bool) -> None:
        """Persist the device's protection and refresh controls without a reload."""
        if not self._entry_loaded:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="entry_unavailable"
            )
        options = self.config_entry.options
        overrides = as_object(options.get(CONF_DEVICE_HEATING))
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            options={**options, CONF_DEVICE_HEATING: {**overrides, device.id: allowed}},
        )
        self.async_update_listeners()

    @callback
    def async_update_listeners(self) -> None:
        """Reconcile active i7 edits before publishing the state to entities."""
        readings = self.data if self.last_update_success and self.data else {}
        for device_id, settings in self.i7_settings.items():
            settings.observe(readings.get(device_id))
        super().async_update_listeners()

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
        self._device_locks = {device.id: asyncio.Lock() for device in self.devices}
        self.i7_settings = {
            device.id: I7Settings() for device in self.devices if device.product_id == 5
        }
        self.camera_enabled = self.config_entry.options.get(
            CONF_ENABLE_CAMERA, False
        ) is True and any(device.product_id == 6 for device in self.devices)

    async def _async_read(self, device: Device, *, publish: bool) -> Reading:
        if self._auth_failed:
            raise AuthenticationExpired
        profile = PROFILES[device.product_id]
        try:
            raw = await self.client.async_read(f"/{profile.endpoint}/{device.id}")
        except AuthenticationExpired as err:
            await self._handle_auth_failure(err)
            raise
        if self._auth_failed:
            raise AuthenticationExpired
        reading = profile.read(raw)
        if reading.online and reading.status:
            if (pending := self._pending.get(device.id)) is not None:
                if (pending := pending.observe(reading)) is None:
                    self._pending.pop(device.id)
                else:
                    self._pending[device.id] = pending
            self._observe_properties(device, reading, pending)
            for switch in profile.switches:
                key = (device.id, switch.key)
                if (
                    (expected := self._unconfirmed_switches.get(key)) is not None
                    and reading.values.get(switch.key) is expected.target
                    and self.hass.loop.time() >= expected.confirm_after
                ):
                    self._unconfirmed_switches.pop(key)
        if publish and self._entry_loaded:
            self._publish_device_reading(device, reading)
        return reading

    def _observe_properties(
        self, device: Device, reading: Reading, pending: _PendingTransition | None
    ) -> None:
        activations = self._pending_activations.get(device.id, {})
        settings = self._pending_settings.get(device.id)
        now = self.hass.loop.time()
        if settings and now >= settings.blocking_until:
            self._pending_settings.pop(device.id)
            settings = None
        if retained := self._retained_properties.get(device.id):
            guarded = self._guarded_schedules(device.id)
            retained = {
                key: value
                for key, value in retained.items()
                # An old cancellation snapshot can predate a queued start.
                if schedule_property_group(key) in guarded
                or not reported_properties_match(
                    device,
                    reading,
                    {key: value},
                    pending_off_field=pending.field
                    if pending and pending.awaiting_off
                    else None,
                )
            }
            if retained:
                self._retained_properties[device.id] = retained
            else:
                self._retained_properties.pop(device.id)
        for group, activation in tuple(activations.items()):
            if reported_properties_match(device, reading, activation.properties):
                activations.pop(group)
        if settings and reported_properties_match(device, reading, settings.properties):
            self._pending_settings.pop(device.id)

    async def _async_poll_device(
        self, device: Device, readbacks: dict[str, Reading]
    ) -> Reading:
        async with self._device_locks[device.id]:
            try:
                return await self._async_read(device, publish=False)
            except RateLimited:
                self._cancel_readbacks()
                raise
            finally:
                # A regular read that completes later supersedes a fast read,
                # even if this device is now unavailable.
                readbacks.pop(device.id, None)

    async def _async_update_data(self) -> dict[str, Reading | None]:
        in_setup = self.config_entry.state is ConfigEntryState.SETUP_IN_PROGRESS
        readbacks: dict[str, Reading] = {}
        self._poll_readbacks = readbacks
        try:
            results = await asyncio.gather(
                *(
                    self._async_poll_device(device, readbacks)
                    for device in self.devices
                ),
                return_exceptions=True,
            )
            if self._auth_failed and not in_setup:
                # The running entry already handled this expiry. A batch can
                # finish after reauth reloads the entry with new credentials.
                raise UpdateFailed("Hauswirt session expired")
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
            readings.update(readbacks)
            if readings and not any(readings.values()):
                raise UpdateFailed("Unable to refresh Hauswirt devices")
            return readings
        finally:
            self._poll_readbacks = None

    def _publish_device_reading(self, device: Device, reading: Reading) -> None:
        """Update one device while keeping the account's polling schedule."""
        if self._poll_readbacks is not None:
            self._poll_readbacks[device.id] = reading
            if not self.last_update_success:
                # HA already captured the account's failure at the start of
                # this poll. Let the poll publish any recovery at completion.
                return
        previous = self.data if self.last_update_success else {}
        if previous.get(device.id) != reading:
            self.data = {**previous, device.id: reading}
            self.last_update_success = True
            self.async_update_listeners()

    def _cancel_readbacks(self) -> None:
        self._readback_generation += 1
        current = asyncio.current_task()
        for readback in self._readback_tasks.values():
            if readback.task is not current:
                readback.task.cancel()
        self._readback_tasks.clear()

    async def _handle_auth_failure(self, error: AuthenticationExpired) -> None:
        if self._auth_failed:
            return
        self._auth_failed = True
        self.update_interval = None
        self._cancel_readbacks()
        if self._entry_loaded:
            await self.async_shutdown()
            self.async_set_update_error(error)
            self.config_entry.async_start_reauth(self.hass)

    def _has_unconfirmed_writes(self, device_id: str) -> bool:
        return (
            device_id in self._pending
            or self._properties_block_write(device_id, {})
            or any(key[0] == device_id for key in self._unconfirmed_switches)
        )

    def _guarded_schedules(self, device_id: str) -> set[str]:
        activations = self._pending_activations.get(device_id, {})
        return {
            group
            for key, value in self._retained_properties.get(device_id, {}).items()
            if (group := schedule_property_group(key)) in activations
            and activations[group].conflicts(key, value)
        }

    def _properties_block_write(
        self, device_id: str, changes: Mapping[str, int]
    ) -> bool:
        if device_id in self._pending_settings:
            return True
        now = self.hass.loop.time()
        if any(
            now < activation.blocking_until
            for activation in self._pending_activations.get(device_id, {}).values()
        ):
            return True
        guarded = self._guarded_schedules(device_id)
        return any(
            # Keep an uncertain cancellation in later writes, while allowing
            # edits that preserve it after the fast readback window.
            schedule_property_group(key) not in guarded
            or (key in changes and changes[key] != value)
            for key, value in self._retained_properties.get(device_id, {}).items()
        )

    def _schedule_readback(
        self,
        device: Device,
        switch: _SwitchReadback | None,
        *,
        command: Request,
        snapshot: bool,
        generation: int,
    ) -> None:
        if not self._entry_loaded or self._auth_failed or self.hass.is_stopping:
            return
        now = self.hass.loop.time()
        # Wait for settings to appear before another full-property write can
        # use them. Safety commands may still run using the reported settings.
        if command.confirmation_properties:
            readback = _SettingsReadback(
                command.confirmation_properties, now + _READBACK_WINDOW
            )
            if command.confirmation_group is not None:
                self._pending_activations.setdefault(device.id, {})[
                    command.confirmation_group
                ] = readback
            else:
                self._pending_settings[device.id] = readback
        if switch is not None and switch.spec.track_reversal:
            key = (device.id, switch.spec.key)
            pending = self._unconfirmed_switches.get(key)
            if pending is not None and (
                pending.target is not switch.target or pending.confirm_after > now
            ):
                # A matching report may belong to an earlier command during
                # a reversal. Keep observing until the bounded window ends.
                switch = replace(switch, confirm_after=now + _READBACK_WINDOW)
            self._unconfirmed_switches[key] = switch

        # Another device can hit a rate limit while this write is in flight.
        # Keep tracking its outcome without starting another fast read batch.
        if generation != self._readback_generation:
            return
        snapshot_until = now + _SNAPSHOT_WINDOW if snapshot else 0.0
        if (previous := self._readback_tasks.get(device.id)) is not None:
            snapshot_until = max(snapshot_until, previous.snapshot_until)
            previous.task.cancel()
        task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_readback(device, switch, snapshot_until),
            "hauswirt device readback",
            eager_start=False,
        )
        self._readback_tasks[device.id] = _DeviceReadback(task, snapshot_until)

    async def _async_readback(
        self, device: Device, switch: _SwitchReadback | None, snapshot_until: float
    ) -> None:
        """Read the addressed device until its outcome appears or the window ends."""
        tracked = switch is not None or self._has_unconfirmed_writes(device.id)
        delays = _READBACK_DELAYS if tracked else _SNAPSHOT_DELAYS
        try:
            async with asyncio.timeout(_READBACK_WINDOW):
                for delay in delays:
                    if delay:
                        await asyncio.sleep(delay)
                    async with self._device_locks[device.id]:
                        if not self._entry_loaded:
                            return
                        try:
                            async with asyncio.timeout(_READBACK_REQUEST_TIMEOUT):
                                reading = await self._async_read(device, publish=True)
                        except AuthenticationExpired:
                            return
                        except RateLimited:
                            self._cancel_readbacks()
                            return
                        except (CloudError, TimeoutError):
                            continue
                        if not self._entry_loaded:
                            return
                        if (
                            self.hass.loop.time() < snapshot_until
                            or not reading.online
                            or not reading.status
                        ):
                            continue
                        if self._has_unconfirmed_writes(device.id):
                            continue
                        if (
                            switch is not None
                            and reading.values.get(switch.spec.key) is not switch.target
                        ):
                            continue
                        return
        except TimeoutError:
            # The normal account poll will reconcile changes reported later.
            pass
        finally:
            if (
                readback := self._readback_tasks.get(device.id)
            ) is not None and readback.task is asyncio.current_task():
                self._readback_tasks.pop(device.id)

    def control_available(
        self,
        device: Device,
        control: Control,
        reading: Reading | None,
        data: JsonObject | None = None,
    ) -> bool:
        """Check whether a control can be offered for the snapshot."""
        return (
            reading is not None
            and reading.online is True
            and reading.status is not None
            and (control.states is None or reading.status in control.states)
            and (
                not control.requires_heating(data)
                or self.device_heating_allowed(device)
                and not reading.faults
            )
        )

    def _validate_control(
        self,
        device: Device,
        control: Control,
        reading: Reading,
        data: JsonObject,
        expected_program_context: str | None,
    ) -> None:
        if not self._entry_loaded:
            raise ControlError("entry_unavailable")
        requires_heating = control.requires_heating(data)
        if requires_heating:
            self._check_heating_allowed(device)
            if reading.faults:
                raise ControlError("active_fault")
        if not self.control_available(device, control, reading, data):
            raise ControlError("invalid_state")
        if (
            expected_program_context is not None
            and expected_program_context != program_context(device, reading)
        ):
            raise ControlError("invalid_state")
        if requires_heating and device.id in self._pending:
            raise ControlError("transition_pending")

    def _check_heating_allowed(self, device: Device) -> None:
        if not self.device_heating_allowed(device):
            raise ControlError(
                "i7_heating_protected" if device.product_id == 5 else "heating_disabled"
            )

    async def async_execute(
        self,
        device: Device,
        action: str,
        data: JsonObject,
        *,
        expected_program_context: str | None = None,
    ) -> None:
        """Refresh the control preconditions and dispatch one explicit command."""
        control = PROFILES[device.product_id].controls.get(action)
        if control is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unsupported_action"
            )
        attempted = False
        try:
            if control.requires_heating(data):
                self._check_heating_allowed(device)
            async with self._device_locks[device.id]:
                if not self._entry_loaded:
                    raise ControlError("entry_unavailable")
                reading = await self._async_read(device, publish=True)
                self._validate_control(
                    device, control, reading, data, expected_program_context
                )
                inputs = await self._async_command_inputs(device, reading, action, data)
                if inputs is not data:
                    # A cloud program lookup can take time. Recheck the
                    # device and ensure the adapter sees its latest state.
                    latest = await self._async_read(device, publish=True)
                    self._validate_control(
                        device, control, latest, data, expected_program_context
                    )
                    if (
                        action == "skip_preheat"
                        and device.product_id == 6
                        and preheat_cycle(latest) != preheat_cycle(reading)
                    ):
                        raise ControlError("invalid_state")
                    reading = latest
                pending = self._pending.get(device.id)
                activations = self._pending_activations.get(device.id, {})
                retained = self._retained_properties.get(device.id, {})
                switching_off = None
                switch_readback = None
                for switch in PROFILES[device.product_id].switches:
                    if action not in (switch.on, switch.off):
                        continue
                    target = action == switch.on
                    current = reading.values.get(switch.key)
                    unconfirmed = self._unconfirmed_switches.get(
                        (device.id, switch.key)
                    )
                    same_pending = pending is not None and pending.field == switch.key
                    activation = (
                        activations.get(switch.property_field)
                        if switch.property_field is not None
                        else None
                    )
                    activation_target = (
                        activation.properties.get(switch.property_field)
                        if activation and switch.property_field is not None
                        else None
                    )
                    property_reversing = switch.property_field is not None and int(
                        not target
                    ) in (
                        activation_target,
                        retained.get(switch.property_field),
                    )
                    # A matching report may predate a queued opposite command.
                    if (
                        current is target
                        and unconfirmed is None
                        and not property_reversing
                        and (target or not same_pending)
                    ):
                        return
                    if not target and (control.transition or same_pending):
                        switching_off = switch.key
                    switch_readback = _SwitchReadback(switch, target)
                    break
                command = control.build(device, reading, inputs)
                if (
                    command.confirmation_properties or control.requires_heating(data)
                ) and (
                    pending is not None
                    or self._properties_block_write(
                        device.id, command.confirmation_properties
                    )
                ):
                    raise ControlError("transition_pending")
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
                await self._async_write(device, command, transition, switch_readback)
        except AuthenticationExpired as err:
            await self._handle_auth_failure(err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authentication_expired"
            ) from None
        except ControlError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=str(err)
            ) from None
        except (Rejected, RateLimited) as err:
            if isinstance(err, RateLimited):
                self._cancel_readbacks()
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

    async def _async_write(
        self,
        device: Device,
        command: Request,
        transition: _PendingTransition | None,
        switch: _SwitchReadback | None,
    ) -> None:
        previous = self._pending.get(device.id)
        retained = self._retained_properties.get(device.id)
        protected = (retained or {}) | command.retained_properties
        if protected:
            command = replace(
                command,
                body=command.body
                | {k: v for k, v in protected.items() if k in command.body},
            )
        if command.retained_properties:
            now = self.hass.loop.time()
            for activation in self._pending_activations.get(device.id, {}).values():
                if now < activation.blocking_until and (
                    shutdown := pending_shutdown_schedule(
                        activation.properties, protected
                    )
                ):
                    command = replace(command, body=command.body | shutdown)
        if command.retained_properties:
            self._retained_properties[device.id] = protected
        if transition is not None:
            self._pending[device.id] = transition
        snapshot = (
            transition is None
            and not command.retained_properties
            and not command.confirmation_properties
            and (switch is None or not switch.spec.track_reversal)
        )
        generation = self._readback_generation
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
        except (CloudError, asyncio.CancelledError):
            self._schedule_readback(
                device,
                switch,
                command=command,
                snapshot=snapshot,
                generation=generation,
            )
            raise
        else:
            self._schedule_readback(
                device,
                switch,
                command=command,
                snapshot=snapshot,
                generation=generation,
            )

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
            expected_id = data.get("expected_custom_id")
            records = await self._async_bread_programs(device)
            for row in records:
                if custom_bread_slot(row.get("code")) == index and (
                    custom_id := as_id(row.get("id"))
                ):
                    if expected_id is not None and custom_id != expected_id:
                        raise ControlError("invalid_state")
                    return {**data, "custom_id": custom_id, "custom_program": row}
            if expected_id is not None:
                raise ControlError("invalid_state")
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
        if self._auth_failed:
            raise AuthenticationExpired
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
        return [
            row
            for row in rows
            if isinstance(row, dict) and is_custom_bread_program(device, row)
        ]

    def _check_query_available(self) -> None:
        if self._auth_failed:
            raise AuthenticationExpired
        if not self._entry_loaded:
            raise ControlError("entry_unavailable")

    @asynccontextmanager
    async def _device_query(self) -> AsyncIterator[None]:
        # Metadata requests do not participate in device write ordering.
        try:
            self._check_query_available()
            yield
            self._check_query_available()
        except AuthenticationExpired as err:
            await self._handle_auth_failure(err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="authentication_expired"
            ) from None
        except ControlError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=str(err)
            ) from None
        except CloudError as err:
            if isinstance(err, RateLimited):
                self._cancel_readbacks()
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="cloud_unavailable"
            ) from None

    async def async_list_programs(
        self, device: Device, source: str, page: int
    ) -> JsonObject:
        """List a device's App recipes or its saved programs on demand."""
        async with self._device_query():
            return await self._async_list_programs(device, source, page)

    async def _async_list_programs(
        self, device: Device, source: str, page: int
    ) -> JsonObject:
        if source == "built_in" and device.product_id in BREAD_MENUS:
            return {"programs": bread_menu_catalog(device.product_id)}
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
        if source == "recipes" and device.product_id in {5, 6, *BREAD_MENUS}:
            data = await self.client.async_read(
                f"/recipe/product/{device.product_id}",
                {"page": str(page), "pageSize": "6"},
            )
            rows = data.get("records")
            if not isinstance(rows, list):
                raise InvalidResponse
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
                if (slot := custom_bread_slot(row.get("code"))) is None:
                    continue
                program["slot"] = slot
            programs.append(program)
        return {"programs": programs}

    async def async_baking_history(self, device: Device, page: int) -> JsonObject:
        """Fetch one page of the oven history without private media sources."""
        async with self._device_query():
            path, query = baking_history_request(device, page)
            data = await self.client.async_read(path, query)
            reading = (
                self.data.get(device.id)
                if self.data and self.last_update_success
                else None
            )
            return {"records": read_baking_history(data, reading)}

    async def async_coffee_statistics(self, device: Device, month: str) -> JsonObject:
        """Fetch the counters and the App's monthly activity calendar on demand."""
        async with self._device_query():
            record_path, log_path, query = coffee_statistics_request(device, month)
            record = await self.client.async_read(record_path)
            self._check_query_available()
            log = await self.client.async_read_list(log_path, query)
            return read_coffee_statistics(record, log, month)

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
            async with self._device_locks[device.id]:
                if not permitted():
                    return None
                reading = await self._async_read(device, publish=True)
                if not permitted():
                    return None
                quality = self.config_entry.options.get(
                    CONF_CAMERA_RESOLUTION, DEFAULT_CAMERA_RESOLUTION
                )
                path, query = live_stream_request(
                    device, reading, CAMERA_RESOLUTIONS[quality]
                )
            # The live endpoint can stall while other operations update the bake.
            source = await self.client.async_read(path, query)
            async with self._device_locks[device.id]:
                if not permitted():
                    return None
                live_stream_request(
                    device, await self._async_read(device, publish=True)
                )
                if permitted():
                    return read_live_stream(source)
        except AuthenticationExpired as err:
            await self._handle_auth_failure(err)
        except (CloudError, ControlError):
            pass
        return None
