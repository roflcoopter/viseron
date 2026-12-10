"""Camera domain config."""

from __future__ import annotations

from typing import Annotated, Literal

import voluptuous as vol
from pydantic import ConfigDict, Field, SecretStr, model_validator
from pydantic_core import PydanticCustomError
from typing_extensions import Self

from viseron.components.storage.config import (
    RECORDER_SCHEMA as STORAGE_RECORDER_SCHEMA,
    TIER_SCHEMA_BASE,
    RecorderConfig as StorageRecorderConfig,
    SnapshotsConfig,
    SnapshotsTiers,
    TierRetention,
    TimelapseConfig,
    get_snapshots_schema,
    get_timelapse_schema,
)
from viseron.components.storage.const import (
    CONFIG_CONTINUOUS,
    CONFIG_EVENTS,
    CONFIG_SNAPSHOTS,
    CONFIG_TIMELAPSE,
    DESC_CONTINUOUS,
    DESC_EVENTS,
    DESC_SNAPSHOTS,
    DESC_SNAPSHOTS_TIERS,
)
from viseron.helpers.config_model import ConfigModel, MapKey
from viseron.helpers.config_types import (
    CronExpression as CronExpressionType,
    NoneToDict,
    Slug as SlugType,
    Timezone as TimezoneType,
)
from viseron.helpers.validators import (
    UNDEFINED,
    CoerceNoneToDict,
    CronExpression,
    Deprecated,
    Maybe,
    Slug,
    Timezone,
)

from .const import (
    AUTHENTICATION_BASIC,
    AUTHENTICATION_DIGEST,
    CONFIG_AUTHENTICATION,
    CONFIG_CONTINUOUS_RECORDING,
    CONFIG_CREATE_EVENT_CLIP,
    CONFIG_EXTENSION,
    CONFIG_FILENAME_PATTERN,
    CONFIG_FOLDER,
    CONFIG_IDLE_TIMEOUT,
    CONFIG_LOOKBACK,
    CONFIG_MAX_RECORDING_TIME,
    CONFIG_MJPEG_DRAW_MOTION,
    CONFIG_MJPEG_DRAW_MOTION_MASK,
    CONFIG_MJPEG_DRAW_OBJECT_MASK,
    CONFIG_MJPEG_DRAW_OBJECTS,
    CONFIG_MJPEG_DRAW_POST_PROCESSOR_MASK,
    CONFIG_MJPEG_DRAW_ZONES,
    CONFIG_MJPEG_HEIGHT,
    CONFIG_MJPEG_MIRROR,
    CONFIG_MJPEG_ROTATE,
    CONFIG_MJPEG_STREAMS,
    CONFIG_MJPEG_WIDTH,
    CONFIG_NAME,
    CONFIG_PASSWORD,
    CONFIG_RECORDER,
    CONFIG_REFRESH_INTERVAL,
    CONFIG_RETAIN,
    CONFIG_SAVE_TO_DISK,
    CONFIG_SCHEDULE,
    CONFIG_SCHEDULE_CONTINUOUS,
    CONFIG_SCHEDULE_END,
    CONFIG_SCHEDULE_EVENTS,
    CONFIG_SCHEDULE_START,
    CONFIG_SCHEDULE_TIMEZONE,
    CONFIG_STILL_IMAGE,
    CONFIG_STILL_IMAGE_HEIGHT,
    CONFIG_STILL_IMAGE_WIDTH,
    CONFIG_STORAGE,
    CONFIG_THUMBNAIL,
    CONFIG_URL,
    CONFIG_USE_LAST_SNAPSHOT_ON_ERROR,
    CONFIG_USERNAME,
    DEFAULT_AUTHENTICATION,
    DEFAULT_CONTINUOUS_RECORDING,
    DEFAULT_CREATE_EVENT_CLIP,
    DEFAULT_FILENAME_PATTERN,
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_LOOKBACK,
    DEFAULT_MAX_RECORDING_TIME,
    DEFAULT_MJPEG_DRAW_MOTION,
    DEFAULT_MJPEG_DRAW_MOTION_MASK,
    DEFAULT_MJPEG_DRAW_OBJECT_MASK,
    DEFAULT_MJPEG_DRAW_OBJECTS,
    DEFAULT_MJPEG_DRAW_POST_PROCESSOR_MASK,
    DEFAULT_MJPEG_DRAW_ZONES,
    DEFAULT_MJPEG_HEIGHT,
    DEFAULT_MJPEG_MIRROR,
    DEFAULT_MJPEG_ROTATE,
    DEFAULT_MJPEG_STREAMS,
    DEFAULT_MJPEG_WIDTH,
    DEFAULT_NAME,
    DEFAULT_PASSWORD,
    DEFAULT_RECORDER,
    DEFAULT_REFRESH_INTERVAL,
    DEFAULT_SAVE_TO_DISK,
    DEFAULT_STILL_IMAGE,
    DEFAULT_STILL_IMAGE_HEIGHT,
    DEFAULT_STILL_IMAGE_WIDTH,
    DEFAULT_STORAGE,
    DEFAULT_THUMBNAIL,
    DEFAULT_URL,
    DEFAULT_USE_LAST_SNAPSHOT_ON_ERROR,
    DEFAULT_USERNAME,
    DEPRECATED_EXTENSION,
    DEPRECATED_FILENAME_PATTERN_THUMBNAIL,
    DEPRECATED_FOLDER,
    DEPRECATED_RETAIN,
    DEPRECATION_EXTENSION,
    DEPRECATION_FOLDER,
    DEPRECATION_RETAIN,
    DESC_AUTHENTICATION,
    DESC_CONTINUOUS_RECORDING,
    DESC_CREATE_EVENT_CLIP,
    DESC_EXTENSION,
    DESC_FILENAME_PATTERN,
    DESC_FILENAME_PATTERN_THUMBNAIL,
    DESC_FOLDER,
    DESC_IDLE_TIMEOUT,
    DESC_LOOKBACK,
    DESC_MAX_RECORDING_TIME,
    DESC_MJPEG_DRAW_MOTION,
    DESC_MJPEG_DRAW_MOTION_MASK,
    DESC_MJPEG_DRAW_OBJECT_MASK,
    DESC_MJPEG_DRAW_OBJECTS,
    DESC_MJPEG_DRAW_POST_PROCESSOR_MASK,
    DESC_MJPEG_DRAW_ZONES,
    DESC_MJPEG_HEIGHT,
    DESC_MJPEG_MIRROR,
    DESC_MJPEG_ROTATE,
    DESC_MJPEG_STREAM,
    DESC_MJPEG_STREAMS,
    DESC_MJPEG_WIDTH,
    DESC_NAME,
    DESC_PASSWORD,
    DESC_RECORDER,
    DESC_REFRESH_INTERVAL,
    DESC_RETAIN,
    DESC_SAVE_TO_DISK,
    DESC_SCHEDULE,
    DESC_SCHEDULE_CONTINUOUS,
    DESC_SCHEDULE_END,
    DESC_SCHEDULE_EVENTS,
    DESC_SCHEDULE_START,
    DESC_SCHEDULE_TIMEZONE,
    DESC_STILL_IMAGE,
    DESC_STILL_IMAGE_HEIGHT,
    DESC_STILL_IMAGE_WIDTH,
    DESC_STORAGE,
    DESC_STORAGE_TIMELAPSE,
    DESC_THUMBNAIL,
    DESC_URL,
    DESC_USE_LAST_SNAPSHOT_ON_ERROR,
    DESC_USERNAME,
    INCLUSION_GROUP_AUTHENTICATION,
    MESSAGE_AUTHENTICATION,
    WARNING_EXTENSION,
    WARNING_FILENAME_PATTERN_THUMBNAIL,
    WARNING_FOLDER,
    WARNING_RETAIN,
)

MJPEG_STREAM_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONFIG_MJPEG_WIDTH,
            default=DEFAULT_MJPEG_WIDTH,
            description=DESC_MJPEG_WIDTH,
        ): vol.Coerce(int),
        vol.Optional(
            CONFIG_MJPEG_HEIGHT,
            default=DEFAULT_MJPEG_HEIGHT,
            description=DESC_MJPEG_HEIGHT,
        ): vol.Coerce(int),
        vol.Optional(
            CONFIG_MJPEG_DRAW_OBJECTS,
            default=DEFAULT_MJPEG_DRAW_OBJECTS,
            description=DESC_MJPEG_DRAW_OBJECTS,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_DRAW_MOTION,
            default=DEFAULT_MJPEG_DRAW_MOTION,
            description=DESC_MJPEG_DRAW_MOTION,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_DRAW_MOTION_MASK,
            default=DEFAULT_MJPEG_DRAW_MOTION_MASK,
            description=DESC_MJPEG_DRAW_MOTION_MASK,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_DRAW_OBJECT_MASK,
            default=DEFAULT_MJPEG_DRAW_OBJECT_MASK,
            description=DESC_MJPEG_DRAW_OBJECT_MASK,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_DRAW_POST_PROCESSOR_MASK,
            default=DEFAULT_MJPEG_DRAW_POST_PROCESSOR_MASK,
            description=DESC_MJPEG_DRAW_POST_PROCESSOR_MASK,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_DRAW_ZONES,
            default=DEFAULT_MJPEG_DRAW_ZONES,
            description=DESC_MJPEG_DRAW_ZONES,
        ): vol.Coerce(bool),
        vol.Optional(
            CONFIG_MJPEG_ROTATE,
            default=DEFAULT_MJPEG_ROTATE,
            description=DESC_MJPEG_ROTATE,
        ): vol.Coerce(int),
        vol.Optional(
            CONFIG_MJPEG_MIRROR,
            default=DEFAULT_MJPEG_MIRROR,
            description=DESC_MJPEG_MIRROR,
        ): vol.Coerce(bool),
    }
)

THUMBNAIL_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONFIG_SAVE_TO_DISK,
            default=DEFAULT_SAVE_TO_DISK,
            description=DESC_SAVE_TO_DISK,
        ): bool,
        Deprecated(
            CONFIG_FILENAME_PATTERN,
            description=DESC_FILENAME_PATTERN_THUMBNAIL,
            message=DEPRECATED_FILENAME_PATTERN_THUMBNAIL,
            warning=WARNING_FILENAME_PATTERN_THUMBNAIL,
        ): str,
    }
)


SCHEDULE_ENTRY_SCHEMA = vol.Schema(
    {
        vol.Required(
            CONFIG_SCHEDULE_START, description=DESC_SCHEDULE_START
        ): CronExpression(),
        vol.Required(
            CONFIG_SCHEDULE_END, description=DESC_SCHEDULE_END
        ): CronExpression(),
    }
)

RECORDING_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONFIG_SCHEDULE_EVENTS,
            default=UNDEFINED,
            description=DESC_SCHEDULE_EVENTS,
        ): Maybe([SCHEDULE_ENTRY_SCHEMA]),
        vol.Optional(
            CONFIG_SCHEDULE_CONTINUOUS,
            default=UNDEFINED,
            description=DESC_SCHEDULE_CONTINUOUS,
        ): Maybe([SCHEDULE_ENTRY_SCHEMA]),
        vol.Optional(
            CONFIG_SCHEDULE_TIMEZONE,
            default=UNDEFINED,
            description=DESC_SCHEDULE_TIMEZONE,
        ): Maybe(Timezone()),
    }
)

RECORDER_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONFIG_LOOKBACK, default=DEFAULT_LOOKBACK, description=DESC_LOOKBACK
        ): vol.All(int, vol.Range(min=0)),
        vol.Optional(
            CONFIG_IDLE_TIMEOUT,
            default=DEFAULT_IDLE_TIMEOUT,
            description=DESC_IDLE_TIMEOUT,
        ): vol.All(int, vol.Range(min=0)),
        vol.Optional(
            CONFIG_MAX_RECORDING_TIME,
            default=DEFAULT_MAX_RECORDING_TIME,
            description=DESC_MAX_RECORDING_TIME,
        ): vol.All(int, vol.Range(min=0)),
        Deprecated(
            CONFIG_RETAIN,
            description=DESC_RETAIN,
            message=DEPRECATED_RETAIN,
            warning=WARNING_RETAIN,
        ): vol.All(int, vol.Range(min=1)),
        Deprecated(
            CONFIG_FOLDER,
            description=DESC_FOLDER,
            message=DEPRECATED_FOLDER,
            warning=WARNING_FOLDER,
        ): str,
        vol.Optional(
            CONFIG_FILENAME_PATTERN,
            default=DEFAULT_FILENAME_PATTERN,
            description=DESC_FILENAME_PATTERN,
        ): str,
        Deprecated(
            CONFIG_EXTENSION,
            description=DESC_EXTENSION,
            message=DEPRECATED_EXTENSION,
            warning=WARNING_EXTENSION,
        ): str,
        vol.Optional(
            CONFIG_THUMBNAIL, default=DEFAULT_THUMBNAIL, description=DESC_THUMBNAIL
        ): vol.All(CoerceNoneToDict(), THUMBNAIL_SCHEMA),
        vol.Optional(
            CONFIG_CONTINUOUS,
            default=UNDEFINED,
            description=DESC_CONTINUOUS,
        ): Maybe(TIER_SCHEMA_BASE),
        vol.Optional(
            CONFIG_EVENTS,
            default=UNDEFINED,
            description=DESC_EVENTS,
        ): Maybe(TIER_SCHEMA_BASE),
        vol.Optional(
            CONFIG_CREATE_EVENT_CLIP,
            default=DEFAULT_CREATE_EVENT_CLIP,
            description=DESC_CREATE_EVENT_CLIP,
        ): bool,
        vol.Optional(
            CONFIG_CONTINUOUS_RECORDING,
            default=DEFAULT_CONTINUOUS_RECORDING,
            description=DESC_CONTINUOUS_RECORDING,
        ): bool,
        vol.Optional(
            CONFIG_SCHEDULE,
            default=UNDEFINED,
            description=DESC_SCHEDULE,
        ): Maybe(RECORDING_SCHEDULE_SCHEMA),
    }
)

STILL_IMAGE_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONFIG_URL,
            default=DEFAULT_URL,
            description=DESC_URL,
        ): Maybe(str),
        vol.Inclusive(
            CONFIG_USERNAME,
            INCLUSION_GROUP_AUTHENTICATION,
            default=DEFAULT_USERNAME,
            description=DESC_USERNAME,
        ): Maybe(str),
        vol.Inclusive(
            CONFIG_PASSWORD,
            INCLUSION_GROUP_AUTHENTICATION,
            default=DEFAULT_PASSWORD,
            description=DESC_PASSWORD,
        ): Maybe(str),
        vol.Optional(
            CONFIG_AUTHENTICATION,
            default=DEFAULT_AUTHENTICATION,
            description=DESC_AUTHENTICATION,
        ): Maybe(vol.In([AUTHENTICATION_BASIC, AUTHENTICATION_DIGEST])),
        vol.Optional(
            CONFIG_REFRESH_INTERVAL,
            default=DEFAULT_REFRESH_INTERVAL,
            description=DESC_REFRESH_INTERVAL,
        ): vol.All(int, vol.Range(min=1)),
        vol.Optional(
            CONFIG_STILL_IMAGE_WIDTH,
            default=DEFAULT_STILL_IMAGE_WIDTH,
            description=DESC_STILL_IMAGE_WIDTH,
        ): Maybe(vol.All(int, vol.Range(min=1))),
        vol.Optional(
            CONFIG_STILL_IMAGE_HEIGHT,
            default=DEFAULT_STILL_IMAGE_HEIGHT,
            description=DESC_STILL_IMAGE_HEIGHT,
        ): Maybe(vol.All(int, vol.Range(min=1))),
        vol.Optional(
            CONFIG_USE_LAST_SNAPSHOT_ON_ERROR,
            default=DEFAULT_USE_LAST_SNAPSHOT_ON_ERROR,
            description=DESC_USE_LAST_SNAPSHOT_ON_ERROR,
        ): bool,
    }
)

BASE_CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(CONFIG_NAME, default=DEFAULT_NAME, description=DESC_NAME): vol.All(
            str, vol.Length(min=1)
        ),
        vol.Optional(
            CONFIG_MJPEG_STREAMS,
            default=DEFAULT_MJPEG_STREAMS,
            description=DESC_MJPEG_STREAMS,
        ): vol.All(
            CoerceNoneToDict(),
            {Slug(description=DESC_MJPEG_STREAM): MJPEG_STREAM_SCHEMA},
        ),
        vol.Optional(
            CONFIG_RECORDER, default=DEFAULT_RECORDER, description=DESC_RECORDER
        ): vol.All(CoerceNoneToDict(), RECORDER_SCHEMA),
        vol.Optional(
            CONFIG_STILL_IMAGE,
            default=DEFAULT_STILL_IMAGE,
            description=DESC_STILL_IMAGE,
        ): vol.All(CoerceNoneToDict(), STILL_IMAGE_SCHEMA),
        vol.Optional(
            CONFIG_STORAGE,
            default=DEFAULT_STORAGE,
            description=DESC_STORAGE,
        ): Maybe(
            {
                vol.Optional(
                    CONFIG_RECORDER,
                    default=UNDEFINED,
                    description=DESC_RECORDER,
                ): Maybe(STORAGE_RECORDER_SCHEMA),
                vol.Optional(
                    CONFIG_SNAPSHOTS,
                    default=UNDEFINED,
                    description=DESC_SNAPSHOTS,
                ): Maybe(get_snapshots_schema(undefined_defaults=True)),
                vol.Optional(
                    CONFIG_TIMELAPSE,
                    default=UNDEFINED,
                    description=DESC_STORAGE_TIMELAPSE,
                ): Maybe(get_timelapse_schema()),
            }
        ),
    }
)


def plain_password(password: str | SecretStr | None) -> str | None:
    """Return a password as a plain string.

    The camera components that are not ported yet keep their password as a string,
    and the ported ones as a SecretStr. Remove this when all of them are ported.
    """
    if isinstance(password, SecretStr):
        return password.get_secret_value()
    return password


MjpegStreamName = Annotated[SlugType, MapKey(description=DESC_MJPEG_STREAM)]


class MjpegStreamConfig(ConfigModel):
    """A static MJPEG stream."""

    width: int = Field(default=DEFAULT_MJPEG_WIDTH, description=DESC_MJPEG_WIDTH)
    height: int = Field(default=DEFAULT_MJPEG_HEIGHT, description=DESC_MJPEG_HEIGHT)
    draw_objects: bool = Field(
        default=DEFAULT_MJPEG_DRAW_OBJECTS, description=DESC_MJPEG_DRAW_OBJECTS
    )
    draw_motion: bool = Field(
        default=DEFAULT_MJPEG_DRAW_MOTION, description=DESC_MJPEG_DRAW_MOTION
    )
    draw_motion_mask: bool = Field(
        default=DEFAULT_MJPEG_DRAW_MOTION_MASK, description=DESC_MJPEG_DRAW_MOTION_MASK
    )
    draw_object_mask: bool = Field(
        default=DEFAULT_MJPEG_DRAW_OBJECT_MASK, description=DESC_MJPEG_DRAW_OBJECT_MASK
    )
    draw_post_processor_mask: bool = Field(
        default=DEFAULT_MJPEG_DRAW_POST_PROCESSOR_MASK,
        description=DESC_MJPEG_DRAW_POST_PROCESSOR_MASK,
    )
    draw_zones: bool = Field(
        default=DEFAULT_MJPEG_DRAW_ZONES, description=DESC_MJPEG_DRAW_ZONES
    )
    rotate: int = Field(default=DEFAULT_MJPEG_ROTATE, description=DESC_MJPEG_ROTATE)
    mirror: bool = Field(default=DEFAULT_MJPEG_MIRROR, description=DESC_MJPEG_MIRROR)


class ThumbnailConfig(ConfigModel):
    """The thumbnail that is created when a recording starts."""

    save_to_disk: bool = Field(
        default=DEFAULT_SAVE_TO_DISK, description=DESC_SAVE_TO_DISK
    )
    filename_pattern: str | None = Field(
        default=None,
        deprecated=DEPRECATED_FILENAME_PATTERN_THUMBNAIL,
        description=DESC_FILENAME_PATTERN_THUMBNAIL,
    )


class ScheduleEntry(ConfigModel):
    """A period of time, from when start fires until end fires."""

    start: CronExpressionType = Field(description=DESC_SCHEDULE_START)
    end: CronExpressionType = Field(description=DESC_SCHEDULE_END)


class RecordingSchedule(ConfigModel):
    """When recordings are allowed. A kind that is not set is always allowed."""

    events: list[ScheduleEntry] | None = Field(
        default=None, description=DESC_SCHEDULE_EVENTS
    )
    continuous: list[ScheduleEntry] | None = Field(
        default=None, description=DESC_SCHEDULE_CONTINUOUS
    )
    timezone: TimezoneType | None = Field(
        default=None, description=DESC_SCHEDULE_TIMEZONE
    )


class RecorderConfig(ConfigModel):
    """Recorder config that all camera components share."""

    lookback: int = Field(default=DEFAULT_LOOKBACK, ge=0, description=DESC_LOOKBACK)
    idle_timeout: int = Field(
        default=DEFAULT_IDLE_TIMEOUT, ge=0, description=DESC_IDLE_TIMEOUT
    )
    max_recording_time: int = Field(
        default=DEFAULT_MAX_RECORDING_TIME, ge=0, description=DESC_MAX_RECORDING_TIME
    )
    retain: int | None = Field(
        default=None, ge=1, deprecated=DEPRECATION_RETAIN, description=DESC_RETAIN
    )
    folder: str | None = Field(
        default=None, deprecated=DEPRECATION_FOLDER, description=DESC_FOLDER
    )
    filename_pattern: str = Field(
        default=DEFAULT_FILENAME_PATTERN, description=DESC_FILENAME_PATTERN
    )
    extension: str | None = Field(
        default=None, deprecated=DEPRECATION_EXTENSION, description=DESC_EXTENSION
    )
    thumbnail: Annotated[ThumbnailConfig, NoneToDict] = Field(
        default_factory=ThumbnailConfig, description=DESC_THUMBNAIL
    )
    continuous: TierRetention | None = Field(default=None, description=DESC_CONTINUOUS)
    events: TierRetention | None = Field(default=None, description=DESC_EVENTS)
    create_event_clip: bool = Field(
        default=DEFAULT_CREATE_EVENT_CLIP, description=DESC_CREATE_EVENT_CLIP
    )
    continuous_recording: bool = Field(
        default=DEFAULT_CONTINUOUS_RECORDING, description=DESC_CONTINUOUS_RECORDING
    )
    schedule: RecordingSchedule | None = Field(default=None, description=DESC_SCHEDULE)


class StillImageConfig(ConfigModel):
    """Where the still image of a camera is fetched from."""

    model_config = ConfigDict(
        json_schema_extra={
            "dependentRequired": {
                "username": ["password"],
                "password": ["username"],
            }
        }
    )

    url: str | None = Field(default=DEFAULT_URL, description=DESC_URL)
    username: str | None = Field(default=DEFAULT_USERNAME, description=DESC_USERNAME)
    password: SecretStr | None = Field(
        default=DEFAULT_PASSWORD, description=DESC_PASSWORD
    )
    authentication: Literal["basic", "digest"] | None = Field(
        default=DEFAULT_AUTHENTICATION, description=DESC_AUTHENTICATION
    )
    refresh_interval: int = Field(
        default=DEFAULT_REFRESH_INTERVAL, ge=1, description=DESC_REFRESH_INTERVAL
    )
    width: int | None = Field(
        default=DEFAULT_STILL_IMAGE_WIDTH, ge=1, description=DESC_STILL_IMAGE_WIDTH
    )
    height: int | None = Field(
        default=DEFAULT_STILL_IMAGE_HEIGHT, ge=1, description=DESC_STILL_IMAGE_HEIGHT
    )
    use_last_snapshot_on_error: bool = Field(
        default=DEFAULT_USE_LAST_SNAPSHOT_ON_ERROR,
        description=DESC_USE_LAST_SNAPSHOT_ON_ERROR,
    )

    @model_validator(mode="after")
    def _check_authentication(self) -> Self:
        if (self.username is None) != (self.password is None):
            raise PydanticCustomError("authentication", MESSAGE_AUTHENTICATION)
        return self


class CameraSnapshotsConfig(SnapshotsConfig):
    """Snapshot tiers of a camera.

    They replace the snapshots config of the storage component as a whole,
    including the tiers of each domain, so the common tiers have no default.
    """

    tiers: SnapshotsTiers = Field(description=DESC_SNAPSHOTS_TIERS)


class CameraStorageConfig(ConfigModel):
    """Tiers of a camera. A section that is set replaces the one of storage."""

    recorder: StorageRecorderConfig | None = Field(
        default=None, description=DESC_RECORDER
    )
    snapshots: CameraSnapshotsConfig | None = Field(
        default=None, description=DESC_SNAPSHOTS
    )
    timelapse: TimelapseConfig | None = Field(
        default=None, description=DESC_STORAGE_TIMELAPSE
    )


class BaseCameraConfig(ConfigModel):
    """Config that all camera components share. They add their own keys to it."""

    name: str | None = Field(default=DEFAULT_NAME, min_length=1, description=DESC_NAME)
    mjpeg_streams: Annotated[dict[MjpegStreamName, MjpegStreamConfig], NoneToDict] = (
        Field(default_factory=dict, description=DESC_MJPEG_STREAMS)
    )
    recorder: Annotated[RecorderConfig, NoneToDict] = Field(
        default_factory=RecorderConfig, description=DESC_RECORDER
    )
    still_image: Annotated[StillImageConfig, NoneToDict] = Field(
        default_factory=StillImageConfig, description=DESC_STILL_IMAGE
    )
    storage: CameraStorageConfig | None = Field(
        default=DEFAULT_STORAGE, description=DESC_STORAGE
    )
