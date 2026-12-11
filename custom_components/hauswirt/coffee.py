"""Coffee machine profiles for product IDs 9, 11, and 85."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import partial

from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Profile,
    Reading,
    Request,
    SensorKind,
    SensorSpec,
    SwitchSpec,
    as_bool,
    as_int,
    as_object,
)

_C5 = 9
_C9 = 11
_C6_PRO = 85
_WRITE_MODES = {_C5: 15, _C9: 1115, _C6_PRO: 1101}
_STATES = {
    -1: "fault",
    0: "offline",
    1: "sleeping",
    2: "scheduled",
    3: "keep_warm",
    4: "preheating",
    5: "preheated",
    6: "baking",
    7: "paused",
    8: "finished",
    9: "standby",
    10: "not_activated",
    11: "disabled",
    12: "kneading",
    13: "resting",
    14: "mixing",
    15: "fermenting",
    16: "automatic_addition",
    17: "manual_addition",
    18: "adding_yeast",
    19: "manual_operation",
    20: "extended_cycle",
    21: "configuring",
    22: "operation_error",
    23: "preinfusion",
    24: "extracting",
    25: "dispensing_hot_water",
}
_SETTING_STATES = frozenset(_STATES.values()) - {
    "fault",
    "offline",
    "not_activated",
    "disabled",
    "operation_error",
}
_HEATER_START_STATES = frozenset(("sleeping", "standby", "preheated", "finished"))
_CYCLE_STATES = frozenset(("preinfusion", "extracting", "dispensing_hot_water"))
_GRINDER = (
    "standby",
    "running",
    "paused",
    "bean_hopper_missing",
    "motor_jammed",
    "finished",
)
_PREHEAT = {"off": 0, "once": 1, "daily": 2}
_SCHEDULE = {"daily": 0, "weekdays": 1, "weekends": 2, "custom": 3, "not_set": 5}
_PRIORITY = {"coffee": 0, "steam": 1}
_SCHEDULE_PREFIXES = {"on": "appointmentPowerOn", "off": "appointmentPowerOff"}
_POWER_ON_TIMER_SWITCH = f"{_SCHEDULE_PREFIXES['on']}Switch"
_POWER_OFF_TIMER_SWITCH = f"{_SCHEDULE_PREFIXES['off']}Switch"
_C6_TIMER_FIELDS = ("Cycle", "Hour", "Min", "CustomDays", "Switch")
_C6_SWITCH_FIELDS = {
    "powerState",
    *(f"{prefix}Switch" for prefix in _SCHEDULE_PREFIXES.values()),
}
_C9_TIMER_FIELDS = ("appointmentType", "appointmentTimeHour", "appointmentTimeMin")
_STANDBY_MINUTES = (0, *range(30, 181, 10))
_HOURS = range(24)
_MINUTES = range(60)
_DAY_MASKS = range(1, 128)


@dataclass(frozen=True, slots=True)
class _Setting:
    field: str
    kind: SensorKind
    allowed: range | tuple[int, ...]
    offset: int = 0
    writable: bool = True
    indexed: bool = False


_C5_SETTINGS = {
    "coffee_temperature_level": _Setting("coffeeTemp", "count", (1, 2, 3, 4), -1),
    "grind_single_seconds": _Setting("grindTimeSingle", "duration", range(1, 31)),
    "grind_double_seconds": _Setting("grindTimeDouble", "duration", range(1, 31)),
    "espresso_single_ml": _Setting("amountSingleIta", "volume", range(15, 41)),
    "espresso_double_ml": _Setting("amountDoubleIta", "volume", range(30, 71)),
    "americano_single_espresso_ml": _Setting(
        "amountSingleAme", "volume", range(15, 41)
    ),
    "americano_single_water_ml": _Setting(
        "amountSingleAmeWater", "volume", range(50, 201)
    ),
    "americano_double_espresso_ml": _Setting(
        "amountDoubleAme", "volume", range(30, 71)
    ),
    "americano_double_water_ml": _Setting(
        "amountDoubleAmeWater", "volume", range(100, 301)
    ),
    "preinfusion_seconds": _Setting("preSoakingTime", "duration", range(11)),
    "hot_water_ml": _Setting("amountWater", "volume", range(100, 301, 10)),
    "milk_target_temperature": _Setting("milkTemp", "temperature", range(60, 81)),
}
_C9_SETTINGS = {
    "coffee_temperature": _Setting("coffeeTemp", "temperature", range(80, 106)),
    "steam_target_temperature": _Setting("steamTemp", "temperature", range(110, 136)),
    "preinfusion_seconds": _Setting("preSoakingTime", "duration", range(31)),
    "preinfusion_wait_seconds": _Setting(
        "preSoakingWaitingTime", "duration", range(31)
    ),
    "sleep_minutes": _Setting("sleepTime", "minutes", _STANDBY_MINUTES),
}
_C6_SETTINGS = {
    **_C9_SETTINGS,
    "coffee_temperature": _Setting("coffeeTemp", "temperature", (90, 93, 96)),
    "preinfusion_wait_seconds": replace(
        _C9_SETTINGS["preinfusion_wait_seconds"], writable=False
    ),
    # C6 Pro sends the position in the standby-time picker.
    "sleep_minutes": replace(_C9_SETTINGS["sleep_minutes"], indexed=True),
}
_SETTINGS = {_C5: _C5_SETTINGS, _C9: _C9_SETTINGS, _C6_PRO: _C6_SETTINGS}
_C5_C9_FAULTS = {1: "H01", 2: "H02", 61: "H61", 62: "H62", 16: "U16", 50: "U50"}
_C6_FAULTS = {
    1: "coffee_boiler_temperature_sensor",
    2: "steam_boiler_temperature_sensor",
    3: "water_tank_empty",
    4: "steam_boiler_probe",
    5: "communication_error",
}
_STATISTICS_COUNTS = {
    "steam_count": "steamCount",
    "grind_single_count": "grindSingle",
    "grind_double_count": "grindDouble",
    "americano_single_count": "extractSingleAme",
    "americano_double_count": "extractDoubleAme",
    "espresso_single_count": "extractSingleIta",
    "espresso_double_count": "extractDoubleIta",
    "hot_water_count": "extractWater",
}


def _properties(data: JsonObject, model: int) -> JsonObject:
    """Prefer C6 Pro's named parameter array for fields the App reads there."""
    params = data.get("param")
    if model != _C6_PRO or not isinstance(params, list):
        return data
    values = dict(data)
    # The App uses find(), so the first matching parameter is authoritative.
    for parameter in reversed(params):
        item = as_object(parameter)
        if isinstance(name := item.get("name"), str) and item.get("value") is not None:
            values[name] = item["value"]
    return values


def _property_value(model: int, field: str, value: object) -> int | None:
    if model == _C6_PRO and field in _C6_SWITCH_FIELDS:
        enabled = as_bool(value)
        return int(enabled) if enabled is not None else None
    return as_int(value)


def reported_properties_match(
    device: Device,
    reading: Reading,
    expected: Mapping[str, int],
    *,
    pending_off_field: str | None = None,
) -> bool:
    """Confirm that a direct read reports the coffee properties sent earlier."""
    if pending_off_field == "coffee_power" and expected.get("powerState") == 0:
        # An off reading can predate a queued on command during a reversal.
        return False
    fields = _properties(reading.raw, device.product_id)
    return all(
        _property_value(device.product_id, field, fields.get(field)) == value
        for field, value in expected.items()
    )


def pending_shutdown_schedule(
    expected: Mapping[str, int], protected: Mapping[str, int]
) -> dict[str, int]:
    """Carry a pending automatic shutdown into a protective write."""
    if protected.get(_POWER_OFF_TIMER_SWITCH) == 0:
        return {}
    return {
        field: value
        for field, value in expected.items()
        if field.startswith(_SCHEDULE_PREFIXES["off"])
    }


def schedule_property_group(field: str) -> str:
    """Group the fields of a timer under its enable property."""
    for prefix in _SCHEDULE_PREFIXES.values():
        if field.startswith(prefix):
            return f"{prefix}Switch"
    return field


def _choice(choices: Mapping[str, int], value: object) -> str | None:
    number = as_int(value)
    return next((key for key, code in choices.items() if code == number), None)


def _time(hour: object, minute: object) -> str | None:
    h, m = as_int(hour), as_int(minute)
    if h is not None and h in _HOURS and m is not None and m in _MINUTES:
        return f"{h:02d}:{m:02d}"
    return None


def _read_coffee(data: JsonObject, *, model: int) -> Reading:
    fields = _properties(data, model)
    state = _STATES.get(as_int(data.get("workState")))
    fault_code = as_int(fields.get("errCode", fields.get("errorCode")))
    errors = _C6_FAULTS if model == _C6_PRO else _C5_C9_FAULTS
    faults = (errors.get(fault_code, "unknown"),) if fault_code else ()
    if not faults and state == "fault":
        faults = ("unknown",)

    values = {}
    for key, setting in _SETTINGS[model].items():
        wire_value = as_int(fields.get(setting.field))
        if wire_value is None or wire_value < 0:
            continue
        if setting.indexed:
            if wire_value >= len(setting.allowed):
                continue
            value = setting.allowed[wire_value]
        else:
            value = wire_value - setting.offset
        if not setting.offset or value in setting.allowed:
            values[key] = value

    if model in (_C9, _C6_PRO):
        values["coffee_count"] = as_int(fields.get("coffeeCount"))

    if model in (_C5, _C9):
        grind = as_int(fields.get("grindState"))
        values["grinder_status"] = (
            _GRINDER[grind]
            if grind is not None and 0 <= grind < len(_GRINDER)
            else None
        )
        steam = as_int(fields.get("steamState"))
        if model == _C5:
            values["steam_status"] = {0: "standby", 1: "running"}.get(steam)
            values["preinfusion_wait_seconds"] = as_int(
                fields.get("preSoakingWaitingTime")
            )
        else:
            values["steam_heater_enabled"] = (
                steam in (0, 2, 3) if steam in range(4) else None
            )
            steam_status = {0: "off", 1: "off", 2: "preheating", 3: "standby"}.get(
                steam
            )
            values["steam_status"] = (
                state if state in ("offline", "sleeping") else steam_status
            )
            values["preheat_schedule_repeat"] = _choice(
                _PREHEAT, fields.get("appointmentType")
            )
            if values["preheat_schedule_repeat"] in ("once", "daily"):
                values["preheat_schedule_time"] = _time(
                    fields.get("appointmentTimeHour"), fields.get("appointmentTimeMin")
                )
    else:
        priority = _choice(_PRIORITY, fields.get("priorityMode"))
        values["priority_mode"] = priority
        values["coffee_power"] = as_bool(fields.get("powerState"))
        values["steam_temperature"] = as_int(fields.get("steamNTCTemp"))
        temperature_phase = {
            "preheating": "heating",
            "preheated": "heating",
            "baking": "heating",
            "standby": "ready",
        }.get(state)
        for boiler in _PRIORITY:
            if state == "offline" or (
                temperature_phase and priority and boiler != priority
            ):
                values[f"{boiler}_boiler_status"] = "off"
            elif boiler == priority:
                values[f"{boiler}_boiler_status"] = temperature_phase
        for direction, prefix in _SCHEDULE_PREFIXES.items():
            repeat = _choice(_SCHEDULE, fields.get(f"{prefix}Cycle"))
            values[f"power_{direction}_schedule_repeat"] = repeat
            values[f"power_{direction}_schedule_enabled"] = as_bool(
                fields.get(f"{prefix}Switch")
            )
            if repeat is not None and repeat != "not_set":
                values[f"power_{direction}_schedule_time"] = _time(
                    fields.get(f"{prefix}Hour"), fields.get(f"{prefix}Min")
                )
            if repeat == "custom":
                values[f"power_{direction}_schedule_days_mask"] = as_int(
                    fields.get(f"{prefix}CustomDays")
                )

    return Reading(
        state, None if state is None else state != "offline", values, faults, data
    )


def _property_request(device: Device, reading: Reading, changes: JsonObject) -> Request:
    """Apply one change to the parameter set the cloud endpoint expects."""
    model = device.product_id
    fields = _properties(reading.raw, model)
    required = {setting.field for setting in _SETTINGS[model].values()}
    required.add("preSoakingWaitingTime")
    commands: JsonObject = {"mode": _WRITE_MODES[model]}
    extras: tuple[str, ...] = ()
    if model == _C9:
        extras = _C9_TIMER_FIELDS
        commands.update(coffeeSwitch=3, steamState=3)
    if model == _C6_PRO:
        required.update(("powerState", "priorityMode"))
        extras = tuple(
            f"{prefix}{suffix}"
            for prefix in _SCHEDULE_PREFIXES.values()
            for suffix in _C6_TIMER_FIELDS
        )
        scene = fields.get("sence")
        if not isinstance(scene, str):
            raise ControlError("invalid_state")
        commands.update(coffeeSwitch=3, steamState=3, scene=scene)

    for field in (*sorted(required), *extras):
        raw_value = changes[field] if field in changes else fields.get(field)
        value = _property_value(model, field, raw_value)
        if value is None or value < 0:
            if field in required:
                raise ControlError("invalid_state")
        else:
            commands[field] = value
    commands.update(changes)

    if model == _C9:
        repeat = _choice(_PREHEAT, commands.get("appointmentType"))
        if repeat is None:
            raise ControlError("invalid_state")
        schedule_time = _time(
            commands.get("appointmentTimeHour"), commands.get("appointmentTimeMin")
        )
        if schedule_time is None:
            if repeat != "off":
                raise ControlError("invalid_state")
            commands.pop("appointmentTimeHour", None)
            commands.pop("appointmentTimeMin", None)
    if model == _C6_PRO:
        if commands["priorityMode"] not in _PRIORITY.values() or commands[
            "powerState"
        ] not in (0, 1):
            raise ControlError("invalid_state")
        for prefix in _SCHEDULE_PREFIXES.values():
            if as_bool(commands.get(f"{prefix}Switch")) is None:
                raise ControlError("invalid_state")
            if commands[f"{prefix}Switch"]:
                cycle = _choice(_SCHEDULE, commands.get(f"{prefix}Cycle"))
                if (
                    cycle in (None, "not_set")
                    or _time(
                        commands.get(f"{prefix}Hour"), commands.get(f"{prefix}Min")
                    )
                    is None
                    or (
                        cycle == "custom"
                        and commands.get(f"{prefix}CustomDays") not in _DAY_MASKS
                    )
                ):
                    raise ControlError("invalid_state")
    return Request(f"/coffee/{device.id}/property", commands)


def _set_settings(device: Device, reading: Reading, params: JsonObject) -> Request:
    settings = _SETTINGS[device.product_id]
    changes = {}
    for key, raw_value in params.items():
        if key == "priority_mode" and device.product_id == _C6_PRO:
            if not isinstance(raw_value, str) or raw_value not in _PRIORITY:
                raise ControlError("invalid_parameters")
            if not coffee_priority_available(reading):
                raise ControlError("invalid_state")
            changes["priorityMode"] = _PRIORITY[raw_value]
            continue
        spec = settings.get(key)
        number = as_int(raw_value)
        if spec is None or not spec.writable or number not in spec.allowed:
            raise ControlError("invalid_parameters")
        changes[spec.field] = (
            spec.allowed.index(number) if spec.indexed else number + spec.offset
        )

    if not changes:
        raise ControlError("invalid_parameters")
    return replace(
        _property_request(device, reading, changes), confirmation_properties=changes
    )


def _set_preheat(device: Device, reading: Reading, params: JsonObject) -> Request:
    repeat = params.get("repeat")
    hour, minute = as_int(params.get("hour")), as_int(params.get("minute"))
    if (
        not isinstance(repeat, str)
        or repeat not in _PREHEAT
        or params.keys() - {"repeat", "hour", "minute"}
    ):
        raise ControlError("invalid_parameters")
    changes = {"appointmentType": _PREHEAT[repeat]}
    if repeat != "off" or "hour" in params or "minute" in params:
        if hour not in _HOURS or minute not in _MINUTES:
            raise ControlError("invalid_parameters")
        changes.update(appointmentTimeHour=hour, appointmentTimeMin=minute)
    request = _property_request(device, reading, changes)
    if repeat == "off":
        return replace(
            request, retained_properties={"appointmentType": _PREHEAT[repeat]}
        )
    return replace(
        request, confirmation_properties=changes, confirmation_group="appointmentType"
    )


def _switch(
    device: Device, reading: Reading, _params: JsonObject, *, field: str, value: int
) -> Request:
    if value == 1 and field in (_POWER_ON_TIMER_SWITCH, _POWER_OFF_TIMER_SWITCH):
        prefix = field.removesuffix("Switch")
        fields = _properties(reading.raw, device.product_id)
        if _choice(_SCHEDULE, fields.get(f"{prefix}Cycle")) in (None, "not_set"):
            raise ControlError("invalid_state")
    changes = {field: value}
    request = _property_request(device, reading, changes)
    if value == 0 and field in (
        "powerState",
        _POWER_ON_TIMER_SWITCH,
        _POWER_OFF_TIMER_SWITCH,
    ):
        return replace(request, retained_properties=changes)
    if value == 1 and field in (_POWER_ON_TIMER_SWITCH, _POWER_OFF_TIMER_SWITCH):
        return replace(
            request,
            confirmation_properties=changes,
            confirmation_group=field,
        )
    return request


def _set_power_schedule(
    device: Device, reading: Reading, params: JsonObject
) -> Request:
    direction, repeat = params.get("power"), params.get("repeat")
    hour, minute = as_int(params.get("hour")), as_int(params.get("minute"))
    days = as_int(params.get("days_mask", 0))
    if (
        not isinstance(direction, str)
        or direction not in _SCHEDULE_PREFIXES
        or not isinstance(repeat, str)
        or repeat not in _SCHEDULE
        or repeat == "not_set"
        or hour not in _HOURS
        or minute not in _MINUTES
        or (days not in _DAY_MASKS if repeat == "custom" else days != 0)
        or params.keys() - {"power", "repeat", "hour", "minute", "days_mask"}
    ):
        raise ControlError("invalid_parameters")
    prefix = _SCHEDULE_PREFIXES[direction]
    changes = {
        f"{prefix}Cycle": _SCHEDULE[repeat],
        f"{prefix}Hour": hour,
        f"{prefix}Min": minute,
        f"{prefix}CustomDays": days,
        f"{prefix}Switch": 1,
    }
    confirmed = (
        changes
        if repeat == "custom"
        else {
            key: value for key, value in changes.items() if key != f"{prefix}CustomDays"
        }
    )
    return replace(
        _property_request(device, reading, changes),
        confirmation_properties=confirmed,
        confirmation_group=f"{prefix}Switch",
    )


def _clear_power_schedule(
    device: Device, reading: Reading, params: JsonObject
) -> Request:
    direction = params.get("power")
    if (
        not isinstance(direction, str)
        or direction not in _SCHEDULE_PREFIXES
        or params.keys() != {"power"}
    ):
        raise ControlError("invalid_parameters")
    prefix = _SCHEDULE_PREFIXES[direction]
    changes = {f"{prefix}Cycle": _SCHEDULE["not_set"], f"{prefix}Switch": 0}
    return replace(
        _property_request(device, reading, changes), retained_properties=changes
    )


def _setting_sensors(model: int) -> tuple[SensorSpec, ...]:
    return tuple(
        SensorSpec(key, setting.kind) for key, setting in _SETTINGS[model].items()
    )


def coffee_numbers(model: int) -> Iterator[tuple[str, SensorKind, range]]:
    """Yield writable settings with a regular range of device values."""
    for key, setting in _SETTINGS.get(model, {}).items():
        if setting.writable and isinstance(setting.allowed, range):
            yield key, setting.kind, setting.allowed


def coffee_selects(model: int) -> dict[str, tuple[str, ...]]:
    """Return writable settings that offer a fixed list of choices."""
    options = {
        key: tuple(map(str, setting.allowed))
        for key, setting in _SETTINGS.get(model, {}).items()
        if setting.writable and isinstance(setting.allowed, tuple)
    }
    if model == _C6_PRO:
        options["priority_mode"] = tuple(_PRIORITY)
    return options


def coffee_priority_available(reading: Reading) -> bool:
    """Check the device phase in which the App allows boiler priority changes."""
    return reading.status in _HEATER_START_STATES


def supports_coffee_statistics(device: Device) -> bool:
    """Return whether the App has a statistics page for this machine."""
    return device.product_id in (_C5, _C9)


def coffee_statistics_request(
    device: Device, month: str
) -> tuple[str, str, dict[str, str]]:
    """Build the App's GET /record and GET /log?month=YYYYMM for a YYYY-MM month."""
    if not supports_coffee_statistics(device) or not isinstance(month, str):
        raise ControlError("invalid_parameters")
    if len(month) != 7:
        raise ControlError("invalid_parameters")
    try:
        date.fromisoformat(f"{month}-01")
    except ValueError:
        raise ControlError("invalid_parameters") from None

    path = f"/coffee/{device.id}"
    return f"{path}/record", f"{path}/log", {"month": month.replace("-", "")}


def read_coffee_statistics(
    record: JsonObject, log: Sequence[object], month: str
) -> JsonObject:
    """Read the App's operation counts and marked dates for a validated month."""
    counts = {
        key: value
        for key, field in _STATISTICS_COUNTS.items()
        if (value := as_int(record.get(field))) is not None and value >= 0
    }
    for total, fields in (
        ("grind_count", ("grind_single_count", "grind_double_count")),
        (
            "extraction_count",
            (
                "americano_single_count",
                "americano_double_count",
                "espresso_single_count",
                "espresso_double_count",
            ),
        ),
    ):
        if all(field in counts for field in fields):
            counts[total] = sum(counts[field] for field in fields)

    dates = set()
    prefix = f"{month}-"
    for value in log:
        if not isinstance(value, str) or not value.startswith(prefix):
            continue
        try:
            day = date.fromisoformat(value)
        except ValueError:
            continue
        if day.isoformat() == value:
            dates.add(value)

    return {"month": month, "counts": counts, "dates": sorted(dates)}


PROFILES = {
    _C5: Profile(
        "C5",
        "coffee",
        tuple(_STATES.values()),
        partial(_read_coffee, model=_C5),
        sensors=(
            *_setting_sensors(_C5),
            SensorSpec("preinfusion_wait_seconds", "duration"),
            SensorSpec("grinder_status", "enum", _GRINDER),
            SensorSpec("steam_status", "enum", ("standby", "running")),
        ),
        controls={
            "set_coffee_settings": Control(_set_settings, _SETTING_STATES, button=False)
        },
        cycle_states=_CYCLE_STATES,
        has_faults=True,
    ),
    _C9: Profile(
        "C9",
        "coffee",
        tuple(_STATES.values()),
        partial(_read_coffee, model=_C9),
        sensors=(
            *_setting_sensors(_C9),
            SensorSpec("coffee_count", "count"),
            SensorSpec("grinder_status", "enum", _GRINDER),
            SensorSpec(
                "steam_status",
                "enum",
                ("offline", "sleeping", "off", "preheating", "standby"),
            ),
            SensorSpec("preheat_schedule_repeat", "enum", tuple(_PREHEAT)),
            SensorSpec("preheat_schedule_time"),
        ),
        controls={
            "set_coffee_settings": Control(
                _set_settings, _SETTING_STATES, heating=True, button=False
            ),
            "set_coffee_preheat": Control(
                _set_preheat,
                _SETTING_STATES,
                heating=True,
                button=False,
                heating_unless={"repeat": "off"},
            ),
            "steam_heater_on": Control(
                partial(_switch, field="steamState", value=0),
                _HEATER_START_STATES,
                heating=True,
                transition=True,
                button=False,
                transition_key="steam_heater_enabled",
            ),
            "steam_heater_off": Control(
                partial(_switch, field="steamState", value=1),
                _SETTING_STATES,
                transition=True,
                button=False,
                transition_key="steam_heater_enabled",
            ),
        },
        switches=(
            SwitchSpec("steam_heater_enabled", "steam_heater_on", "steam_heater_off"),
        ),
        cycle_states=_CYCLE_STATES,
        has_faults=True,
    ),
    _C6_PRO: Profile(
        "C6 Pro",
        "coffee",
        tuple(_STATES.values()),
        partial(_read_coffee, model=_C6_PRO),
        sensors=(
            *_setting_sensors(_C6_PRO),
            SensorSpec("priority_mode", "enum", tuple(_PRIORITY)),
            SensorSpec("steam_temperature", "temperature"),
            SensorSpec("coffee_count", "count"),
            *(
                SensorSpec(
                    f"{boiler}_boiler_status", "enum", ("off", "heating", "ready")
                )
                for boiler in _PRIORITY
            ),
            *(
                sensor
                for direction in _SCHEDULE_PREFIXES
                for sensor in (
                    SensorSpec(
                        f"power_{direction}_schedule_repeat", "enum", tuple(_SCHEDULE)
                    ),
                    SensorSpec(f"power_{direction}_schedule_time"),
                    SensorSpec(f"power_{direction}_schedule_days_mask", "count"),
                )
            ),
        ),
        controls={
            "set_coffee_settings": Control(
                _set_settings,
                _SETTING_STATES,
                heating=True,
                button=False,
            ),
            "set_coffee_power_schedule": Control(
                _set_power_schedule, _SETTING_STATES, heating=True, button=False
            ),
            "clear_coffee_power_schedule": Control(
                _clear_power_schedule, _SETTING_STATES, button=False
            ),
            "coffee_power_on": Control(
                partial(_switch, field="powerState", value=1),
                _HEATER_START_STATES,
                heating=True,
                transition=True,
                button=False,
                transition_key="coffee_power",
            ),
            "coffee_power_off": Control(
                partial(_switch, field="powerState", value=0),
                frozenset(("standby",)),
                transition=True,
                button=False,
                transition_key="coffee_power",
            ),
            **{
                f"power_{direction}_schedule_{operation}": Control(
                    partial(
                        _switch,
                        field=f"{prefix}Switch",
                        value=int(operation == "enable"),
                    ),
                    _SETTING_STATES,
                    heating=direction == "on" and operation == "enable",
                    button=False,
                )
                for direction, prefix in _SCHEDULE_PREFIXES.items()
                for operation in ("enable", "disable")
            },
        },
        switches=(
            SwitchSpec("coffee_power", "coffee_power_on", "coffee_power_off"),
            *(
                SwitchSpec(
                    f"power_{direction}_schedule_enabled",
                    f"power_{direction}_schedule_enable",
                    f"power_{direction}_schedule_disable",
                    property_field=f"{prefix}Switch",
                )
                for direction, prefix in _SCHEDULE_PREFIXES.items()
            ),
        ),
        cycle_states=_CYCLE_STATES,
        has_faults=True,
    ),
}
