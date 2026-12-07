"""Tests for the config of the camera domain."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, patch

import pytest
import voluptuous as vol

from viseron.components.storage.config import TIER_SCHEMA_TIMELAPSE
from viseron.domains.camera.config import (
    BASE_CONFIG_SCHEMA,
    RECORDING_SCHEDULE_SCHEMA,
    BaseCameraConfig,
    StillImageConfig,
)
from viseron.domains.camera.const import (
    CONFIG_SCHEDULE_EVENTS,
    CONFIG_SCHEDULE_TIMEZONE,
)
from viseron.helpers.config_validation import ConfigValidationError, validate_config
from viseron.helpers.validators import UNDEFINED

if TYPE_CHECKING:
    from collections.abc import Iterator

RETENTION = {
    "min_size": {"gb": 1, "mb": 2},
    "max_size": {"gb": 3, "mb": 4},
    "max_age": {"days": 1, "hours": 2, "minutes": 3},
    "min_age": {"days": 0, "hours": 1, "minutes": 2},
}

EVERY_KEY = {
    "name": "Camera 1",
    "mjpeg_streams": {
        "my_stream": {
            "width": 100,
            "height": 100,
            "draw_objects": True,
            "draw_motion": True,
            "draw_motion_mask": True,
            "draw_object_mask": True,
            "draw_post_processor_mask": True,
            "draw_zones": True,
            "rotate": 45,
            "mirror": True,
        }
    },
    "recorder": {
        "lookback": 10,
        "idle_timeout": 5,
        "max_recording_time": 60,
        "retain": 7,
        "folder": "/recordings",
        "filename_pattern": "%H-%M-%S",
        "extension": "mp4",
        "thumbnail": {"save_to_disk": False, "filename_pattern": "%H-%M-%S"},
        "continuous": RETENTION,
        "events": RETENTION,
        "create_event_clip": True,
        "continuous_recording": False,
        "schedule": {
            "events": [{"start": "0 22 * * *", "end": "0 6 * * *"}],
            "continuous": [{"start": "0 8 * * mon-fri", "end": "0 18 * * mon-fri"}],
            "timezone": "Europe/Stockholm",
        },
    },
    "still_image": {
        "url": "http://camera.lan/snapshot.jpg",
        "username": "user",
        "password": "pass",
        "authentication": "digest",
        "refresh_interval": 5,
        "width": 1280,
        "height": 720,
        "use_last_snapshot_on_error": True,
    },
    "storage": {
        "recorder": {
            "tiers": [{"path": "/", "events": RETENTION, "continuous": RETENTION}]
        },
        "snapshots": {
            "tiers": [{"path": "/", **RETENTION}],
            "face_recognition": {"tiers": [{"path": "/face_recognition"}]},
            "image_classification": {"tiers": [{"path": "/image_classification"}]},
            "object_detector": {"tiers": [{"path": "/object_detector"}]},
            "license_plate_recognition": {
                "tiers": [{"path": "/license_plate_recognition"}]
            },
            "motion_detector": {"tiers": [{"path": "/motion_detector"}]},
        },
        "timelapse": {
            "tiers": [{"path": "/config/timelapse", "interval": {"seconds": 30}}]
        },
    },
}

ACCEPTED = [
    pytest.param({}, id="minimal"),
    pytest.param(EVERY_KEY, id="every_key"),
    pytest.param(
        {
            "mjpeg_streams": {
                "my_stream": {"width": 100, "height": 100, "draw_objects": True},
                "objects": {"draw_objects": True, "draw_zones": True, "rotate": 45},
            }
        },
        id="docs_mjpeg_streams",
    ),
    pytest.param(
        {
            "recorder": {
                "continuous_recording": True,
                "continuous": {"max_size": {"gb": 10}},
            }
        },
        id="docs_continuous_recording",
    ),
    pytest.param(
        {"recorder": {"events": {"max_age": {"days": 14}}}}, id="docs_events_retention"
    ),
    pytest.param(
        {
            "storage": {
                "recorder": {
                    "tiers": [
                        {
                            "path": "/",
                            "events": {"max_age": {"days": 14}},
                            "continuous": {"max_size": {"gb": 10}},
                        }
                    ]
                }
            }
        },
        id="docs_storage_retention",
    ),
    pytest.param(
        {
            "recorder": {
                "schedule": {
                    "events": [{"start": "0 22 * * *", "end": "0 6 * * *"}],
                    "continuous": [
                        {"start": "0 8 * * mon-fri", "end": "0 18 * * mon-fri"}
                    ],
                }
            }
        },
        id="docs_schedule",
    ),
    pytest.param(
        {
            "storage": {
                "timelapse": {
                    "tiers": [
                        {
                            "path": "/config/timelapse",
                            "interval": {"seconds": 30},
                            "max_age": {"days": 30},
                        }
                    ]
                }
            }
        },
        id="docs_timelapse",
    ),
    pytest.param({"recorder": {"lookback": 0}}, id="lookback_min"),
    pytest.param({"recorder": {"idle_timeout": 0}}, id="idle_timeout_min"),
    pytest.param({"recorder": {"max_recording_time": 0}}, id="max_recording_time_min"),
    pytest.param({"recorder": {"retain": 1}}, id="retain_min"),
    pytest.param({"still_image": {"refresh_interval": 1}}, id="refresh_interval_min"),
    pytest.param({"still_image": {"width": 1, "height": 1}}, id="still_image_size_min"),
]

REJECTED = [
    pytest.param({"name": ""}, id="name_empty"),
    pytest.param({"recorder": {"lookback": -1}}, id="lookback_below_range"),
    pytest.param({"recorder": {"idle_timeout": -1}}, id="idle_timeout_below_range"),
    pytest.param(
        {"recorder": {"max_recording_time": -1}}, id="max_recording_time_below_range"
    ),
    pytest.param({"recorder": {"retain": 0}}, id="retain_below_range"),
    pytest.param(
        {"still_image": {"refresh_interval": 0}}, id="refresh_interval_below_range"
    ),
    pytest.param({"still_image": {"width": 0}}, id="still_image_width_below_range"),
    pytest.param({"still_image": {"height": 0}}, id="still_image_height_below_range"),
    pytest.param(
        {"still_image": {"authentication": "ntlm"}}, id="authentication_not_supported"
    ),
    pytest.param({"still_image": {"username": "user"}}, id="username_without_password"),
    pytest.param({"still_image": {"password": "pass"}}, id="password_without_username"),
    pytest.param(
        {"recorder": {"schedule": {"events": [{"start": "nope", "end": "0 6 * * *"}]}}},
        id="schedule_start_not_cron",
    ),
    pytest.param(
        {"recorder": {"schedule": {"timezone": "Not/AZone"}}},
        id="schedule_timezone_unknown",
    ),
    pytest.param(
        {
            "storage": {
                "snapshots": {"face_recognition": {"tiers": [{"path": "/faces"}]}}
            }
        },
        id="storage_snapshots_without_tiers",
    ),
    pytest.param(
        {"storage": {"recorder": {"tiers": [{"path": "/"}, {"path": "/"}]}}},
        id="storage_recorder_path_twice",
    ),
    pytest.param(
        {"storage": {"snapshots": {"tiers": [{"path": "/"}, {"path": "/"}]}}},
        id="storage_snapshots_path_twice",
    ),
    pytest.param(
        {"storage": {"timelapse": {"tiers": [{"path": "/"}, {"path": "/"}]}}},
        id="storage_timelapse_path_twice",
    ),
]


@pytest.fixture(autouse=True)
def fixture_paths_exist() -> Iterator[Mock]:
    """Make every tier path exist."""
    with patch(
        "viseron.components.storage.config.os.path.exists", return_value=True
    ) as mock_exists:
        yield mock_exists


@pytest.mark.parametrize("config", ACCEPTED)
def test_config_is_accepted(config: dict) -> None:
    """A valid config passes validation."""
    validate_config(BaseCameraConfig, config)


@pytest.mark.parametrize("config", REJECTED)
def test_config_is_rejected(config: dict) -> None:
    """A config that is not valid fails validation."""
    with pytest.raises(ConfigValidationError):
        validate_config(BaseCameraConfig, config)


def test_defaults() -> None:
    """Keys that are not set get their defaults."""
    assert validate_config(BaseCameraConfig, {}).model_dump() == {
        "name": None,
        "mjpeg_streams": {},
        "recorder": {
            "lookback": 5,
            "idle_timeout": 10,
            "max_recording_time": 300,
            "retain": None,
            "folder": None,
            "filename_pattern": "%H:%M:%S",
            "extension": None,
            "thumbnail": {"save_to_disk": True, "filename_pattern": None},
            "continuous": None,
            "events": None,
            "create_event_clip": False,
            "continuous_recording": True,
            "schedule": None,
        },
        "still_image": {
            "url": None,
            "username": None,
            "password": None,
            "authentication": None,
            "refresh_interval": 10,
            "width": None,
            "height": None,
            "use_last_snapshot_on_error": False,
        },
        "storage": None,
    }


def test_mjpeg_stream_defaults() -> None:
    """A stream that sets no keys shows the frame as it is."""
    validated = validate_config(BaseCameraConfig, {"mjpeg_streams": {"plain": {}}})
    assert validated.mjpeg_streams["plain"].model_dump() == {
        "width": 0,
        "height": 0,
        "draw_objects": False,
        "draw_motion": False,
        "draw_motion_mask": False,
        "draw_object_mask": False,
        "draw_post_processor_mask": False,
        "draw_zones": False,
        "rotate": 0,
        "mirror": False,
    }


def test_still_image_declares_the_keys_that_go_together() -> None:
    """The docs mark username and password as given together."""
    assert StillImageConfig.model_json_schema()["dependentRequired"] == {
        "username": ["password"],
        "password": ["username"],
    }


def test_authentication_error_message() -> None:
    """Setting only one of username and password tells that both are needed."""
    with pytest.raises(
        ConfigValidationError,
        match="still_image: username and password must be provided together",
    ):
        validate_config(BaseCameraConfig, {"still_image": {"username": "user"}})


@pytest.mark.parametrize(
    "storage",
    [
        pytest.param(None, id="storage_null"),
        pytest.param({}, id="storage_empty"),
        pytest.param(
            {"recorder": None, "snapshots": None, "timelapse": None},
            id="sections_null",
        ),
    ],
)
def test_storage_sections_are_not_set(storage: dict[str, Any] | None) -> None:
    """A section that is not set, or null, leaves the tiers of the storage component.

    A section must not get default tiers, since any tiers that a camera sets
    replace those of the storage component.
    """
    validated = validate_config(BaseCameraConfig, {"storage": storage})
    if storage is None:
        assert validated.storage is None
        return
    assert validated.storage.recorder is None
    assert validated.storage.snapshots is None
    assert validated.storage.timelapse is None


def test_recorder_retention_is_not_set() -> None:
    """Retention that is not set, or null, leaves the tiers of the storage component."""
    validated = validate_config(
        BaseCameraConfig, {"recorder": {"continuous": None, "events": None}}
    )
    assert validated.recorder.continuous is None
    assert validated.recorder.events is None


def test_recorder_retention_without_rules() -> None:
    """Retention written with no rules is set, which replaces the tiers."""
    validated = validate_config(BaseCameraConfig, {"recorder": {"events": {}}})
    assert validated.recorder.events is not None
    assert not validated.recorder.events.enabled


def test_missing_tier_path_rejects_config(fixture_paths_exist: Mock) -> None:
    """The tiers that a camera sets have to be mounted, like those of storage."""
    fixture_paths_exist.return_value = False
    with pytest.raises(
        ConfigValidationError,
        match=(
            r"storage.timelapse: The /config/timelapse/ folder does not exist. "
            "Please mount it to the container."
        ),
    ):
        validate_config(
            BaseCameraConfig,
            {"storage": {"timelapse": {"tiers": [{"path": "/config/timelapse"}]}}},
        )


# Tests of the Voluptuous schemas, which are removed together with them when the
# ffmpeg and gstreamer components are ported.


def test_timezone_defaults_to_undefined():
    """Omitting timezone leaves it UNDEFINED, to be resolved at runtime."""
    result = RECORDING_SCHEDULE_SCHEMA({CONFIG_SCHEDULE_EVENTS: None})
    # voluptuous calls the UNDEFINED class as a default factory, so the stored
    # value is an instance. UNDEFINED.__eq__ makes == the idiomatic check.
    assert result[CONFIG_SCHEDULE_TIMEZONE] == UNDEFINED


def test_timezone_can_be_overridden():
    """An explicit timezone is preserved."""
    result = RECORDING_SCHEDULE_SCHEMA({CONFIG_SCHEDULE_TIMEZONE: "America/New_York"})
    assert result[CONFIG_SCHEDULE_TIMEZONE] == "America/New_York"


def test_timezone_accepts_none():
    """An explicit null falls back to runtime resolution too."""
    result = RECORDING_SCHEDULE_SCHEMA({CONFIG_SCHEDULE_TIMEZONE: None})
    assert result[CONFIG_SCHEDULE_TIMEZONE] is None


def test_invalid_timezone_override_rejected():
    """An invalid timezone override fails schema validation."""
    with pytest.raises(vol.Invalid):
        RECORDING_SCHEDULE_SCHEMA({CONFIG_SCHEDULE_TIMEZONE: "Not/AZone"})


@pytest.mark.parametrize(
    ("storage", "expected_timelapse"),
    [
        pytest.param({}, UNDEFINED, id="defaults_to_undefined"),
        pytest.param({"timelapse": None}, None, id="accepts_none"),
        pytest.param(
            {"timelapse": {"tiers": [{"path": "/timelapse/"}]}},
            {"tiers": [TIER_SCHEMA_TIMELAPSE({"path": "/timelapse/"})]},
            id="override_tiers",
        ),
    ],
)
def test_storage_timelapse(
    storage: dict[str, object], expected_timelapse: object
) -> None:
    """Cameras can override the timelapse tiers."""
    config = BASE_CONFIG_SCHEMA({"name": "Camera", "storage": storage})
    assert config["storage"]["timelapse"] == expected_timelapse
