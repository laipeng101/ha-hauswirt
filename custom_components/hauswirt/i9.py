"""Cloud contract for ovens that use the app's product 6 control page."""

from collections.abc import Callable
from dataclasses import replace
from urllib.parse import urlsplit

from .api import InvalidResponse
from .device import (
    Control,
    ControlError,
    Device,
    JsonObject,
    Profile,
    Reading,
    Request,
    SensorSpec,
    as_bool,
    as_id,
    as_int,
    as_object,
    as_text,
)
from .oven import (
    BACK,
    BOTTOM,
    OVEN_CYCLE,
    OVEN_FIELDS,
    OVEN_READY,
    OVEN_STATES,
    RECIPE_READY,
    TOP,
    ZONE_NAMES,
    Program,
    active_program,
    oven_state,
    read_oven,
    recipe_command,
)

PROGRAMS = (
    Program(1, "top_bottom", "上下管", (TOP, BOTTOM), 60, 230, 180, 30),
    Program(2, "convection", "风炉", (BACK,), 60, 230, 180, 30),
    Program(3, "air_fry", "空气炸", (BACK,), 60, 230, 180, 30),
    Program(7, "top", "单上管", (TOP,), 60, 200, 100, 30),
    Program(8, "bottom", "单下管", (BOTTOM,), 60, 200, 180, 30),
    Program(
        4,
        "proof",
        "发酵",
        (BOTTOM,),
        28,
        50,
        35,
        60,
        temperature_step=1,
        minimum_duration=10,
        maximum_duration=720,
        segmented=True,
        preheat=False,
    ),
    Program(
        5,
        "defrost",
        "解冻",
        (TOP, BOTTOM),
        40,
        80,
        60,
        20,
        temperature_step=1,
        preheat=False,
        linked_temperatures=True,
    ),
    Program(
        6,
        "dehydrate",
        "果干",
        (BACK,),
        30,
        90,
        60,
        420,
        temperature_step=1,
        minimum_duration=30,
        maximum_duration=900,
        segmented=True,
        preheat=False,
    ),
)
_PROGRAM_BY_ID = {program.id: program for program in PROGRAMS}
_PROGRAM_BY_KEY = {program.key: program for program in PROGRAMS}
_SOURCE = {1: "recipe", 2: "preset", 3: "manual", 4: "multi_stage"}
PREHEAT_STATES = frozenset({"preheating", "preheated"})
_ADJUST = frozenset({"preheating", "baking", "paused"})
_ACTIVE_BAKE = frozenset({"baking", "paused"})
_HISTORY_FIELDS = {
    **{name: key for key, name in ZONE_NAMES.items()},
    "温度": "temperature",
    "时间": "duration_minutes",
}
CAMERA_RESOLUTIONS = {"1080p": 1, "720p": 2, "480p": 3}
DEFAULT_CAMERA_RESOLUTION = "1080p"


def _bake_data(reading: Reading) -> JsonObject:
    return as_object(reading.raw.get("bakeParam"))


def _mode(reading: Reading) -> int | None:
    return as_int(_bake_data(reading).get("bakeMode"))


def _source(reading: Reading) -> int | None:
    bake = _bake_data(reading)
    source = as_int(bake.get("bakeType"))
    relation = as_int(bake.get("relationId"))
    if source == 1 and relation is not None and 1 <= relation <= 37:
        return 2
    return source


def _standalone_preheat(reading: Reading) -> bool:
    mode = _mode(reading)
    return mode is not None and mode < 0


def _read(data: JsonObject) -> Reading:
    reading = read_oven(data, _PROGRAM_BY_ID)
    bake = _bake_data(reading)
    mode = _mode(reading)
    source = _source(reading)
    return replace(
        reading,
        values={
            **reading.values,
            "standalone_preheat": (
                reading.status in PREHEAT_STATES and mode < 0
                if mode is not None
                else None
            ),
            "program_source": _SOURCE.get(source) if source is not None else None,
            "recipe_name": as_text(bake.get("recipeName")),
        },
    )


def _history_code(reading: Reading) -> str | int:
    code = _bake_data(reading).get("bakeHistoryCode")
    if type(code) is int and code > 0:
        return code
    if isinstance(code, str) and code.strip().lower() not in {
        "",
        "0",
        "null",
        "undefind",
        "undefined",
    }:
        return code
    raise ControlError("invalid_state")


def _async_request(
    device: Device, action: str, body: JsonObject, **query: str
) -> Request:
    return Request(f"/device/async/{device.id}/{action}", body, query)


def _finish(device: Device, _reading: Reading, _params: JsonObject) -> Request:
    return Request(f"/device/{device.id}/finish", {}, {"isNeedHistory": "true"})


def _history_command(action: str) -> Callable[[Device, Reading, JsonObject], Request]:
    def build(device: Device, reading: Reading, _params: JsonObject) -> Request:
        return _async_request(
            device,
            action,
            {"bakeHistoryCode": _history_code(reading)},
            isNeedHistory="true",
        )

    return build


_stop_history = _history_command("stop")


def _stop(device: Device, reading: Reading, params: JsonObject) -> Request:
    if reading.status == "preheating" or (
        reading.status == "preheated" and _standalone_preheat(reading)
    ):
        return _finish(device, reading, params)
    return _stop_history(device, reading, params)


def _start(device: Device, reading: Reading, params: JsonObject) -> Request:
    key = as_text(params.get("program"))
    program = _PROGRAM_BY_KEY.get(key) if key is not None else None
    if program is None:
        raise ControlError("invalid_parameters")
    during_preheat = reading.status in PREHEAT_STATES
    if during_preheat and not _standalone_preheat(reading):
        raise ControlError("invalid_state")
    return _async_request(
        device,
        "bakeByManual",
        {"bakeDetails": program.details(params), "isPreheat": True},
        isNeedHistory="true",
        preHeatRequest=str(program.preheat and not during_preheat).lower(),
    )


def _start_recipe(device: Device, reading: Reading, params: JsonObject) -> Request:
    return recipe_command(device, reading, params, _PROGRAM_BY_ID)


def _start_multi(device: Device, reading: Reading, params: JsonObject) -> Request:
    if oven_state(reading.raw.get("status")) not in RECIPE_READY:
        raise ControlError("invalid_state")
    requested = as_id(params.get("multi_bake_id"))
    multi = as_object(params.get("multi_program"))
    multi_id = multi.get("id")
    steps = multi.get("step")
    preheat = as_bool(multi.get("isPreheat"))
    if (
        requested in (None, "0")
        or as_id(multi_id) != requested
        or as_id(multi.get("deviceId")) != device.id
        or preheat is None
    ):
        raise ControlError("invalid_parameters")
    if not isinstance(steps, list):
        raise ControlError("invalid_parameters")
    active_steps = [
        step
        for step in map(as_object, steps)
        if as_bool(step.get("isDeleted")) is not True
    ]
    if not active_steps or any(
        as_int(step.get("productModeId")) not in _PROGRAM_BY_ID for step in active_steps
    ):
        raise ControlError("invalid_parameters")
    query = {"isNeedHistory": "true", "preHeatRequest": "true"} if preheat else {}
    return _async_request(device, "bakeByMulti", {"multiBakeId": multi_id}, **query)


def skip_preheat_recipe_id(reading: Reading, params: JsonObject) -> str | None:
    """Check the i9 action inputs and find a recipe that needs a lookup."""
    if params.keys() & {"duration", *ZONE_NAMES}:
        raise ControlError("skip_preheat_uses_current_program")
    if _source(reading) != 1:
        return None
    _history_code(reading)
    if (recipe_id := as_id(_bake_data(reading).get("relationId"))) is not None:
        return recipe_id
    raise ControlError("invalid_state")


def preheat_cycle(
    reading: Reading,
) -> tuple[int | None, int | None, str | None, str]:
    """Identify the i9 program and cycle independently of its preheat stage."""
    bake = _bake_data(reading)
    return (
        _source(reading),
        _mode(reading),
        as_id(bake.get("relationId")),
        str(_history_code(reading)),
    )


def _skip_preheat(device: Device, reading: Reading, params: JsonObject) -> Request:
    if _standalone_preheat(reading):
        raise ControlError("invalid_state")
    source = _source(reading)
    bake = _bake_data(reading)
    if skip_preheat_recipe_id(reading, params) is not None:
        return recipe_command(
            device, reading, params, _PROGRAM_BY_ID, continue_preheat=True
        )
    if source == 4:
        multi_id = bake.get("relationId")
        if as_id(multi_id) in (None, "0"):
            raise ControlError("invalid_state")
        return _async_request(device, "bakeByMulti", {"multiBakeId": multi_id})
    if source != 3:
        raise ControlError("invalid_state")
    return _async_request(
        device,
        "bakeByManual",
        {
            "bakeHistoryCode": _history_code(reading),
            "bakeDetails": active_program(reading, _PROGRAM_BY_ID).details(
                {"duration": as_int(bake.get("workTime"))}, reading
            ),
            "isPreheat": False,
        },
        isNeedHistory="true",
        preHeatRequest="false",
    )


def _preheat(device: Device, reading: Reading, params: JsonObject) -> Request:
    temperature = as_int(params.get("temperature"))
    if temperature is None or not 60 <= temperature <= 230 or temperature % 5:
        raise ControlError("invalid_parameters")
    if reading.status == "preheating" and not _standalone_preheat(reading):
        raise ControlError("invalid_state")
    return Request(f"/device/{device.id}/preHeat", {"preHeatTemperature": temperature})


def _adjust(device: Device, reading: Reading, params: JsonObject) -> Request:
    if reading.status in _ACTIVE_BAKE and _source(reading) == 2:
        raise ControlError("invalid_state")
    return _async_request(
        device,
        "adjust",
        {
            "bakeHistoryCode": _history_code(reading),
            "bakeDetails": active_program(reading, _PROGRAM_BY_ID).details(
                params, reading
            ),
            "isPreheat": True,
        },
        isNeedHistory="true",
    )


def _extend(device: Device, reading: Reading, params: JsonObject) -> Request:
    # The app's extra-time picker allows 1–10 minutes for every program.
    program = replace(
        active_program(reading, _PROGRAM_BY_ID),
        minimum_duration=1,
        maximum_duration=10,
        segmented=False,
    )
    return _async_request(
        device,
        "moreTime",
        {
            "bakeHistoryCode": _history_code(reading),
            "bakeDetails": program.details(params, reading),
            "isPreheat": True,
        },
        isNeedHistory="true",
    )


def baking_history_request(device: Device, page: int) -> tuple[str, dict[str, str]]:
    """Build the App's paginated read of this oven's bake history."""
    if device.product_id != 6 or type(page) is not int or page < 1:
        raise ControlError("invalid_parameters")
    return "/bakeHistory/", {
        "deviceId": device.id,
        "pageNo": str(page),
        "pageSize": "10",
    }


def _history_step(data: JsonObject) -> JsonObject:
    mode = as_int(data.get("productModeId"))
    step = {
        "program_id": mode,
        "name": as_text(data.get("productModeName")),
        "start_time": as_text(data.get("startTime")) or as_int(data.get("startTime")),
    }
    details = data.get("detailParams")
    for item in details if isinstance(details, list) else ():
        detail = as_object(item)
        name = as_text(detail.get("name"))
        value = as_int(detail.get("value"))
        if name in _HISTORY_FIELDS and value is not None:
            step[_HISTORY_FIELDS[name]] = value
    return step


def read_baking_history(
    data: JsonObject, reading: Reading | None = None
) -> list[JsonObject]:
    """Read the history records, omitting the current bake and media URLs."""
    records = data.get("records")
    if not isinstance(records, list):
        raise InvalidResponse
    active_code = (
        _bake_data(reading).get("bakeHistoryCode")
        if reading is not None and reading.status in _ACTIVE_BAKE
        else None
    )
    history = []
    for item in records:
        record = as_object(item)
        record_id = as_id(record.get("id"))
        if record_id is None or (
            active_code and str(record.get("bakeHistoryCode")) == str(active_code)
        ):
            continue
        source = as_int(record.get("bakeType"))
        details = record.get("bakeDetails")
        history.append(
            {
                "id": record_id,
                "title": as_text(record.get("title")),
                "source": _SOURCE.get(source) if source is not None else None,
                "steps": [
                    _history_step(detail)
                    for detail in details
                    if isinstance(detail, dict)
                ]
                if isinstance(details, list)
                else [],
            }
        )
    return history


def live_stream_request(
    device: Device,
    reading: Reading,
    resolution: int = CAMERA_RESOLUTIONS[DEFAULT_CAMERA_RESOLUTION],
) -> tuple[str, dict[str, str]]:
    """Build the on-demand request that opens a live oven camera stream."""
    if (
        device.product_id != 6
        or type(resolution) is not int
        or resolution not in CAMERA_RESOLUTIONS.values()
    ):
        raise ControlError("invalid_parameters")
    if reading.status != "baking" or reading.online is not True:
        raise ControlError("invalid_state")
    return f"/device/{device.id}/live", {"videoResolution": str(resolution)}


def read_live_stream(data: JsonObject) -> str:
    """Return the temporary RTMP source for the video player."""
    url = data.get("liveUrl")
    if not isinstance(url, str) or any(
        char.isspace() or ord(char) < 32 for char in url
    ):
        raise InvalidResponse
    try:
        source = urlsplit(url)
        if (
            source.scheme != "rtmp"
            or not source.hostname
            or source.username is not None
            or source.port == 0
        ):
            raise InvalidResponse
    except ValueError:
        raise InvalidResponse from None
    return url


PROFILE = Profile(
    name="i9 / i7 Max",
    endpoint="device",
    states=OVEN_STATES,
    read=_read,
    sensors=(
        *OVEN_FIELDS,
        SensorSpec("program", "enum", tuple(_PROGRAM_BY_KEY)),
        SensorSpec("standalone_preheat", "binary"),
        SensorSpec("program_source", "enum", tuple(_SOURCE.values())),
        SensorSpec("recipe_name"),
    ),
    controls={
        "start_oven_program": Control(
            _start,
            OVEN_READY | PREHEAT_STATES,
            heating=True,
            transition=True,
            button=False,
        ),
        "start_recipe": Control(
            _start_recipe, RECIPE_READY, heating=True, transition=True, button=False
        ),
        "start_multi_program": Control(
            _start_multi, RECIPE_READY, heating=True, transition=True, button=False
        ),
        "preheat_oven": Control(
            _preheat,
            OVEN_READY | {"preheating"},
            heating=True,
            transition=True,
            button=False,
            transition_key=TOP,
        ),
        "skip_preheat": Control(
            _skip_preheat, PREHEAT_STATES, heating=True, transition=True
        ),
        "adjust_oven_program": Control(_adjust, _ADJUST, heating=True, button=False),
        "extend_oven_program": Control(
            _extend,
            frozenset({"finished"}),
            heating=True,
            transition=True,
            button=False,
        ),
        "pause": Control(
            _history_command("pause"), frozenset({"baking"}), transition=True
        ),
        "resume": Control(
            _history_command("continue"),
            frozenset({"paused"}),
            heating=True,
            transition=True,
        ),
        "stop": Control(_stop, PREHEAT_STATES | _ACTIVE_BAKE),
        "finish": Control(_finish, frozenset({"finished"}), transition=True),
    },
    cycle_states=OVEN_CYCLE,
    has_faults=True,
)
