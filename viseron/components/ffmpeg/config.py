"""FFmpeg configuration."""

from __future__ import annotations

import os
from typing import Annotated, Any, Literal

from pydantic import ConfigDict, Field, RootModel, SecretStr

from viseron.const import ENV_CUDA_SUPPORTED, ENV_VAAPI_SUPPORTED
from viseron.domains.camera.config import BaseCameraConfig, RecorderConfig
from viseron.helpers.config_model import ComponentRoot, ConfigModel
from viseron.helpers.config_types import CameraIdentifier, NoneToDict, OneOf

from .const import (
    DEFAULT_AUDIO_CODEC,
    DEFAULT_CODEC,
    DEFAULT_FFMPEG_LOGLEVEL,
    DEFAULT_FFMPEG_RECOVERABLE_ERRORS,
    DEFAULT_FFPROBE_LOGLEVEL,
    DEFAULT_FPS,
    DEFAULT_FRAME_TIMEOUT,
    DEFAULT_GLOBAL_ARGS,
    DEFAULT_HEIGHT,
    DEFAULT_HWACCEL_ARGS,
    DEFAULT_INPUT_ARGS,
    DEFAULT_PASSWORD,
    DEFAULT_PIX_FMT,
    DEFAULT_PROTOCOL,
    DEFAULT_RAW_COMMAND,
    DEFAULT_RECORD_ONLY,
    DEFAULT_RECORDER_AUDIO_CODEC,
    DEFAULT_RECORDER_AUDIO_FILTERS,
    DEFAULT_RECORDER_HWACCEL_ARGS,
    DEFAULT_RECORDER_OUTPUT_ARGS,
    DEFAULT_RECORDER_VIDEO_FILTERS,
    DEFAULT_RTSP_TRANSPORT,
    DEFAULT_STREAM_FORMAT,
    DEFAULT_SUBSTREAM,
    DEFAULT_USERNAME,
    DEFAULT_VIDEO_FILTERS,
    DEFAULT_WIDTH,
    DESC_AUDIO_CODEC,
    DESC_CAMERA,
    DESC_CODEC,
    DESC_COMPONENT,
    DESC_FFMPEG_LOGLEVEL,
    DESC_FFMPEG_RECOVERABLE_ERRORS,
    DESC_FFPROBE_LOGLEVEL,
    DESC_FPS,
    DESC_FRAME_TIMEOUT,
    DESC_GLOBAL_ARGS,
    DESC_HEIGHT,
    DESC_HOST,
    DESC_HWACCEL_ARGS,
    DESC_INPUT_ARGS,
    DESC_PASSWORD,
    DESC_PATH,
    DESC_PIX_FMT,
    DESC_PORT,
    DESC_PROTOCOL,
    DESC_RAW_COMMAND,
    DESC_RECORD_ONLY,
    DESC_RECORDER,
    DESC_RECORDER_AUDIO_CODEC,
    DESC_RECORDER_AUDIO_FILTERS,
    DESC_RECORDER_CODEC,
    DESC_RECORDER_FFMPEG_LOGLEVEL,
    DESC_RECORDER_HWACCEL_ARGS,
    DESC_RECORDER_OUTPUT_ARGS,
    DESC_RECORDER_VIDEO_FILTERS,
    DESC_RTSP_TRANSPORT,
    DESC_SEGMENTS_FOLDER,
    DESC_STREAM_FORMAT,
    DESC_SUBSTREAM,
    DESC_USERNAME,
    DESC_VIDEO_FILTERS,
    DESC_WIDTH,
    FFMPEG_LOGLEVELS,
    HWACCEL_VAAPI,
    STREAM_FORMAT_MAP,
)

FFmpegLogLevel = Annotated[str, OneOf(FFMPEG_LOGLEVELS)]
StreamFormat = Annotated[str, OneOf(STREAM_FORMAT_MAP)]


def get_default_hwaccel_args() -> list[str]:
    """Return hardware acceleration args for FFmpeg."""
    # Dont enable VA-API if CUDA is available
    if (
        os.getenv(ENV_VAAPI_SUPPORTED) == "true"
        and os.getenv(ENV_CUDA_SUPPORTED) != "true"
    ):
        return HWACCEL_VAAPI
    return DEFAULT_HWACCEL_ARGS


class StreamConfig(ConfigModel):
    """A stream of a camera. The substream has the same keys as the camera."""

    path: str = Field(min_length=1, description=DESC_PATH)
    port: int = Field(ge=1, description=DESC_PORT)
    stream_format: StreamFormat = Field(
        default=DEFAULT_STREAM_FORMAT, description=DESC_STREAM_FORMAT
    )
    protocol: Literal["rtsp", "rtsps", "rtmp", "http", "https"] | None = Field(
        default=DEFAULT_PROTOCOL, description=DESC_PROTOCOL
    )
    width: int | None = Field(default=DEFAULT_WIDTH, description=DESC_WIDTH)
    height: int | None = Field(default=DEFAULT_HEIGHT, description=DESC_HEIGHT)
    fps: int | None = Field(default=DEFAULT_FPS, ge=1, description=DESC_FPS)
    input_args: list[str] | None = Field(
        default=DEFAULT_INPUT_ARGS, description=DESC_INPUT_ARGS
    )
    hwaccel_args: list[str] = Field(
        default_factory=get_default_hwaccel_args, description=DESC_HWACCEL_ARGS
    )
    codec: str = Field(default=DEFAULT_CODEC, description=DESC_CODEC)
    audio_codec: str | None = Field(
        default=DEFAULT_AUDIO_CODEC, description=DESC_AUDIO_CODEC
    )
    rtsp_transport: Literal["tcp", "udp", "udp_multicast", "http"] = Field(
        default=DEFAULT_RTSP_TRANSPORT, description=DESC_RTSP_TRANSPORT
    )
    video_filters: list[str] = Field(
        default=DEFAULT_VIDEO_FILTERS, description=DESC_VIDEO_FILTERS
    )
    pix_fmt: Literal["nv12", "yuv420p"] = Field(
        default=DEFAULT_PIX_FMT, description=DESC_PIX_FMT
    )
    frame_timeout: int = Field(
        default=DEFAULT_FRAME_TIMEOUT, ge=1, le=60, description=DESC_FRAME_TIMEOUT
    )
    raw_command: str | None = Field(
        default=DEFAULT_RAW_COMMAND, description=DESC_RAW_COMMAND
    )


class FFmpegRecorderConfig(RecorderConfig):
    """Recorder config of an FFmpeg camera."""

    hwaccel_args: list[str] = Field(
        default=DEFAULT_RECORDER_HWACCEL_ARGS, description=DESC_RECORDER_HWACCEL_ARGS
    )
    codec: str | None = Field(default=None, description=DESC_RECORDER_CODEC)
    # null removes the audio, which is not the same as the default "unset"
    audio_codec: str | None = Field(
        default=DEFAULT_RECORDER_AUDIO_CODEC, description=DESC_RECORDER_AUDIO_CODEC
    )
    video_filters: list[str] = Field(
        default=DEFAULT_RECORDER_VIDEO_FILTERS,
        description=DESC_RECORDER_VIDEO_FILTERS,
    )
    audio_filters: list[str] = Field(
        default=DEFAULT_RECORDER_AUDIO_FILTERS,
        description=DESC_RECORDER_AUDIO_FILTERS,
    )
    output_args: list[str] = Field(
        default=DEFAULT_RECORDER_OUTPUT_ARGS, description=DESC_RECORDER_OUTPUT_ARGS
    )
    segments_folder: str | None = Field(
        default=None, deprecated=True, description=DESC_SEGMENTS_FOLDER
    )
    ffmpeg_loglevel: FFmpegLogLevel = Field(
        default=DEFAULT_FFMPEG_LOGLEVEL, description=DESC_RECORDER_FFMPEG_LOGLEVEL
    )


class CameraConfig(BaseCameraConfig, StreamConfig):
    """Config of an FFmpeg camera."""

    host: str = Field(description=DESC_HOST)
    username: str | None = Field(default=DEFAULT_USERNAME, description=DESC_USERNAME)
    password: SecretStr | None = Field(
        default=DEFAULT_PASSWORD, description=DESC_PASSWORD
    )
    global_args: list[str] = Field(
        default=DEFAULT_GLOBAL_ARGS, description=DESC_GLOBAL_ARGS
    )
    substream: StreamConfig | None = Field(
        default=DEFAULT_SUBSTREAM, description=DESC_SUBSTREAM
    )
    ffmpeg_loglevel: FFmpegLogLevel = Field(
        default=DEFAULT_FFMPEG_LOGLEVEL, description=DESC_FFMPEG_LOGLEVEL
    )
    ffmpeg_recoverable_errors: list[str] = Field(
        default=DEFAULT_FFMPEG_RECOVERABLE_ERRORS,
        description=DESC_FFMPEG_RECOVERABLE_ERRORS,
    )
    ffprobe_loglevel: FFmpegLogLevel = Field(
        default=DEFAULT_FFPROBE_LOGLEVEL, description=DESC_FFPROBE_LOGLEVEL
    )
    recorder: Annotated[FFmpegRecorderConfig, NoneToDict] = Field(
        default_factory=FFmpegRecorderConfig, description=DESC_RECORDER
    )
    record_only: bool = Field(default=DEFAULT_RECORD_ONLY, description=DESC_RECORD_ONLY)


class FFmpegConfig(ConfigModel):
    """Config of the ffmpeg component."""

    # The cameras are validated by the camera domain, one at a time
    camera: dict[str, Any] = Field(description=DESC_CAMERA)


class FFmpegRoot(ComponentRoot):
    """Config with the ffmpeg component at the root."""

    ffmpeg: FFmpegConfig = Field(description=DESC_COMPONENT)


class FFmpegCameras(RootModel[dict[CameraIdentifier, CameraConfig]]):
    """Config of the cameras that the ffmpeg component sets up."""

    # A RootModel does not inherit this from ConfigModel
    model_config = ConfigDict(hide_input_in_errors=True)
