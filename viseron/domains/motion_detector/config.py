"""Config of the motion detector domain."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field, field_validator
from pydantic_core import PydanticCustomError

from viseron.helpers.config_model import ConfigModel
from viseron.helpers.config_types import (
    CameraIdentifier,
    Coordinates,
    FloatZeroToOne,
    NoneToDict,
)

from .const import (
    CONFIG_TRIGGER_RECORDER,
    DEFAULT_AREA,
    DEFAULT_CONSECUTIVE_FRAMES,
    DEFAULT_FPS,
    DEFAULT_HEIGHT,
    DEFAULT_MAX_MOTION_DURATION,
    DEFAULT_MAX_RECORDER_KEEPALIVE,
    DEFAULT_RECORDER_KEEPALIVE,
    DEFAULT_TRIGGER_EVENT_RECORDING,
    DEFAULT_WIDTH,
    DEPRECATED_TRIGGER_RECORDER,
    DESC_AREA,
    DESC_CAMERAS,
    DESC_CONSECUTIVE_FRAMES,
    DESC_COORDINATES,
    DESC_FPS,
    DESC_HEIGHT,
    DESC_MASK,
    DESC_MAX_MOTION_DURATION,
    DESC_MAX_RECORDER_KEEPALIVE,
    DESC_RECORDER_KEEPALIVE,
    DESC_TRIGGER_EVENT_RECORDING,
    DESC_TRIGGER_RECORDER,
    DESC_WIDTH,
)


class MotionDetectorMaskConfig(ConfigModel):
    """Mask polygon for excluding regions from motion detection."""

    coordinates: Coordinates = Field(description=DESC_COORDINATES)


class MotionDetectorCameraConfig(ConfigModel):
    """Base per-camera configuration for motion detectors."""

    trigger_recorder: bool | None = Field(
        default=None,
        deprecated=DEPRECATED_TRIGGER_RECORDER,
        description=DESC_TRIGGER_RECORDER,
    )
    trigger_event_recording: bool = Field(
        default=DEFAULT_TRIGGER_EVENT_RECORDING,
        description=DESC_TRIGGER_EVENT_RECORDING,
    )
    recorder_keepalive: bool = Field(
        default=DEFAULT_RECORDER_KEEPALIVE,
        description=DESC_RECORDER_KEEPALIVE,
    )
    max_recorder_keepalive: int = Field(
        default=DEFAULT_MAX_RECORDER_KEEPALIVE,
        ge=0,
        description=DESC_MAX_RECORDER_KEEPALIVE,
    )

    @field_validator(CONFIG_TRIGGER_RECORDER, mode="before")
    @classmethod
    def _reject_null_trigger_recorder(cls, value: Any) -> Any:
        """Reject explicit null for the deprecated boolean trigger_recorder."""
        if value is None:
            raise PydanticCustomError("bool_type", "Input should be a valid boolean")
        return value


class MotionDetectorScannerCameraConfig(MotionDetectorCameraConfig):
    """Per-camera configuration for frame-scanning motion detectors."""

    fps: float = Field(default=DEFAULT_FPS, gt=0, description=DESC_FPS)
    area: FloatZeroToOne = Field(default=DEFAULT_AREA, description=DESC_AREA)
    consecutive_frames: int = Field(
        default=DEFAULT_CONSECUTIVE_FRAMES, ge=1, description=DESC_CONSECUTIVE_FRAMES
    )
    width: int = Field(default=DEFAULT_WIDTH, description=DESC_WIDTH)
    height: int = Field(default=DEFAULT_HEIGHT, description=DESC_HEIGHT)
    mask: list[MotionDetectorMaskConfig] = Field(
        default_factory=list, description=DESC_MASK
    )


class MotionDetectorExternalCameraConfig(MotionDetectorCameraConfig):
    """Per-camera configuration for external event-driven motion detectors."""

    max_motion_duration: int = Field(
        default=DEFAULT_MAX_MOTION_DURATION,
        ge=0,
        description=DESC_MAX_MOTION_DURATION,
    )


class MotionDetectorConfig(ConfigModel):
    """Base configuration for the motion detector domain."""

    cameras: dict[
        CameraIdentifier, Annotated[MotionDetectorCameraConfig, NoneToDict]
    ] = Field(description=DESC_CAMERAS)


class MotionDetectorScannerConfig(ConfigModel):
    """Base configuration for frame-scanning motion detectors."""

    cameras: dict[
        CameraIdentifier, Annotated[MotionDetectorScannerCameraConfig, NoneToDict]
    ] = Field(description=DESC_CAMERAS)


class MotionDetectorExternalConfig(ConfigModel):
    """Base configuration for external event-driven motion detectors."""

    cameras: dict[
        CameraIdentifier, Annotated[MotionDetectorExternalCameraConfig, NoneToDict]
    ] = Field(description=DESC_CAMERAS)
