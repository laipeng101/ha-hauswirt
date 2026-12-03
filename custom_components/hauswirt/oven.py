"""State and program wire formats shared by the Hauswirt ovens."""

from collections.abc import Mapping
from dataclasses import dataclass

from .device import (
    ControlError,
    Device,
    JsonObject,
    Reading,
    Request,
    SensorSpec,
    as_bool,
    as_id,
    as_int,
    as_object,
    as_text,
    oven_faults,
)

OVEN_STATES = (
    "offline",
    "sleeping",
    "scheduled",
    "keep_warm",
    "preheating",
    "preheated",
    "baking",
    "paused",
    "finished",
    "standby",
)
OVEN_CYCLE = frozenset(("keep_warm", "preheating", "preheated", "baking", "paused"))
OVEN_READY = frozenset(("sleeping", "standby"))
RECIPE_READY = OVEN_READY | {"finished"}
TOP = "top_temperature"
BOTTOM = "bottom_temperature"
BACK = "back_temperature"
ZONE_NAMES = {TOP: "上管温度", BOTTOM: "下管温度", BACK: "后管温度"}
TEMP_FIELDS = {
    TOP: "topTemperature",
    BOTTOM: "downTemperature",
    BACK: "backTemperature",
}
OVEN_FIELDS = (
    SensorSpec("remaining", "duration"),
    SensorSpec("program_duration", "minutes"),
    *(SensorSpec(zone, "temperature") for zone in ZONE_NAMES),
)
NO_HISTORY = {"isNeedHistory": "false"}


@dataclass(frozen=True, slots=True)
class Program:
    """One program and the constraints enforced by its App controls."""

    id: int
    key: str
    name: str
    zones: tuple[str, ...]
    minimum: int
    maximum: int
    temperature: int
    duration: int
    temperature_step: int = 5
    minimum_duration: int = 1
    maximum_duration: int = 120
    segmented: bool = False
    preheat: bool = True
    linked_temperatures: bool = False

    def temperature_valid(self, value: int) -> bool:
        """Check the permitted setpoints for any active zone."""
        return (
            self.minimum <= value <= self.maximum
            and (value - self.minimum) % self.temperature_step == 0
        )

    def duration_valid(self, value: int) -> bool:
        """Check the program's minute range and the App's segmented ruler."""
        return self.minimum_duration <= value <= self.maximum_duration and (
            not self.segmented or value % (10 if value <= 120 else 30) == 0
        )

    def duration_options(self) -> list[int] | None:
        """Return discrete choices for modes with a segmented time scale."""
        if not self.segmented:
            return None
        return [
            minutes
            for minutes in range(self.minimum_duration, self.maximum_duration + 1)
            if self.duration_valid(minutes)
        ]

    def details(
        self,
        params: JsonObject,
        reading: Reading | None = None,
        *,
        name: str | None = None,
    ) -> list[JsonObject]:
        """Build bake details using minutes and the active heater zones."""
        if any(
            params.get(zone) is not None
            for zone in ZONE_NAMES
            if zone not in self.zones
        ):
            raise ControlError("invalid_parameters")
        if reading is None:
            raw_temperatures = {
                zone: params.get(zone, self.temperature) for zone in self.zones
            }
        else:
            raw_temperatures = {
                zone: params.get(zone, reading.values.get(zone)) for zone in self.zones
            }
        if self.linked_temperatures:
            supplied = {as_int(params[zone]) for zone in self.zones if zone in params}
            linked = supplied or set(raw_temperatures.values())
            if len(linked) != 1:
                raise ControlError("invalid_parameters")
            raw_temperatures = dict.fromkeys(self.zones, next(iter(linked)))

        fields: dict[str, int] = {}
        for zone, raw in raw_temperatures.items():
            value = as_int(raw)
            if value is None or not self.temperature_valid(value):
                raise ControlError("invalid_parameters")
            fields[ZONE_NAMES[zone]] = value

        duration = as_int(
            params.get("duration", self.duration if reading is None else None)
        )
        if duration is None or not self.duration_valid(duration):
            raise ControlError("invalid_parameters")
        fields["时间"] = duration
        identity = {"productModeId": self.id, "productModeName": name or self.name}
        return [
            {
                **identity,
                "detailParams": [
                    {**identity, "productModeParamId": 0, "name": field, "value": value}
                    for field, value in fields.items()
                ],
            }
        ]


def oven_state(raw: object) -> str | None:
    """Read the documented 0–9 oven states."""
    number = as_int(raw)
    if number is not None and 0 <= number < len(OVEN_STATES):
        return OVEN_STATES[number]
    return None


def read_oven(data: JsonObject, programs: Mapping[int, Program]) -> Reading:
    """Read oven status and setpoints from the HTTP detail response."""
    bake = as_object(data.get("bakeParam"))
    state = oven_state(bake.get("workState"))
    # The outer status is a separate guard in the recipe UI. It can still
    # establish offline when an offline response omits the bake parameters.
    if state is None and oven_state(data.get("status")) == "offline":
        state = "offline"
    program = programs.get(as_int(bake.get("bakeMode")) or 0)
    remaining = as_int(bake.get("remainingWorkTime"))
    if remaining is None:
        remaining = as_int(data.get("remainingWorkTime"))
    # The program setting is in minutes. The countdown is in seconds.
    program_duration = as_int(bake.get("workTime"))
    values = {
        "program": program.key if program else None,
        "remaining": remaining if remaining is not None and remaining >= 0 else None,
        "program_duration": (
            program_duration
            if program_duration is not None and program_duration > 0
            else None
        ),
        "lamp": as_bool(data.get("lampSwitch")),
    }
    for zone, field in TEMP_FIELDS.items():
        temperature = as_int(bake.get(field))
        values[zone] = (
            temperature
            if temperature and (not program or zone in program.zones)
            else None
        )
    return Reading(
        status=state,
        online=None if state is None else state != "offline",
        values=values,
        faults=oven_faults(data.get("error")),
        raw=data,
    )


def active_program(reading: Reading, programs: Mapping[int, Program]) -> Program:
    """Resolve the current program using the most recent device response."""
    mode = as_int(as_object(reading.raw.get("bakeParam")).get("bakeMode"))
    if (program := programs.get(mode or 0)) is not None:
        return program
    raise ControlError("invalid_state")


def oven_recipe_ready(reading: Reading | None) -> bool:
    """Check the outer device status required by the App's recipe action."""
    return reading is not None and oven_state(reading.raw.get("status")) in RECIPE_READY


def recipe_command(
    device: Device,
    reading: Reading,
    data: JsonObject,
    programs: Mapping[int, Program],
    *,
    continue_preheat: bool = False,
) -> Request:
    """Build the App's one-touch oven recipe from the factory program."""
    if not continue_preheat and not oven_recipe_ready(reading):
        raise ControlError("invalid_state")
    recipe_id = as_id(data.get("recipe_id"))
    recipe = as_object(data.get("recipe"))
    name = as_text(recipe.get("title"))
    products = recipe.get("products")
    if (
        not recipe_id
        or as_id(recipe.get("id")) != recipe_id
        or not name
        or not isinstance(products, list)
        or not any(
            as_int(as_object(product).get("id")) == device.product_id
            for product in products
        )
    ):
        raise ControlError("invalid_recipe")
    metadata = as_object(as_object(data.get("recipe_program")).get("program"))
    preheat = as_bool(metadata.get("isPreheat"))
    steps = metadata.get("steps")
    if preheat is None or not isinstance(steps, list) or not steps:
        raise ControlError("invalid_recipe")
    step = as_object(steps[0])
    mode = as_int(step.get("bakeModeId"))
    program = programs.get(mode or 0)
    mode_name = as_text(step.get("bakeModeName"))
    params = step.get("params")
    if not program or not mode_name or not isinstance(params, list):
        raise ControlError("invalid_recipe")

    names = {label: key for key, label in ZONE_NAMES.items() if key in program.zones}
    names["时间"] = "duration"
    values: JsonObject = {}
    for item in params:
        param = as_object(item)
        label = as_text(param.get("name"))
        if label in names:
            key = names[label]
            if key in values or (value := as_int(param.get("value"))) is None:
                raise ControlError("invalid_recipe")
            values[key] = value
    if set(values) != set(names.values()):
        raise ControlError("invalid_recipe")
    source = None
    if continue_preheat:
        bake = as_object(reading.raw.get("bakeParam"))
        if (
            as_id(bake.get("relationId")) != recipe_id
            or as_int(bake.get("bakeMode")) != program.id
        ):
            raise ControlError("invalid_state")
        values = {"duration": as_int(bake.get("workTime"))}
        source = reading
    try:
        details = program.details(values, source, name=mode_name)
    except ControlError:
        raise ControlError("invalid_recipe") from None
    return Request(
        f"/device/async/{device.id}/bakeByRecipe",
        {
            "recipeName": name,
            "recipeId": recipe.get("id"),
            "isPreheat": preheat,
            "bakeDetails": details,
        },
        {
            "preHeatRequest": str(preheat and not continue_preheat).lower(),
            "isNeedHistory": "true",
        },
    )
