"""Tests for motion_detector config."""

from __future__ import annotations

import warnings
from typing import Any

import pytest
import voluptuous as vol
from pydantic import BaseModel
from scripts.gen_docs.model_docs import convert_model

from viseron.domains.motion_detector import CAMERA_SCHEMA, CAMERA_SCHEMA_SCANNER
from viseron.domains.motion_detector.config import (
    MotionDetectorCameraConfig,
    MotionDetectorConfig,
    MotionDetectorExternalCameraConfig,
    MotionDetectorExternalConfig,
    MotionDetectorScannerCameraConfig,
    MotionDetectorScannerConfig,
)
from viseron.helpers.config_model import LegacyConfigAccessWarning
from viseron.helpers.config_validation import ConfigValidationError, validate_config

TRIANGLE = [
    {"x": 0, "y": 0},
    {"x": 10, "y": 0},
    {"x": 5, "y": 5},
]


@pytest.mark.parametrize("value", [0, 0.0, "0"])
def test_camera_schema_rejects_zero_fps(value: Any) -> None:
    """Test that fps 0 is rejected by the legacy Voluptuous schema."""
    with pytest.raises(vol.Invalid):
        CAMERA_SCHEMA_SCANNER({"fps": value})


def test_camera_schema_accepts_positive_fps() -> None:
    """Test that positive fractional fps values are accepted by Voluptuous."""
    assert CAMERA_SCHEMA_SCANNER({"fps": 0.5})["fps"] == 0.5
    assert CAMERA_SCHEMA_SCANNER({})["fps"] == 1


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"cameras": {"camera_one": {}}}, id="empty_camera"),
        pytest.param({"cameras": {"camera_one": None}}, id="null_camera"),
        pytest.param(
            {
                "cameras": {
                    "camera_1": {
                        "trigger_event_recording": True,
                        "recorder_keepalive": False,
                        "max_recorder_keepalive": 0,
                    }
                }
            },
            id="every_key",
        ),
    ],
)
def test_base_config_is_accepted(config: dict[str, Any]) -> None:
    """Valid MotionDetectorConfig payloads pass validation."""
    validate_config(MotionDetectorConfig, config)


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="missing_cameras"),
        pytest.param({"cameras": None}, id="null_cameras"),
        pytest.param({"cameras": {"Camera 1": {}}}, id="invalid_camera_identifier"),
        pytest.param(
            {"cameras": {"camera_one": {"unknown": True}}}, id="unknown_camera_key"
        ),
        pytest.param({"cameras": {}, "extra": 1}, id="unknown_top_key"),
    ],
)
def test_base_config_is_rejected(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorConfig payloads are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorConfig, config)


def test_null_camera_config_is_normalized() -> None:
    """A null camera section normalizes to defaults."""
    validated = validate_config(MotionDetectorConfig, {"cameras": {"camera_one": None}})
    assert validated.cameras["camera_one"].model_dump() == {
        "trigger_recorder": None,
        "trigger_event_recording": False,
        "recorder_keepalive": True,
        "max_recorder_keepalive": 30,
    }


def test_base_camera_defaults_and_deprecated_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Base camera defaults are applied and deprecated trigger_recorder warns."""
    defaulted = validate_config(MotionDetectorCameraConfig, {})
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", LegacyConfigAccessWarning)
        assert "trigger_recorder" not in defaulted

    validated = validate_config(MotionDetectorCameraConfig, {"trigger_recorder": True})
    assert validated.trigger_recorder is True
    assert "Config option 'trigger_recorder' is deprecated" in caplog.text


def test_trigger_recorder_explicit_null_parity() -> None:
    """Explicit null trigger_recorder is rejected by both Voluptuous and Pydantic."""
    with pytest.raises(vol.Invalid):
        CAMERA_SCHEMA({"trigger_recorder": None})

    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorCameraConfig, {"trigger_recorder": None})


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"max_recorder_keepalive": -1}, id="negative_keepalive"),
        pytest.param({"max_recorder_keepalive": "abc"}, id="invalid_keepalive_type"),
        pytest.param(
            {"trigger_event_recording": "not_a_bool"}, id="invalid_trigger_type"
        ),
        pytest.param({"recorder_keepalive": "not_a_bool"}, id="invalid_keepalive_bool"),
    ],
)
def test_base_camera_rejects_invalid(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorCameraConfig values are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorCameraConfig, config)


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="defaults"),
        pytest.param({"fps": 0.5}, id="fractional_fps"),
        pytest.param({"area": 0.0}, id="area_min"),
        pytest.param({"area": 1.0}, id="area_max"),
        pytest.param(
            {
                "fps": 2,
                "area": 0.25,
                "width": 640,
                "height": 480,
                "mask": [{"coordinates": TRIANGLE}],
                "trigger_event_recording": True,
                "recorder_keepalive": False,
                "max_recorder_keepalive": 60,
            },
            id="every_key",
        ),
    ],
)
def test_scanner_camera_is_accepted(config: dict[str, Any]) -> None:
    """Valid MotionDetectorScannerCameraConfig payloads pass validation."""
    validate_config(MotionDetectorScannerCameraConfig, config)


def test_scanner_camera_defaults() -> None:
    """Scanner camera model populates expected defaults."""
    validated = validate_config(MotionDetectorScannerCameraConfig, {})
    assert validated.model_dump() == {
        "trigger_recorder": None,
        "trigger_event_recording": False,
        "recorder_keepalive": True,
        "max_recorder_keepalive": 30,
        "fps": 1,
        "area": 0.08,
        "width": 300,
        "height": 300,
        "mask": [],
    }


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"fps": 0}, id="fps_zero_int"),
        pytest.param({"fps": 0.0}, id="fps_zero_float"),
        pytest.param({"fps": "0"}, id="fps_zero_str"),
        pytest.param({"fps": -1}, id="fps_negative"),
        pytest.param({"area": -0.01}, id="area_below_min"),
        pytest.param({"area": 1.01}, id="area_above_max"),
        pytest.param({"width": "wide"}, id="invalid_width"),
        pytest.param({"height": "tall"}, id="invalid_height"),
        pytest.param({"mask": [{"coordinates": TRIANGLE[:2]}]}, id="mask_too_few_pts"),
        pytest.param(
            {"mask": [{"coordinates": TRIANGLE, "extra": 1}]}, id="mask_unknown_key"
        ),
        pytest.param({"unknown": 123}, id="unknown_key"),
    ],
)
def test_scanner_camera_is_rejected(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorScannerCameraConfig payloads are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorScannerCameraConfig, config)


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="defaults"),
        pytest.param({"max_motion_duration": 0}, id="duration_zero"),
        pytest.param(
            {
                "max_motion_duration": 60,
                "trigger_event_recording": True,
                "recorder_keepalive": False,
                "max_recorder_keepalive": 10,
            },
            id="every_key",
        ),
    ],
)
def test_external_camera_is_accepted(config: dict[str, Any]) -> None:
    """Valid MotionDetectorExternalCameraConfig payloads pass validation."""
    validate_config(MotionDetectorExternalCameraConfig, config)


def test_external_camera_defaults() -> None:
    """External camera model populates expected defaults."""
    validated = validate_config(MotionDetectorExternalCameraConfig, {})
    assert validated.model_dump() == {
        "trigger_recorder": None,
        "trigger_event_recording": False,
        "recorder_keepalive": True,
        "max_recorder_keepalive": 30,
        "max_motion_duration": 0,
    }


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"max_motion_duration": -1}, id="negative_duration"),
        pytest.param({"max_motion_duration": "abc"}, id="invalid_duration_type"),
        pytest.param({"unknown": True}, id="unknown_key"),
    ],
)
def test_external_camera_is_rejected(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorExternalCameraConfig payloads are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorExternalCameraConfig, config)


def _docs_by_name(model: type[BaseModel]) -> dict[str, dict[str, Any]]:
    """Index convert_model() entries by option name, including deprecated ones."""
    return {
        (
            entry["name"]["name"] if isinstance(entry["name"], dict) else entry["name"]
        ): entry
        for entry in convert_model(model)
    }


def test_models_convert_for_docs() -> None:
    """Pydantic models convert cleanly for documentation generation."""
    scanner_docs = _docs_by_name(MotionDetectorScannerCameraConfig)
    assert scanner_docs["trigger_recorder"]["deprecated"] is True
    assert scanner_docs["fps"]["valueMin"] == 0
    assert scanner_docs["area"]["valueMin"] == 0.0
    assert scanner_docs["area"]["valueMax"] == 1.0

    external_docs = _docs_by_name(MotionDetectorExternalCameraConfig)
    assert external_docs["trigger_recorder"]["deprecated"] is True
    assert external_docs["max_motion_duration"]["valueMin"] == 0


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"cameras": {"camera_one": None}}, id="null_camera"),
        pytest.param({"cameras": {"camera_one": {}}}, id="empty_camera"),
        pytest.param(
            {
                "cameras": {
                    "camera_1": {
                        "fps": 2.5,
                        "area": 0.2,
                        "width": 640,
                        "height": 480,
                        "mask": [{"coordinates": TRIANGLE}],
                    }
                }
            },
            id="scanner_options",
        ),
    ],
)
def test_scanner_top_level_config_is_accepted(config: dict[str, Any]) -> None:
    """Valid MotionDetectorScannerConfig payloads pass validation."""
    validated = validate_config(MotionDetectorScannerConfig, config)
    assert isinstance(
        validated.cameras[
            "camera_one" if "camera_one" in validated.cameras else "camera_1"
        ],
        MotionDetectorScannerCameraConfig,
    )


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="missing_cameras"),
        pytest.param({"cameras": {"Camera 1": {}}}, id="invalid_camera_id"),
        pytest.param({"cameras": {"camera_one": {"fps": 0}}}, id="zero_fps"),
        pytest.param(
            {"cameras": {"camera_one": {"unknown": True}}}, id="unknown_camera_key"
        ),
    ],
)
def test_scanner_top_level_config_is_rejected(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorScannerConfig payloads are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorScannerConfig, config)


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"cameras": {"camera_one": None}}, id="null_camera"),
        pytest.param({"cameras": {"camera_one": {}}}, id="empty_camera"),
        pytest.param(
            {
                "cameras": {
                    "camera_1": {
                        "max_motion_duration": 45,
                        "trigger_event_recording": True,
                    }
                }
            },
            id="external_options",
        ),
    ],
)
def test_external_top_level_config_is_accepted(config: dict[str, Any]) -> None:
    """Valid MotionDetectorExternalConfig payloads pass validation."""
    validated = validate_config(MotionDetectorExternalConfig, config)
    assert isinstance(
        validated.cameras[
            "camera_one" if "camera_one" in validated.cameras else "camera_1"
        ],
        MotionDetectorExternalCameraConfig,
    )


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({}, id="missing_cameras"),
        pytest.param({"cameras": {"Camera 1": {}}}, id="invalid_camera_id"),
        pytest.param(
            {"cameras": {"camera_one": {"max_motion_duration": -1}}},
            id="negative_duration",
        ),
        pytest.param(
            {"cameras": {"camera_one": {"unknown": True}}}, id="unknown_camera_key"
        ),
    ],
)
def test_external_top_level_config_is_rejected(config: dict[str, Any]) -> None:
    """Invalid MotionDetectorExternalConfig payloads are rejected."""
    with pytest.raises(ConfigValidationError):
        validate_config(MotionDetectorExternalConfig, config)
