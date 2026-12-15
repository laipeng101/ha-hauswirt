"""Exercise the integration through actual Home Assistant entry points."""

import asyncio
import logging
import re
from collections import defaultdict
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from inspect import isawaitable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientConnectionError
from homeassistant import bootstrap, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components import frontend
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.const import CONF_UNIT_OF_MEASUREMENT
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import device_registry, entity_registry
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from yarl import URL

from custom_components.hauswirt.api import BASE_URL
from custom_components.hauswirt.const import (
    CONF_ALLOW_HEATING,
    CONF_CAMERA_RESOLUTION,
    CONF_DEVICE_HEATING,
    CONF_ENABLE_CAMERA,
    CONF_I7_HEATING,
    DOMAIN,
)
from custom_components.hauswirt.diagnostics import async_get_config_entry_diagnostics
from custom_components.hauswirt.panel import PANEL_PATH, websocket_device_panel

PHONE = "13800000000"
CODE = "0042"
TOKEN = "unit-test-token"
ARTIFACT = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
DEVICE_LIST = f"{BASE_URL}/device/?userId=12345"


def response(data):
    return {"code": 200, "data": data}


class CloudFixture:
    """Provide vendor responses at the aiohttp session boundary."""

    def __init__(self):
        self.requests = defaultdict(list)
        self._rules = []

    def get(self, url, **rule):
        self._rules.append(("GET", url, rule))

    def post(self, url, **rule):
        self._rules.append(("POST", url, rule))

    def clear(self):
        self.requests.clear()
        self._rules.clear()

    @asynccontextmanager
    async def request(self, method, url, *, params=None, **kwargs):
        url = URL(url).update_query(params or {})
        self.requests[method, url].append(SimpleNamespace(kwargs=kwargs))
        for index, (verb, pattern, rule) in enumerate(self._rules):
            matches = (
                pattern.fullmatch(str(url))
                if isinstance(pattern, re.Pattern)
                else URL(pattern).path == url.path
                and sorted(URL(pattern).query.items()) == sorted(url.query.items())
            )
            if verb == method and matches:
                if not rule.get("repeat"):
                    self._rules.pop(index)
                if error := rule.get("exception"):
                    raise error

                payload = rule.get("payload")

                async def json(_payload=payload, **kwargs):
                    data = _payload() if callable(_payload) else _payload
                    if isawaitable(data):
                        data = await data
                    return deepcopy(data)

                yield SimpleNamespace(status=rule.get("status", 200), json=json)
                return
        raise ClientConnectionError(f"Unmatched fixture request {method} {url}")


@pytest.fixture
async def hass(tmp_path, monkeypatch, cloud):
    custom_components = tmp_path / "custom_components"
    custom_components.mkdir()
    (custom_components / DOMAIN).symlink_to(ARTIFACT, target_is_directory=True)
    instance = HomeAssistant(str(tmp_path))
    instance.config.skip_pip = True
    loader.async_setup(instance)
    instance.config_entries = ConfigEntries(instance, {})
    await bootstrap.async_load_base_functionality(instance)
    monkeypatch.setattr(
        "custom_components.hauswirt.async_get_clientsession", lambda hass: cloud
    )
    monkeypatch.setattr(
        "custom_components.hauswirt.config_flow.async_get_clientsession",
        lambda hass: cloud,
    )
    try:
        yield instance
    finally:
        await instance.async_stop(force=True)


@pytest.fixture
def cloud():
    mock = CloudFixture()
    mock.post(f"{BASE_URL}/sys/sendSmsCode", payload=response(None), repeat=True)
    mock.post(
        f"{BASE_URL}/sys/loginBySmsCode",
        payload=response({"user": {"id": 12345}, "token": TOKEN}),
        repeat=True,
    )
    return mock


def _device(product_id, device_id, name):
    return {"id": device_id, "productId": product_id, "productName": name}


def _oven_state(status):
    return {
        "status": status,
        "lampSwitch": 0,
        "bakeParam": {
            "workState": status,
            "bakeMode": 1,
            "topTemperature": 180,
            "downTemperature": 175,
            "workTime": 24,
            "remainingWorkTime": 300,
        },
    }


async def _login(hass, phone=PHONE):
    started = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert started["step_id"] == "user"
    code = await hass.config_entries.flow.async_configure(
        started["flow_id"], {"phone": phone}
    )
    assert code["step_id"] == "code"
    result = await hass.config_entries.flow.async_configure(
        code["flow_id"], {"code": CODE}
    )
    await hass.async_block_till_done()
    return result


def _entry(result):
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _entity(hass, domain, unique_id):
    return entity_registry.async_get(hass).async_get_entity_id(
        domain, DOMAIN, unique_id
    )


def _registered_device(hass, device_id):
    registry = entity_registry.async_get(hass)
    status = registry.async_get(_entity(hass, "sensor", f"{device_id}_status"))
    return device_registry.async_get(hass).async_get(status.device_id)


def _requests(cloud, method, path):
    return [
        request
        for (verb, url), requests in cloud.requests.items()
        if verb == method and url.path == f"/app{path}"
        for request in requests
    ]


@contextmanager
def _observe_states(hass, entity_id):
    changes = asyncio.Queue()

    @callback
    def record(event):
        old = event.data["old_state"]
        new = event.data["new_state"]
        if new is not None and (old is None or old.state != new.state):
            changes.put_nowait(new.state)

    unsubscribe = async_track_state_change_event(hass, [entity_id], record)
    try:
        yield changes
    finally:
        unsubscribe()


async def test_discovers_all_app_models_through_sms(hass, cloud, caplog):
    hass.config.components.add("frontend")
    hass.http = SimpleNamespace(async_register_static_paths=AsyncMock())
    rows = [
        (5, "i7", "i7", "device"),
        (6, "i9", "i9", "device"),
        (7, "a5", "A5", "bread"),
        (65, "a7", "A7", "bread"),
        (9, "c5", "C5", "coffee"),
        (11, "c9", "C9", "coffee"),
        (85, "c6", "C6 Pro", "coffee"),
    ]
    cloud.get(
        DEVICE_LIST,
        payload=response(
            [_device(product, dev, name) for product, dev, name, _ in rows]
            + [_device(500, "other", "Unknown")]
        ),
        repeat=True,
    )
    for _, dev, _, route in rows:
        raw = _oven_state(9) if route == "device" else {"workState": 9}
        cloud.get(f"{BASE_URL}/{route}/{dev}", payload=response(raw), repeat=True)

    entry = _entry(await _login(hass, "+86" + PHONE))
    assert len(entry.runtime_data.devices) == len(rows)
    assert entry.unique_id == "12345"
    assert entry.data["token"] == TOKEN
    assert PANEL_PATH in hass.data[frontend.DATA_PANELS]
    (assets,) = hass.http.async_register_static_paths.call_args.args
    assert [Path(asset.path).name for asset in assets] == [
        "device-panel.js",
        "device-controls.js",
    ]
    assert _requests(cloud, "POST", "/sys/sendSmsCode")[0].kwargs["json"] == {
        "phone": PHONE
    }
    assert _requests(cloud, "POST", "/sys/loginBySmsCode")[0].kwargs["json"] == {
        "phone": PHONE,
        "code": CODE,
    }

    for product, dev, _name, route in rows:
        registered = _registered_device(hass, dev)
        assert registered.model_id == str(product)
        assert (
            registered.configuration_url
            == f"homeassistant://{PANEL_PATH}/{registered.id}"
        )
        connection = Mock()
        connection.user.permissions.check_entity.return_value = True
        websocket_device_panel(hass, connection, {"id": 1, "device_id": registered.id})
        _, panel = connection.send_result.call_args.args
        assert panel["product_id"] == product
        assert panel["entities"]["sensor"]["status"] == _entity(
            hass, "sensor", f"{dev}_status"
        )
        assert ("heating_protection" in panel["entities"].get("select", {})) == (
            product != 9
        )
        if dev == "i7":
            assert len(panel["programs"]) == 14
            proof = next(
                program for program in panel["programs"] if program["key"] == "proof"
            )
            assert proof["zones"] == ("bottom_temperature",)
            assert proof["duration_options"][11:14] == [120, 150, 180]
        if dev == "i9":
            assert len(panel["programs"]) == 8
            defrost = next(
                program for program in panel["programs"] if program["key"] == "defrost"
            )
            assert defrost["linked_temperatures"]
        if dev == "c9":
            assert panel["controls"]["set_coffee_preheat"]["heating_unless"] == {
                "repeat": "off"
            }
            assert panel["number_units"]["coffee_temperature"] == "°C"
        if dev == "c5":
            assert panel["number_units"]["grind_single_seconds"] == "s"
        assert (
            hass.states.get(_entity(hass, "sensor", f"{dev}_status")).state == "standby"
        )
        assert (
            _requests(cloud, "GET", f"/{route}/{dev}")[0].kwargs["headers"][
                "Authorization"
            ]
            == TOKEN
        )
    assert not hass.services.has_service("camera", "turn_on")
    for device in ("i7", "i9"):
        duration = hass.states.get(
            _entity(hass, "sensor", f"{device}_program_duration")
        )
        assert duration.state == "24"
        assert duration.attributes["unit_of_measurement"] == "min"
    assert _entity(hass, "number", "i7_oven_setting_duration") is not None
    assert _entity(hass, "number", "i9_oven_setting_duration") is None
    assert _entity(hass, "select", "c5_coffee_temperature_level") is not None
    assert _entity(hass, "number", "c5_hot_water_ml") is not None
    assert _entity(hass, "number", "c6_preinfusion_wait_seconds") is None

    dump = await async_get_config_entry_diagnostics(hass, entry)
    assert len(dump["devices"]) == len(rows)
    assert not any(sensitive in str(dump) for sensitive in (PHONE, TOKEN, "12345"))

    connection = Mock()
    connection.user.permissions.check_entity.return_value = False
    websocket_device_panel(hass, connection, {"id": 2, "device_id": registered.id})
    connection.send_result.assert_not_called()
    assert connection.send_error.call_args.args[:2] == (2, "unauthorized")
    assert not [
        message
        for logger, level, message in caplog.record_tuples
        if logger == "homeassistant.helpers.frame"
        and level >= logging.WARNING
        and "custom_components/hauswirt/panel.py" in message
    ]


@pytest.fixture
async def oven(hass, cloud):
    raw = _oven_state(9)
    cloud.get(DEVICE_LIST, payload=response([_device(5, "oven", "i7")]), repeat=True)
    cloud.get(
        f"{BASE_URL}/device/oven",
        payload=lambda: response(raw),
        repeat=True,
    )
    entry = _entry(await _login(hass))
    return entry, _registered_device(hass, "oven"), raw


async def _oven_control(hass, domain, service, key, **data):
    await hass.services.async_call(
        domain,
        service,
        data,
        target={"entity_id": _entity(hass, domain, f"oven_{key}")},
        blocking=True,
    )


@pytest.fixture
async def heating_admin(hass):
    hass.auth = await auth_manager_from_config(hass, [], [])
    admin = await hass.auth.async_create_user(
        "Administrator", group_ids=[GROUP_ID_ADMIN]
    )
    return Context(user_id=admin.id)


async def _oven_protection(hass, *, allowed, context=None):
    await hass.services.async_call(
        "select",
        "select_option",
        {"option": "allow_heating" if allowed else "protected"},
        target={"entity_id": _entity(hass, "select", "oven_heating_protection")},
        context=context,
        blocking=True,
    )


@pytest.mark.parametrize(
    (
        "mode",
        "mode_id",
        "zones",
        "temperature_scale",
        "time_scale",
        "target",
        "duration",
        "preheat",
    ),
    [
        (
            "top_bottom",
            1,
            ("top", "bottom"),
            (60, 230, 5, 180),
            (1, 120, 30),
            170,
            25,
            True,
        ),
        ("convection", 2, ("back",), (60, 230, 5, 180), (1, 120, 30), 195, 25, True),
        ("proof", 4, ("bottom",), (28, 50, 1, 28), (10, 720, 60), 29, 150, False),
        ("top", 7, ("top",), (60, 200, 5, 180), (1, 120, 30), 165, 25, True),
        ("bottom", 8, ("bottom",), (60, 200, 5, 180), (1, 120, 30), 175, 25, True),
        (
            "chiffon",
            51,
            ("top", "bottom"),
            (120, 180, 5, 145),
            (1, 120, 50),
            160,
            30,
            True,
        ),
        (
            "toast",
            52,
            ("top", "bottom"),
            (150, 210, 5, 185),
            (1, 120, 30),
            160,
            25,
            True,
        ),
        ("cookies", 53, ("back",), (130, 190, 5, 155), (1, 120, 15), 145, 25, True),
        (
            "dinner_rolls",
            54,
            ("top", "bottom"),
            (160, 210, 5, 180),
            (1, 120, 15),
            195,
            25,
            True,
        ),
        (
            "chinese_pastry",
            55,
            ("back",),
            (130, 170, 5, 150),
            (1, 120, 30),
            140,
            25,
            True,
        ),
        (
            "artisan_bread",
            56,
            ("top", "bottom"),
            (190, 230, 5, 210),
            (1, 120, 15),
            225,
            25,
            True,
        ),
        ("croissants", 57, ("back",), (160, 200, 5, 180), (1, 120, 25), 170, 25, True),
        ("dehydrate", 58, ("back",), (30, 90, 1, 64), (30, 900, 420), 71, 90, False),
        ("air_fry", 59, ("back",), (150, 230, 5, 180), (1, 120, 15), 180, 25, True),
    ],
)
async def test_i7_device_page_stages_only_the_mode_zones_then_starts(
    hass,
    cloud,
    oven,
    heating_admin,
    mode,
    mode_id,
    zones,
    temperature_scale,
    time_scale,
    target,
    duration,
    preheat,
):
    _, device, _ = oven
    select = _entity(hass, "select", "oven_selected_oven_program")
    start_button = _entity(hass, "button", "oven_start_oven_program")
    protection = _entity(hass, "select", "oven_heating_protection")
    registry = entity_registry.async_get(hass)
    assert all(
        registry.async_get(entity_id).device_id == device.id
        for entity_id in (select, start_button, protection)
    )
    assert hass.states.get(select).state == "unknown"
    assert len(hass.states.get(select).attributes["options"]) == 14
    assert hass.states.get(protection).state == "protected"
    assert hass.states.get(start_button).state == "unavailable"
    await _oven_control(
        hass, "select", "select_option", "selected_oven_program", option=mode
    )
    names = {"top": "上管温度", "bottom": "下管温度", "back": "后管温度"}
    intended = {"时间": duration}
    segmented = mode in {"proof", "dehydrate"}
    for index, (zone, name) in enumerate(names.items()):
        key = f"oven_setting_{zone}_temperature"
        field = hass.states.get(_entity(hass, "number", f"oven_{key}"))
        if zone not in zones:
            assert field.state == "unavailable"
            await _oven_control(hass, "number", "set_value", key, value=target)
            continue
        assert field.state != "unavailable"
        assert field.attributes["unit_of_measurement"] == "°C"
        assert (
            field.attributes["min"],
            field.attributes["max"],
            field.attributes["step"],
            int(float(field.state)),
        ) == temperature_scale
        value = target + index * temperature_scale[2]
        intended[name] = value
        await _oven_control(hass, "number", "set_value", key, value=value)
        assert int(float(hass.states.get(field.entity_id).state)) == value
    minimum, maximum, default = time_scale
    number = hass.states.get(_entity(hass, "number", "oven_oven_setting_duration"))
    duration_select = hass.states.get(
        _entity(hass, "select", "oven_oven_duration_minutes")
    )
    if segmented:
        assert number.state == "unavailable"
        assert duration_select.state == str(default)
        assert duration_select.attributes["options"] == [
            str(minutes)
            for minutes in (*range(minimum, 121, 10), *range(150, maximum + 1, 30))
        ]
        await _oven_control(
            hass,
            "select",
            "select_option",
            "oven_duration_minutes",
            option=str(duration),
        )
    else:
        assert duration_select.state == "unavailable"
        assert number.attributes["unit_of_measurement"] == "min"
        assert (number.attributes["min"], number.attributes["max"]) == (
            minimum,
            maximum,
        )
        assert number.attributes["step"] == 1
        assert float(number.state) == default
        await _oven_control(
            hass, "number", "set_value", "oven_setting_duration", value=duration
        )
    assert hass.states.get(start_button).state == "unavailable"
    await _oven_control(hass, "button", "press", "start_oven_program")
    await _oven_protection(hass, allowed=True, context=heating_admin)
    assert hass.states.get(start_button).state != "unavailable"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")

    cloud.post(
        f"{BASE_URL}/device/async/oven/bakeByManual?preHeatRequest={str(preheat).lower()}&isNeedHistory=false",
        payload=response(None),
    )
    await _oven_control(hass, "button", "press", "start_oven_program")
    [call] = _requests(cloud, "POST", "/device/async/oven/bakeByManual")
    [program] = call.kwargs["json"]["bakeDetails"]
    assert program["productModeId"] == mode_id
    assert {item["name"]: item["value"] for item in program["detailParams"]} == intended


async def test_i7_device_page_switches_drafts_and_validates_segmented_time(
    hass, cloud, oven
):
    for mode in ("top", "convection"):
        await _oven_control(
            hass, "select", "select_option", "selected_oven_program", option=mode
        )
        field = hass.states.get(_entity(hass, "number", "oven_oven_setting_duration"))
        assert field.attributes["unit_of_measurement"] == "min"
        assert float(field.state) == 30
        await _oven_control(
            hass, "number", "set_value", "oven_setting_duration", value=40
        )

    await _oven_control(
        hass, "select", "select_option", "selected_oven_program", option="proof"
    )
    with pytest.raises(ServiceValidationError):
        await _oven_control(
            hass, "select", "select_option", "oven_duration_minutes", option="130"
        )
    field = hass.states.get(_entity(hass, "select", "oven_oven_duration_minutes"))
    assert field.state == "60"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")


async def test_i7_device_page_keeps_celsius_and_minutes(hass, oven):
    hass.config.units = US_CUSTOMARY_SYSTEM
    registry = entity_registry.async_get(hass)
    duration = _entity(hass, "number", "oven_oven_setting_duration")
    temperature = _entity(hass, "number", "oven_oven_setting_top_temperature")
    registry.async_update_entity_options(
        duration, "number", {CONF_UNIT_OF_MEASUREMENT: "h"}
    )
    registry.async_update_entity_options(
        temperature, "number", {CONF_UNIT_OF_MEASUREMENT: "°F"}
    )
    await _oven_control(
        hass, "select", "select_option", "selected_oven_program", option="top"
    )
    await _oven_control(hass, "number", "set_value", "oven_setting_duration", value=25)
    await _oven_control(
        hass, "number", "set_value", "oven_setting_top_temperature", value=175
    )
    state = hass.states.get(duration)
    assert (float(state.state), state.attributes["unit_of_measurement"]) == (25, "min")
    state = hass.states.get(temperature)
    assert (float(state.state), state.attributes["unit_of_measurement"]) == (175, "°C")


@pytest.mark.parametrize(
    ("status", "action", "url", "is_preheat"),
    [
        (
            4,
            "skip_preheat",
            "bakeByManual?preHeatRequest=false&isNeedHistory=false",
            False,
        ),
        (6, "adjust_oven_program", "adjust?isNeedHistory=false", True),
        (7, "adjust_oven_program", "adjust?isNeedHistory=false", True),
    ],
)
async def test_i7_current_program_buttons_recheck_the_setpoints(
    hass, cloud, oven, heating_admin, status, action, url, is_preheat
):
    entry, _, raw = oven
    await _oven_control(
        hass, "select", "select_option", "selected_oven_program", option="top"
    )
    raw.update(_oven_state(status))
    raw["bakeParam"].update(bakeMode=2, backTemperature=190)
    await entry.runtime_data.async_refresh()
    back = _entity(hass, "number", "oven_oven_setting_back_temperature")
    upper = _entity(hass, "number", "oven_oven_setting_top_temperature")
    start_button = _entity(hass, "button", "oven_start_oven_program")
    assert float(hass.states.get(back).state) == 190
    assert hass.states.get(upper).state == "unavailable"
    assert hass.states.get(start_button).state == "unavailable"
    await _oven_control(
        hass, "number", "set_value", "oven_setting_back_temperature", value=200
    )
    await _oven_protection(hass, allowed=True, context=heating_admin)
    path = f"/device/async/oven/{url.split('?')[0]}"
    if action == "adjust_oven_program":
        duration = _entity(hass, "number", "oven_oven_setting_duration")
        adjust = _entity(hass, "button", "oven_adjust_oven_program")
        assert hass.states.get(duration).state == "unknown"
        assert hass.states.get(adjust).state == "unavailable"
        await _oven_control(hass, "button", "press", action)
        assert not _requests(cloud, "POST", path)
        await _oven_control(
            hass, "number", "set_value", "oven_setting_duration", value=5
        )

    # External changes after the last poll supersede the staged adjustment.
    raw["bakeParam"]["backTemperature"] = 195
    with pytest.raises(ServiceValidationError) as invalid:
        await _oven_control(hass, "button", "press", action)
    assert invalid.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", path)
    assert float(hass.states.get(back).state) == 195

    await _oven_control(
        hass, "number", "set_value", "oven_setting_back_temperature", value=205
    )
    if action == "adjust_oven_program":
        assert hass.states.get(duration).state == "unknown"
        await _oven_control(
            hass, "number", "set_value", "oven_setting_duration", value=5
        )
    raw["bakeParam"]["remainingWorkTime"] = 299
    cloud.post(f"{BASE_URL}/device/async/oven/{url}", payload=response(None))
    await _oven_control(hass, "button", "press", action)
    [call] = _requests(cloud, "POST", path)
    body = call.kwargs["json"]
    assert body["isPreheat"] is is_preheat
    [program] = body["bakeDetails"]
    assert program["productModeId"] == 2
    assert {item["name"]: item["value"] for item in program["detailParams"]} == {
        "后管温度": 205,
        "时间": 5 if action == "adjust_oven_program" else 24,
    }


@pytest.mark.parametrize("product", [5, 6])
async def test_panel_adjustment_matches_the_reported_oven_cycle(hass, cloud, product):
    raw = _oven_state(6)
    raw["bakeParam"].update(bakeType=3, bakeHistoryCode="cycle-a")
    cloud.get(
        DEVICE_LIST, payload=response([_device(product, "test", "Oven")]), repeat=True
    )
    cloud.get(f"{BASE_URL}/device/test", payload=lambda: response(raw), repeat=True)
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    target = _entity(hass, "sensor", "test_status")
    initial = hass.states.get(target).attributes["active_program"]
    assert initial["mode"] == "top_bottom"
    if product == 5:
        assert initial["setpoints"]["top_temperature"] == 180

    raw["bakeParam"]["remainingWorkTime"] -= 1
    await entry.runtime_data.async_refresh()
    assert hass.states.get(target).attributes["active_program"] == initial

    raw["bakeParam"]["bakeHistoryCode"] = "cycle-b"
    fields = {"duration": 12, "expected_program_context": initial["context"]}
    path = "/device/async/test/adjust"
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN,
            "adjust_oven_program",
            fields,
            target={"entity_id": target},
            blocking=True,
        )
    assert blocked.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", path)

    latest = hass.states.get(target).attributes["active_program"]
    assert latest["context"] != initial["context"]
    history = str(product == 6).lower()
    cloud.post(f"{BASE_URL}{path}?isNeedHistory={history}", payload=response(None))
    await hass.services.async_call(
        DOMAIN,
        "adjust_oven_program",
        {**fields, "expected_program_context": latest["context"]},
        target={"entity_id": target},
        blocking=True,
    )
    [call] = _requests(cloud, "POST", path)
    assert call.kwargs["json"].get("bakeHistoryCode") == (
        "cycle-b" if product == 6 else None
    )


@pytest.mark.parametrize(
    ("product", "menu", "other_menu"), [(7, 701, 702), (65, 702, 703)]
)
async def test_panel_extension_matches_the_reported_bread_menu(
    hass, cloud, product, menu, other_menu
):
    raw = {"workState": 8, "menu": menu, "moreNum": 2, "workTime": 120}
    cloud.get(
        DEVICE_LIST,
        payload=response([_device(product, "test", "Bread maker")]),
        repeat=True,
    )
    cloud.get(f"{BASE_URL}/bread/test", payload=lambda: response(raw), repeat=True)
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    target = _entity(hass, "sensor", "test_status")
    active = hass.states.get(target).attributes["active_program"]
    assert active["menu"] == menu and active["extensions_remaining"] == 2

    raw["menu"] = other_menu
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN,
            "extend_baking",
            {"duration": 10, "expected_program_context": active["context"]},
            target={"entity_id": target},
            blocking=True,
        )
    assert blocked.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", "/bread/test/property")
    latest = hass.states.get(target).attributes["active_program"]
    cloud.post(f"{BASE_URL}/bread/test/property", payload=response(None))
    await hass.services.async_call(
        DOMAIN,
        "extend_baking",
        {"duration": 10, "expected_program_context": latest["context"]},
        target={"entity_id": target},
        blocking=True,
    )
    [call] = _requests(cloud, "POST", "/bread/test/property")
    assert call.kwargs["json"]["workTime"] == 10


async def test_panel_start_does_not_take_over_a_new_i9_preheat(hass, cloud):
    raw = _oven_state(9)
    cloud.get(DEVICE_LIST, payload=response([_device(6, "test", "i9")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/test", payload=lambda: response(raw), repeat=True)
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    target = _entity(hass, "sensor", "test_status")
    ready = hass.states.get(target).attributes["ready_context"]
    raw.update(_oven_state(4))
    raw["bakeParam"]["bakeMode"] = -1
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            {"program": "defrost", "expected_program_context": ready},
            target={"entity_id": target},
            blocking=True,
        )
    assert blocked.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", "/device/async/test/bakeByManual")
    assert hass.states.get(target).attributes["active_program"]["standalone"] is True


async def test_i7_protection_is_per_device_and_survives_reload(
    hass, cloud, heating_admin
):
    rows = [
        _device(5, "oven", "i7"),
        _device(5, "other", "Other i7"),
        _device(6, "i9", "i9"),
    ]
    cloud.get(DEVICE_LIST, payload=response(rows), repeat=True)
    for device_id in ("oven", "other", "i9"):
        cloud.get(
            f"{BASE_URL}/device/{device_id}",
            payload=response(_oven_state(9)),
            repeat=True,
        )
    entry = _entry(await _login(hass))
    before = entry.runtime_data
    hass.config_entries.async_update_entry(
        entry, options={CONF_I7_HEATING: {"oven": True}}
    )
    assert before.device_heating_allowed(before.devices[0])
    await _oven_protection(hass, allowed=True, context=heating_admin)
    assert entry.runtime_data is before
    assert not before.heating_allowed
    assert before.device_heating_allowed(before.devices[0])
    assert not before.device_heating_allowed(before.devices[1])
    await _oven_protection(hass, allowed=False)
    i9_protection = _entity(hass, "select", "i9_heating_protection")
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "select",
            "select_option",
            {"option": "allow_heating"},
            target={"entity_id": i9_protection},
            blocking=True,
        )
    await hass.services.async_call(
        "select",
        "select_option",
        {"option": "allow_heating"},
        target={"entity_id": i9_protection},
        blocking=True,
        context=heating_admin,
    )
    assert before.device_heating_allowed(before.devices[2])
    assert not before.device_heating_allowed(before.devices[0])
    assert not before.device_heating_allowed(before.devices[1])
    await hass.services.async_call(
        "select",
        "select_option",
        {"option": "protected"},
        target={"entity_id": i9_protection},
        blocking=True,
    )

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {CONF_ALLOW_HEATING: True, CONF_ENABLE_CAMERA: False}
    )
    await hass.async_block_till_done()
    devices = {device.id: device for device in entry.runtime_data.devices}
    assert not entry.runtime_data.device_heating_allowed(devices["oven"])
    assert entry.runtime_data.device_heating_allowed(devices["other"])
    assert not entry.runtime_data.device_heating_allowed(devices["i9"])
    assert entry.options[CONF_DEVICE_HEATING] == {"oven": False, "i9": False}
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["remote_heating_enabled"] is True
    assert [row["remote_heating_enabled"] for row in diagnostics["devices"]] == [
        False,
        True,
        False,
    ]
    assert (
        hass.states.get(_entity(hass, "select", "oven_heating_protection")).state
        == "protected"
    )
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            {"program": "top_bottom"},
            target={"device_id": _registered_device(hass, "oven").id},
            blocking=True,
        )
    assert blocked.value.translation_key == "i7_heating_protected"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            {"program": "defrost"},
            target={"device_id": _registered_device(hass, "i9").id},
            blocking=True,
        )
    assert blocked.value.translation_key == "heating_disabled"
    assert not _requests(cloud, "POST", "/device/async/i9/bakeByManual")


@pytest.mark.parametrize(
    ("action", "status", "path"),
    [("start_oven_program", 9, "bakeByManual"), ("resume", 7, "continue")],
)
async def test_i7_protection_blocks_a_button_waiting_on_cloud_preflight(
    hass, cloud, oven, heating_admin, action, status, path
):
    entry, _, raw = oven
    if action == "start_oven_program":
        await _oven_control(
            hass,
            "select",
            "select_option",
            "selected_oven_program",
            option="convection",
        )
    raw.update(_oven_state(status))
    await entry.runtime_data.async_refresh()
    await _oven_protection(hass, allowed=True, context=heating_admin)
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def delayed_read():
        waiting.set()
        await release.wait()
        return response(raw)

    cloud.clear()
    cloud.get(f"{BASE_URL}/device/oven", payload=delayed_read, repeat=True)
    press = asyncio.create_task(_oven_control(hass, "button", "press", action))
    try:
        await asyncio.wait_for(waiting.wait(), timeout=3)
        await _oven_protection(hass, allowed=False)
    finally:
        release.set()
    with pytest.raises(ServiceValidationError) as blocked:
        await press
    assert blocked.value.translation_key == "i7_heating_protected"
    assert not _requests(cloud, "POST", f"/device/async/oven/{path}")


async def test_i7_protection_requires_an_authenticated_admin(
    hass, cloud, oven, heating_admin
):
    entry, _, _ = oven
    member = await hass.auth.async_create_user("Member", group_ids=[GROUP_ID_USER])
    assert not member.is_admin
    protection = _entity(hass, "select", "oven_heating_protection")

    await hass.services.async_call(
        "switch", "turn_off", target={"entity_id": "all"}, blocking=True
    )
    assert hass.states.get(protection).state == "protected"
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            "select", "select_last", target={"entity_id": "all"}, blocking=True
        )
    assert hass.states.get(protection).state == "protected"
    with pytest.raises(Unauthorized):
        await _oven_protection(hass, allowed=True, context=Context(user_id=member.id))
    assert hass.states.get(protection).state == "protected"
    assert not entry.runtime_data.device_heating_allowed(entry.runtime_data.devices[0])

    await _oven_protection(hass, allowed=True, context=heating_admin)
    assert hass.states.get(protection).state == "allow_heating"
    await _oven_protection(hass, allowed=False, context=Context(user_id=member.id))
    assert hass.states.get(protection).state == "protected"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")


@pytest.mark.parametrize(
    ("action", "status", "data", "path"),
    [
        ("skip_preheat", 4, {"duration": 25}, "bakeByManual"),
        ("adjust_oven_program", 6, {"duration": 5}, "adjust"),
        ("start_recipe", 9, {"recipe_id": 57}, "bakeByRecipe"),
    ],
)
async def test_i7_protection_guards_other_heating_actions(
    hass, cloud, oven, action, status, data, path
):
    _, device, raw = oven
    raw.update(_oven_state(status))
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            DOMAIN, action, data, target={"device_id": device.id}, blocking=True
        )
    assert blocked.value.translation_key == "i7_heating_protected"
    assert not _requests(cloud, "POST", f"/device/async/oven/{path}")


async def test_native_action_sends_one_command_per_device(hass, cloud, oven):
    entry, device, raw = oven
    start = f"{BASE_URL}/device/async/oven/bakeByManual?preHeatRequest=true&isNeedHistory=false"
    cloud.post(start, payload=response(None), repeat=True)
    args = {
        "program": "top_bottom",
        "top_temperature": 170,
        "bottom_temperature": 160,
        "duration": 24,
    }
    with pytest.raises(ServiceValidationError) as disabled:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            args,
            target={"device_id": device.id},
            blocking=True,
        )
    assert disabled.value.translation_key == "i7_heating_protected"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")

    options = await hass.config_entries.options.async_init(entry.entry_id)
    assert options["step_id"] == "init"
    saved = await hass.config_entries.options.async_configure(
        options["flow_id"], {CONF_ALLOW_HEATING: True, CONF_ENABLE_CAMERA: False}
    )
    await hass.async_block_till_done()
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.heating_allowed is True
    await hass.services.async_call(
        DOMAIN,
        "start_oven_program",
        args,
        target={"device_id": device.id},
        blocking=True,
    )
    [call] = _requests(cloud, "POST", "/device/async/oven/bakeByManual")
    payload = call.kwargs["json"]
    assert payload["isPreheat"] is True
    assert {
        p["name"]: p["value"] for p in payload["bakeDetails"][0]["detailParams"]
    } == {
        "上管温度": 170,
        "下管温度": 160,
        "时间": 24,
    }

    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            args,
            target={"device_id": device.id},
            blocking=True,
        )
    assert pending.value.translation_key == "transition_pending"
    assert len(_requests(cloud, "POST", "/device/async/oven/bakeByManual")) == 1
    raw.update(_oven_state(4))
    await entry.runtime_data.async_refresh()
    with pytest.raises(ServiceValidationError) as state:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            args,
            target={"device_id": device.id},
            blocking=True,
        )
    assert state.value.translation_key == "invalid_state"


async def test_reload_cannot_dispatch_an_action_waiting_for_an_old_snapshot(
    hass, cloud, oven
):
    entry, device, raw = oven
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    reading = asyncio.Event()
    resume = asyncio.Event()

    async def delayed_reading():
        reading.set()
        await resume.wait()
        return response(raw)

    cloud.clear()
    cloud.get(DEVICE_LIST, payload=response([_device(5, "oven", "i7")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/oven", payload=delayed_reading)
    cloud.get(f"{BASE_URL}/device/oven", payload=lambda: response(raw), repeat=True)
    cloud.post(
        f"{BASE_URL}/device/async/oven/bakeByManual?preHeatRequest=true&isNeedHistory=false",
        payload=response(None),
    )
    action = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            {"program": "top_bottom"},
            target={"device_id": device.id},
            blocking=True,
        )
    )
    async with asyncio.timeout(5):
        try:
            await reading.wait()
            assert await hass.config_entries.async_reload(entry.entry_id)
        finally:
            resume.set()
        with pytest.raises(ServiceValidationError) as err:
            await action
    assert err.value.translation_key == "entry_unavailable"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByManual")


async def test_removed_appliance_can_be_deleted_after_reloading_its_account(
    hass, cloud, oven
):
    entry, device, _ = oven
    integration = await loader.async_get_integration(hass, DOMAIN)
    component = await integration.async_get_component()
    assert entry.supports_remove_device
    assert not await component.async_remove_config_entry_device(hass, entry, device)
    cloud.clear()
    cloud.get(DEVICE_LIST, payload=response([]))
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert await component.async_remove_config_entry_device(hass, entry, device)

    connection = Mock()
    websocket_device_panel(hass, connection, {"id": 1, "device_id": device.id})
    connection.send_result.assert_not_called()
    assert connection.send_error.call_args.args[:2] == (1, "not_found")


async def test_i7_lamp_and_stop_are_explicit_and_ungated(hass, cloud, oven):
    _, _, raw = oven
    lamp_entity = _entity(hass, "switch", "oven_lamp")
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": lamp_entity}, blocking=True
    )
    assert _requests(cloud, "POST", "/device/async/oven/light")[0].kwargs["json"] == {
        "lampSwitch": True
    }
    assert hass.states.get(lamp_entity).state == "off"
    with _observe_states(hass, lamp_entity) as changes:
        raw.update({**_oven_state(6), "lampSwitch": 1})
        async with asyncio.timeout(3):
            assert await changes.get() == "on"

    cloud.post(
        f"{BASE_URL}/device/async/oven/stop?isNeedHistory=false",
        payload=response(None),
    )
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity(hass, "button", "oven_stop")},
        blocking=True,
    )
    assert _requests(cloud, "POST", "/device/async/oven/stop")[0].kwargs["json"] == {
        "bakeHistoryId": ""
    }


@pytest.mark.parametrize(
    ("commands", "reports", "ambiguous"),
    [
        (("on", "off"), ("on", "off"), None),
        (("off", "on"), ("off", "on"), None),
        (("on", "off", "off"), ("on", "off"), 1),
        (("on", "off", "on"), ("on", "off", "on"), None),
    ],
)
async def test_i7_lamp_observes_reports_after_rapid_reversals(
    hass, cloud, oven, commands, reports, ambiguous
):
    entry, _, raw = oven
    initial = "off" if commands[0] == "on" else "on"
    if initial == "on":
        raw["lampSwitch"] = 1
        await entry.runtime_data.async_refresh()
    entity_id = _entity(hass, "switch", "oven_lamp")
    url = f"{BASE_URL}/device/async/oven/light"
    for index, _ in enumerate(commands):
        if index == ambiguous:
            cloud.post(url, exception=TimeoutError)
        else:
            cloud.post(url, payload=response(None))

    with _observe_states(hass, entity_id) as changes:
        for index, command in enumerate(commands):
            call = hass.services.async_call(
                "switch", f"turn_{command}", {"entity_id": entity_id}, blocking=True
            )
            if index == ambiguous:
                with pytest.raises(HomeAssistantError) as error:
                    await call
                assert error.value.translation_key == "command_unconfirmed"
            else:
                await call
        assert hass.states.get(entity_id).state == initial
        async with asyncio.timeout(3):
            for reported in reports:
                raw["lampSwitch"] = int(reported == "on")
                assert await changes.get() == reported

    writes = _requests(cloud, "POST", "/device/async/oven/light")
    assert [call.kwargs["json"]["lampSwitch"] for call in writes] == [
        command == "on" for command in commands
    ]


async def test_i7_lamp_retries_a_reversal_after_a_late_matching_report(
    hass, cloud, oven
):
    _, _, raw = oven
    entity_id = _entity(hass, "switch", "oven_lamp")
    url = f"{BASE_URL}/device/async/oven/light"
    for result in (None, None, TimeoutError, None):
        if result is None:
            cloud.post(url, payload=response(None))
        else:
            cloud.post(url, exception=result)

    with _observe_states(hass, entity_id) as changes:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True
        )
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": entity_id}, blocking=True
        )
        with pytest.raises(HomeAssistantError) as error:
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": entity_id}, blocking=True
            )
        assert error.value.translation_key == "command_unconfirmed"
        raw["lampSwitch"] = 1
        async with asyncio.timeout(3):
            assert await changes.get() == "on"
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id}, blocking=True
        )

    writes = _requests(cloud, "POST", "/device/async/oven/light")
    assert [call.kwargs["json"]["lampSwitch"] for call in writes] == [
        True,
        False,
        True,
        True,
    ]


async def test_i7_lamp_coalesced_reversal_allows_a_later_noop(
    hass, cloud, oven, monkeypatch
):
    monkeypatch.setattr("custom_components.hauswirt.coordinator._READBACK_WINDOW", 0.1)
    entity_id = _entity(hass, "switch", "oven_lamp")
    cloud.post(
        f"{BASE_URL}/device/async/oven/light", payload=response(None), repeat=True
    )

    for action in ("turn_on", "turn_off"):
        await hass.services.async_call(
            "switch", action, {"entity_id": entity_id}, blocking=True
        )
    await asyncio.sleep(0.15)
    assert hass.states.get(entity_id).state == "off"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )

    writes = _requests(cloud, "POST", "/device/async/oven/light")
    assert [call.kwargs["json"]["lampSwitch"] for call in writes] == [True, False]


@pytest.mark.parametrize("light_first", [True, False])
async def test_i7_pause_is_read_back_when_interleaved_with_lamp(
    hass, cloud, oven, light_first
):
    entry, _, raw = oven
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    lamp = _entity(hass, "switch", "oven_lamp")
    status = _entity(hass, "sensor", "oven_status")
    pause = _entity(hass, "button", "oven_pause")
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    cloud.post(
        f"{BASE_URL}/device/async/oven/pause?isNeedHistory=false",
        payload=response(None),
    )
    actions = [("switch", "turn_on", lamp), ("button", "press", pause)]
    if not light_first:
        actions.reverse()

    with (
        _observe_states(hass, lamp) as lamp_changes,
        _observe_states(hass, status) as status_changes,
    ):
        async with asyncio.timeout(3):
            for domain, action, entity_id in actions:
                await hass.services.async_call(
                    domain, action, {"entity_id": entity_id}, blocking=True
                )
            raw["lampSwitch"] = 1
            assert await lamp_changes.get() == "on"
            assert hass.states.get(status).state == "baking"
            raw.update(_oven_state(7) | {"lampSwitch": 1})
            assert await status_changes.get() == "paused"


async def test_i7_publishes_a_lamp_report_seen_only_in_command_preflight(
    hass, cloud, oven, monkeypatch
):
    entry, _, raw = oven
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    monkeypatch.setattr("custom_components.hauswirt.coordinator._READBACK_DELAYS", (1,))
    lamp = _entity(hass, "switch", "oven_lamp")
    pause = _entity(hass, "button", "oven_pause")
    url = f"{BASE_URL}/device/oven"
    cloud.clear()
    cloud.get(url, payload=response(raw))
    cloud.get(url, payload=response(raw | {"lampSwitch": 1}))
    cloud.get(url, payload=response(raw), repeat=True)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    cloud.post(
        f"{BASE_URL}/device/async/oven/pause?isNeedHistory=false",
        payload=response(None),
    )

    with _observe_states(hass, lamp) as changes:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": lamp}, blocking=True
        )
        await hass.services.async_call(
            "button", "press", {"entity_id": pause}, blocking=True
        )
        async with asyncio.timeout(3):
            assert await changes.get() == "on"
            assert await changes.get() == "off"


async def test_readback_only_fetches_the_command_device(hass, cloud):
    raw = _oven_state(9)
    cloud.get(
        DEVICE_LIST,
        payload=response([_device(5, "oven", "i7"), _device(7, "bread", "A5")]),
        repeat=True,
    )
    cloud.get(f"{BASE_URL}/device/oven", payload=lambda: response(raw), repeat=True)
    cloud.get(
        f"{BASE_URL}/bread/bread", payload=response({"workState": 9}), repeat=True
    )
    entry = _entry(await _login(hass))
    lamp_entity = _entity(hass, "switch", "oven_lamp")
    initial_other_reads = len(_requests(cloud, "GET", "/bread/bread"))

    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    with _observe_states(hass, lamp_entity) as changes:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": lamp_entity}, blocking=True
        )
        raw["lampSwitch"] = 1
        async with asyncio.timeout(3):
            assert await changes.get() == "on"
    assert len(_requests(cloud, "GET", "/bread/bread")) == initial_other_reads
    await entry.runtime_data.async_refresh()
    assert len(_requests(cloud, "GET", "/bread/bread")) == initial_other_reads + 1


async def test_slow_account_poll_cannot_delay_or_overwrite_another_device_readback(
    hass, cloud
):
    raw = _oven_state(9)
    cloud.get(
        DEVICE_LIST,
        payload=response([_device(5, "oven", "i7"), _device(7, "bread", "A5")]),
        repeat=True,
    )
    cloud.get(f"{BASE_URL}/device/oven", payload=lambda: response(raw), repeat=True)
    cloud.get(f"{BASE_URL}/bread/bread", payload=response({"workState": 9}))
    entry = _entry(await _login(hass))
    lamp = _entity(hass, "switch", "oven_lamp")
    polling = asyncio.Event()
    resume = asyncio.Event()

    async def delayed_bread():
        polling.set()
        await resume.wait()
        return response({"workState": 9})

    cloud.get(f"{BASE_URL}/bread/bread", payload=delayed_bread)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    poll = asyncio.create_task(entry.runtime_data.async_refresh())
    try:
        with _observe_states(hass, lamp) as changes:
            async with asyncio.timeout(3):
                await polling.wait()
                await hass.services.async_call(
                    "switch", "turn_on", {"entity_id": lamp}, blocking=True
                )
                raw["lampSwitch"] = 1
                assert await changes.get() == "on"
    finally:
        resume.set()
        await poll
    assert hass.states.get(lamp).state == "on"


@pytest.mark.parametrize("failure", [503, 401])
async def test_readback_during_failed_account_poll_leaves_entity_unavailable(
    hass, cloud, oven, monkeypatch, failure
):
    entry, _, raw = oven
    coordinator = entry.runtime_data
    lamp = _entity(hass, "switch", "oven_lamp")
    url = f"{BASE_URL}/device/oven"
    monkeypatch.setattr("custom_components.hauswirt.coordinator._READBACK_DELAYS", (0,))
    fast_reading = asyncio.Event()
    resume_readback = asyncio.Event()

    async def delayed_readback():
        fast_reading.set()
        await resume_readback.wait()
        return response(raw | {"lampSwitch": 1})

    first_poll = None

    async def accept():
        nonlocal first_poll
        first_poll = asyncio.create_task(coordinator.async_refresh())
        await asyncio.sleep(0)
        return response(None)

    cloud.clear()
    cloud.get(url, payload=response(raw))
    cloud.get(url, status=503)
    cloud.get(url, payload=delayed_readback)
    cloud.get(url, status=failure, repeat=True)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=accept)
    async with asyncio.timeout(3):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": lamp}, blocking=True
        )
        assert first_poll is not None
        await first_poll
        await fast_reading.wait()
        assert hass.states.get(lamp).state == "unavailable"

        next_poll = asyncio.create_task(coordinator.async_refresh())
        await asyncio.sleep(0)
        resume_readback.set()
        await next_poll
    assert not coordinator.last_update_success
    assert hass.states.get(lamp).state == "unavailable"


@pytest.mark.parametrize("code", [401, 429])
async def test_readback_stops_on_auth_failure_or_rate_limit(
    hass, cloud, oven, monkeypatch, code
):
    entry, _, raw = oven
    entity_id = _entity(hass, "switch", "oven_lamp")
    monkeypatch.setattr(
        "custom_components.hauswirt.coordinator._READBACK_DELAYS", (0, 0.01, 0.01)
    )
    accepted = False
    readback = asyncio.Event()

    def accept():
        nonlocal accepted
        accepted = True
        return response(None)

    def details():
        if accepted:
            readback.set()
            return {"code": code}
        return response(raw)

    cloud.clear()
    cloud.get(f"{BASE_URL}/device/oven", payload=details, repeat=True)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=accept)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    async with asyncio.timeout(3):
        await readback.wait()
    await asyncio.sleep(0.04)
    await hass.async_block_till_done()
    assert len(_requests(cloud, "GET", "/device/oven")) == 2
    assert hass.states.get(entity_id).state == ("unavailable" if code == 401 else "off")
    active = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in active] == (
        ["reauth"] if code == 401 else []
    )
    if code == 401:
        await entry.runtime_data.async_refresh()
        assert len(_requests(cloud, "GET", "/device/oven")) == 2


async def test_rate_limit_suppresses_readback_from_another_in_flight_write(
    hass, cloud, monkeypatch
):
    monkeypatch.setattr("custom_components.hauswirt.coordinator._READBACK_DELAYS", (0,))
    cloud.get(
        DEVICE_LIST,
        payload=response([_device(5, "oven", "i7"), _device(5, "spare", "Spare i7")]),
        repeat=True,
    )
    writing = asyncio.Event()
    resume = asyncio.Event()
    limited = asyncio.Event()

    async def delayed_write():
        writing.set()
        await resume.wait()
        return response(None)

    def rate_limit():
        limited.set()
        return {"code": 429}

    oven_detail = f"{BASE_URL}/device/oven"
    for _ in range(2):
        cloud.get(oven_detail, payload=response(_oven_state(9)))
    cloud.get(oven_detail, payload=rate_limit)
    cloud.get(f"{BASE_URL}/device/spare", payload=response(_oven_state(9)), repeat=True)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=response(None))
    spare_command = f"{BASE_URL}/device/async/spare/light"
    cloud.post(spare_command, payload=delayed_write)
    await _login(hass)
    oven_lamp = _entity(hass, "switch", "oven_lamp")
    spare_lamp = _entity(hass, "switch", "spare_lamp")

    async with asyncio.timeout(3):
        async with asyncio.TaskGroup() as commands:
            commands.create_task(
                hass.services.async_call(
                    "switch", "turn_on", {"entity_id": spare_lamp}, blocking=True
                )
            )
            await writing.wait()
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": oven_lamp}, blocking=True
            )
            await limited.wait()
            resume.set()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_requests(cloud, "GET", "/device/spare")) == 2

    cloud.post(spare_command, payload=response(None))
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": spare_lamp}, blocking=True
    )
    writes = _requests(cloud, "POST", "/device/async/spare/light")
    assert [call.kwargs["json"]["lampSwitch"] for call in writes] == [True, False]


async def test_unload_cancels_in_flight_device_readback(hass, cloud, oven):
    entry, _, raw = oven
    accepted = False
    reading = asyncio.Event()
    cancelled = asyncio.Event()

    def accept():
        nonlocal accepted
        accepted = True
        return response(None)

    async def details():
        if accepted:
            reading.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return response(raw)

    cloud.clear()
    cloud.get(f"{BASE_URL}/device/oven", payload=details, repeat=True)
    cloud.post(f"{BASE_URL}/device/async/oven/light", payload=accept)
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _entity(hass, "switch", "oven_lamp")},
        blocking=True,
    )
    async with asyncio.timeout(3):
        await reading.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert cancelled.is_set()


async def test_completion_event_requires_an_observed_cycle(hass, oven):
    entry, _, raw = oven
    event_id = _entity(hass, "event", "oven_program_event")
    raw.update(_oven_state(8))
    await entry.runtime_data.async_refresh()
    assert hass.states.get(event_id).state == "unknown"

    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    raw.update(_oven_state(0))
    await entry.runtime_data.async_refresh()
    raw.update(_oven_state(8))
    await entry.runtime_data.async_refresh()
    assert hass.states.get(event_id).state == "unknown"

    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    raw.update(_oven_state(8))
    await entry.runtime_data.async_refresh()
    finished = hass.states.get(event_id)
    assert finished.attributes["event_type"] == "completed"
    await entry.runtime_data.async_refresh()
    assert hass.states.get(event_id).state == finished.state


async def test_program_listing_uses_native_response_action(hass, cloud, oven):
    _, device, _ = oven
    cloud.get(
        re.compile(rf"{BASE_URL}/recipe/product/5\?.*"),
        payload=response(
            {"records": [{"id": 423, "title": "饼干", "mediaUrl": "discard"}]}
        ),
    )
    result = await hass.services.async_call(
        DOMAIN,
        "list_programs",
        {"source": "recipes"},
        target={"device_id": device.id},
        blocking=True,
        return_response=True,
    )
    assert result == {
        _entity(hass, "sensor", "oven_status"): {
            "programs": [{"id": "423", "name": "饼干"}]
        }
    }
    descriptions = await async_get_all_descriptions(hass)
    assert set(descriptions[DOMAIN]["start_oven_program"]["fields"]) == {
        "program",
        "duration",
        "top_temperature",
        "bottom_temperature",
        "back_temperature",
    }
    catalog = await hass.services.async_call(
        DOMAIN,
        "list_programs",
        {"source": "built_in"},
        target={"device_id": device.id},
        blocking=True,
        return_response=True,
    )
    assert len(catalog[_entity(hass, "sensor", "oven_status")]["programs"]) == 14


async def test_factory_recipe_rechecks_state_after_lookup(
    hass, cloud, oven, heating_admin
):
    entry, device, raw = oven
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    cloud.get(
        f"{BASE_URL}/recipe/57",
        payload=response({"id": 57, "title": "饼干", "products": [{"id": 5}]}),
        repeat=True,
    )
    factory = response(
        {
            "program": {
                "isPreheat": True,
                "steps": [
                    {
                        "bakeModeId": 53,
                        "bakeModeName": "饼干",
                        "params": [
                            {"name": "后管温度", "value": 155},
                            {"name": "时间", "value": 15},
                        ],
                    }
                ],
            }
        }
    )

    def changed_state():
        raw.update(_oven_state(6))
        return factory

    cloud.get(f"{BASE_URL}/recipe/57/bakeParam/5", payload=changed_state)
    with pytest.raises(ServiceValidationError) as changed:
        await hass.services.async_call(
            DOMAIN,
            "start_recipe",
            {"recipe_id": 57},
            target={"device_id": device.id},
            blocking=True,
        )
    assert changed.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByRecipe")

    raw.update(_oven_state(9))
    await entry.runtime_data.async_refresh()
    await _oven_control(hass, "number", "set_value", "oven_recipe_page", value=2)
    cloud.get(
        f"{BASE_URL}/recipe/product/5?page=2&pageSize=6",
        payload=response({"records": [{"id": 57, "title": "饼干"}]}),
    )
    await _oven_control(hass, "button", "press", "load_oven_recipes")
    recipe = hass.states.get(_entity(hass, "select", "oven_selected_oven_recipe"))
    assert recipe.state == "unknown"
    assert recipe.attributes["options"] == ["饼干 (57)"]
    await _oven_control(
        hass, "select", "select_option", "selected_oven_recipe", option="饼干 (57)"
    )
    with pytest.raises(HomeAssistantError) as unavailable:
        await _oven_control(hass, "button", "press", "load_oven_recipes")
    assert unavailable.value.translation_key == "cloud_unavailable"
    assert hass.states.get(recipe.entity_id).state == "饼干 (57)"
    cloud.get(f"{BASE_URL}/recipe/product/5?page=2&pageSize=6", payload=response({}))
    with pytest.raises(HomeAssistantError) as malformed:
        await _oven_control(hass, "button", "press", "load_oven_recipes")
    assert malformed.value.translation_key == "cloud_unavailable"
    assert hass.states.get(recipe.entity_id).state == "饼干 (57)"

    start = _entity(hass, "button", "oven_start_recipe")
    assert hass.states.get(start).state != "unavailable"
    raw["status"] = 6
    await entry.runtime_data.async_refresh()
    assert hass.states.get(start).state == "unavailable"
    read_count = len(_requests(cloud, "GET", "/recipe/57"))
    await _oven_control(hass, "button", "press", "start_recipe")
    assert len(_requests(cloud, "GET", "/recipe/57")) == read_count
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByRecipe")
    raw["status"] = 9
    await entry.runtime_data.async_refresh()

    async def protect_after_lookup():
        await _oven_protection(hass, allowed=False)
        return factory

    cloud.get(f"{BASE_URL}/recipe/57/bakeParam/5", payload=protect_after_lookup)
    with pytest.raises(ServiceValidationError) as protected:
        await _oven_control(hass, "button", "press", "start_recipe")
    assert protected.value.translation_key == "i7_heating_protected"
    assert not _requests(cloud, "POST", "/device/async/oven/bakeByRecipe")
    await _oven_protection(hass, allowed=True, context=heating_admin)
    cloud.get(f"{BASE_URL}/recipe/57/bakeParam/5", payload=factory)
    cloud.post(
        f"{BASE_URL}/device/async/oven/bakeByRecipe?preHeatRequest=true&isNeedHistory=true",
        payload=response(None),
    )
    await _oven_control(hass, "button", "press", "start_recipe")
    [call] = _requests(cloud, "POST", "/device/async/oven/bakeByRecipe")
    assert call.kwargs["json"]["recipeId"] == 57
    assert call.kwargs["json"]["bakeDetails"][0]["detailParams"][1]["value"] == 15


@pytest.mark.parametrize("from_panel", [False, True])
async def test_custom_bread_slot_is_resolved_for_the_target(hass, cloud, from_panel):
    cloud.get(DEVICE_LIST, payload=response([_device(65, "bread", "A7")]), repeat=True)
    cloud.get(
        f"{BASE_URL}/bread/bread", payload=response({"workState": 9}), repeat=True
    )
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    device = _registered_device(hass, "bread")
    cloud.get(
        f"{BASE_URL}/bread/a7/custom/list/bread?deviceId=bread&pageNo=1&pageSize=30",
        payload=response(
            [
                {"id": 505, "deviceId": "different", "code": 37},
                {"id": 606, "deviceId": None, "code": 37},
                {"id": 808, "code": 37, "name": "面包"},
                {"id": 909, "deviceId": "bread", "code": 35, "name": "吐司"},
            ]
        ),
        repeat=True,
    )
    result = await hass.services.async_call(
        DOMAIN,
        "list_programs",
        {"source": "saved"},
        target={"device_id": device.id},
        blocking=True,
        return_response=True,
    )
    assert result[_entity(hass, "sensor", "bread_status")] == {
        "programs": [
            {"id": "808", "name": "面包", "slot": 3},
            {"id": "909", "name": "吐司", "slot": 1},
        ]
    }
    if from_panel:
        with pytest.raises(ServiceValidationError) as replaced:
            await hass.services.async_call(
                DOMAIN,
                "start_custom_bread",
                {"custom_slot": 3, "expected_custom_id": "807"},
                target={"device_id": device.id},
                blocking=True,
            )
        assert replaced.value.translation_key == "invalid_state"
        assert not _requests(cloud, "POST", "/bread/bread/property/customer/37")
    cloud.post(f"{BASE_URL}/bread/bread/property/customer/37", payload=response(None))
    await hass.services.async_call(
        DOMAIN,
        "start_custom_bread",
        {"custom_slot": 3, **({"expected_custom_id": "808"} if from_panel else {})},
        target={"device_id": device.id},
        blocking=True,
    )
    [call] = _requests(cloud, "POST", "/bread/bread/property/customer/37")
    assert call.kwargs["json"]["menu"] == 37
    assert call.kwargs["json"]["wordCmd"] == 1


@pytest.mark.parametrize("product", (7, 65))
async def test_bread_cloud_recipes_use_the_bound_product(hass, cloud, product):
    cloud.get(
        DEVICE_LIST, payload=response([_device(product, "bread", "Bread")]), repeat=True
    )
    cloud.get(
        f"{BASE_URL}/bread/bread", payload=response({"workState": 9}), repeat=True
    )
    _entry(await _login(hass))
    cloud.get(
        f"{BASE_URL}/recipe/product/{product}?page=2&pageSize=6",
        payload=response({"records": [{"id": 42, "title": "面包"}]}),
    )
    result = await hass.services.async_call(
        DOMAIN,
        "list_programs",
        {"source": "recipes", "page": 2},
        target={"device_id": _registered_device(hass, "bread").id},
        blocking=True,
        return_response=True,
    )
    assert result[_entity(hass, "sensor", "bread_status")] == {
        "programs": [{"id": "42", "name": "面包"}]
    }


async def test_a7_accepts_the_full_fermentation_duration(hass, cloud):
    cloud.get(DEVICE_LIST, payload=response([_device(65, "bread", "A7")]), repeat=True)
    cloud.get(
        f"{BASE_URL}/bread/bread", payload=response({"workState": 9}), repeat=True
    )
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    device = _registered_device(hass, "bread")
    cloud.post(f"{BASE_URL}/bread/bread/property", payload=response(None))
    descriptions = await async_get_all_descriptions(hass)
    duration = descriptions[DOMAIN]["start_bread"]["fields"]["duration"]
    assert duration["selector"]["number"]["max"] == 1080
    await hass.services.async_call(
        DOMAIN,
        "start_bread",
        {"menu": 741, "duration": 1080},
        target={"device_id": device.id},
        blocking=True,
    )
    [call] = _requests(cloud, "POST", "/bread/bread/property")
    assert call.kwargs["json"]["workTime"] == 1080


@pytest.fixture
async def preheating_i9(hass, cloud):
    raw = _oven_state(4)
    raw["bakeParam"].update(
        bakeType=1, relationId=57, bakeHistoryCode="cycle-1", workTime=30
    )
    cloud.get(DEVICE_LIST, payload=response([_device(6, "i9", "i9")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/i9", payload=lambda: response(raw), repeat=True)
    entry = _entry(await _login(hass))
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    return _registered_device(hass, "i9"), raw


async def test_i9_skip_rejects_overrides_before_recipe_lookup(
    hass, cloud, preheating_i9
):
    device, _ = preheating_i9
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "skip_preheat",
            {"duration": 5, "top_temperature": 150},
            target={"device_id": device.id},
            blocking=True,
        )
    assert err.value.translation_key == "skip_preheat_uses_current_program"
    assert not _requests(cloud, "GET", "/recipe/57")
    assert not _requests(cloud, "POST", "/device/async/i9/bakeByRecipe")


@pytest.mark.parametrize(
    ("change", "allowed"),
    [({}, True), ({"bakeType": 3}, False), ({"bakeHistoryCode": "cycle-2"}, False)],
)
@pytest.mark.parametrize("from_panel", [False, True])
async def test_i9_skip_after_recipe_lookup_targets_the_same_cycle(
    hass, cloud, preheating_i9, change, allowed, from_panel
):
    device, raw = preheating_i9
    detail = {"id": 57, "title": "饼干", "products": [{"id": 6}]}
    cloud.get(f"{BASE_URL}/recipe/57", payload=response(detail))

    def finish_preheat_during_lookup():
        raw["bakeParam"].update(workState=5, **change)
        return response(
            {
                "program": {
                    "isPreheat": True,
                    "steps": [
                        {
                            "bakeModeId": 1,
                            "bakeModeName": "上下管",
                            "params": [
                                {"name": "上管温度", "value": 180},
                                {"name": "下管温度", "value": 180},
                                {"name": "时间", "value": 25},
                            ],
                        }
                    ],
                }
            }
        )

    cloud.get(f"{BASE_URL}/recipe/57/bakeParam/6", payload=finish_preheat_during_lookup)
    cloud.post(
        f"{BASE_URL}/device/async/i9/bakeByRecipe?preHeatRequest=false&isNeedHistory=true",
        payload=response(None),
    )
    fields = {}
    if from_panel:
        state = hass.states.get(_entity(hass, "sensor", "i9_status"))
        fields["expected_program_context"] = state.attributes["active_program"][
            "context"
        ]
    action = hass.services.async_call(
        DOMAIN, "skip_preheat", fields, target={"device_id": device.id}, blocking=True
    )
    if allowed:
        await action
        [call] = _requests(cloud, "POST", "/device/async/i9/bakeByRecipe")
        assert call.kwargs["json"]["recipeId"] == 57
    else:
        with pytest.raises(ServiceValidationError) as err:
            await action
        assert err.value.translation_key == "invalid_state"
        assert not _requests(cloud, "POST", "/device/async/i9/bakeByRecipe")
        assert not _requests(cloud, "POST", "/device/async/i9/bakeByManual")


@pytest.mark.parametrize("report", ["rejected", "late_temperature", "preheated"])
async def test_stop_keeps_heating_blocked_until_the_device_reports_the_outcome(
    hass, cloud, preheating_i9, report
):
    device, raw = preheating_i9
    raw["bakeParam"]["bakeMode"] = -1
    cloud.post(f"{BASE_URL}/device/i9/preHeat", exception=TimeoutError)
    cloud.post(f"{BASE_URL}/device/i9/preHeat", payload=response(None), repeat=True)
    cloud.post(
        f"{BASE_URL}/device/i9/finish?isNeedHistory=true",
        payload=response(None),
        status=409 if report == "rejected" else 200,
    )
    target = {"device_id": device.id}

    with pytest.raises(HomeAssistantError) as failure:
        await hass.services.async_call(
            DOMAIN,
            "preheat_oven",
            {"temperature": 200},
            target=target,
            blocking=True,
        )
    assert failure.value.translation_key == "command_unconfirmed"
    stop = hass.services.async_call(
        "button",
        "press",
        {"entity_id": _entity(hass, "button", "i9_stop")},
        blocking=True,
    )
    if report == "rejected":
        with pytest.raises(HomeAssistantError) as rejected:
            await stop
        assert rejected.value.translation_key == "cloud_rejected"
    else:
        await stop
        raw["bakeParam"]["topTemperature"] = 200
    action, data = "preheat_oven", {"temperature": 205}
    if report == "preheated":
        raw["status"] = raw["bakeParam"]["workState"] = 5
        action, data = "start_oven_program", {"program": "top_bottom"}
    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call(
            DOMAIN, action, data, target=target, blocking=True
        )
    assert pending.value.translation_key == "transition_pending"
    assert len(_requests(cloud, "POST", "/device/i9/preHeat")) == 1
    assert not _requests(cloud, "POST", "/device/async/i9/bakeByManual")
    raw.update(_oven_state(9))
    await hass.services.async_call(
        DOMAIN, "preheat_oven", {"temperature": 205}, target=target, blocking=True
    )
    assert len(_requests(cloud, "POST", "/device/i9/preHeat")) == 2


@pytest.mark.parametrize("missing_history", [None, "0"])
async def test_i9_recipe_skip_requires_a_cycle_identifier(
    hass, cloud, preheating_i9, missing_history
):
    device, raw = preheating_i9
    raw["bakeParam"]["bakeHistoryCode"] = missing_history
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, "skip_preheat", target={"device_id": device.id}, blocking=True
        )
    assert err.value.translation_key == "invalid_state"
    assert not _requests(cloud, "GET", "/recipe/57")
    assert not _requests(cloud, "POST", "/device/async/i9/bakeByRecipe")


@pytest.fixture
async def coffee_c9(hass, cloud):
    raw = {
        "workState": 9,
        "steamState": 1,
        "coffeeCount": 0,
        "coffeeTemp": 95,
        "steamTemp": 125,
        "preSoakingTime": 2,
        "preSoakingWaitingTime": 2,
        "sleepTime": 30,
        "appointmentType": 2,
        "appointmentTimeHour": 8,
        "appointmentTimeMin": 30,
        "statusUpdateTime": 100,
    }
    cloud.get(DEVICE_LIST, payload=response([_device(11, "coffee", "C9")]), repeat=True)
    cloud.get(
        f"{BASE_URL}/coffee/coffee",
        payload=lambda: response(raw),
        repeat=True,
    )
    return _entry(await _login(hass)), raw


async def test_c5_settings_preserve_an_unconfirmed_edit(hass, cloud):
    raw = {
        "workState": 9,
        "coffeeTemp": 1,
        "grindTimeSingle": 8,
        "grindTimeDouble": 10,
        "amountSingleIta": 30,
        "amountDoubleIta": 60,
        "amountSingleAme": 30,
        "amountSingleAmeWater": 120,
        "amountDoubleAme": 60,
        "amountDoubleAmeWater": 240,
        "preSoakingTime": 2,
        "preSoakingWaitingTime": 3,
        "amountWater": 200,
        "milkTemp": 65,
    }
    cloud.get(DEVICE_LIST, payload=response([_device(9, "coffee", "C5")]), repeat=True)
    cloud.get(f"{BASE_URL}/coffee/coffee", payload=lambda: response(raw), repeat=True)
    cloud.post(
        f"{BASE_URL}/coffee/coffee/property", payload=response(None), repeat=True
    )
    _entry(await _login(hass))

    temperature = _entity(hass, "select", "coffee_coffee_temperature_level")
    grind = _entity(hass, "number", "coffee_grind_single_seconds")
    assert hass.states.get(temperature).state == "2"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": temperature, "option": "4"},
        blocking=True,
    )
    assert hass.states.get(temperature).state == "2"
    params = {"entity_id": grind, "value": 12}
    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call("number", "set_value", params, blocking=True)
    assert pending.value.translation_key == "transition_pending"
    raw["coffeeTemp"] = 3
    await hass.services.async_call("number", "set_value", params, blocking=True)
    set_temperature, set_grind = [
        request.kwargs["json"]
        for request in _requests(cloud, "POST", "/coffee/coffee/property")
    ]
    assert set_temperature["coffeeTemp"] == set_grind["coffeeTemp"] == 3
    assert set_temperature["preSoakingWaitingTime"] == 3
    assert set_grind["preSoakingWaitingTime"] == 3
    assert set_grind["grindTimeSingle"] == 12
    assert hass.states.get(temperature).state == "4"


async def test_coffee_device_settings_use_cloud_readback(hass, cloud, coffee_c9):
    entry, raw = coffee_c9
    temperature = _entity(hass, "number", "coffee_coffee_temperature")
    standby = _entity(hass, "select", "coffee_sleep_minutes")
    sensor = _entity(hass, "sensor", "coffee_coffee_temperature")
    assert hass.states.get(temperature).state == "unavailable"
    assert hass.states.get(standby).state == "unavailable"
    assert hass.states.get(sensor).state == "95"
    assert (
        entity_registry.async_get(hass).async_get(temperature).entity_category
        == "config"
    )
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await entry.runtime_data.async_refresh()
    number_state = hass.states.get(temperature)
    assert float(number_state.state) == 95
    assert number_state.attributes["min"] == 80
    assert number_state.attributes["max"] == 105
    assert number_state.attributes["step"] == 1
    assert hass.states.get(standby).attributes["options"][:3] == ["0", "30", "40"]
    cloud.post(
        f"{BASE_URL}/coffee/coffee/property", payload=response(None), repeat=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": temperature, "value": 100}, blocking=True
    )
    [command] = _requests(cloud, "POST", "/coffee/coffee/property")
    assert command.kwargs["json"]["coffeeTemp"] == 100
    assert command.kwargs["json"]["sleepTime"] == 30
    assert float(hass.states.get(temperature).state) == 95
    with pytest.raises(ServiceValidationError) as blocked:
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": standby, "option": "120"},
            blocking=True,
        )
    assert blocked.value.translation_key == "transition_pending"
    assert len(_requests(cloud, "POST", "/coffee/coffee/property")) == 1
    raw["coffeeTemp"] = 100
    await entry.runtime_data.async_refresh()
    assert float(hass.states.get(temperature).state) == 100
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": standby, "option": "120"},
        blocking=True,
    )
    assert (
        _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs["json"][
            "sleepTime"
        ]
        == 120
    )
    assert hass.states.get(standby).state == "30"
    raw["sleepTime"] = 120
    await entry.runtime_data.async_refresh()
    assert hass.states.get(standby).state == "120"


async def test_coffee_statistics_is_an_on_demand_device_action(hass, cloud, coffee_c9):
    assert hass.states.get(_entity(hass, "sensor", "coffee_coffee_count")).state == "0"
    cloud.get(
        f"{BASE_URL}/coffee/coffee/record",
        payload=response({"steamCount": 0, "grindSingle": 3, "grindDouble": 5}),
    )
    cloud.get(
        f"{BASE_URL}/coffee/coffee/log?month=202612",
        payload=response(["2026-12-08", "2026-12-02", "2026-11-21"]),
    )
    target = {"device_id": _registered_device(hass, "coffee").id}
    with pytest.raises(ServiceValidationError) as invalid:
        await hass.services.async_call(
            DOMAIN,
            "get_coffee_statistics",
            {"month": "2026-13"},
            target=target,
            blocking=True,
            return_response=True,
        )
    assert invalid.value.translation_key == "invalid_parameters"
    assert not _requests(cloud, "GET", "/coffee/coffee/record")
    result = await hass.services.async_call(
        DOMAIN,
        "get_coffee_statistics",
        {"month": "2026-12"},
        target=target,
        blocking=True,
        return_response=True,
    )
    assert result[_entity(hass, "sensor", "coffee_status")] == {
        "month": "2026-12",
        "counts": {
            "steam_count": 0,
            "grind_single_count": 3,
            "grind_double_count": 5,
            "grind_count": 8,
        },
        "dates": ["2026-12-02", "2026-12-08"],
    }


@pytest.mark.parametrize("unload", [False, True])
async def test_coffee_statistics_does_not_hold_the_control_lock(
    hass, cloud, coffee_c9, unload
):
    entry, raw = coffee_c9
    raw["steamState"] = 3
    entered, finish = asyncio.Event(), asyncio.Event()

    async def delayed_log():
        entered.set()
        await finish.wait()
        return response([])

    cloud.get(f"{BASE_URL}/coffee/coffee/record", payload=response({}))
    cloud.get(f"{BASE_URL}/coffee/coffee/log?month=202612", payload=delayed_log)
    cloud.post(f"{BASE_URL}/coffee/coffee/property", payload=response(None))
    query = asyncio.create_task(
        hass.services.async_call(
            DOMAIN,
            "get_coffee_statistics",
            {"month": "2026-12"},
            target={"device_id": _registered_device(hass, "coffee").id},
            blocking=True,
            return_response=True,
        )
    )
    try:
        async with asyncio.timeout(2):
            await entered.wait()
            if unload:
                assert await hass.config_entries.async_unload(entry.entry_id)
            else:
                await hass.services.async_call(
                    "switch",
                    "turn_off",
                    target={
                        "entity_id": _entity(
                            hass, "switch", "coffee_steam_heater_enabled"
                        )
                    },
                    blocking=True,
                )
                [shutdown] = _requests(cloud, "POST", "/coffee/coffee/property")
                assert shutdown.kwargs["json"]["steamState"] == 1
    finally:
        finish.set()
        if unload:
            with pytest.raises(ServiceValidationError) as err:
                await query
            assert err.value.translation_key == "entry_unavailable"
        else:
            assert await query


async def test_c9_settings_wait_for_the_preheat_schedule(hass, cloud, coffee_c9):
    entry, raw = coffee_c9
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await entry.runtime_data.async_refresh()
    cloud.post(
        f"{BASE_URL}/coffee/coffee/property", payload=response(None), repeat=True
    )
    await hass.services.async_call(
        DOMAIN,
        "set_coffee_preheat",
        {"repeat": "daily", "hour": 6, "minute": 15},
        target={"device_id": _registered_device(hass, "coffee").id},
        blocking=True,
    )
    settings = {
        "entity_id": _entity(hass, "number", "coffee_coffee_temperature"),
        "value": 100,
    }
    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call("number", "set_value", settings, blocking=True)
    assert error.value.translation_key == "transition_pending"
    assert len(_requests(cloud, "POST", "/coffee/coffee/property")) == 1
    raw.update(appointmentTimeHour=6, appointmentTimeMin=15)
    await hass.services.async_call("number", "set_value", settings, blocking=True)
    command = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs["json"]
    assert (command["appointmentTimeHour"], command["appointmentTimeMin"]) == (6, 15)
    assert command["coffeeTemp"] == 100


@pytest.mark.parametrize("off_accepted", [True, False])
async def test_c9_reversal_requires_an_observed_on_to_off_change(
    hass, cloud, coffee_c9, off_accepted
):
    entry, raw = coffee_c9
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    url = f"{BASE_URL}/coffee/coffee/property"
    cloud.post(url, payload=response(None))
    if not off_accepted:
        cloud.post(url, exception=TimeoutError)
    cloud.post(url, payload=response(None), repeat=True)
    target = {"entity_id": _entity(hass, "switch", "coffee_steam_heater_enabled")}
    await hass.services.async_call("switch", "turn_on", target=target, blocking=True)
    off = hass.services.async_call("switch", "turn_off", target=target, blocking=True)
    if off_accepted:
        await off
    else:
        with pytest.raises(HomeAssistantError) as err:
            await off
        assert err.value.translation_key == "command_unconfirmed"
    for state, timestamp in ((1, 100), (1, 101), (3, 102), (1, 101)):
        raw.update(steamState=state, statusUpdateTime=timestamp)
        with pytest.raises(ServiceValidationError) as pending:
            await hass.services.async_call(
                "switch", "turn_on", target=target, blocking=True
            )
        assert pending.value.translation_key == "transition_pending"
    raw.update(steamState=1, statusUpdateTime=103)
    await hass.services.async_call("switch", "turn_on", target=target, blocking=True)
    commands = _requests(cloud, "POST", "/coffee/coffee/property")
    assert [command.kwargs["json"]["steamState"] for command in commands] == [0, 1, 0]


@pytest.mark.parametrize("cancel_accepted", [False, True])
async def test_c9_can_cancel_but_cannot_enable_a_schedule_without_opt_in(
    hass, cloud, coffee_c9, cancel_accepted
):
    _, raw = coffee_c9
    raw.update(steamState=3, appointmentTimeHour=6, appointmentTimeMin=45)
    url = f"{BASE_URL}/coffee/coffee/property"
    if not cancel_accepted:
        cloud.post(url, exception=TimeoutError)
    cloud.post(url, payload=response(None), repeat=True)
    target = {"device_id": _registered_device(hass, "coffee").id}
    cancel = hass.services.async_call(
        DOMAIN, "set_coffee_preheat", {"repeat": "off"}, target=target, blocking=True
    )
    if cancel_accepted:
        await cancel
    else:
        with pytest.raises(HomeAssistantError) as pending:
            await cancel
        assert pending.value.translation_key == "command_unconfirmed"
    await hass.services.async_call(
        "switch",
        "turn_off",
        target={"entity_id": _entity(hass, "switch", "coffee_steam_heater_enabled")},
        blocking=True,
    )
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "set_coffee_preheat",
            {"repeat": "once", "hour": 6, "minute": 0},
            target=target,
            blocking=True,
        )
    assert err.value.translation_key == "heating_disabled"
    commands = [
        r.kwargs["json"] for r in _requests(cloud, "POST", "/coffee/coffee/property")
    ]
    assert [(p["appointmentType"], p["steamState"]) for p in commands] == [
        (0, 3),
        (0, 1),
    ]
    assert [(p["appointmentTimeHour"], p["appointmentTimeMin"]) for p in commands] == [
        (6, 45),
        (6, 45),
    ]


@pytest.fixture
async def coffee_c6(hass, cloud):
    raw = {
        "workState": 9,
        "sleepTime": 4,
        "sence": "家用",
        "param": [
            {"name": name, "value": value}
            for name, value in {
                "coffeeTemp": 93,
                "steamTemp": 125,
                "priorityMode": 1,
                "powerState": 1,
                "preSoakingTime": 2,
                "preSoakingWaitingTime": 2,
                "appointmentPowerOnCycle": 0,
                "appointmentPowerOnHour": 6,
                "appointmentPowerOnMin": 30,
                "appointmentPowerOnSwitch": 0,
                "appointmentPowerOffSwitch": 0,
            }.items()
        ],
    }
    cloud.get(DEVICE_LIST, payload=response([_device(85, "coffee", "C6")]), repeat=True)
    cloud.get(f"{BASE_URL}/coffee/coffee", payload=lambda: response(raw), repeat=True)
    cloud.post(
        f"{BASE_URL}/coffee/coffee/property", payload=response(None), repeat=True
    )
    return _entry(await _login(hass)), raw


async def test_c6_uses_reported_choices_and_encodes_sleep_index(hass, cloud, coffee_c6):
    entry, raw = coffee_c6
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await entry.runtime_data.async_refresh()
    standby = _entity(hass, "select", "coffee_sleep_minutes")
    temperature = _entity(hass, "select", "coffee_coffee_temperature")
    assert hass.states.get(standby).state == "60"
    assert hass.states.get(temperature).state == "93"
    assert hass.states.get(temperature).attributes["options"] == ["90", "93", "96"]
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": standby, "option": "120"},
        blocking=True,
    )
    [command] = _requests(cloud, "POST", "/coffee/coffee/property")
    assert command.kwargs["json"]["sleepTime"] == 10
    raw["param"].extend(
        {"name": f"appointmentPowerOff{field}", "value": value}
        for field, value in (("Cycle", 0), ("Hour", 20), ("Min", 30))
    )
    target = {"entity_id": _entity(hass, "switch", "coffee_power_off_schedule_enabled")}
    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call(
            "switch", "turn_on", target=target, blocking=True
        )
    assert pending.value.translation_key == "transition_pending"
    raw["sleepTime"] = 10
    await entry.runtime_data.async_refresh()
    assert hass.states.get(standby).state == "120"
    await hass.services.async_call("switch", "turn_on", target=target, blocking=True)
    timer = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs["json"]
    assert timer["appointmentPowerOffSwitch"] == 1 and timer["sleepTime"] == 10


async def test_c6_power_off_does_not_write_without_a_reported_scene(
    hass, cloud, coffee_c6
):
    entry, raw = coffee_c6
    del raw["sence"]
    await entry.runtime_data.async_refresh()
    power = _entity(hass, "switch", "coffee_coffee_power")

    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(
            "switch", "turn_off", target={"entity_id": power}, blocking=True
        )
    assert error.value.translation_key == "invalid_state"
    assert not _requests(cloud, "POST", "/coffee/coffee/property")


async def test_c6_off_schedule_readback_survives_power_off(hass, cloud, coffee_c6):
    entry, raw = coffee_c6
    raw["param"].extend(
        {"name": f"appointmentPowerOff{field}", "value": value}
        for field, value in (("Cycle", 0), ("Hour", 20), ("Min", 30))
    )
    fields = {row["name"]: row for row in raw["param"]}
    await entry.runtime_data.async_refresh()
    power = _entity(hass, "switch", "coffee_coffee_power")
    schedule = _entity(hass, "switch", "coffee_power_off_schedule_enabled")

    with (
        _observe_states(hass, power) as power_changes,
        _observe_states(hass, schedule) as schedule_changes,
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": schedule}, blocking=True
        )
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": power}, blocking=True
        )
        shutdown = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs[
            "json"
        ]
        assert (
            shutdown["powerState"] == 0 and shutdown["appointmentPowerOffSwitch"] == 1
        )
        fields["powerState"]["value"] = False
        async with asyncio.timeout(3):
            assert await power_changes.get() == "off"
            fields["appointmentPowerOffSwitch"]["value"] = True
            assert await schedule_changes.get() == "on"


async def test_c6_timer_cancellation_uses_the_reported_boiler_priority(
    hass, cloud, coffee_c6
):
    entry, raw = coffee_c6
    next(row for row in raw["param"] if row["name"] == "priorityMode")["value"] = 0
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await entry.runtime_data.async_refresh()
    priority = _entity(hass, "select", "coffee_priority_mode")
    assert hass.states.get(priority).state == "coffee"
    raw["workState"] = 24
    await entry.runtime_data.async_refresh()
    assert hass.states.get(priority).state == "unavailable"
    raw["workState"] = 9
    await entry.runtime_data.async_refresh()
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": priority, "option": "steam"},
        blocking=True,
    )
    assert hass.states.get(priority).state == "coffee"
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: False})
    await hass.services.async_call(
        DOMAIN,
        "clear_coffee_power_schedule",
        {"power": "on"},
        target={"device_id": _registered_device(hass, "coffee").id},
        blocking=True,
    )
    set_priority, cancel = [
        request.kwargs["json"]
        for request in _requests(cloud, "POST", "/coffee/coffee/property")
    ]
    assert set_priority["priorityMode"] == 1
    assert cancel["priorityMode"] == 0
    assert cancel["appointmentPowerOnCycle"] == 5
    assert cancel["appointmentPowerOnSwitch"] == 0


@pytest.mark.parametrize("clear", [False, True])
async def test_c6_protects_timer_cancellation_during_a_delayed_activation(
    hass, cloud, coffee_c6, clear
):
    entry, raw = coffee_c6
    fields = {row["name"]: row for row in raw["param"]}
    fields["appointmentPowerOnCycle"]["value"] = 5
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    target = {"device_id": _registered_device(hass, "coffee").id}
    await hass.services.async_call(
        DOMAIN,
        "set_coffee_power_schedule",
        {"power": "on", "repeat": "daily", "hour": 8, "minute": 15},
        target=target,
        blocking=True,
    )
    temperature = {
        "entity_id": _entity(hass, "select", "coffee_coffee_temperature"),
        "option": "96",
    }
    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call(
            "select", "select_option", temperature, blocking=True
        )
    assert pending.value.translation_key == "transition_pending"
    if clear:
        await hass.services.async_call(
            DOMAIN,
            "clear_coffee_power_schedule",
            {"power": "on"},
            target=target,
            blocking=True,
        )
    else:
        await hass.services.async_call(
            "switch",
            "turn_off",
            target={
                "entity_id": _entity(hass, "switch", "coffee_power_on_schedule_enabled")
            },
            blocking=True,
        )
    # A snapshot still shows the state from before the first command.
    await entry.runtime_data.async_refresh()
    fields["appointmentPowerOnSwitch"]["value"] = 1
    fields["appointmentPowerOnCycle"]["value"] = 0
    fields["appointmentPowerOnHour"]["value"] = 8
    fields["appointmentPowerOnMin"]["value"] = 15
    await hass.services.async_call(
        "switch",
        "turn_off",
        target={"entity_id": _entity(hass, "switch", "coffee_coffee_power")},
        blocking=True,
    )
    start, cancel, shutdown = [
        r.kwargs["json"] for r in _requests(cloud, "POST", "/coffee/coffee/property")
    ]
    assert start["appointmentPowerOnSwitch"] == 1
    assert (
        cancel["appointmentPowerOnSwitch"] == shutdown["appointmentPowerOnSwitch"] == 0
    )
    assert cancel["appointmentPowerOnCycle"] == 5
    assert shutdown["appointmentPowerOnCycle"] == (5 if clear else 0)
    assert shutdown["powerState"] == 0
    fields["powerState"]["value"] = 0
    fields["appointmentPowerOnSwitch"]["value"] = 0
    fields["appointmentPowerOnCycle"]["value"] = shutdown["appointmentPowerOnCycle"]
    await hass.services.async_call(
        "select", "select_option", temperature, blocking=True
    )
    update = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs["json"]
    assert update["coffeeTemp"] == 96
    assert update["appointmentPowerOnSwitch"] == 0


@pytest.mark.parametrize(
    ("direction", "use_switch"), [("on", False), ("on", True), ("off", True)]
)
async def test_c6_timer_cancellation_preserves_other_edits_without_an_on_report(
    hass, cloud, coffee_c6, monkeypatch, direction, use_switch
):
    monkeypatch.setattr("custom_components.hauswirt.coordinator._READBACK_WINDOW", 0)
    entry, raw = coffee_c6
    fields = {row["name"]: row for row in raw["param"]}
    prefix = f"appointmentPower{direction.title()}"
    if direction == "off":
        raw["param"].extend(
            {"name": f"{prefix}{field}", "value": value}
            for field, value in (("Cycle", 0), ("Hour", 20), ("Min", 30))
        )
    elif not use_switch:
        fields[f"{prefix}Cycle"]["value"] = 5
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    target = {"device_id": _registered_device(hass, "coffee").id}
    schedule = {"power": direction, "repeat": "daily", "hour": 8, "minute": 15}
    if use_switch:
        await hass.services.async_call(
            "switch",
            "turn_on",
            target={
                "entity_id": _entity(
                    hass, "switch", f"coffee_power_{direction}_schedule_enabled"
                )
            },
            blocking=True,
        )
    else:
        await hass.services.async_call(
            DOMAIN, "set_coffee_power_schedule", schedule, target=target, blocking=True
        )
    await hass.services.async_call(
        DOMAIN,
        "clear_coffee_power_schedule",
        {"power": direction},
        target=target,
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "set_coffee_settings",
        {"coffee_temperature": 96},
        target=target,
        blocking=True,
    )
    update = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs["json"]
    assert update["coffeeTemp"] == 96 and update[f"{prefix}Switch"] == 0
    assert update[f"{prefix}Cycle"] == 5
    with pytest.raises(ServiceValidationError) as pending:
        await hass.services.async_call(
            DOMAIN, "set_coffee_power_schedule", schedule, target=target, blocking=True
        )
    assert pending.value.translation_key == "transition_pending"


async def test_c6_turning_off_an_inactive_schedule_does_not_overwrite_pending_on(
    hass, cloud, coffee_c6
):
    entry, _ = coffee_c6
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    for schedule, action in (("on", "turn_on"), ("off", "turn_off")):
        switch = _entity(hass, "switch", f"coffee_power_{schedule}_schedule_enabled")
        await hass.services.async_call(
            "switch", action, target={"entity_id": switch}, blocking=True
        )
    [command] = _requests(cloud, "POST", "/coffee/coffee/property")
    assert command.kwargs["json"]["appointmentPowerOnSwitch"] == 1


@pytest.mark.parametrize("unconfirmed_start", [False, True])
async def test_c6_timer_cancellation_preserves_pending_shutdown(
    hass, cloud, coffee_c6, unconfirmed_start
):
    entry, raw = coffee_c6
    raw["statusUpdateTime"] = 100
    fields = {row["name"]: row for row in raw["param"]}
    power = {"entity_id": _entity(hass, "switch", "coffee_coffee_power")}
    if unconfirmed_start:
        fields["powerState"]["value"] = False
        hass.config_entries.async_update_entry(
            entry, options={CONF_ALLOW_HEATING: True}
        )
        await hass.services.async_call("switch", "turn_on", target=power, blocking=True)
        hass.config_entries.async_update_entry(
            entry, options={CONF_ALLOW_HEATING: False}
        )
    await hass.services.async_call("switch", "turn_off", target=power, blocking=True)
    if unconfirmed_start:
        await entry.runtime_data.async_refresh()
        fields["powerState"]["value"] = True
        raw["statusUpdateTime"] = 101

    await hass.services.async_call(
        DOMAIN,
        "clear_coffee_power_schedule",
        {"power": "off"},
        target={"device_id": _registered_device(hass, "coffee").id},
        blocking=True,
    )
    commands = _requests(cloud, "POST", "/coffee/coffee/property")
    shutdown, cancel = commands[-2:]
    assert (
        shutdown.kwargs["json"]["powerState"]
        == cancel.kwargs["json"]["powerState"]
        == 0
    )
    assert cancel.kwargs["json"]["appointmentPowerOffCycle"] == 5

    fields["powerState"]["value"] = False
    raw["param"].append({"name": "appointmentPowerOffCycle", "value": 5})
    raw["statusUpdateTime"] = 102
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await hass.services.async_call("switch", "turn_on", target=power, blocking=True)
    [on] = _requests(cloud, "POST", "/coffee/coffee/property")[len(commands) :]
    assert on.kwargs["json"]["powerState"] == 1


@pytest.mark.parametrize("clear_schedule", [False, True])
async def test_c6_power_off_preserves_a_cancelled_power_on_schedule(
    hass, cloud, coffee_c6, clear_schedule
):
    entry, raw = coffee_c6
    fields = {row["name"]: row for row in raw["param"]}
    fields["appointmentPowerOnSwitch"]["value"] = True
    target = {"device_id": _registered_device(hass, "coffee").id}
    if clear_schedule:
        await hass.services.async_call(
            DOMAIN,
            "clear_coffee_power_schedule",
            {"power": "on"},
            target=target,
            blocking=True,
        )
    else:
        await hass.services.async_call(
            "switch",
            "turn_off",
            target={
                "entity_id": _entity(hass, "switch", "coffee_power_on_schedule_enabled")
            },
            blocking=True,
        )
    await hass.services.async_call(
        "switch",
        "turn_off",
        target={"entity_id": _entity(hass, "switch", "coffee_coffee_power")},
        blocking=True,
    )
    cancel, power_off = [
        r.kwargs["json"] for r in _requests(cloud, "POST", "/coffee/coffee/property")
    ]
    assert (
        cancel["appointmentPowerOnSwitch"] == power_off["appointmentPowerOnSwitch"] == 0
    )
    assert (
        cancel["appointmentPowerOnCycle"]
        == power_off["appointmentPowerOnCycle"]
        == (5 if clear_schedule else 0)
    )
    assert power_off["powerState"] == 0

    fields["appointmentPowerOnSwitch"]["value"] = False
    fields["appointmentPowerOnCycle"]["value"] = cancel["appointmentPowerOnCycle"]
    fields["powerState"]["value"] = False
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    await hass.services.async_call(
        DOMAIN,
        "set_coffee_power_schedule",
        {"power": "on", "repeat": "daily", "hour": 6, "minute": 15},
        target=target,
        blocking=True,
    )
    new_schedule = _requests(cloud, "POST", "/coffee/coffee/property")[-1].kwargs[
        "json"
    ]
    assert new_schedule["appointmentPowerOnSwitch"] == 1
    assert new_schedule["appointmentPowerOnMin"] == 15


async def test_pending_and_error_after_ambiguous_write(hass, cloud, oven):
    entry, device, _ = oven
    hass.config_entries.async_update_entry(entry, options={CONF_ALLOW_HEATING: True})
    url = f"{BASE_URL}/device/async/oven/bakeByManual?preHeatRequest=true&isNeedHistory=false"
    cloud.post(url, exception=TimeoutError)
    with pytest.raises(HomeAssistantError) as failure:
        await hass.services.async_call(
            DOMAIN,
            "start_oven_program",
            {"program": "top_bottom"},
            target={"device_id": device.id},
            blocking=True,
        )
    assert failure.value.translation_key == "command_unconfirmed"
    assert len(_requests(cloud, "POST", "/device/async/oven/bakeByManual")) == 1


async def test_concurrent_config_submissions_send_one_sms(hass, cloud):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    sending = asyncio.Event()
    resume = asyncio.Event()

    async def send_sms():
        sending.set()
        await resume.wait()
        return response(None)

    cloud.clear()
    cloud.post(f"{BASE_URL}/sys/sendSmsCode", payload=send_sms)
    cloud.post(f"{BASE_URL}/sys/sendSmsCode", payload=response(None))
    first = asyncio.create_task(
        hass.config_entries.flow.async_configure(flow["flow_id"], {"phone": PHONE})
    )
    async with asyncio.timeout(5):
        try:
            await sending.wait()
            second = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"phone": "13800000001"}
            )
        finally:
            resume.set()
        code_form = await first
    assert second["errors"] == {"base": "sms_cooldown"}
    assert code_form["step_id"] == "code"
    assert code_form["description_placeholders"]["phone_last4"] == PHONE[-4:]
    [sent] = _requests(cloud, "POST", "/sys/sendSmsCode")
    assert sent.kwargs["json"] == {"phone": PHONE}


async def test_only_one_sms_code_is_verified_at_a_time(hass, cloud):
    cloud.clear()
    cloud.post(f"{BASE_URL}/sys/sendSmsCode", payload=response(None))
    login_url = f"{BASE_URL}/sys/loginBySmsCode"
    cloud.post(login_url, status=409)
    cloud.get(DEVICE_LIST, payload=response([_device(5, "oven", "i7")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/oven", payload=response(_oven_state(9)), repeat=True)
    login_started = asyncio.Event()
    resume = asyncio.Event()
    account = response({"user": {"id": 12345}, "token": TOKEN})

    async def verify():
        login_started.set()
        await resume.wait()
        return account

    cloud.post(login_url, payload=verify)
    cloud.post(login_url, payload=account)
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow_id = flow["flow_id"]
    configure = hass.config_entries.flow.async_configure
    assert (await configure(flow_id, {"phone": PHONE}))["step_id"] == "code"
    assert (await configure(flow_id, {"code": "0000"}))["errors"] == {
        "code": "invalid_code"
    }

    first = asyncio.create_task(configure(flow_id, {"code": CODE}))
    async with asyncio.timeout(5):
        try:
            await login_started.wait()
            second = await configure(flow_id, {"code": CODE})
        finally:
            resume.set()
        entry = _entry(await first)
    assert second["errors"] == {"base": "login_in_progress"}
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert len(_requests(cloud, "POST", "/sys/loginBySmsCode")) == 2


async def test_setup_can_retry_after_the_verification_request_is_cancelled(
    hass, cloud, monkeypatch
):
    cloud.get(DEVICE_LIST, payload=response([_device(5, "oven", "i7")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/oven", payload=response(_oven_state(9)), repeat=True)
    manager = hass.config_entries.flow
    finish = manager.async_finish_flow
    finishing = asyncio.Event()

    async def pause_before_setup(flow, result):
        if result["type"] is FlowResultType.CREATE_ENTRY and not finishing.is_set():
            finishing.set()
            await asyncio.Future()
        return await finish(flow, result)

    monkeypatch.setattr(manager, "async_finish_flow", pause_before_setup)
    flow = await manager.async_init(DOMAIN, context={"source": "user"})
    flow_id = flow["flow_id"]
    assert (await manager.async_configure(flow_id, {"phone": PHONE}))[
        "step_id"
    ] == "code"
    first = asyncio.create_task(manager.async_configure(flow_id, {"code": CODE}))
    async with asyncio.timeout(5):
        await finishing.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    entry = _entry(await manager.async_configure(flow_id, {"code": CODE}))
    assert hass.config_entries.async_entries(DOMAIN) == [entry]


@pytest.mark.parametrize(
    ("user_id", "reason"), [(678, "wrong_account"), (12345, "reauth_successful")]
)
async def test_expired_session_enters_reauth_without_sending_sms(
    hass, cloud, oven, user_id, reason
):
    entry, _, _ = oven
    cloud.clear()
    cloud.get(f"{BASE_URL}/device/oven", payload={"code": 401})
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    [[flow_id, active]] = [
        [progress["flow_id"], progress]
        for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    ]
    assert active["context"]["source"] == "reauth"
    assert active["step_id"] == "reauth_confirm"
    assert not _requests(cloud, "POST", "/sys/sendSmsCode")

    cloud.post(f"{BASE_URL}/sys/sendSmsCode", payload=response(None))
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["step_id"] == "code"
    cloud.post(
        f"{BASE_URL}/sys/loginBySmsCode",
        payload=response({"user": {"id": user_id}, "token": "new-session-token"}),
    )
    cloud.get(DEVICE_LIST, payload=response([_device(5, "oven", "i7")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/oven", payload=response(_oven_state(9)), repeat=True)
    result = await hass.config_entries.flow.async_configure(flow_id, {"code": CODE})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.data["token"] == ("new-session-token" if user_id == 12345 else TOKEN)


async def test_old_account_poll_cannot_restart_reauth_after_reload(hass, cloud):
    devices = [_device(5, "oven", "i7"), _device(7, "bread", "A5")]
    oven_url = f"{BASE_URL}/device/oven"
    bread_url = f"{BASE_URL}/bread/bread"
    cloud.get(DEVICE_LIST, payload=response(devices), repeat=True)
    cloud.get(oven_url, payload=response(_oven_state(9)))
    cloud.get(bread_url, payload=response({"workState": 9}))
    entry = _entry(await _login(hass))
    previous = entry.runtime_data
    reading_bread = asyncio.Event()
    resume_bread = asyncio.Event()

    async def delayed_bread():
        reading_bread.set()
        await resume_bread.wait()
        return response({"workState": 9})

    async def expired_oven():
        await reading_bread.wait()
        return {"code": 401}

    cloud.get(oven_url, payload=expired_oven)
    cloud.get(bread_url, payload=delayed_bread)
    async with asyncio.timeout(4):
        poll = asyncio.create_task(previous.async_refresh())
        try:
            await reading_bread.wait()
            await hass.async_block_till_done()
            flows = hass.config_entries.flow
            [reauth] = flows.async_progress_by_handler(DOMAIN)
            assert reauth["step_id"] == "reauth_confirm"

            cloud.clear()
            cloud.get(DEVICE_LIST, payload=response(devices), repeat=True)
            cloud.get(oven_url, payload=response(_oven_state(9)), repeat=True)
            cloud.get(bread_url, payload=response({"workState": 9}), repeat=True)
            cloud.post(f"{BASE_URL}/sys/sendSmsCode", payload=response(None))
            cloud.post(
                f"{BASE_URL}/sys/loginBySmsCode",
                payload=response({"user": {"id": 12345}, "token": "new-session-token"}),
            )
            assert (await flows.async_configure(reauth["flow_id"], {}))[
                "step_id"
            ] == "code"
            result = await flows.async_configure(reauth["flow_id"], {"code": CODE})
            assert result["reason"] == "reauth_successful"
            await hass.async_block_till_done()
            assert entry.runtime_data is not previous
        finally:
            resume_bread.set()
            await poll
        await hass.async_block_till_done()
    assert not flows.async_progress_by_handler(DOMAIN)
    assert hass.states.get(_entity(hass, "switch", "oven_lamp")).state == "off"


@pytest.fixture
async def oven_camera(hass, cloud, monkeypatch, unused_tcp_port, request):
    from homeassistant.components.camera import get_camera_from_entity_id

    hass.auth = await auth_manager_from_config(hass, [], [])
    monkeypatch.setattr(
        "homeassistant.components.http.async_get_source_ip",
        AsyncMock(return_value="127.0.0.1"),
    )
    assert await async_setup_component(
        hass,
        "http",
        {"http": {"server_host": ["127.0.0.1"], "server_port": unused_tcp_port}},
    )
    raw = _oven_state(9)
    cloud.get(DEVICE_LIST, payload=response([_device(6, "i9", "i9")]), repeat=True)
    cloud.get(f"{BASE_URL}/device/i9", payload=lambda: response(raw), repeat=True)
    entry = _entry(await _login(hass))
    assert _entity(hass, "camera", "i9_oven_camera") is None
    options = await hass.config_entries.options.async_init(entry.entry_id)
    changes = {CONF_ENABLE_CAMERA: True, CONF_ALLOW_HEATING: False}
    if resolution := getattr(request, "param", None):
        changes[CONF_CAMERA_RESOLUTION] = resolution
    result = await hass.config_entries.options.async_configure(
        options["flow_id"], changes
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    camera_id = _entity(hass, "camera", "i9_oven_camera")
    return entry, get_camera_from_entity_id(hass, camera_id), raw


LIVE_URL = f"{BASE_URL}/device/i9/live?videoResolution=1"
VIDEO_SOURCE = "rtmp://vendor.example/live/i9?auth_key=fixture-only"


@pytest.mark.parametrize(
    ("oven_camera", "resolution_code"),
    [(None, 1), ("480p", 3)],
    indirect=["oven_camera"],
)
async def test_oven_video_is_requested_only_on_demand_while_baking(
    hass, cloud, monkeypatch, oven_camera, resolution_code
):
    from homeassistant.components.camera import async_register_webrtc_provider

    entry, camera, raw = oven_camera
    camera_id = camera.entity_id
    assert hass.states.get(camera_id).state == "unavailable"
    assert await camera.async_create_stream() is None
    assert not _requests(cloud, "GET", "/device/i9/live")

    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    assert hass.states.get(camera_id).state == "idle"
    remove_provider = async_register_webrtc_provider(
        hass, Mock(async_is_supported=lambda source: False)
    )
    await hass.async_block_till_done()
    remove_provider()
    assert not _requests(cloud, "GET", "/device/i9/live")

    cloud.get(
        f"{BASE_URL}/device/i9/live?videoResolution={resolution_code}",
        payload=response({"liveUrl": VIDEO_SOURCE}),
    )
    stream = await camera.async_create_stream()
    assert stream is not None and stream.source == VIDEO_SOURCE
    stream.add_provider("hls")
    assert stream.endpoint_url("hls").startswith("/api/hls/")
    assert len(_requests(cloud, "GET", "/device/i9/live")) == 1

    preferences = stream.dynamic_stream_settings
    preferences.preload_stream = True
    stop_worker = AsyncMock()
    monkeypatch.setattr(stream, "_stop", stop_worker)
    raw.update(_oven_state(8))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(camera_id).state == "unavailable"
    assert camera.stream is None and preferences.preload_stream is True
    assert stream.source == VIDEO_SOURCE
    assert stream.access_token is None
    assert not stream.outputs()
    stop_worker.assert_awaited_once()


async def test_i9_saving_resolution_retires_the_open_stream(
    hass, cloud, monkeypatch, oven_camera
):
    from homeassistant.components.camera import get_camera_from_entity_id

    entry, camera, raw = oven_camera
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.get(LIVE_URL, payload=response({"liveUrl": VIDEO_SOURCE}))
    opened = await camera.async_create_stream()
    assert opened is not None
    stop = AsyncMock(wraps=opened.stop)
    monkeypatch.setattr(opened, "stop", stop)

    options = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        options["flow_id"], {**entry.options, CONF_CAMERA_RESOLUTION: "720p"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    stop.assert_awaited_once()
    assert camera.stream is None
    assert len(_requests(cloud, "GET", "/device/i9/live")) == 1

    cloud.get(
        f"{BASE_URL}/device/i9/live?videoResolution=2",
        payload=response({"liveUrl": VIDEO_SOURCE}),
    )
    current = get_camera_from_entity_id(hass, camera.entity_id)
    assert current is not camera
    new_stream = await current.async_create_stream()
    assert new_stream is not None and new_stream is not opened
    assert len(_requests(cloud, "GET", "/device/i9/live")) == 2


@pytest.mark.parametrize("stop_reason", ["ended", "refreshed", "unloaded"])
async def test_camera_discards_a_source_returned_after_the_bake_or_entry_ends(
    hass, cloud, oven_camera, stop_reason
):
    from homeassistant.components.stream.const import ATTR_STREAMS

    entry, camera, raw = oven_camera
    opening = asyncio.Event()
    resume = asyncio.Event()

    async def delayed_stream():
        opening.set()
        await resume.wait()
        return response({"liveUrl": VIDEO_SOURCE})

    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.get(LIVE_URL, payload=delayed_stream)
    opening_stream = asyncio.create_task(camera.async_create_stream())
    async with asyncio.timeout(5):
        try:
            await opening.wait()
            if stop_reason == "unloaded":
                assert await hass.config_entries.async_unload(entry.entry_id)
            else:
                raw.update(_oven_state(8))
                if stop_reason == "refreshed":
                    await entry.runtime_data.async_refresh()
        finally:
            resume.set()
        assert await opening_stream is None
    assert camera.stream is None
    assert not hass.data["stream"][ATTR_STREAMS]


@pytest.mark.parametrize("budget_exhausted", [False, True])
async def test_camera_rechecks_the_bake_within_a_bounded_source_timeout(
    cloud, monkeypatch, oven_camera, budget_exhausted
):
    from homeassistant.components.camera import Camera

    from custom_components.hauswirt import camera as hauswirt_camera

    entry, camera, raw = oven_camera
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.clear()
    detail_url = f"{BASE_URL}/device/i9"

    async def confirm_baking():
        await asyncio.sleep(0.02)
        return response(raw)

    cloud.get(detail_url, payload=lambda: response(raw))
    cloud.get(LIVE_URL, payload=response({"liveUrl": VIDEO_SOURCE}))
    cloud.get(detail_url, payload=confirm_baking)
    monkeypatch.setattr(
        f"{Camera.async_create_stream.__module__}.CAMERA_STREAM_SOURCE_TIMEOUT", 0.001
    )
    if budget_exhausted:
        monkeypatch.setattr(
            hauswirt_camera, "_LIVE_SOURCE_TIMEOUT", 0.001, raising=False
        )

    stream = await camera.async_create_stream()
    assert len(_requests(cloud, "GET", "/device/i9")) == 2
    assert (stream is None) is budget_exhausted


async def test_unloading_oven_waits_for_an_already_detached_stream(
    hass, cloud, monkeypatch, oven_camera
):
    entry, camera, raw = oven_camera
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.get(LIVE_URL, payload=response({"liveUrl": VIDEO_SOURCE}))
    stream = await camera.async_create_stream()
    stopping = asyncio.Event()
    resume = asyncio.Event()
    stopped = asyncio.Event()
    removing = asyncio.Event()
    remove_camera = camera.async_will_remove_from_hass

    async def remove():
        removing.set()
        await remove_camera()
        assert stopped.is_set()

    async def stop_worker():
        stopping.set()
        await resume.wait()
        stopped.set()

    monkeypatch.setattr(camera, "async_will_remove_from_hass", remove)
    monkeypatch.setattr(stream, "_stop", stop_worker)
    raw.update(_oven_state(8))
    await entry.runtime_data.async_refresh()
    async with asyncio.timeout(5):
        try:
            await stopping.wait()
            unload = asyncio.create_task(
                hass.config_entries.async_unload(entry.entry_id)
            )
            await removing.wait()
            assert camera.stream is None
        finally:
            resume.set()
        assert await unload
    assert stream.source == VIDEO_SOURCE


async def test_disabling_camera_with_a_queued_request_never_opens_the_vendor_stream(
    hass, cloud, monkeypatch, oven_camera
):
    entry, camera, raw = oven_camera
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.clear()
    reading = asyncio.Event()
    requesting = asyncio.Event()
    removed = asyncio.Event()
    resume = asyncio.Event()
    remove_camera = camera.async_will_remove_from_hass

    async def delayed_reading():
        reading.set()
        await resume.wait()
        return response(raw)

    async def open_stream():
        requesting.set()
        return await camera.async_create_stream()

    async def remove():
        await remove_camera()
        removed.set()

    monkeypatch.setattr(camera, "async_will_remove_from_hass", remove)
    cloud.get(f"{BASE_URL}/device/i9", payload=delayed_reading)
    cloud.get(f"{BASE_URL}/device/i9", payload=lambda: response(raw), repeat=True)
    cloud.get(LIVE_URL, payload=response({"liveUrl": VIDEO_SOURCE}))
    async with asyncio.timeout(5):
        refresh = asyncio.create_task(entry.runtime_data.async_refresh())
        try:
            await reading.wait()
            video = asyncio.create_task(open_stream())
            await requesting.wait()
            entity_registry.async_get(hass).async_update_entity(
                camera.entity_id, disabled_by=entity_registry.RegistryEntryDisabler.USER
            )
            await removed.wait()
        finally:
            resume.set()
        await refresh
        assert await video is None
    assert not _requests(cloud, "GET", "/device/i9/live")


async def test_hls_viewer_passes_the_signed_url_to_the_decoder_and_redacts_logs(
    hass, cloud, monkeypatch, oven_camera, caplog
):
    from homeassistant.components.camera import async_request_stream
    from homeassistant.components.stream import redact_credentials
    from homeassistant.components.stream.exceptions import StreamWorkerError

    entry, camera, raw = oven_camera
    raw.update(_oven_state(6))
    await entry.runtime_data.async_refresh()
    cloud.get(LIVE_URL, payload=response({"liveUrl": VIDEO_SOURCE}))
    decoder_called = asyncio.Event()
    sources = []

    def decode(source, _options, _settings, _state, _converter, interrupt):
        sources.append(source)
        hass.loop.call_soon_threadsafe(decoder_called.set)
        # Let unloading stop the worker through Core's stream lifecycle.
        interrupt.wait(timeout=5)
        raise StreamWorkerError(f"Fixture open error ({redact_credentials(source)})")

    monkeypatch.setattr("homeassistant.components.stream.worker.stream_worker", decode)
    logger = f"homeassistant.components.stream.stream.{camera.entity_id}"
    caplog.set_level(logging.DEBUG, logger=logger)
    url = await async_request_stream(hass, camera.entity_id, "hls")
    assert url.startswith("/api/hls/")
    async with asyncio.timeout(5):
        await decoder_called.wait()
        assert await hass.config_entries.async_unload(entry.entry_id)

    log_text = [
        record.getMessage() for record in caplog.records if record.name == logger
    ]
    assert sources == [VIDEO_SOURCE]
    assert any("Started stream:" in message for message in log_text)
    assert any("Error from stream worker:" in message for message in log_text)
    assert all("fixture-only" not in message for message in log_text)
