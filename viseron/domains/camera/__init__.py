"""Camera domain."""

from __future__ import annotations

import logging
import os
import secrets
from abc import abstractmethod
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from threading import Event, Lock, Timer
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

import cv2
import imutils
from apscheduler.jobstores.base import JobLookupError
from pydantic import BaseModel
from sqlalchemy import or_, select
from typing_extensions import assert_never

from viseron.components.go2rtc.const import COMPONENT as GO2RTC_COMPONENT
from viseron.components.storage.config import validate_tiers
from viseron.components.storage.const import (
    COMPONENT as STORAGE_COMPONENT,
    TIER_CATEGORY_RECORDER,
    TIER_CATEGORY_SNAPSHOTS,
    TIER_SUBCATEGORY_SEGMENTS,
    TIER_SUBCATEGORY_THUMBNAILS,
)
from viseron.components.storage.models import Files, TriggerTypes
from viseron.components.webserver.const import COMPONENT as WEBSERVER_COMPONENT
from viseron.const import TEMP_DIR
from viseron.domain_registry import DomainEntry, DomainState
from viseron.domains import AbstractDomain
from viseron.domains.camera.config import BaseCameraConfig, plain_password
from viseron.domains.camera.const import DOMAIN
from viseron.domains.camera.entity.sensor import (
    CameraAccessTokenSensor,
    CameraNotificationsPausedSensor,
)
from viseron.domains.camera.fragmenter import Fragmenter
from viseron.domains.camera.recorder import FailedCameraRecorder
from viseron.events import EventData, EventEmptyData
from viseron.helpers import (
    annotate_frame,
    calculate_absolute_coords,
    create_directory,
    draw_objects,
    escape_string,
    utcnow,
    zoom_boundingbox,
)
from viseron.helpers.logs import SensitiveInformationFilterTracker
from viseron.helpers.notifications import notifications_configured
from viseron.viseron_types import SnapshotDomain

from .const import (
    CONFIG_MJPEG_STREAMS,
    CONFIG_NAME,
    CONFIG_PASSWORD,
    CONFIG_REFRESH_INTERVAL,
    CONFIG_STILL_IMAGE,
    CONFIG_STILL_IMAGE_HEIGHT,
    CONFIG_STILL_IMAGE_WIDTH,
    CONFIG_STORAGE,
    CONFIG_URL,
    DEFAULT_OUTPUT_FPS,
    EVENT_CAMERA_STARTED,
    EVENT_CAMERA_STATUS,
    EVENT_CAMERA_STATUS_CONNECTED,
    EVENT_CAMERA_STATUS_DISCONNECTED,
    EVENT_CAMERA_STILL_IMAGE_AVAILABLE,
    EVENT_CAMERA_STOPPED,
    MAX_ACCESS_TOKENS,
    UPDATE_TOKEN_INTERVAL_MINUTES,
    VIDEO_CONTAINER,
)
from .entity.binary_sensor import (
    ConnectionStatusBinarySensor,
    StillImageAvailableBinarySensor,
)
from .entity.toggle import CameraConnectionToggle
from .shared_frames import SharedFrames

if TYPE_CHECKING:
    from collections.abc import Callable

    import numpy as np
    from apscheduler.job import Job

    from viseron import Viseron
    from viseron.components.nvr.nvr import FrameIntervalCalculator
    from viseron.domains.object_detector.detected_object import DetectedObject

    from .recorder import AbstractRecorder
    from .shared_frames import SharedFrame


LOGGER = logging.getLogger(__name__)


@dataclass
class EventFrameBytesData(EventData):
    """Hold information on camera frame bytes event."""

    json_serializable = False
    camera_identifier: str
    shared_frame: SharedFrame


@dataclass
class EventCameraStatusData(EventData):
    """Hold information on camera status event."""

    status: str


@dataclass
class EventCameraStillImageAvailable(EventData):
    """Hold information on camera still image available event."""

    available: bool


EVENT_FRAME_BYTES_TOPIC = "{camera_identifier}/camera/frame_bytes"


class AbstractCamera(AbstractDomain):
    """Represent a camera."""

    def __init__(
        self,
        vis: Viseron,
        component: str,
        config: dict[str, Any] | BaseCameraConfig,
        identifier: str,
    ) -> None:
        self._vis = vis
        self._config = config
        self._identifier = identifier

        self._logger = logging.getLogger(f"{self.__module__}.{self.identifier}")

        # A model has had its tiers validated already
        if self._config[CONFIG_STORAGE] and not isinstance(self._config, BaseModel):
            validate_tiers(self._config)

        self._connected: bool = False
        self._still_image_available: bool = False
        self.stopped = Event()
        self.stopped.set()
        self.current_frame: SharedFrame | None = None
        self.shared_frames = SharedFrames()
        self.frame_bytes_topic = EVENT_FRAME_BYTES_TOPIC.format(
            camera_identifier=self.identifier
        )

        self._sensitive_string_tracker = SensitiveInformationFilterTracker()
        self.access_tokens: deque = deque(maxlen=MAX_ACCESS_TOKENS)
        access_token = self.generate_token()
        self._sensitive_string_tracker.add_sensitive_string(access_token)
        self.access_tokens.append(access_token)

        self._clear_cache_timer: Timer | None = None
        vis.add_entity(
            component,
            ConnectionStatusBinarySensor(vis, self),
            DOMAIN,
            identifier=self.identifier,
        )
        vis.add_entity(
            component,
            StillImageAvailableBinarySensor(vis, self),
            DOMAIN,
            identifier=self.identifier,
        )
        vis.add_entity(
            component,
            CameraConnectionToggle(vis, self),
            DOMAIN,
            identifier=self.identifier,
        )
        self._access_token_entity = vis.add_entity(
            component,
            CameraAccessTokenSensor(vis, self),
            DOMAIN,
            identifier=self.identifier,
        )

        self._update_token_job = self._vis.background_scheduler.add_job(
            self.update_token, "interval", minutes=UPDATE_TOKEN_INTERVAL_MINUTES
        )

        self._notifications_paused = False
        self._notifications_paused_until: datetime | None = None
        self._notifications_resume_job: Job | None = None
        # Pause requests run on web-server worker threads and must not
        # interleave between cancelling the old resume job and assigning
        # the new one, or the earlier job leaks uncancellable.
        self._notifications_pause_lock = Lock()
        self._notifications_paused_entity = vis.add_entity(
            component,
            CameraNotificationsPausedSensor(vis, self),
            DOMAIN,
            identifier=self.identifier,
        )

        self._storage = vis.data[STORAGE_COMPONENT]
        self.event_clips_folder: str = self._storage.get_event_clips_path(self)
        self.segments_folder: str = self._storage.get_segments_path(self)
        self.thumbnails_folder: str = self._storage.get_thumbnails_path(self)
        self.temp_segments_folder: str = TEMP_DIR + self.segments_folder
        self.snapshots_object_folder: str = self._storage.get_snapshots_path(
            self, SnapshotDomain.OBJECT_DETECTOR
        )
        self.snapshots_face_folder: str = self._storage.get_snapshots_path(
            self, SnapshotDomain.FACE_RECOGNITION
        )
        self.snapshots_image_classification_folder: str = (
            self._storage.get_snapshots_path(self, SnapshotDomain.IMAGE_CLASSIFICATION)
        )
        self.snapshots_license_plate_folder: str = self._storage.get_snapshots_path(
            self, SnapshotDomain.LICENSE_PLATE_RECOGNITION
        )
        self.snapshots_motion_folder: str = self._storage.get_snapshots_path(
            self, SnapshotDomain.MOTION_DETECTOR
        )
        self.timelapse_folder: str | None = self._storage.get_timelapse_path(self)
        self.temp_timelapse_folder: str | None = (
            TEMP_DIR + self.timelapse_folder if self.timelapse_folder else None
        )

        self.fragmenter: Fragmenter = Fragmenter(vis, self)
        if password := plain_password(self.config[CONFIG_PASSWORD]):
            self._sensitive_string_tracker.add_sensitive_string(password)
            self._sensitive_string_tracker.add_sensitive_string(escape_string(password))

        if self.still_image_configured:
            self._logger.debug("Still image is configured, setting availability.")
            self.still_image_available = True

        self._ptz_support: str | None = None

    def __post_init__(self, *args: Any, **kwargs: Any) -> None:
        """Post init hook."""
        self._vis.register_domain(DOMAIN, self._identifier, self)

    def as_dict(self) -> dict[str, Any]:
        """Return camera information as dict."""
        return {
            "identifier": self.identifier,
            "name": self.name,
            "width": self.resolution[0],
            "height": self.resolution[1],
            "access_token": self.access_token,
            "mainstream": {
                "width": self.mainstream_resolution[0],
                "height": self.mainstream_resolution[1],
            },
            "still_image": {
                "refresh_interval": self.still_image[CONFIG_REFRESH_INTERVAL],
                "available": self.still_image_available,
                "width": self.still_image_width,
                "height": self.still_image_height,
            },
            "is_on": self.is_on,
            "connected": self.connected,
            "live_stream_available": self.live_stream_available,
            "is_recording": self.is_recording,
            "is_manual_recording": self.is_manual_recording,
            "ptz_support": self.ptz_support,
            "notifications_configured": notifications_configured(
                self._vis, self.identifier
            ),
            "notifications_paused": self.notifications_paused,
            "notifications_paused_until": (
                self.notifications_paused_until.isoformat()
                if self.notifications_paused_until
                else None
            ),
            "timelapse": self.timelapse_folder is not None,
        }

    @property
    def notifications_paused(self) -> bool:
        """Return if notifications for this camera are paused."""
        if not self._notifications_paused:
            return False
        # The resume job can lag behind, so the deadline is checked directly
        return (
            self._notifications_paused_until is None
            or self._notifications_paused_until > utcnow()
        )

    @property
    def notifications_paused_until(self) -> datetime | None:
        """Return when paused notifications resume, None if not timed."""
        return self._notifications_paused_until if self.notifications_paused else None

    def pause_notifications(self, until: datetime | None = None) -> None:
        """Pause notifications until a point in time, or until resumed if None."""
        with self._notifications_pause_lock:
            self._cancel_notifications_resume_job()
            self._notifications_paused = True
            self._notifications_paused_until = until
            if until is not None:
                self._notifications_resume_job = self._vis.background_scheduler.add_job(
                    self.resume_notifications,
                    "date",
                    run_date=until,
                )
        self._logger.debug(
            "Notifications paused until %s",
            self._notifications_paused_until or "resumed",
        )
        self._notifications_paused_entity.set_state()

    def resume_notifications(self) -> None:
        """Resume paused notifications."""
        with self._notifications_pause_lock:
            self._cancel_notifications_resume_job()
            self._notifications_paused = False
            self._notifications_paused_until = None
        self._logger.debug("Notifications resumed")
        self._notifications_paused_entity.set_state()

    def _cancel_notifications_resume_job(self) -> None:
        if self._notifications_resume_job is None:
            return
        try:
            self._notifications_resume_job.remove()
        except JobLookupError:
            # Already ran
            pass
        self._notifications_resume_job = None

    def generate_token(self) -> str:
        """Generate a new access token."""
        return secrets.token_hex(64)

    def update_token(self) -> None:
        """Update access token."""
        old_access_token = None
        if len(self.access_tokens) == MAX_ACCESS_TOKENS:
            old_access_token = self.access_tokens[0]

        new_access_token = self.generate_token()
        self._sensitive_string_tracker.add_sensitive_string(new_access_token)

        self.access_tokens.append(new_access_token)

        if old_access_token:
            self._sensitive_string_tracker.remove_sensitive_string(
                old_access_token,
            )
        self._access_token_entity.set_state()

    def calculate_output_fps(self, scanners: list[FrameIntervalCalculator]) -> None:
        """Calculate the camera output fps based on registered frame scanners.

        When no scanners require frames (e.g. only an external, event-driven
        motion detector is configured) the output fps is set to
        ``DEFAULT_OUTPUT_FPS`` so we don't decode frames that nothing consumes.
        """
        if not scanners:
            self.output_fps = DEFAULT_OUTPUT_FPS
            return
        highest_fps = max(scanner.scan_fps for scanner in scanners)
        self.output_fps = highest_fps

    def start_camera(self) -> None:
        """Start camera streaming."""
        self.stopped.clear()
        self.fragmenter.start()
        self._start_camera()
        self._vis.dispatch_event(
            EVENT_CAMERA_STARTED.format(camera_identifier=self.identifier),
            EventEmptyData(),
        )

    @abstractmethod
    def _start_camera(self) -> None:
        """Start camera streaming."""

    def stop_camera(self) -> None:
        """Stop camera streaming."""
        self._stop_camera()
        self.still_image_available = self.still_image_configured
        self.stopped.set()
        self.fragmenter.stop()
        self._vis.dispatch_event(
            EVENT_CAMERA_STOPPED.format(camera_identifier=self.identifier),
            EventEmptyData(),
        )
        if self.is_recording:
            self.stop_recorder()
        self.current_frame = None

    @abstractmethod
    def _stop_camera(self) -> None:
        """Stop camera streaming."""

    @abstractmethod
    def start_recorder(
        self,
        shared_frame: SharedFrame,
        objects_in_fov: list[DetectedObject] | None,
        trigger_type: TriggerTypes,
    ) -> None:
        """Start camera recorder."""

    @abstractmethod
    def stop_recorder(self) -> None:
        """Stop camera recorder."""

    @property
    def name(self) -> str:
        """Return camera name."""
        return self._config[CONFIG_NAME] or self.identifier

    @property
    def identifier(self) -> str:
        """Return camera identifier."""
        return self._identifier

    @property
    def mjpeg_streams(self) -> dict[str, Any]:
        """Return mjpeg streams."""
        return self._config[CONFIG_MJPEG_STREAMS]

    @property
    def access_token(self) -> str:
        """Return access token."""
        return self.access_tokens[-1]

    @property
    @abstractmethod
    def output_fps(self) -> int:
        """Return stream output fps."""

    @output_fps.setter
    def output_fps(self, fps: int) -> None:
        """Set stream output fps."""

    @property
    @abstractmethod
    def resolution(self) -> tuple[int, int]:
        """Return stream resolution."""

    @property
    @abstractmethod
    def mainstream_resolution(self) -> tuple[int, int]:
        """Return mainstream resolution.

        Only applicable for components that support substreams.
        """

    @property
    def extension(self) -> str:
        """Return recording file extension."""
        return VIDEO_CONTAINER

    @property
    @abstractmethod
    def recorder(self) -> AbstractRecorder:
        """Return recorder."""

    @property
    @abstractmethod
    def is_recording(self) -> bool:
        """Return recording status."""

    @property
    def is_manual_recording(self) -> bool:
        """Return if the active recording is a manual recording."""
        return (
            self.is_recording
            and self.recorder.active_recording is not None
            and self.recorder.active_recording.trigger_type == TriggerTypes.MANUAL
        )

    @property
    def is_on(self) -> bool:
        """Return if camera is on.

        Not the same as self.connected below.
        A camera can be on (or armed) while still being disconnected, eg during
        network outages.
        """
        return not self.stopped.is_set()

    @property
    def connected(self) -> bool:
        """Return if connected to camera."""
        return self._connected

    @connected.setter
    def connected(self, connected: bool) -> None:
        if connected == self._connected:
            return

        self._connected = connected
        self._vis.dispatch_event(
            EVENT_CAMERA_STATUS.format(camera_identifier=self.identifier),
            EventCameraStatusData(
                status=EVENT_CAMERA_STATUS_CONNECTED
                if connected
                else EVENT_CAMERA_STATUS_DISCONNECTED
            ),
        )

    @property
    def still_image(self) -> dict[str, Any]:
        """Return still image config."""
        return self._config[CONFIG_STILL_IMAGE]

    @property
    def still_image_configured(self) -> bool:
        """Return if still image is configured."""
        return bool(self._config[CONFIG_STILL_IMAGE][CONFIG_URL])

    @property
    def still_image_width(self) -> int:
        """Return still image width."""
        if self.still_image[CONFIG_STILL_IMAGE_WIDTH]:
            return self.still_image[CONFIG_STILL_IMAGE_WIDTH]
        return self.resolution[0]

    @property
    def still_image_height(self) -> int:
        """Return still image height."""
        if self.still_image[CONFIG_STILL_IMAGE_HEIGHT]:
            return self.still_image[CONFIG_STILL_IMAGE_HEIGHT]
        return self.resolution[1]

    @property
    def still_image_available(self) -> bool:
        """Return if still image is available."""
        return self._still_image_available

    @still_image_available.setter
    def still_image_available(self, available: bool) -> None:
        """Set still image availability."""
        if available == self._still_image_available:
            return

        self._still_image_available = available
        self._vis.dispatch_event(
            EVENT_CAMERA_STILL_IMAGE_AVAILABLE.format(
                camera_identifier=self.identifier
            ),
            EventCameraStillImageAvailable(available=available),
        )

    @property
    def live_stream_available(self) -> bool:
        """Return if live stream is available."""
        go2rtc = self._vis.data.get(GO2RTC_COMPONENT, None)
        return bool(go2rtc and self.identifier in go2rtc.configured_cameras())

    @property
    def config(self) -> dict[str, Any] | BaseCameraConfig:
        """Return camera config."""
        return self._config

    @property
    def ptz_support(self) -> str | None:
        """Return PTZ support type."""
        return self._ptz_support

    @ptz_support.setter
    def ptz_support(self, value: str | None) -> None:
        """Set PTZ support."""
        self._ptz_support = value

    @staticmethod
    def _clear_snapshot_cache(clear_cache: Callable[[], None]) -> None:
        """Clear snapshot cache."""
        clear_cache()

    @lru_cache(maxsize=2)  # noqa: B019
    def get_snapshot(
        self,
        current_frame: SharedFrame,
        width: int | None = None,
        height: int | None = None,
    ) -> tuple[Literal[True], bytes] | tuple[Literal[False], None]:
        """Return current frame as jpg bytes.

        current_frame is passed in instead of taken from self.current_frame to allow
        the use of lru_cache
        """
        if self._clear_cache_timer:
            self._clear_cache_timer.cancel()

        decoded_frame = self.shared_frames.get_decoded_frame_rgb(current_frame)
        if width and height:
            decoded_frame = cv2.resize(
                decoded_frame, (width, height), interpolation=cv2.INTER_AREA
            )
        elif width or height:
            decoded_frame = imutils.resize(decoded_frame, width, height)

        ret, jpg = cv2.imencode(
            ".jpg", decoded_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 100]
        )

        # Start a timer to clear the cache after some time.
        # This is done to avoid storing a frame in memory after its no longer valid
        self._clear_cache_timer = Timer(
            self.output_fps * 2,
            self._clear_snapshot_cache,
            (self.get_snapshot.cache_clear,),
        )
        self._clear_cache_timer.start()

        if ret:
            return ret, jpg.tobytes()
        return ret, None

    def _get_folder(self, domain: SnapshotDomain) -> str:
        if domain is SnapshotDomain.OBJECT_DETECTOR:
            return self.snapshots_object_folder
        if domain is SnapshotDomain.FACE_RECOGNITION:
            return self.snapshots_face_folder
        if domain is SnapshotDomain.IMAGE_CLASSIFICATION:
            return self.snapshots_image_classification_folder
        if domain is SnapshotDomain.LICENSE_PLATE_RECOGNITION:
            return self.snapshots_license_plate_folder
        if domain == SnapshotDomain.MOTION_DETECTOR:
            return self.snapshots_motion_folder
        assert_never(domain)

    def build_snapshot_frame(
        self,
        shared_frame: SharedFrame,
        zoom_coordinates: tuple[float, float, float, float] | None = None,
        detected_object: DetectedObject | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        text: str | None = None,
    ) -> np.ndarray:
        """Build an annotated snapshot frame without writing it to disk."""
        decoded_frame = self.shared_frames.get_decoded_frame_rgb(shared_frame)
        snapshot_frame = decoded_frame

        if detected_object:
            draw_objects(snapshot_frame, [detected_object])
        if bbox:
            annotate_frame(
                snapshot_frame,
                calculate_absolute_coords(bbox, self.resolution),
                text or None,
            )

        if zoom_coordinates:
            snapshot_frame = zoom_boundingbox(
                decoded_frame,
                calculate_absolute_coords(zoom_coordinates, self.resolution),
                crop_correction_factor=1.2,
            )

        return snapshot_frame

    def write_snapshot(
        self,
        frame: np.ndarray,
        domain: SnapshotDomain,
        subfolder: str | None = None,
        filename: str | None = None,
    ) -> str:
        """Write a prepared snapshot frame to disk."""
        folder = self._get_folder(domain)

        if subfolder:
            folder = os.path.join(folder, subfolder)

        if filename is None:
            filename = f"{utcnow().strftime('%Y-%m-%d-%H-%M-%S-')}{uuid4()!s}.jpg"

        path = os.path.join(folder, filename)
        self._logger.debug(f"Saving snapshot to {path}")
        create_directory(folder)
        cv2.imwrite(path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 100])
        return path

    def save_snapshot(
        self,
        shared_frame: SharedFrame,
        domain: SnapshotDomain,
        zoom_coordinates: tuple[float, float, float, float] | None = None,
        detected_object: DetectedObject | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        text: str | None = None,
        subfolder: str | None = None,
        filename: str | None = None,
    ) -> str:
        """Save snapshot to disk."""
        snapshot_frame = self.build_snapshot_frame(
            shared_frame,
            zoom_coordinates=zoom_coordinates,
            detected_object=detected_object,
            bbox=bbox,
            text=text,
        )
        return self.write_snapshot(
            snapshot_frame, domain, subfolder=subfolder, filename=filename
        )

    def unload(self) -> None:
        """Unload camera."""
        if self._clear_cache_timer:
            self._clear_cache_timer.cancel()

        try:
            self._update_token_job.remove()
        except Exception:  # pylint: disable=broad-except
            self._logger.exception("Failed to remove update token job.")
        self._cancel_notifications_resume_job()
        self.stop_camera()
        self.fragmenter.unload()
        self._sensitive_string_tracker.clear_sensitive_strings()

        self.get_snapshot.cache_clear()


class FailedCamera:
    """Failed camera.

    This class is instantiated when a camera fails to initialize.
    It allows us to expose the camera to the frontend, so that the user can
    see that the camera has failed.
    It also gives access to the cameras recordings.
    """

    def __init__(self, vis: Viseron, entry: DomainEntry) -> None:
        """Initialize failed camera."""
        # Local import to avoid circular import
        # pylint: disable=import-outside-toplevel
        from viseron.components.storage.tier_handler import (  # noqa: PLC0415
            add_file_handler,
        )

        self._vis = vis
        self._entry = entry
        # The config is not validated, so it can have any shape
        camera_config = (
            entry.config[entry.identifier] if isinstance(entry.config, dict) else None
        )
        self._config: dict[str, Any] = (
            camera_config if isinstance(camera_config, dict) else {}
        )

        self._storage = vis.data[STORAGE_COMPONENT]
        self._webserver = vis.data[WEBSERVER_COMPONENT]
        self._recorder = FailedCameraRecorder(vis, self._config, self)

        # Try to guess the path to the camera recordings
        with self._storage.get_session() as session:
            recorder_dir_stmt = (
                select(Files)
                .distinct(Files.directory)
                .where(Files.camera_identifier == self.identifier)
                .where(Files.category == TIER_CATEGORY_RECORDER)
                .where(Files.subcategory == TIER_SUBCATEGORY_SEGMENTS)
                .order_by(Files.directory, Files.created_at.desc())
            )
            for file in session.execute(recorder_dir_stmt).scalars():
                add_file_handler(
                    vis,
                    self._webserver,
                    file.directory,
                    rf"{file.directory}/(.*.m4s$)",
                    self,
                    TIER_CATEGORY_RECORDER,
                    TIER_SUBCATEGORY_SEGMENTS,
                )
                add_file_handler(
                    vis,
                    self._webserver,
                    file.directory,
                    rf"{file.directory}/(.*.mp4$)",
                    self,
                    TIER_CATEGORY_RECORDER,
                    TIER_SUBCATEGORY_SEGMENTS,
                )

        # Try to guess the path to the camera snapshots and thumbnails
        with self._storage.get_session() as session:
            jpg_dir_stmt = (
                select(Files)
                .distinct(Files.directory)
                .where(Files.camera_identifier == self.identifier)
                .where(
                    or_(
                        Files.category == TIER_CATEGORY_SNAPSHOTS,
                        Files.subcategory == TIER_SUBCATEGORY_THUMBNAILS,
                    )
                )
                .order_by(Files.directory, Files.created_at.desc())
            )
            for file in session.execute(jpg_dir_stmt).scalars():
                add_file_handler(
                    vis,
                    self._webserver,
                    file.directory,
                    rf"{file.directory}/(.*.jpg$)",
                    self,
                    file.category,
                    file.subcategory,
                )

    def as_dict(self) -> dict[str, Any]:
        """Return camera as dict."""
        return {
            "name": self.name,
            "identifier": self.identifier,
            "width": self.width,
            "height": self.height,
            "mainstream": {
                "width": self.width,
                "height": self.height,
            },
            "error": self.error,
            "retrying": self.retrying,
            "failed": True,
        }

    @property
    def config(self) -> dict[str, Any]:
        """Return camera config."""
        return self._config

    @property
    def name(self) -> str:
        """Return camera name."""
        return self._config.get(CONFIG_NAME) or self._entry.identifier

    @property
    def identifier(self) -> str:
        """Return camera identifier."""
        return self._entry.identifier

    @property
    def width(self) -> int:
        """Return width."""
        return 1920

    @property
    def height(self) -> int:
        """Return height."""
        return 1080

    @property
    def extension(self) -> str:
        """Return recording file extension."""
        return VIDEO_CONTAINER

    @property
    def error(self) -> str | None:
        """Return error."""
        return self._entry.error

    @property
    def retrying(self) -> bool:
        """Return retrying."""
        return self._entry.state == DomainState.RETRYING

    @property
    def recorder(self) -> FailedCameraRecorder:
        """Return recorder."""
        return self._recorder


def setup_failed(vis: Viseron, entry: DomainEntry) -> FailedCamera:
    """Handle failed setup."""
    return FailedCamera(vis, entry)
