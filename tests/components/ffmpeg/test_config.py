"""Tests for the config of the ffmpeg component."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from viseron.components.ffmpeg import CONFIG_SCHEMA as COMPONENT_SCHEMA
from viseron.components.ffmpeg.camera import CONFIG_SCHEMA
from viseron.components.ffmpeg.const import HWACCEL_VAAPI
from viseron.const import ENV_CUDA_SUPPORTED, ENV_VAAPI_SUPPORTED
from viseron.helpers.config_validation import ConfigValidationError, validate_config

REQUIRED = {"host": "192.168.0.1", "port": 554, "path": "/Streaming/Channels/101/"}


def camera(**keys: Any) -> dict[str, Any]:
    """Return a config with one camera that has the required keys and the given ones."""
    return {"camera_one": {**REQUIRED, **keys}}


EVERY_STREAM_KEY = {
    "path": "/stream",
    "port": 8554,
    "stream_format": "rtmp",
    "protocol": "rtmp",
    "width": 1920,
    "height": 1080,
    "fps": 30,
    "input_args": ["-fflags", "nobuffer"],
    "hwaccel_args": ["-hwaccel", "cuda"],
    "codec": "h264_cuvid",
    "audio_codec": "aac",
    "rtsp_transport": "udp",
    "video_filters": ["transpose=1"],
    "pix_fmt": "yuv420p",
    "frame_timeout": 30,
    "raw_command": "ffmpeg -i rtsp://camera pipe:1",
}

EVERY_KEY = camera(
    **EVERY_STREAM_KEY,
    name="Camera 1",
    username="user",
    password="pass",
    global_args=["-hide_banner"],
    substream={**EVERY_STREAM_KEY, "raw_command": None},
    ffmpeg_loglevel="warning",
    ffmpeg_recoverable_errors=["error while decoding MB"],
    ffprobe_loglevel="info",
    record_only=True,
    recorder={
        "idle_timeout": 5,
        "hwaccel_args": ["-hwaccel", "cuda"],
        "codec": "h264_nvenc",
        "audio_codec": "aac",
        "video_filters": ["transpose=1"],
        "audio_filters": ["volume=2"],
        "output_args": ["-movflags", "+faststart"],
        "segments_folder": "/segments",
        "ffmpeg_loglevel": "debug",
    },
)

DRAWTEXT = "drawtext=text='%{localtime}':x=(w-tw):y=h-(2*lh):fontcolor=white"

ACCEPTED = [
    pytest.param(camera(), id="minimal"),
    pytest.param(EVERY_KEY, id="every_key"),
    pytest.param(
        {
            "camera_one": {
                "name": "Camera 1",
                "host": "192.168.XX.X",
                "port": 554,
                "path": "/Streaming/Channels/101/",
                "username": "user",
                "password": "pass",
                "substream": {
                    "path": "/Streaming/Channels/102/",
                    "stream_format": "rtsp",
                    "port": 554,
                },
                "mjpeg_streams": {
                    "my_stream": {
                        "width": 100,
                        "height": 100,
                        "draw_objects": True,
                        "rotate": 45,
                        "mirror": True,
                    },
                    "objects": {"draw_objects": True, "draw_zones": True},
                },
                "recorder": {"idle_timeout": 5},
                "frame_timeout": 10,
            }
        },
        id="docs_example",
    ),
    pytest.param(
        camera(
            video_filters=["transpose=1"],
            width=1080,
            height=1920,
            recorder={"idle_timeout": 5, "video_filters": ["transpose=1"]},
        ),
        id="docs_rotate",
    ),
    pytest.param(
        camera(
            video_filters=[DRAWTEXT],
            recorder={"codec": "h264", "video_filters": [DRAWTEXT]},
        ),
        id="docs_timestamp",
    ),
    pytest.param(
        camera(
            width=1920,
            height=1080,
            fps=30,
            substream={
                "port": 554,
                "path": "/onvif_camera/profile.1",
                "width": 1920,
                "height": 1080,
                "fps": 1,
                "raw_command": "ffmpeg -i rtsp://camera -f rawvideo pipe:1\n",
            },
            raw_command="ffmpeg -i rtsp://camera -f segment /segments/%Y.mp4\n",
        ),
        id="docs_raw_command",
    ),
    pytest.param(camera(port=1, fps=1, frame_timeout=1), id="lower_bounds"),
    pytest.param(camera(frame_timeout=60), id="frame_timeout_max"),
    pytest.param(camera(stream_format="mjpeg"), id="stream_format_mjpeg"),
    pytest.param(camera(rtsp_transport="udp_multicast"), id="rtsp_transport_multicast"),
    pytest.param(camera(ffmpeg_loglevel="trace"), id="loglevel_trace"),
]

REJECTED = [
    pytest.param(camera(path=""), id="path_empty"),
    pytest.param(camera(port=0), id="port_below_range"),
    pytest.param(camera(fps=0), id="fps_below_range"),
    pytest.param(camera(frame_timeout=0), id="frame_timeout_below_range"),
    pytest.param(camera(frame_timeout=61), id="frame_timeout_above_range"),
    pytest.param(camera(stream_format="hls"), id="stream_format_not_supported"),
    pytest.param(camera(protocol="ftp"), id="protocol_not_supported"),
    pytest.param(camera(rtsp_transport="sctp"), id="rtsp_transport_not_supported"),
    pytest.param(camera(pix_fmt="rgb24"), id="pix_fmt_not_supported"),
    pytest.param(camera(ffmpeg_loglevel="loud"), id="ffmpeg_loglevel_not_supported"),
    pytest.param(camera(ffprobe_loglevel="loud"), id="ffprobe_loglevel_not_supported"),
    pytest.param(
        camera(recorder={"ffmpeg_loglevel": "loud"}),
        id="recorder_loglevel_not_supported",
    ),
    pytest.param(camera(substream={"port": 554}), id="substream_without_path"),
    pytest.param(
        camera(substream={"path": "/", "port": 554, "host": "other"}),
        id="substream_with_host",
    ),
]


@pytest.mark.parametrize("config", ACCEPTED)
def test_config_is_accepted(config: dict) -> None:
    """A valid config passes validation."""
    validate_config(CONFIG_SCHEMA, config)


@pytest.mark.parametrize("config", REJECTED)
def test_config_is_rejected(config: dict) -> None:
    """A config that is not valid fails validation."""
    with pytest.raises(ConfigValidationError):
        validate_config(CONFIG_SCHEMA, config)


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param({}, [], id="none"),
        pytest.param({ENV_VAAPI_SUPPORTED: "true"}, HWACCEL_VAAPI, id="vaapi"),
        pytest.param(
            {ENV_VAAPI_SUPPORTED: "true", ENV_CUDA_SUPPORTED: "true"},
            [],
            id="cuda_before_vaapi",
        ),
    ],
)
def test_default_hwaccel_args(env: dict[str, str], expected: list[str]) -> None:
    """VA-API is the default unless CUDA is available, for the stream and substream."""
    with patch.dict("os.environ", env, clear=True):
        validated = validate_config(
            CONFIG_SCHEMA, camera(substream={"path": "/", "port": 554})
        ).root["camera_one"]
    assert validated.hwaccel_args == expected
    assert validated.substream is not None
    assert validated.substream.hwaccel_args == expected


def test_recorder_audio_codec_null_is_not_the_default() -> None:
    """Null removes the audio from recordings, which "unset" does not."""
    validated = validate_config(
        CONFIG_SCHEMA, camera(recorder={"audio_codec": None})
    ).root["camera_one"]
    assert validated.recorder.audio_codec is None


def test_component_leaves_the_cameras_to_the_domain() -> None:
    """The component only needs a camera map, each camera is validated by the domain."""
    config = {"ffmpeg": {"camera": {"camera_one": {"anything": 1}}}}
    validated = validate_config(COMPONENT_SCHEMA, config)
    assert validated.ffmpeg.camera == {"camera_one": {"anything": 1}}
