"""Contract tests for the product 6 oven's distinct commands and programs."""

import pytest

from custom_components.hauswirt.api import InvalidResponse
from custom_components.hauswirt.device import ControlError, Device, Reading, Request
from custom_components.hauswirt.i9 import (
    CAMERA_RESOLUTIONS,
    PROFILE,
    baking_history_request,
    live_stream_request,
    read_baking_history,
    read_live_stream,
)

OVEN = Device("oven-6", 6, "Test oven", "i9")


def _reading(
    state: int, *, mode: int = 1, source: int = 3, relation: int = 41, **bake_param
) -> Reading:
    return PROFILE.read(
        {
            "status": state,
            "bakeParam": {
                "workState": state,
                "bakeMode": mode,
                "bakeType": source,
                "relationId": relation,
                "topTemperature": 175,
                "downTemperature": 165,
                "backTemperature": 180,
                "remainingWorkTime": 780,
                "workTime": 30,
                "bakeHistoryCode": "synthetic-history",
                **bake_param,
            },
        }
    )


def _write(action: str, reading: Reading, **params) -> Request:
    return PROFILE.controls[action].build(OVEN, reading, params)


def _parameters(request: Request) -> dict[str, int]:
    fields = request.body["bakeDetails"][0]["detailParams"]
    return {field["name"]: field["value"] for field in fields}


@pytest.mark.parametrize(
    ("mode", "program"),
    [
        (1, "top_bottom"),
        (2, "convection"),
        (3, "air_fry"),
        (4, "proof"),
        (5, "defrost"),
        (6, "dehydrate"),
        (7, "top"),
        (8, "bottom"),
    ],
)
def test_product_6_program_codes(mode: int, program: str) -> None:
    data = _reading(6, mode=mode)
    assert data.status == "baking"
    assert data.values["program"] == program
    assert data.values["remaining"] == 780


@pytest.mark.parametrize(
    ("work_time", "duration"),
    [(30, 30), ("45", 45), (0, None), (-1, None), (None, None)],
)
def test_oven_preserves_program_minutes_and_remaining_seconds(
    work_time: object, duration: int | None
) -> None:
    data = _reading(6, workTime=work_time)
    assert data.values["program_duration"] == duration
    assert data.values["remaining"] == 780


def test_product_6_manual_start_uses_history_and_only_active_zones() -> None:
    request = _write("start_oven_program", _reading(9), program="air_fry")
    assert request.path == "/device/async/oven-6/bakeByManual"
    assert request.query == {"preHeatRequest": "true", "isNeedHistory": "true"}
    assert request.body["isPreheat"] is True
    assert request.body["bakeDetails"][0]["productModeId"] == 3
    assert _parameters(request) == {"后管温度": 180, "时间": 30}
    assert "bakeHistoryCode" not in request.body


def test_defrost_links_both_tubes_and_skips_preheat() -> None:
    reading = _reading(9)
    request = _write(
        "start_oven_program", reading, program="defrost", top_temperature=65
    )
    assert request.query["preHeatRequest"] == "false"
    assert _parameters(request) == {"上管温度": 65, "下管温度": 65, "时间": 20}
    with pytest.raises(ControlError, match="invalid_parameters"):
        _write(
            "start_oven_program",
            reading,
            program="defrost",
            top_temperature=65,
            bottom_temperature=60,
        )


def test_i9_dehydrate_uses_model_specific_minimum_duration() -> None:
    with pytest.raises(ControlError, match="invalid_parameters"):
        _write("start_oven_program", _reading(9), program="dehydrate", duration=10)
    request = _write(
        "start_oven_program", _reading(9), program="dehydrate", duration=30
    )
    assert _parameters(request) == {"后管温度": 60, "时间": 30}


def test_standalone_preheat_and_start_after_preheat_are_distinct() -> None:
    standalone = _reading(4, mode=-1)
    assert standalone.values["standalone_preheat"] is True
    assert _write("preheat_oven", standalone, temperature=165) == Request(
        "/device/oven-6/preHeat", {"preHeatTemperature": 165}
    )
    command = _write("start_oven_program", _reading(5, mode=-1), program="top_bottom")
    assert command.query["preHeatRequest"] == "false"
    assert command.body["isPreheat"] is True
    with pytest.raises(ControlError, match="invalid_parameters"):
        _write("preheat_oven", _reading(9), temperature=166)
    with pytest.raises(ControlError, match="invalid_state"):
        _write("preheat_oven", _reading(4), temperature=165)
    with pytest.raises(ControlError, match="invalid_state"):
        _write("start_oven_program", _reading(5), program="top_bottom")


@pytest.mark.parametrize(
    ("action", "state", "verb"),
    [("pause", 6, "pause"), ("resume", 7, "continue"), ("stop", 7, "stop")],
)
def test_product_6_history_command_targets_current_cycle(
    action: str, state: int, verb: str
) -> None:
    assert _write(action, _reading(state)) == Request(
        f"/device/async/oven-6/{verb}",
        {"bakeHistoryCode": "synthetic-history"},
        {"isNeedHistory": "true"},
    )
    with pytest.raises(ControlError, match="invalid_state"):
        _write(action, _reading(state, bakeHistoryCode=None))


def test_end_preheat_and_acknowledge_use_finish_with_empty_body() -> None:
    finish = Request("/device/oven-6/finish", {}, {"isNeedHistory": "true"})
    assert _write("stop", _reading(4, bakeHistoryCode=None)) == finish
    assert _write("stop", _reading(5, mode=-1, bakeHistoryCode=None)) == finish
    assert _write("finish", _reading(8)) == finish
    assert _write("stop", _reading(5)).path == "/device/async/oven-6/stop"


def test_manual_direct_bake_uses_minutes_and_code_from_current_program() -> None:
    request = _write("skip_preheat", _reading(4, mode=2))
    assert request.path == "/device/async/oven-6/bakeByManual"
    assert request.query == {"preHeatRequest": "false", "isNeedHistory": "true"}
    assert request.body["isPreheat"] is False
    assert request.body["bakeHistoryCode"] == "synthetic-history"
    assert _parameters(request) == {"后管温度": 180, "时间": 30}


def test_direct_recipe_bake_preserves_current_temperatures_and_duration() -> None:
    data = {
        "recipe_id": "41",
        "recipe": {"id": 41, "title": "Test recipe", "products": [{"id": 6}]},
        "recipe_program": {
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
        },
    }
    reading = _reading(4, source=1)
    request = _write("skip_preheat", reading, **data)
    assert request.path == "/device/async/oven-6/bakeByRecipe"
    assert request.query == {"preHeatRequest": "false", "isNeedHistory": "true"}
    assert request.body["isPreheat"] is True
    assert _parameters(request) == {"上管温度": 175, "下管温度": 165, "时间": 30}
    with pytest.raises(ControlError, match="invalid_state"):
        _write("skip_preheat", _reading(4, source=1, relation=42), **data)


def test_adjust_is_not_available_for_built_in_recipe_programs() -> None:
    preset = _reading(6, source=1, relation=10)
    assert preset.values["program_source"] == "preset"
    with pytest.raises(ControlError, match="invalid_state"):
        _write("adjust_oven_program", preset, duration=15)

    request = _write(
        "adjust_oven_program", _reading(7), duration=15, top_temperature=180
    )
    assert request.path == "/device/async/oven-6/adjust"
    assert request.query == {"isNeedHistory": "true"}
    assert request.body["bakeHistoryCode"] == "synthetic-history"
    assert _parameters(request) == {"上管温度": 180, "下管温度": 165, "时间": 15}

    preheating_preset = _reading(4, source=1, relation=10)
    assert _write("adjust_oven_program", preheating_preset, duration=15).path.endswith(
        "/adjust"
    )


def test_extra_time_uses_finished_cycle_and_independent_duration_bounds() -> None:
    data = _reading(8, mode=6, backTemperature=60)
    request = _write("extend_oven_program", data, duration=5)
    assert request.path == "/device/async/oven-6/moreTime"
    assert request.body["bakeHistoryCode"] == "synthetic-history"
    assert _parameters(request) == {"后管温度": 60, "时间": 5}
    with pytest.raises(ControlError, match="invalid_parameters"):
        _write("extend_oven_program", data, duration=11)


def test_start_saved_multi_program_checks_ownership_and_preheat() -> None:
    multi = {
        "id": 41,
        "deviceId": OVEN.id,
        "step": [{"productModeId": 1}],
        "isPreheat": True,
    }
    request = _write(
        "start_multi_program", _reading(9), multi_bake_id=41, multi_program=multi
    )
    assert request == Request(
        "/device/async/oven-6/bakeByMulti",
        {"multiBakeId": 41},
        {"preHeatRequest": "true", "isNeedHistory": "true"},
    )
    followup = _write("skip_preheat", _reading(5, source=4))
    assert followup == Request("/device/async/oven-6/bakeByMulti", {"multiBakeId": 41})
    with pytest.raises(ControlError, match="invalid_parameters"):
        _write(
            "start_multi_program",
            _reading(9),
            multi_bake_id=41,
            multi_program={**multi, "deviceId": "different-oven"},
        )


def test_history_read_matches_pagination_and_omits_live_cycle_and_media() -> None:
    assert baking_history_request(OVEN, 2) == (
        "/bakeHistory/",
        {"pageNo": "2", "pageSize": "10", "deviceId": "oven-6"},
    )
    with pytest.raises(ControlError, match="invalid_parameters"):
        baking_history_request(OVEN, 0)
    assert read_baking_history(
        {
            "records": [
                {"id": 4, "bakeHistoryCode": "synthetic-history"},
                {
                    "id": 1,
                    "title": "Test cycle",
                    "bakeHistoryCode": "older-history",
                    "bakeType": 3,
                    "videoUrl": "https://media.invalid/private-token",
                    "bakeDetails": [
                        {
                            "productModeId": 1,
                            "productModeName": "上下管",
                            "startTime": "2026-12-02 11:51:09",
                            "detailParams": [
                                {"name": "时间", "value": "30"},
                                {"name": "上管温度", "value": "180"},
                            ],
                        }
                    ],
                },
            ]
        },
        _reading(6),
    ) == [
        {
            "id": "1",
            "title": "Test cycle",
            "source": "manual",
            "steps": [
                {
                    "program_id": 1,
                    "name": "上下管",
                    "start_time": "2026-12-02 11:51:09",
                    "duration_minutes": 30,
                    "top_temperature": 180,
                }
            ],
        }
    ]


@pytest.mark.parametrize(
    ("quality", "resolution"), [("1080p", "1"), ("720p", "2"), ("480p", "3")]
)
def test_camera_request_uses_vendor_resolution(quality: str, resolution: str) -> None:
    assert live_stream_request(OVEN, _reading(6), CAMERA_RESOLUTIONS[quality]) == (
        "/device/oven-6/live",
        {"videoResolution": resolution},
    )


def test_camera_request_defaults_to_1080p_and_requires_active_baking() -> None:
    assert live_stream_request(OVEN, _reading(6)) == (
        "/device/oven-6/live",
        {"videoResolution": "1"},
    )
    with pytest.raises(ControlError, match="invalid_state"):
        live_stream_request(OVEN, _reading(7))
    with pytest.raises(ControlError, match="invalid_parameters"):
        live_stream_request(OVEN, _reading(6), 4)


def test_camera_adapter_passes_signed_rtmp_through_to_player() -> None:
    url = "rtmp://media.invalid/oven/stream?auth_key=test-signature"
    assert read_live_stream({"liveUrl": url}) == url
    for invalid in (
        {},
        {"liveUrl": "https://media.invalid/oven/stream.m3u8"},
        {"liveUrl": "rtmp:///no-host"},
        {"liveUrl": "rtmp://media.invalid:invalid/oven/stream"},
        {"liveUrl": "rtmp://media.invalid/oven\n/stream"},
    ):
        with pytest.raises(InvalidResponse):
            read_live_stream(invalid)
