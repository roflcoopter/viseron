"""Tests for motion_detector config."""

import pytest
import voluptuous as vol

from viseron.domains.motion_detector import CAMERA_SCHEMA_SCANNER


@pytest.mark.parametrize("value", [0, 0.0, "0"])
def test_camera_schema_rejects_zero_fps(value):
    """Test that fps 0 is rejected."""
    with pytest.raises(vol.Invalid):
        CAMERA_SCHEMA_SCANNER({"fps": value})


def test_camera_schema_accepts_positive_fps():
    """Test that positive fractional fps values are accepted."""
    assert CAMERA_SCHEMA_SCANNER({"fps": 0.5})["fps"] == 0.5
    assert CAMERA_SCHEMA_SCANNER({})["fps"] == 1


@pytest.mark.parametrize("value", [0, -1, -5])
def test_camera_schema_rejects_invalid_consecutive_frames(value):
    """Test that consecutive_frames must be at least 1."""
    with pytest.raises(vol.Invalid):
        CAMERA_SCHEMA_SCANNER({"consecutive_frames": value})


def test_camera_schema_accepts_consecutive_frames():
    """Test that valid consecutive_frames values are accepted."""
    assert CAMERA_SCHEMA_SCANNER({})["consecutive_frames"] == 1
    assert CAMERA_SCHEMA_SCANNER({"consecutive_frames": 5})["consecutive_frames"] == 5
