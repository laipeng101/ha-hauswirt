"""Cloud device profile for the i7 oven (product ID 5)."""

from dataclasses import dataclass, replace
from functools import partial

from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Profile,
    Reading,
    Request,
    SensorSpec,
    SwitchSpec,
    as_id,
    as_int,
    as_object,
)
from .oven import (
    BACK,
    BOTTOM,
    NO_HISTORY,
    OVEN_CYCLE,
    OVEN_FIELDS,
    OVEN_READY,
    OVEN_STATES,
    RECIPE_READY,
    TOP,
    Program,
    active_program,
    read_oven,
    recipe_command,
)

PROGRAMS = (
    Program(1, "top_bottom", "上下管", (TOP, BOTTOM), 60, 230, 180, 30),
    Program(2, "convection", "风炉", (BACK,), 60, 230, 180, 30),
    Program(4, "proof", "发酵", (BOTTOM,), 28, 50, 28, 60, 1, 10, 720, True, False),
    Program(7, "top", "单上管", (TOP,), 60, 200, 180, 30),
    Program(8, "bottom", "单下管", (BOTTOM,), 60, 200, 180, 30),
    Program(51, "chiffon", "戚风", (TOP, BOTTOM), 120, 180, 145, 50),
    Program(52, "toast", "吐司", (TOP, BOTTOM), 150, 210, 185, 30),
    Program(53, "cookies", "饼干", (BACK,), 130, 190, 155, 15),
    Program(54, "dinner_rolls", "小餐包", (TOP, BOTTOM), 160, 210, 180, 15),
    Program(55, "chinese_pastry", "中式酥", (BACK,), 130, 170, 150, 30),
    Program(56, "artisan_bread", "欧包", (TOP, BOTTOM), 190, 230, 210, 15),
    Program(57, "croissants", "牛角包", (BACK,), 160, 200, 180, 25),
    Program(58, "dehydrate", "果干", (BACK,), 30, 90, 64, 420, 1, 30, 900, True, False),
    Program(59, "air_fry", "空气炸", (BACK,), 150, 230, 180, 15),
)
PROGRAMS_BY_ID = {program.id: program for program in PROGRAMS}
PROGRAMS_BY_KEY = {program.key: program for program in PROGRAMS}
SKIP_STATES = frozenset(("preheating",))
ADJUST_STATES = frozenset(("baking", "paused"))
EDIT_STATES = SKIP_STATES | ADJUST_STATES
EXPECTED_ACTIVE_SETTINGS = "_expected_active_settings"


@dataclass(frozen=True, slots=True)
class ActiveSettings:
    """The reported program and setpoints that the device page can edit."""

    program: Program
    status: str
    values: dict[str, int]
    history_code: str | None
    relation_id: str | None


def active_settings(reading: Reading | None) -> ActiveSettings | None:
    """Identify the active draft's source without its changing countdown."""
    if (
        reading is None
        or reading.online is not True
        or reading.status not in EDIT_STATES
    ):
        return None
    bake = as_object(reading.raw.get("bakeParam"))
    mode = as_int(bake.get("bakeMode"))
    if mode is None or (program := PROGRAMS_BY_ID.get(mode)) is None:
        return None
    values = {
        zone: value
        for zone in program.zones
        if (value := as_int(reading.values.get(zone))) is not None
    }
    if (duration := as_int(reading.values.get("program_duration"))) is not None:
        values["duration"] = duration
    return ActiveSettings(
        program,
        reading.status,
        values,
        as_id(bake.get("bakeHistoryCode")),
        as_id(bake.get("relationId")),
    )


def _program_command(
    device: Device, reading: Reading, params: JsonObject, *, action: str
) -> Request:
    """Translate a start, a skip-preheat or an adjustment."""
    if action == "start":
        program = PROGRAMS_BY_KEY.get(params.get("program"))
        if program is None:
            raise ControlError("invalid_parameters")
        details = program.details(params)
    else:
        if (
            expected := params.get(EXPECTED_ACTIVE_SETTINGS)
        ) is not None and expected != active_settings(reading):
            raise ControlError("invalid_state")
        program = active_program(reading, PROGRAMS_BY_ID)
        details = program.details(params, reading)

    if action == "adjust":
        path = "adjust"
        query = NO_HISTORY
    else:
        path = "bakeByManual"
        query = {
            **NO_HISTORY,
            "preHeatRequest": str(action == "start" and program.preheat).lower(),
        }
    return Request(
        f"/device/async/{device.id}/{path}",
        {"bakeDetails": details, "isPreheat": action != "skip"},
        query,
    )


def _simple_command(
    device: Device, _reading: Reading, _params: JsonObject, *, command: str
) -> Request:
    """Build the App's no-parameter oven controls."""
    if command == "finish":
        return Request(f"/device/{device.id}/finish", {"bakeHistoryId": ""})
    return Request(
        f"/device/async/{device.id}/{command}", {"bakeHistoryId": ""}, NO_HISTORY
    )


def _lamp(
    device: Device, _reading: Reading, _params: JsonObject, *, on: bool
) -> Request:
    """Set the oven lamp to the requested state."""
    return Request(f"/device/async/{device.id}/light", {"lampSwitch": on})


def _recipe(device: Device, reading: Reading, data: JsonObject) -> Request:
    return recipe_command(device, reading, data, PROGRAMS_BY_ID)


def _read(data: JsonObject) -> Reading:
    return read_oven(data, PROGRAMS_BY_ID)


_LAMP_STATES = frozenset(
    ("sleeping", "preheating", "baking", "paused", "finished", "standby")
)
_LAMP_CONTROL = Control(partial(_lamp, on=True), _LAMP_STATES, button=False)
PROFILE = Profile(
    "i7",
    "device",
    OVEN_STATES,
    _read,
    sensors=(
        *OVEN_FIELDS,
        SensorSpec("program", "enum", tuple(PROGRAMS_BY_KEY)),
    ),
    controls={
        "lamp_on": _LAMP_CONTROL,
        "lamp_off": replace(_LAMP_CONTROL, build=partial(_lamp, on=False)),
        "stop": Control(
            partial(_simple_command, command="stop"),
            frozenset(("preheating", "baking", "paused")),
        ),
        "pause": Control(
            partial(_simple_command, command="pause"), frozenset(("baking",))
        ),
        "resume": Control(
            partial(_simple_command, command="continue"),
            frozenset(("paused",)),
            heating=True,
            transition=True,
        ),
        "finish": Control(
            partial(_simple_command, command="finish"), frozenset(("finished",))
        ),
        "start_oven_program": Control(
            partial(_program_command, action="start"),
            OVEN_READY,
            heating=True,
            transition=True,
            button=False,
        ),
        "skip_preheat": Control(
            partial(_program_command, action="skip"),
            SKIP_STATES,
            heating=True,
            transition=True,
            button=False,
        ),
        "adjust_oven_program": Control(
            partial(_program_command, action="adjust"),
            ADJUST_STATES,
            heating=True,
            button=False,
        ),
        "start_recipe": Control(
            _recipe, RECIPE_READY, heating=True, transition=True, button=False
        ),
    },
    switches=(SwitchSpec("lamp", "lamp_on", "lamp_off", track_reversal=True),),
    cycle_states=OVEN_CYCLE,
    has_faults=True,
)
