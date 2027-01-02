"""Class to interact with an FFmpeg stream."""

from __future__ import annotations

import json
import logging
import os
import subprocess as sp
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Any, TypeAlias

from viseron.const import (
    CAMERA_SEGMENT_DURATION,
    ENV_CUDA_SUPPORTED,
    ENV_FFMPEG_BACKEND,
    ENV_JETSON_NANO,
    ENV_RASPBERRYPI3,
    ENV_RASPBERRYPI4,
)
from viseron.domains.camera.config import plain_password
from viseron.exceptions import FFprobeError, FFprobeTimeout, StreamInformationError
from viseron.helpers import escape_string
from viseron.helpers.logs import LogPipe, UnhelpfullLogFilter
from viseron.watchdog.subprocess_watchdog import RestartablePopen

from .const import (
    CAMERA_INPUT_ARGS,
    CONFIG_AUDIO_CODEC,
    CONFIG_CODEC,
    CONFIG_FFMPEG_LOGLEVEL,
    CONFIG_FFMPEG_RECOVERABLE_ERRORS,
    CONFIG_FFPROBE_LOGLEVEL,
    CONFIG_FPS,
    CONFIG_GLOBAL_ARGS,
    CONFIG_HEIGHT,
    CONFIG_HOST,
    CONFIG_HWACCEL_ARGS,
    CONFIG_INPUT_ARGS,
    CONFIG_PASSWORD,
    CONFIG_PATH,
    CONFIG_PIX_FMT,
    CONFIG_PORT,
    CONFIG_PROTOCOL,
    CONFIG_RAW_COMMAND,
    CONFIG_RECORDER,
    CONFIG_RECORDER_AUDIO_CODEC,
    CONFIG_RECORDER_AUDIO_FILTERS,
    CONFIG_RECORDER_CODEC,
    CONFIG_RECORDER_OUPTUT_ARGS,
    CONFIG_RECORDER_VIDEO_FILTERS,
    CONFIG_RTSP_TRANSPORT,
    CONFIG_STREAM_FORMAT,
    CONFIG_SUBSTREAM,
    CONFIG_USERNAME,
    CONFIG_VIDEO_FILTERS,
    CONFIG_WIDTH,
    DEFAULT_AUDIO_CODEC,
    DEFAULT_CODEC,
    DEFAULT_FFMPEG_RECOVERABLE_ERRORS,
    DEFAULT_RECORDER_AUDIO_CODEC,
    ENV_FFMPEG_PATH,
    FFMPEG_BACKEND_JETSON_ORIN_R39,
    FFMPEG_LOGLEVELS,
    FFPROBE_LOGLEVELS,
    FFPROBE_TIMEOUT,
    HWACCEL_CUDA_DECODER_CODEC_MAP,
    HWACCEL_JETSON_NANO_DECODER_CODEC_MAP,
    HWACCEL_JETSON_ORIN_R39_DECODER_CODEC_MAP,
    HWACCEL_RPI3_DECODER_CODEC_MAP,
    HWACCEL_RPI4_DECODER_CODEC_MAP,
    ORIN_RAWVIDEO_OUTPUT,
    STREAM_FORMAT_MAP,
)
from .pipe import FFmpegPipe

if TYPE_CHECKING:
    from viseron.components.ffmpeg.camera import Camera

    from .config import CameraConfig, StreamConfig

    # The GStreamer camera passes its config as a dict until it is ported
    StreamConfigType: TypeAlias = StreamConfig | dict[str, Any]
    CameraConfigType: TypeAlias = CameraConfig | dict[str, Any]


@dataclass
class StreamInformation:
    """Stream information class."""

    width: int
    height: int
    fps: int
    codec: str
    audio_codec: str | None
    url: str
    config: StreamConfigType


@cache
def validate_jetson_orin_r39_ffmpeg(ffmpeg_path: str) -> None:
    """Check the selected FFmpeg for NVIDIA decoders with NV12 output."""
    commands = [
        [ffmpeg_path, "-hide_banner", "-decoders"],
        [ffmpeg_path, "-hide_banner", "-h", "decoder=h264_nvv4l2dec"],
        [ffmpeg_path, "-hide_banner", "-h", "decoder=hevc_nvv4l2dec"],
    ]
    outputs = []
    for command in commands:
        try:
            result = sp.run(
                command, capture_output=True, check=False, text=True, timeout=10
            )
        except (OSError, sp.TimeoutExpired) as error:
            raise RuntimeError(
                "Unable to validate the jetson_orin_r39 FFmpeg backend"
            ) from error
        if result.returncode:
            raise RuntimeError(
                "jetson_orin_r39 FFmpeg capability check exited with "
                f"{result.returncode}: {' '.join(command)}"
            )
        outputs.append(result.stdout + result.stderr)

    for decoder in ("h264_nvv4l2dec", "hevc_nvv4l2dec"):
        if decoder not in outputs[0].split():
            raise RuntimeError(f"jetson_orin_r39 FFmpeg is missing {decoder}")
    for decoder, output in zip(
        ("h264_nvv4l2dec", "hevc_nvv4l2dec"), outputs[1:], strict=True
    ):
        if "Supported pixel formats:" not in output or "nv12" not in output:
            raise RuntimeError(
                f"jetson_orin_r39 FFmpeg decoder lacks NV12 output: {decoder}"
            )


class Stream:
    """Represents a stream of frames from a camera."""

    def __init__(
        self,
        config: CameraConfigType,
        camera: Camera,
        camera_identifier: str,
        attempt: int = 1,
    ) -> None:
        self._logger = logging.getLogger(__name__ + "." + camera_identifier)
        self._logger.addFilter(
            UnhelpfullLogFilter(
                list(  # Remove duplicates
                    set(config[CONFIG_FFMPEG_RECOVERABLE_ERRORS])
                    | set(DEFAULT_FFMPEG_RECOVERABLE_ERRORS)
                )
            )
        )
        self._config = config
        self._camera_identifier = camera_identifier

        self._camera: Camera = camera

        self._ffmpeg_pipe: FFmpegPipe | None = None
        self._ffmpeg_backend = os.getenv(ENV_FFMPEG_BACKEND)
        if self._ffmpeg_backend == FFMPEG_BACKEND_JETSON_ORIN_R39:
            ffmpeg_path = os.getenv(ENV_FFMPEG_PATH)
            if not ffmpeg_path:
                raise RuntimeError(
                    "VISERON_FFMPEG_PATH is required for jetson_orin_r39"
                )
            validate_jetson_orin_r39_ffmpeg(ffmpeg_path)
        elif self._ffmpeg_backend:
            raise RuntimeError(f"Unsupported FFmpeg backend: {self._ffmpeg_backend}")
        self._ffprobe = FFprobe(config, camera_identifier, attempt)

        self._mainstream = self.get_stream_information(config)
        self._substream = None
        if config.get(CONFIG_SUBSTREAM):
            self._substream = self.get_stream_information(config[CONFIG_SUBSTREAM])

        self._output_fps = self.fps
        self.pixel_format = (
            self._substream.config[CONFIG_PIX_FMT]
            if self._substream
            else self._mainstream.config[CONFIG_PIX_FMT]
        )
        self.color_plane_width = self.width
        self.color_plane_height = int(self.height * 1.5)
        self.frame_bytes_size = int(self.width * self.height * 1.5)

        self.create_symlink(self.alias)
        self.create_symlink(self.segments_alias)

    @property
    def output_args(self) -> list:
        """Return FFmpeg output args."""
        # Jetson Nano still builds FFmpeg 4.2.2, where -fps_mode (added in 5.1)
        # does not exist yet. All other targets use FFmpeg >= 5.1 (8.1 in Docker,
        # 9.0+ on rolling distros where deprecated -vsync was removed).
        fps_sync_args = (
            ["-vsync", "0"]
            if os.getenv(ENV_JETSON_NANO) == "true"
            else ["-fps_mode", "passthrough"]
        )
        return [
            *fps_sync_args,
            "-f",
            "rawvideo",
            "-pix_fmt",
            self.pixel_format,
            ORIN_RAWVIDEO_OUTPUT if self.use_rawvideo_fd else "pipe:1",
        ]

    @property
    def use_rawvideo_fd(self) -> bool:
        """Return whether this stream explicitly selected Orin rawvideo transport."""
        return self._ffmpeg_backend == FFMPEG_BACKEND_JETSON_ORIN_R39

    @property
    def alias(self) -> str:
        """Return FFmpeg executable alias."""
        return f"ffmpeg_{self._camera_identifier}"

    @property
    def segments_alias(self) -> str:
        """Return FFmpeg segments executable alias."""
        return f"ffmpeg_{self._camera_identifier}_seg"

    @staticmethod
    def create_symlink(alias: str) -> None:
        """Create a symlink to FFmpeg executable.

        This is done to know which FFmpeg command belongs to which camera.
        """
        path = os.getenv(ENV_FFMPEG_PATH)

        if not path:
            raise RuntimeError("FFmpeg path not set")

        try:
            os.symlink(path, f"/home/abc/bin/{alias}")
        except FileExistsError:
            pass

    @property
    def mainstream(self) -> StreamInformation:
        """Return main stream information."""
        return self._mainstream

    @property
    def width(self) -> int:
        """Return stream width."""
        if self._substream:
            return self._substream.width
        return self._mainstream.width

    @property
    def height(self) -> int:
        """Return stream height."""
        if self._substream:
            return self._substream.height
        return self._mainstream.height

    @property
    def fps(self) -> int:
        """Return stream FPS."""
        if self._substream:
            return self._substream.fps
        return self._mainstream.fps

    @property
    def output_fps(self) -> int:
        """Return stream output FPS."""
        return self._output_fps

    @output_fps.setter
    def output_fps(self, fps: int) -> None:
        self._output_fps = fps

    def get_stream_url(self, stream_config: StreamConfigType) -> str:
        """Return stream url."""
        username = self._config[CONFIG_USERNAME]
        password = plain_password(self._config[CONFIG_PASSWORD])
        auth = ""
        if username is not None and password is not None:
            auth = f"{username}:{escape_string(password)}@"

        protocol = (
            stream_config[CONFIG_PROTOCOL]
            or STREAM_FORMAT_MAP[stream_config[CONFIG_STREAM_FORMAT]]["protocol"]
        )

        return (
            f"{protocol}://"
            f"{auth}"
            f"{self._config[CONFIG_HOST]}:{stream_config[CONFIG_PORT]}"
            f"{stream_config[CONFIG_PATH]}"
        )

    def get_stream_information(
        self, stream_config: StreamConfigType
    ) -> StreamInformation:
        """Return stream information."""
        # If any of the parameters are unset we need to fetch them using FFprobe
        stream_url = self.get_stream_url(stream_config)
        if (
            not stream_config[CONFIG_WIDTH]
            or not stream_config[CONFIG_HEIGHT]
            or not stream_config[CONFIG_FPS]
            or not stream_config[CONFIG_CODEC]
            or stream_config[CONFIG_CODEC] == DEFAULT_CODEC
            or stream_config[CONFIG_AUDIO_CODEC] == DEFAULT_AUDIO_CODEC
        ):
            self._logger.debug(f"Getting stream information for {stream_url}")
            width, height, fps, codec, audio_codec = self._ffprobe.stream_information(
                stream_url, stream_config
            )

        width = (
            stream_config[CONFIG_WIDTH]  # noqa: FURB110
            if stream_config[CONFIG_WIDTH]
            else width
        )
        height = (
            stream_config[CONFIG_HEIGHT]  # noqa: FURB110
            if stream_config[CONFIG_HEIGHT]
            else height
        )
        fps = (
            stream_config[CONFIG_FPS]  # noqa: FURB110
            if stream_config[CONFIG_FPS]
            else fps
        )
        codec = (
            stream_config[CONFIG_CODEC]
            if stream_config[CONFIG_CODEC] != DEFAULT_CODEC
            else codec
        )
        audio_codec = (
            stream_config[CONFIG_AUDIO_CODEC]
            if stream_config[CONFIG_AUDIO_CODEC] != DEFAULT_AUDIO_CODEC
            else audio_codec
        )

        self._logger.debug(
            "Stream information from FFprobe: "
            f"Width: {width} "
            f"Height: {height} "
            f"FPS: {fps} "
            f"Video Codec: {codec} "
            f"Audio Codec: {audio_codec}"
        )
        if width and height and fps and codec:
            pass
        else:
            raise StreamInformationError(width, height, fps, codec)

        return StreamInformation(
            width, height, fps, codec, audio_codec, stream_url, stream_config
        )

    def get_decoder_codec(
        self, stream_config: StreamConfigType, stream_codec: str
    ) -> list[str]:
        """Return decoder codec set in config or from predefined codec map."""
        if stream_config[CONFIG_CODEC] and stream_config[CONFIG_CODEC] != DEFAULT_CODEC:
            return ["-c:v", stream_config[CONFIG_CODEC]]

        codec = None
        codec_map = None
        if stream_codec and stream_config[CONFIG_STREAM_FORMAT] in ["rtsp", "rtmp"]:
            if self.use_rawvideo_fd:
                codec_map = HWACCEL_JETSON_ORIN_R39_DECODER_CODEC_MAP
            elif os.getenv(ENV_RASPBERRYPI3) == "true":
                codec_map = HWACCEL_RPI3_DECODER_CODEC_MAP
            elif os.getenv(ENV_RASPBERRYPI4) == "true":
                codec_map = HWACCEL_RPI4_DECODER_CODEC_MAP
            elif os.getenv(ENV_JETSON_NANO) == "true":
                codec_map = HWACCEL_JETSON_NANO_DECODER_CODEC_MAP
            elif os.getenv(ENV_CUDA_SUPPORTED) == "true":
                codec_map = HWACCEL_CUDA_DECODER_CODEC_MAP
            if codec_map:
                codec = codec_map.get(stream_codec, None)

        if codec:
            return ["-c:v", codec]
        return []

    @property
    def is_mjpeg_stream(self) -> bool:
        """Return whether the mainstream contains MJPEG video."""
        return (
            self._config[CONFIG_STREAM_FORMAT] == "mjpeg"
            or self._mainstream.codec.lower() == "mjpeg"
        )

    @property
    def encoder_codec(self) -> str:
        """Return encoder codec set in config."""
        # Not set is the same as null, and the GStreamer camera uses UNDEFINED
        if codec := self._config[CONFIG_RECORDER][CONFIG_RECORDER_CODEC]:
            return codec
        if self.is_mjpeg_stream or self._mainstream.codec.lower() in ["mpeg4", "mp4v"]:
            self._logger.warning(
                "Browser-incompatible stream codec detected. Defaulting to h264 "
                "encoder codec. "
                "Consider setting `codec: h264` under the cameras `recorder` "
                "section in your config.yaml to avoid this warning. "
            )
            return "h264"
        return "copy"

    def encoder_codec_args(self) -> list[str]:
        """Return encoder codec set in config."""
        return ["-c:v", self.encoder_codec]

    def stream_command(
        self, stream_config: StreamConfigType, stream_codec: str, stream_url: str
    ) -> list[str]:
        """Return FFmpeg input stream."""
        if stream_config[CONFIG_INPUT_ARGS]:
            input_args = stream_config[CONFIG_INPUT_ARGS]
        else:
            timeout_option = list(
                STREAM_FORMAT_MAP[stream_config[CONFIG_STREAM_FORMAT]]["timeout_option"]
            )
            # Issue #617: Jetson Nano uses ffmpeg 4.x, where the RTSP-specific
            # timeout option is -stimeout. Other images use ffmpeg 5.x and -timeout.
            if (
                os.getenv(ENV_JETSON_NANO) == "true"
                and stream_config[CONFIG_STREAM_FORMAT] == "rtsp"
                and timeout_option
                and timeout_option[0] == "-timeout"
            ):
                timeout_option[0] = "-stimeout"
            input_args = CAMERA_INPUT_ARGS + timeout_option

        return (
            input_args
            + stream_config[CONFIG_HWACCEL_ARGS]
            + self.get_decoder_codec(stream_config, stream_codec)
            + (
                ["-rtsp_transport", stream_config[CONFIG_RTSP_TRANSPORT]]
                if stream_config[CONFIG_STREAM_FORMAT] == "rtsp"
                else []
            )
            + ["-i", stream_url]
        )

    def get_encoder_audio_codec(
        self,
        stream_audio_codec: str | None,
    ) -> list[str]:
        """Return audio codec used for saving segments."""
        if (
            self._config[CONFIG_RECORDER][CONFIG_RECORDER_AUDIO_CODEC]
            and self._config[CONFIG_RECORDER][CONFIG_RECORDER_AUDIO_CODEC]
            != DEFAULT_RECORDER_AUDIO_CODEC
        ):
            return [
                "-c:a",
                self._config[CONFIG_RECORDER][CONFIG_RECORDER_AUDIO_CODEC],
            ]

        if self._config[CONFIG_RECORDER][CONFIG_RECORDER_AUDIO_CODEC] is None:
            return ["-an"]

        if stream_audio_codec in [
            "pcm_alaw",
            "pcm_mulaw",
            "pcm_s16be",
        ]:
            self._logger.warning(
                f"Container mp4 does not support {stream_audio_codec} audio "
                "codec. Audio will be transcoded as aac"
            )
            return ["-c:a", "aac"]

        if stream_audio_codec:
            return ["-c:a", "copy"]

        return ["-an"]

    def recorder_video_filter_args(self) -> list[str] | list:
        """Return video filter arguments."""
        if filters := self._config[CONFIG_RECORDER][CONFIG_RECORDER_VIDEO_FILTERS]:
            return [
                "-vf",
                ",".join(filters),
            ]
        return []

    def recorder_audio_filter_args(self) -> list[str] | list:
        """Return audio filter arguments."""
        if filters := self._config[CONFIG_RECORDER][CONFIG_RECORDER_AUDIO_FILTERS]:
            return [
                "-af",
                ",".join(filters),
            ]
        return []

    def encoder_tuning_args(self) -> list[str]:
        """Return encoder tuning args for MJPEG streams.

        The libx264 encoder sometimes buffers frames when encoding MJPEG streams,
        causing a delay in the output.
        Using -tune zerolatency eliminates this buffering delay.
        """
        if self.is_mjpeg_stream and self.encoder_codec.lower() in [
            "libx264",
            "h264",
        ]:
            return ["-tune", "zerolatency"]
        return []

    def force_keyframe_args(self) -> list[str]:
        """Return force keyframe args for MJPEG streams.

        The HLS muxer never triggers segment splits based on hls_time for some
        MJPEG streams. Force keyframes at the segment
        duration interval to ensure segments are created.
        """
        if self.is_mjpeg_stream:
            return [
                "-force_key_frames",
                f"expr:gte(t,n_forced*{CAMERA_SEGMENT_DURATION})",
            ]
        return []

    def segment_args(self) -> list[str]:
        """Generate FFmpeg segment args."""
        return (
            [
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
                os.path.join(
                    self._camera.temp_segments_folder,
                    "%s.m4s",
                ),
            ]
            + self.encoder_codec_args()
            + self.encoder_tuning_args()
            + self.force_keyframe_args()
            + self.recorder_video_filter_args()
            + self.get_encoder_audio_codec(self._mainstream.audio_codec)
            + self.recorder_audio_filter_args()
            + self._camera.config[CONFIG_RECORDER][CONFIG_RECORDER_OUPTUT_ARGS]
            + [
                os.path.join(
                    self._camera.temp_segments_folder,
                    "index.m3u8",
                ),
            ]
        )

    def filter_args(self) -> list[str]:
        """Return filter arguments."""
        filters = self._config[CONFIG_VIDEO_FILTERS].copy()
        if self.output_fps < self.fps:
            filters.append(f"fps={self.output_fps}")

        if filters:
            return [
                "-vf",
                ",".join(filters),
            ]
        return []

    def build_segment_command(self) -> list[str]:
        """Return command for writing segments only from main stream.

        Only used when a substream is configured.
        """
        if self._config[CONFIG_RAW_COMMAND]:
            return self._config[CONFIG_RAW_COMMAND].split(" ")

        stream_input_command = self.stream_command(
            self._config, self._mainstream.codec, self._mainstream.url
        )
        return (
            [self.segments_alias]
            + self._config[CONFIG_GLOBAL_ARGS]
            + ["-loglevel"]
            + [self._config[CONFIG_FFMPEG_LOGLEVEL]]
            + stream_input_command
            + self.segment_args()
        )

    def build_command(self) -> list[str]:
        """Return full FFmpeg command."""
        if self._substream:
            if self._config[CONFIG_SUBSTREAM][CONFIG_RAW_COMMAND]:
                if self.use_rawvideo_fd:
                    raise RuntimeError(
                        "raw_command is unsupported with jetson_orin_r39"
                    )
                return self._config[CONFIG_SUBSTREAM][CONFIG_RAW_COMMAND].split(" ")
            stream_input_command = self.stream_command(
                self._substream.config,
                self._substream.codec,
                self._substream.url,
            )
            camera_segment_args = []
        else:
            if self._config[CONFIG_RAW_COMMAND]:
                if self.use_rawvideo_fd:
                    raise RuntimeError(
                        "raw_command is unsupported with jetson_orin_r39"
                    )
                return self._config[CONFIG_RAW_COMMAND].split(" ")
            stream_input_command = self.stream_command(
                self._mainstream.config,
                self._mainstream.codec,
                self._mainstream.url,
            )
            camera_segment_args = self.segment_args()

        return (
            [self.alias]
            + self._config[CONFIG_GLOBAL_ARGS]
            + ["-loglevel"]
            + [self._config[CONFIG_FFMPEG_LOGLEVEL]]
            + stream_input_command
            + camera_segment_args
            + self.filter_args()
            + self.output_args
        )

    @property
    def segment_process(self) -> RestartablePopen | None:
        """Return the segment subprocess."""
        if self._ffmpeg_pipe:
            return self._ffmpeg_pipe.segment_process
        return None

    def close_pipe(self) -> None:
        """Close FFmpeg pipe."""
        if self._ffmpeg_pipe:
            self._ffmpeg_pipe.close()

    def record_only(self) -> None:
        """Record only the stream."""
        self._ffmpeg_pipe = FFmpegPipe(
            self._camera_identifier,
            self._logger,
            FFMPEG_LOGLEVELS[self._config[CONFIG_FFMPEG_LOGLEVEL]],
            segment_command=self.build_segment_command(),
        )
        self._ffmpeg_pipe.start()


class FFprobe:
    """FFprobe wrapper class."""

    def __init__(
        self, config: CameraConfigType, camera_identifier: str, attempt: int
    ) -> None:
        self._logger = logging.getLogger(__name__ + "." + camera_identifier)
        self._config = config
        self._camera_identifier = camera_identifier
        self._ffprobe_timeout = FFPROBE_TIMEOUT * attempt

    def stream_information(
        self, stream_url: str, stream_config: StreamConfigType
    ) -> tuple[int, int, int, str | None, str | None]:
        """Return stream information using FFprobe."""
        width, height, fps, codec, audio_codec = 0, 0, 0, None, None
        streams = self.run_ffprobe(stream_url, stream_config)

        video_stream: dict[str, Any] | None = None
        audio_stream: dict[str, Any] | None = None
        for stream in streams["streams"]:
            if video_stream and audio_stream:
                break
            if stream["codec_type"] == "video":
                video_stream = stream
            elif stream["codec_type"] == "audio":
                audio_stream = stream

        if audio_stream:
            audio_codec = audio_stream.get("codec_name", None)

        if video_stream is None:
            return (width, height, fps, codec, audio_codec)

        try:
            numerator = int(video_stream["avg_frame_rate"].split("/")[0])
            denominator = int(video_stream["avg_frame_rate"].split("/")[1])
        except KeyError:
            return (width, height, fps, codec, audio_codec)
        except (ValueError, IndexError):
            # ffprobe reports "N/A" (or a bare numerator) when the frame rate is
            # unknown; keep fps at 0 like the "0/0" case instead of crashing
            numerator = 0
            denominator = 0

        try:
            fps = int(numerator / denominator)
        except ZeroDivisionError:
            pass

        width = video_stream.get("width", 0)
        height = video_stream.get("height", 0)
        codec = video_stream.get("codec_name", None)

        return (width, height, fps, codec, audio_codec)

    def run_ffprobe(
        self,
        stream_url: str,
        stream_config: StreamConfigType,
    ) -> dict[str, Any]:
        """Run FFprobe command."""
        ffprobe_command = (
            [
                "ffprobe",
                "-hide_banner",
                "-loglevel",
            ]
            + [self._config[CONFIG_FFPROBE_LOGLEVEL]]
            + [
                "-print_format",
                "json",
                "-show_error",
                "-show_entries",
                "stream=codec_type,codec_name,width,height,avg_frame_rate",
            ]
            + (
                ["-rtsp_transport", stream_config[CONFIG_RTSP_TRANSPORT]]
                if stream_config[CONFIG_STREAM_FORMAT] == "rtsp"
                else []
            )
            + [stream_url]
        )
        self._logger.debug(f"FFprobe command: {' '.join(ffprobe_command)}")

        log_pipe = LogPipe(
            self._logger,
            FFPROBE_LOGLEVELS[self._config[CONFIG_FFPROBE_LOGLEVEL]],
        )
        pipe = RestartablePopen(
            ffprobe_command,
            name=f"viseron.camera.{self._camera_identifier}.ffprobe",
            register=False,
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=log_pipe,
        )
        try:
            stdout, _ = pipe.communicate(timeout=self._ffprobe_timeout)
            pipe.wait(timeout=FFPROBE_TIMEOUT)
        except sp.TimeoutExpired as error:
            pipe.terminate()
            pipe.wait(timeout=FFPROBE_TIMEOUT)
            raise FFprobeTimeout(self._ffprobe_timeout) from error
        finally:
            log_pipe.close()

        try:
            # Trim away any text before start of JSON object
            trimmed_stdout = stdout[stdout.find(b"{") :]
            output: dict = json.loads(trimmed_stdout)
        except json.decoder.JSONDecodeError as error:
            raise FFprobeError(
                stdout,
            ) from error

        if output.get("error"):
            raise FFprobeError(
                output,
            )

        return output
