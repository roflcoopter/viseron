"""FFmpeg camera."""

from __future__ import annotations

import logging
import multiprocessing as mp
import time
from queue import Empty
from typing import TYPE_CHECKING

import cv2
import voluptuous as vol

from viseron.domains.camera import AbstractCamera, EventFrameBytesData
from viseron.domains.camera.shared_frames import SharedFrame
from viseron.exceptions import DomainNotReady, FFprobeError, FFprobeTimeout
from viseron.helpers import escape_string, utcnow
from viseron.helpers.child_process_context import (
    CHILD_PROCESS_START_METHOD,
    get_child_process_context,
)
from viseron.helpers.logs import SensitiveInformationFilter
from viseron.watchdog.process_watchdog import RestartableProcess
from viseron.watchdog.thread_watchdog import RestartableThread

from .config import CameraConfig, FFmpegCameras
from .const import (
    COMPONENT,
    DEFAULT_FFMPEG_RECOVERABLE_ERRORS,
    DEFAULT_FRAME_TIMEOUT,
    FFMPEG_LOGLEVELS,
)
from .frame_reader import (
    FrameReaderConfig,
    frame_reader_logger_name,
    run_frame_reader,
)
from .recorder import Recorder
from .stream import Stream

if TYPE_CHECKING:
    from viseron import Viseron
    from viseron.components.nvr.nvr import FrameIntervalCalculator
    from viseron.components.storage.models import TriggerTypes
    from viseron.domains.object_detector.detected_object import DetectedObject


# The GStreamer camera validates its loglevels with this until it is ported
FFMPEG_LOGLEVEL_SCEHMA = vol.Schema(vol.In(FFMPEG_LOGLEVELS.keys()))

CONFIG_SCHEMA = FFmpegCameras


def setup(
    vis: Viseron,
    config: FFmpegCameras,
    identifier: str,
    attempt: int,
) -> bool:
    """Set up the ffmpeg camera domain."""
    try:
        Camera(vis, config.root[identifier], identifier, attempt)
    except (FFprobeError, FFprobeTimeout) as error:
        raise DomainNotReady from error
    return True


class Camera(AbstractCamera):
    """Represents a camera which is consumed via FFmpeg."""

    _config: CameraConfig

    def __init__(
        self, vis: Viseron, config: CameraConfig, identifier: str, attempt: int
    ) -> None:
        # Add password to SensitiveInformationFilter.
        # It is done in AbstractCamera but since we are calling Stream before
        # super().__init__ we need to do it here as well.
        # For this reason we dont have to clear the SensitiveInformationFilter
        # on unload since AbstractCamera will do it in its unload method
        if config.password:
            password = config.password.get_secret_value()
            SensitiveInformationFilter.add_sensitive_string(password)
            SensitiveInformationFilter.add_sensitive_string(escape_string(password))

        self._poll_timer = utcnow().timestamp()
        self._frame_reader: RestartableProcess | None = None
        self._frame_relay: RestartableThread | None = None
        # Stream must be initialized before super().__init__ is called as it raises
        # FFprobeError/FFprobeTimeout which is caught in setup() and re-raised as
        # DomainNotReady
        self.stream = Stream(config, self, identifier, attempt)

        super().__init__(vis, COMPONENT, config, identifier)
        self._mp_context = get_child_process_context()
        self._frame_queue: mp.Queue[  # pylint: disable=unsubscriptable-object
            bytes
        ] = self._mp_context.Queue(maxsize=2)
        self._capture_frames = self._mp_context.Event()
        self.resolution = self.stream.width, self.stream.height
        self.decode_error = self._mp_context.Event()

        if cv2.ocl.haveOpenCL():
            cv2.ocl.setUseOpenCL(True)
        self._recorder = Recorder(vis, config, self)

        self._check_segment_process_thread: RestartableThread | None = None

        self._logger.debug(
            f"Resolution: {self.resolution[0]}x{self.resolution[1]} "
            f"@ {self.stream.fps} FPS"
        )
        self._logger.debug(f"Camera {self.name} initialized")

    @property
    def _frame_reader_name(self) -> str:
        """Return the name of the frame reader process."""
        return "viseron.camera." + self.identifier

    def _create_frame_reader(self) -> tuple[RestartableProcess, RestartableThread]:
        """Return a frame reader process and its relay thread."""
        if self._frame_queue:
            self._frame_queue.close()
        self._frame_queue = self._mp_context.Queue(maxsize=2)

        frame_reader_config = FrameReaderConfig(
            camera_identifier=self.identifier,
            decoder_command=self.stream.build_command(),
            dedicated_rawvideo_fd=self.stream.use_rawvideo_fd,
            segment_command=(
                self.stream.build_segment_command() if self._config.substream else None
            ),
            frame_bytes_size=self.stream.frame_bytes_size,
            ffmpeg_loglevel=self._config.ffmpeg_loglevel,
            recoverable_errors=list(
                set(self._config.ffmpeg_recoverable_errors)
                | set(DEFAULT_FFMPEG_RECOVERABLE_ERRORS)
            ),
            sensitive_strings=tuple(SensitiveInformationFilter.sensitive_strings),
            log_level=logging.getLogger().level,
        )

        # Start watchdogs for this process since it spawns a RestartablePopen
        return RestartableProcess(
            name=self._frame_reader_name,
            args=(
                frame_reader_config,
                self._frame_queue,
                self._capture_frames,
                self.decode_error,
            ),
            target=run_frame_reader,
            daemon=True,
            register=True,
            start_watchdogs=True,
            context=CHILD_PROCESS_START_METHOD,
            child_logger_names=(frame_reader_logger_name(self.identifier),),
        ), RestartableThread(
            name=self._frame_reader_name + ".relay_frame",
            target=self.relay_frame,
            poll_method=self.poll_method,
            poll_target=self.poll_target,
            daemon=True,
            register=True,
            restart_method=self.start_camera,
        )

    def _start_recording_only(self) -> None:
        """Record segments only.

        Used when output_frames is False which means we are only using the camera for
        storing recordings and not for image processing.
        """
        self._logger.debug("Starting recording only mode")

        def check_segment_process() -> None:
            while self._capture_frames.is_set():
                time.sleep(1)
                if (
                    self.stream.segment_process
                    and self.stream.segment_process.subprocess
                    and self.stream.segment_process.subprocess.poll() is None
                ):
                    self.connected = True
                    continue
                self.connected = False
            self.connected = False

        self._check_segment_process_thread = RestartableThread(
            name="viseron.camera." + self.identifier + ".segment_check",
            target=check_segment_process,
            daemon=True,
            register=True,
        )
        self._check_segment_process_thread.start()
        self.stream.record_only()

    def relay_frame(self) -> None:
        """Read from the frame queue and create a SharedFrame."""
        self._logger.debug("Starting frame relay")
        self._poll_timer = utcnow().timestamp()
        while self._capture_frames.is_set():
            if self.decode_error.is_set():
                self.connected = False
                self.still_image_available = self.still_image_configured

            try:
                frame_bytes = self._frame_queue.get(timeout=1)
            except Empty:
                continue

            self.connected = True
            self.still_image_available = True

            if len(frame_bytes) == self.stream.frame_bytes_size:
                shared_frame = SharedFrame(
                    frame_bytes,
                    self.stream.color_plane_width,
                    self.stream.color_plane_height,
                    self.stream.pixel_format,
                    (self.stream.width, self.stream.height),
                    self.identifier,
                )
            else:
                continue

            self._poll_timer = utcnow().timestamp()
            self.current_frame = shared_frame
            self._vis.dispatch_event(
                self.frame_bytes_topic,
                EventFrameBytesData(
                    camera_identifier=self.identifier,
                    shared_frame=self.current_frame,
                ),
                store=False,
            )

        self.connected = False
        self.still_image_available = self.still_image_configured
        self._logger.debug("Frame relay stopped")

    def poll_target(self) -> None:
        """Close pipe when RestartableThread.poll_timeout has been reached."""
        self._logger.error("Timeout waiting for frame")
        self.stop_camera()

    def poll_method(self) -> bool:
        """Return true on frame timeout for RestartableThread to trigger a restart."""
        now = utcnow().timestamp()

        # Make sure we timeout at some point if we never get the first frame.
        if now - self._poll_timer > (DEFAULT_FRAME_TIMEOUT * 2):
            return True

        if not self.connected:
            return False

        return now - self._poll_timer > self._config.frame_timeout

    def calculate_output_fps(self, scanners: list[FrameIntervalCalculator]) -> None:
        """Calculate the camera output fps based on registered frame scanners.

        Overrides AbstractCamera.calculate_output_fps since we can't use the default
        implementation if the user has entered a raw pipeline.
        """
        if self._config.raw_command:
            self.output_fps = self.stream.fps
            return None

        return super().calculate_output_fps(scanners)

    def _start_camera(self) -> None:
        """Start capturing frames from camera."""
        self._capture_frames.set()
        if self._config.record_only:
            self._start_recording_only()
            return

        self._logger.debug("Starting capture thread")
        if not self._frame_reader or not self._frame_reader.is_alive():
            self._logger.debug("Creating new frame reader")
            self._frame_reader, self._frame_relay = self._create_frame_reader()
            self._frame_reader.start()
            self._frame_relay.start()

    def _stop_camera(self) -> None:
        """Release the connection to the camera."""
        self._capture_frames.clear()
        if self._frame_relay:
            self._logger.debug("Stopping capture thread")
            self._frame_relay.stop()
            self._frame_relay.join(timeout=5)

        if self._frame_reader:
            self._logger.debug("Stopping frame reader process")
            self._frame_reader.stop()
            self._frame_reader.join(timeout=5)
            if self._frame_reader.is_alive():
                self._logger.debug("Timed out trying to stop camera. Killing pipe")
                self._frame_reader.kill()
                self._frame_reader.join(timeout=5)
                self._frame_reader = None

        if self._config.record_only and self._check_segment_process_thread:
            self._logger.debug("Stopping record-only process")
            self._check_segment_process_thread.stop()
            self._check_segment_process_thread.join(timeout=5)
            self._check_segment_process_thread = None
            self.stream.close_pipe()

    def start_recorder(
        self,
        shared_frame: SharedFrame,
        objects_in_fov: list[DetectedObject] | None,
        trigger_type: TriggerTypes,
    ) -> None:
        """Start camera recorder."""
        self._recorder.start(shared_frame, objects_in_fov or [], trigger_type)

    def stop_recorder(self) -> None:
        """Stop camera recorder."""
        self._recorder.stop(self.recorder.active_recording)

    @property
    def output_fps(self) -> int:
        """Set stream output fps."""
        return self.stream.output_fps

    @output_fps.setter
    def output_fps(self, fps: int) -> None:
        self.stream.output_fps = fps

    @property
    def resolution(self) -> tuple[int, int]:
        """Return stream resolution."""
        return self._resolution

    @resolution.setter
    def resolution(self, resolution: tuple[int, int]) -> None:
        """Set stream resolution."""
        self._resolution = resolution

    @property
    def mainstream_resolution(self) -> tuple[int, int]:
        """Return mainstream resolution."""
        return self.stream.mainstream.width, self.stream.mainstream.height

    @property
    def recorder(self) -> Recorder:
        """Return recorder instance."""
        return self._recorder

    @property
    def is_recording(self) -> bool:
        """Return recording status."""
        return self._recorder.is_recording
