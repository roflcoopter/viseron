"""FFmpeg stream tests."""

from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING, Any
from unittest.mock import ANY, MagicMock, patch

import pytest

from viseron.components.ffmpeg.const import (
    CAMERA_INPUT_ARGS as FFMPEG_CAMERA_INPUT_ARGS,
    CONFIG_PASSWORD,
    CONFIG_RECORDER,
    CONFIG_RECORDER_CODEC,
    CONFIG_STREAM_FORMAT,
    CONFIG_USERNAME,
    DEFAULT_CODEC,
    DEFAULT_PASSWORD,
    DEFAULT_RECORDER_AUDIO_CODEC,
    DEFAULT_USERNAME,
)
from viseron.components.ffmpeg.stream import FFprobe, Stream
from viseron.const import (
    CAMERA_INPUT_ARGS as DEFAULT_CAMERA_INPUT_ARGS,
    CAMERA_SEGMENT_DURATION,
    ENV_CUDA_SUPPORTED,
    ENV_JETSON_NANO,
    ENV_RASPBERRYPI3,
    ENV_RASPBERRYPI4,
)
from viseron.exceptions import StreamInformationError
from viseron.helpers.validators import UNDEFINED

from tests.common import MockCamera
from tests.components.ffmpeg.common import camera_config

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from viseron.components.ffmpeg.config import CameraConfig

CREDENTIALS = {"username": "test_username", "password": "test_password"}

CONFIG = camera_config(**CREDENTIALS, pix_fmt="yuv420p")

CONFIG_WITH_SUBSTREAM = camera_config(
    **CREDENTIALS,
    pix_fmt="yuv420p",
    substream={
        "port": 1234,
        "path": "/",
        "width": 1921,
        "height": 1081,
        "fps": 31,
        "codec": "h265",
        "pix_fmt": "yuv420p",
    },
)

# Everything is set, so FFprobe is not needed to build the commands
COMPLETE_STREAM: dict[str, Any] = {
    "path": "/main",
    "port": 554,
    "width": 1920,
    "height": 1080,
    "fps": 30,
    "codec": "h264",
    "audio_codec": "aac",
    "input_args": ["-input_arg"],
    "hwaccel_args": ["-hwaccel_arg"],
    "rtsp_transport": "udp",
}

COMMAND_CAMERA: dict[str, Any] = {
    **COMPLETE_STREAM,
    **CREDENTIALS,
    "global_args": ["-hide_banner"],
    "video_filters": ["transpose=1"],
    "recorder": {
        "codec": "libx264",
        "audio_codec": "mp3",
        "video_filters": ["hflip", "vflip"],
        "audio_filters": ["volume=2"],
        "output_args": ["-output_arg"],
    },
}

COMMAND_SUBSTREAM: dict[str, Any] = {
    **COMPLETE_STREAM,
    "path": "/sub",
    "width": 640,
    "height": 360,
}

MAIN_INPUT = [
    "-input_arg",
    "-hwaccel_arg",
    "-c:v",
    "h264",
    "-rtsp_transport",
    "udp",
    "-i",
    "rtsp://test_username:test_password@test_host:554/main",
]
SUB_INPUT = [*MAIN_INPUT[:-1], "rtsp://test_username:test_password@test_host:554/sub"]
SEGMENT_OUTPUT = [
    "-f",
    "hls",
    "-hls_time",
    str(CAMERA_SEGMENT_DURATION),
    "-hls_segment_type",
    "fmp4",
    "-hls_list_size",
    "10",
    "-hls_flags",
    "program_date_time+delete_segments",
    "-strftime",
    "1",
    "-hls_segment_filename",
    "/segments/%s.m4s",
    "-c:v",
    "libx264",
    "-vf",
    "hflip,vflip",
    "-c:a",
    "mp3",
    "-af",
    "volume=2",
    "-output_arg",
    "/segments/index.m3u8",
]
PREFIX = ["-hide_banner", "-loglevel", "error"]
FRAME_OUTPUT = [
    "-vf",
    "transpose=1",
    "-fps_mode",
    "passthrough",
    "-f",
    "rawvideo",
    "-pix_fmt",
    "nv12",
    "pipe:1",
]


def _stream(config: CameraConfig) -> Stream:
    """Return a stream of a camera with the config, without touching the system."""
    camera = MockCamera(identifier="cam", config=config)
    camera.temp_segments_folder = "/segments"
    with patch.object(Stream, "create_symlink", MagicMock()):
        return Stream(config, camera, "cam")


class TestStream:
    """Test the Stream class."""

    @pytest.mark.parametrize(
        "config, stream_information, expected_probes, expected_width, "
        "expected_height, expected_fps, raises",
        [
            (
                CONFIG,
                (1920, 1080, 30, "h264", "aac"),
                1,
                1920,
                1080,
                30,
                nullcontext(),
            ),
            (
                CONFIG_WITH_SUBSTREAM,
                (1920, 1080, 30, "h264", "aac"),
                2,
                1921,
                1081,
                31,
                nullcontext(),
            ),
            (
                CONFIG,
                (1920, 1080, 30, "h264", "pcm_alaw"),
                1,
                1920,
                1080,
                30,
                nullcontext(),
            ),
            (
                CONFIG,
                (None, 1080, 30, "h264", "mp4"),
                1,
                1920,
                1080,
                30,
                pytest.raises(StreamInformationError),
            ),
        ],
    )
    def test_init(
        self,
        config: CameraConfig,
        stream_information: tuple,
        expected_probes: int,
        expected_width: int,
        expected_height: int,
        expected_fps: int,
        raises: AbstractContextManager,
    ) -> None:
        """Test that the stream is correctly initialized."""
        mocked_camera = MockCamera(identifier="test_camera_identifier")
        with (
            raises,
            patch.object(
                FFprobe,
                "stream_information",
                MagicMock(return_value=stream_information),
            ) as mock_stream_information,
            patch.object(Stream, "create_symlink", MagicMock()),
        ):
            stream = Stream(config, mocked_camera, "test_camera_identifier")
            assert mock_stream_information.call_count == expected_probes
            assert stream._camera == mocked_camera
            assert stream.width == expected_width
            assert stream.height == expected_height
            assert stream.fps == expected_fps

    @pytest.mark.parametrize(
        "config_codec, stream_codec, device_env, expected_cmd",
        [
            ("test_codec", "hevc", None, ["-c:v", "test_codec"]),
            (DEFAULT_CODEC, "h264", ENV_RASPBERRYPI3, ["-c:v", "h264_mmal"]),
            (DEFAULT_CODEC, "h264", ENV_RASPBERRYPI4, ["-c:v", "h264_v4l2m2m"]),
            (DEFAULT_CODEC, "h264", ENV_JETSON_NANO, ["-c:v", "h264_nvv4l2dec"]),
            (DEFAULT_CODEC, "h264", ENV_CUDA_SUPPORTED, ["-c:v", "h264_cuvid"]),
            (DEFAULT_CODEC, "dummy", ENV_CUDA_SUPPORTED, []),
        ],
    )
    def test_get_decoder_codec(
        self,
        monkeypatch: pytest.MonkeyPatch,
        config_codec: str,
        stream_codec: str,
        device_env: str | None,
        expected_cmd: list[str],
    ) -> None:
        """Test that the correct codec is returned."""
        mocked_camera = MockCamera(identifier="test_camera_identifier")
        config = camera_config(codec=config_codec)

        if device_env:
            monkeypatch.setenv(device_env, "true")

        with patch.object(
            Stream, "__init__", MagicMock(spec=Stream, return_value=None)
        ):
            stream = Stream(config, mocked_camera, "test_camera_identifier")
            stream._logger = MagicMock()
            stream._ffmpeg_backend = None
            assert stream.get_decoder_codec(config, stream_codec) == expected_cmd

    @pytest.mark.parametrize(
        "config_audio_codec, stream_audio_codec, expected_audio_cmd",
        [
            (DEFAULT_RECORDER_AUDIO_CODEC, "aac", ["-c:a", "copy"]),
            (DEFAULT_RECORDER_AUDIO_CODEC, "pcm_alaw", ["-c:a", "aac"]),
            ("test_codec", "pcm_alaw", ["-c:a", "test_codec"]),
            (DEFAULT_RECORDER_AUDIO_CODEC, None, ["-an"]),
            (None, None, ["-an"]),
            (None, "aac", ["-an"]),
        ],
    )
    def test_get_encoder_audio_codec(
        self,
        config_audio_codec: str | None,
        stream_audio_codec: str | None,
        expected_audio_cmd: list[str],
    ) -> None:
        """Test that the correct audio codec is returned."""
        mocked_camera = MockCamera(identifier="test_camera_identifier")
        config = camera_config(recorder={"audio_codec": config_audio_codec})

        with patch.object(
            Stream, "__init__", MagicMock(spec=Stream, return_value=None)
        ):
            stream = Stream(config, mocked_camera, "test_camera_identifier")
            stream._logger = MagicMock()
            stream._config = config
            assert (
                stream.get_encoder_audio_codec(stream_audio_codec) == expected_audio_cmd
            )

    @pytest.mark.parametrize(
        "username, password, expected_url",
        [
            (
                "test_username",
                "test_password",
                "rtsp://test_username:test_password@test_host:1234/",
            ),
            ("admin", "", "rtsp://admin:@test_host:1234/"),
            (DEFAULT_USERNAME, DEFAULT_PASSWORD, "rtsp://test_host:1234/"),
        ],
    )
    def test_get_stream_url(
        self, username: str | None, password: str | None, expected_url: str
    ) -> None:
        """Test that the correct stream url is returned."""
        config = camera_config(username=username, password=password)
        stream = Stream.__new__(Stream)
        stream._config = config
        assert stream.get_stream_url(config) == expected_url

    def test_get_stream_url_with_a_dict_config(self) -> None:
        """The GStreamer camera passes a dict, where the password is a string."""
        config = {
            **CONFIG.model_dump(),
            CONFIG_USERNAME: "test_username",
            CONFIG_PASSWORD: "p@ss",
        }
        stream = Stream.__new__(Stream)
        stream._config = config
        assert stream.get_stream_url(config) == (
            "rtsp://test_username:p%40ss@test_host:1234/"
        )

    @pytest.mark.parametrize(
        "stream_format, jetson_nano, expected_timeout_option",
        [
            ("rtsp", True, ["-stimeout", "5000000"]),
            ("mjpeg", True, ["-timeout", "5000000"]),
            ("rtmp", True, ["-rw_timeout", "5000000"]),
            ("rtsp", False, ["-timeout", "5000000"]),
        ],
    )
    def test_stream_command_jetson_nano_timeout_option(
        self,
        monkeypatch: pytest.MonkeyPatch,
        stream_format: str,
        jetson_nano: bool,
        expected_timeout_option: list[str],
    ) -> None:
        """Test stream-format timeout options on Jetson Nano."""
        config = camera_config(stream_format=stream_format, hwaccel_args=[])

        if jetson_nano:
            monkeypatch.setenv(ENV_JETSON_NANO, "true")
        else:
            monkeypatch.delenv(ENV_JETSON_NANO, raising=False)

        with (
            patch.object(Stream, "__init__", MagicMock(spec=Stream, return_value=None)),
            patch.object(Stream, "get_decoder_codec", MagicMock(return_value=[])),
        ):
            stream = Stream(
                config, MockCamera(identifier="test_camera_identifier"), "test_camera"
            )
            result = stream.stream_command(config, "h264", "test_stream_url")

        timeout_option_index = result.index(expected_timeout_option[0])
        assert (
            result[timeout_option_index : timeout_option_index + 2]
            == expected_timeout_option
        )

        if jetson_nano and stream_format == "rtsp":
            assert "-timeout" not in result
        if stream_format == "mjpeg":
            assert "-stimeout" not in result
        if stream_format == "rtmp":
            assert "-stimeout" not in result
            assert "-timeout" not in result

    def test_get_stream_information(self) -> None:
        """Test that the correct stream information is returned."""
        mocked_camera = MockCamera(identifier="test_camera_identifier")
        config = CONFIG

        with (
            patch.object(Stream, "__init__", MagicMock(spec=Stream, return_value=None)),
            patch.object(
                Stream, "get_stream_url", MagicMock(return_value="test_stream_url")
            ),
        ):
            stream = Stream(config, mocked_camera, "test_camera_identifier")
            mock_ffprobe = MagicMock(spec=FFprobe)
            mock_ffprobe.stream_information.return_value = (
                1920,
                1080,
                30,
                "h264",
                "aac",
            )
            stream._ffprobe = mock_ffprobe
            mock_logger = MagicMock()
            stream._logger = mock_logger

            result = stream.get_stream_information(config)

            assert result.width == 1920
            assert result.height == 1080
            assert result.fps == 30
            assert result.codec == "h264"
            assert result.audio_codec == "aac"

            mock_ffprobe.stream_information.assert_called_once_with(
                "test_stream_url", ANY
            )

    def test_get_stream_information_missing_parameters(self) -> None:
        """Test that StreamInformationError is raised when parameters are missing."""
        mocked_camera = MockCamera(identifier="test_camera_identifier")
        config = CONFIG

        with (
            patch.object(Stream, "__init__", MagicMock(spec=Stream, return_value=None)),
            patch.object(
                Stream, "get_stream_url", MagicMock(return_value="test_stream_url")
            ),
        ):
            stream = Stream(config, mocked_camera, "test_camera_identifier")
            mock_ffprobe = MagicMock(spec=FFprobe)
            mock_ffprobe.stream_information.return_value = (
                None,
                1080,
                30,
                "h264",
                "mp4",
            )
            stream._ffprobe = mock_ffprobe
            mock_logger = MagicMock()
            stream._logger = mock_logger

            with pytest.raises(StreamInformationError) as excinfo:
                stream.get_stream_information(config)

            assert "Width: None Height: 1080 FPS: 30 Codec: h264" in str(excinfo.value)

            mock_ffprobe.stream_information.assert_called_once_with(
                "test_stream_url", ANY
            )

    @pytest.mark.parametrize(
        ("avg_frame_rate", "expected_fps"),
        [
            pytest.param("25/1", 25, id="valid_rate"),
            pytest.param("0/0", 0, id="zero_rate"),
            pytest.param("N/A", 0, id="not_a_number"),
            pytest.param("30", 0, id="missing_denominator"),
        ],
    )
    def test_stream_information_unknown_frame_rate(
        self, avg_frame_rate: str, expected_fps: int
    ) -> None:
        """An unparsable avg_frame_rate leaves fps at 0 instead of crashing.

        ffprobe reports "N/A" (or a bare numerator) when the frame rate is
        unknown; the resolution and codec must still be extracted, like the
        "0/0" case already does.
        """
        fprobe = FFprobe(CONFIG, "test_camera_identifier", 1)
        streams = {
            "streams": [
                {
                    "codec_type": "video",
                    "avg_frame_rate": avg_frame_rate,
                    "width": 1920,
                    "height": 1080,
                    "codec_name": "h264",
                },
                {"codec_type": "audio", "codec_name": "aac"},
            ]
        }
        with patch.object(FFprobe, "run_ffprobe", return_value=streams):
            result = fprobe.stream_information("test_stream_url", {})

        assert result == (1920, 1080, expected_fps, "h264", "aac")

    @pytest.mark.parametrize(
        "stream_format, stream_codec, recorder_codec, expected_args",
        [
            ("mjpeg", None, "h264", ["-tune", "zerolatency"]),
            ("mjpeg", None, "hevc", []),
            ("mjpeg", None, None, ["-tune", "zerolatency"]),
            ("rtsp", "mjpeg", "libx264", ["-tune", "zerolatency"]),
            ("rtsp", "mjpeg", "hevc", []),
            ("rtsp", "mjpeg", None, ["-tune", "zerolatency"]),
            ("rtsp", "h264", None, []),
            ("rtmp", "h264", None, []),
        ],
    )
    def test_encoder_tuning_args(
        self,
        stream_format: str,
        stream_codec: str | None,
        recorder_codec: str | None,
        expected_args: list[str],
    ) -> None:
        """Test that encoder tuning args are only added for MJPEG streams."""
        with patch.object(
            Stream, "__init__", MagicMock(spec=Stream, return_value=None)
        ):
            stream = Stream.__new__(Stream)
            stream._mainstream = MagicMock(codec=stream_codec)
            stream._config = camera_config(
                stream_format=stream_format, recorder={"codec": recorder_codec}
            )
            mock_logger = MagicMock()
            stream._logger = mock_logger
            result = stream.encoder_tuning_args()
            assert result == expected_args

    @pytest.mark.parametrize(
        "stream_format, stream_codec, expected_args",
        [
            (
                "mjpeg",
                None,
                [
                    "-force_key_frames",
                    f"expr:gte(t,n_forced*{CAMERA_SEGMENT_DURATION})",
                ],
            ),
            (
                "rtsp",
                "mjpeg",
                [
                    "-force_key_frames",
                    f"expr:gte(t,n_forced*{CAMERA_SEGMENT_DURATION})",
                ],
            ),
            ("rtsp", "h264", []),
            ("rtmp", "h264", []),
        ],
    )
    def test_force_keyframe_args(
        self, stream_format: str, stream_codec: str | None, expected_args: list[str]
    ) -> None:
        """Test that force keyframe args are only added for MJPEG streams."""
        with patch.object(
            Stream, "__init__", MagicMock(spec=Stream, return_value=None)
        ):
            stream = Stream.__new__(Stream)
            stream._mainstream = MagicMock(codec=stream_codec)
            stream._config = camera_config(stream_format=stream_format)
            result = stream.force_keyframe_args()
            assert result == expected_args

    @pytest.mark.parametrize(
        "recorder_codec, stream_format, stream_codec, expected_cmd",
        [
            # MJPEG transport with no user-set codec should auto-convert to h264.
            # None is a codec that is not set.
            (None, "mjpeg", None, ["-c:v", "h264"]),
            # Browser-incompatible source codecs should auto-convert to h264
            (None, "rtsp", "mjpeg", ["-c:v", "h264"]),
            (None, "rtsp", "mpeg4", ["-c:v", "h264"]),
            (None, "rtmp", "mp4v", ["-c:v", "h264"]),
            # Browser-compatible source codecs should be copied
            (None, "rtsp", "h264", ["-c:v", "copy"]),
            (None, "rtmp", "hevc", ["-c:v", "copy"]),
            # User-set codec should always take precedence
            ("libx264", "mjpeg", None, ["-c:v", "libx264"]),
            ("h264_nvenc", "rtsp", "mjpeg", ["-c:v", "h264_nvenc"]),
            ("hevc", "rtsp", "mpeg4", ["-c:v", "hevc"]),
            ("copy", "rtmp", "h264", ["-c:v", "copy"]),
        ],
    )
    def test_get_encoder_codec(
        self,
        recorder_codec: str | None,
        stream_format: str,
        stream_codec: str | None,
        expected_cmd: list[str],
    ) -> None:
        """Test that the correct encoder codec is returned."""
        with patch.object(
            Stream, "__init__", MagicMock(spec=Stream, return_value=None)
        ):
            stream = Stream.__new__(Stream)
            stream._logger = MagicMock()
            stream._mainstream = MagicMock(codec=stream_codec)
            stream._config = camera_config(
                stream_format=stream_format, recorder={"codec": recorder_codec}
            )
            assert stream.encoder_codec_args() == expected_cmd

    def test_get_encoder_codec_undefined(self) -> None:
        """The GStreamer camera passes UNDEFINED for a codec that is not set."""
        stream = Stream.__new__(Stream)
        stream._mainstream = MagicMock(codec="h264")
        stream._config = {
            CONFIG_STREAM_FORMAT: "rtsp",
            CONFIG_RECORDER: {CONFIG_RECORDER_CODEC: UNDEFINED()},
        }
        assert stream.encoder_codec_args() == ["-c:v", "copy"]

    @pytest.mark.parametrize(
        "jetson_nano, expected_sync_args",
        [
            (False, ["-fps_mode", "passthrough"]),
            (True, ["-vsync", "0"]),
        ],
    )
    def test_output_args_fps_sync_mode(
        self, monkeypatch, jetson_nano, expected_sync_args
    ) -> None:
        """Use -fps_mode passthrough in output_args except on Jetson Nano FFmpeg 4.x."""
        assert "-vsync" not in DEFAULT_CAMERA_INPUT_ARGS
        assert "-vsync" not in FFMPEG_CAMERA_INPUT_ARGS

        if jetson_nano:
            monkeypatch.setenv(ENV_JETSON_NANO, "true")
        else:
            monkeypatch.delenv(ENV_JETSON_NANO, raising=False)

        stream = Stream.__new__(Stream)
        stream._ffmpeg_backend = None
        stream.pixel_format = "nv12"
        assert stream.output_args[:2] == expected_sync_args


@pytest.mark.parametrize(
    ("keys", "expected_command"),
    [
        pytest.param(
            {},
            [
                "ffmpeg_cam",
                *PREFIX,
                *MAIN_INPUT,
                *SEGMENT_OUTPUT,
                *FRAME_OUTPUT,
            ],
            id="mainstream",
        ),
        pytest.param(
            {"substream": COMMAND_SUBSTREAM},
            ["ffmpeg_cam", *PREFIX, *SUB_INPUT, *FRAME_OUTPUT],
            id="substream",
        ),
        pytest.param(
            {"raw_command": "ffmpeg -i main pipe:1"},
            ["ffmpeg", "-i", "main", "pipe:1"],
            id="raw_command",
        ),
        pytest.param(
            {"substream": {**COMMAND_SUBSTREAM, "raw_command": "ffmpeg -i sub"}},
            ["ffmpeg", "-i", "sub"],
            id="substream_raw_command",
        ),
    ],
)
def test_build_command(keys: dict[str, Any], expected_command: list[str]) -> None:
    """The command that reads frames is built from the config of the camera."""
    stream = _stream(camera_config(**{**COMMAND_CAMERA, **keys}))
    assert stream.build_command() == expected_command


@pytest.mark.parametrize(
    ("keys", "expected_command"),
    [
        pytest.param(
            {},
            ["ffmpeg_cam_seg", *PREFIX, *MAIN_INPUT, *SEGMENT_OUTPUT],
            id="mainstream",
        ),
        pytest.param(
            {"raw_command": "ffmpeg -i main"},
            ["ffmpeg", "-i", "main"],
            id="raw_command",
        ),
    ],
)
def test_build_segment_command(
    keys: dict[str, Any], expected_command: list[str]
) -> None:
    """The command that writes segments reads the mainstream."""
    stream = _stream(
        camera_config(**COMMAND_CAMERA, substream=COMMAND_SUBSTREAM, **keys)
    )
    assert stream.build_segment_command() == expected_command


def test_ffprobe_command() -> None:
    """The FFprobe command takes its loglevel and transport from the config."""
    config = camera_config(ffprobe_loglevel="info", rtsp_transport="udp")
    with (
        patch("viseron.components.ffmpeg.stream.LogPipe"),
        patch("viseron.components.ffmpeg.stream.RestartablePopen") as popen,
    ):
        popen.return_value.communicate.return_value = (b"{}", None)
        FFprobe(config, "cam", 1).run_ffprobe("rtsp://camera", config)

    command = popen.call_args.args[0]
    assert command[command.index("-loglevel") + 1] == "info"
    assert command[-3:] == ["-rtsp_transport", "udp", "rtsp://camera"]
