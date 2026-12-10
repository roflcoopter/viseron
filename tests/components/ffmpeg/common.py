"""Test helpers for the ffmpeg component."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from viseron.components.ffmpeg.camera import CONFIG_SCHEMA
from viseron.components.ffmpeg.config import CameraConfig
from viseron.helpers.config_validation import validate_config


def camera_config(**keys: Any) -> CameraConfig:
    """Return the validated config of an FFmpeg camera, with the given keys.

    The paths of the tiers it sets do not have to exist.
    """
    config = {"host": "test_host", "port": 1234, "path": "/", **keys}
    with patch("viseron.components.storage.config._check_path_exists"):
        validated = validate_config(CONFIG_SCHEMA, {"test_camera": config})
    return validated.root["test_camera"]
