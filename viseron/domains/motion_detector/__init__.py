"""Motion detector domain."""

from __future__ import annotations

import logging
import threading
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any

import numpy as np
import voluptuous as vol
from sqlalchemy import insert, update

from viseron.components.nvr.const import EVENT_SCAN_FRAMES, MOTION_DETECTOR
from viseron.components.storage.const import COMPONENT as STORAGE_COMPONENT
from viseron.components.storage.models import Motion, MotionContours
from viseron.const import INSERT, UPDATE, VISERON_SIGNAL_SHUTDOWN
from viseron.domains import AbstractDomain
from viseron.domains.camera.const import (
    DOMAIN as CAMERA_DOMAIN,
    EVENT_CAMERA_EVENT_DB_OPERATION,
)
from viseron.domains.camera.events import EventCameraEventData
from viseron.domains.motion_detector.binary_sensor import MotionDetectionBinarySensor
from viseron.domains.motion_detector.config import (
    MotionDetectorConfig,
    MotionDetectorExternalConfig,
    MotionDetectorScannerConfig,
)
from viseron.domains.motion_detector.const import (
    CONFIG_AREA,
    CONFIG_CAMERAS,
    CONFIG_CONSECUTIVE_FRAMES,
    CONFIG_COORDINATES,
    CONFIG_FPS,
    CONFIG_HEIGHT,
    CONFIG_MASK,
    CONFIG_MAX_MOTION_DURATION,
    CONFIG_MAX_RECORDER_KEEPALIVE,
    CONFIG_RECORDER_KEEPALIVE,
    CONFIG_TRIGGER_EVENT_RECORDING,
    CONFIG_TRIGGER_RECORDER,
    CONFIG_WIDTH,
    DEFAULT_AREA,
    DEFAULT_CONSECUTIVE_FRAMES,
    DEFAULT_FPS,
    DEFAULT_HEIGHT,
    DEFAULT_MASK,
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
    DOMAIN,
    EVENT_MOTION_DETECTED,
    EVENT_MOTION_DETECTOR_RESULT,
    EVENT_MOTION_DETECTOR_SCAN,
    WARNING_TRIGGER_RECORDER,
)
from viseron.events import EventData
from viseron.helpers import apply_mask, generate_mask, generate_mask_image, utcnow
from viseron.helpers.schemas import (
    COORDINATES_SCHEMA,
    FLOAT_MIN_ZERO_MAX_ONE,
    FLOAT_POSITIVE,
)
from viseron.helpers.validators import CameraIdentifier, Deprecated
from viseron.viseron_types import SnapshotDomain
from viseron.watchdog.thread_watchdog import RestartableThread

if TYPE_CHECKING:
    from viseron import Event, Viseron
    from viseron.components.nvr.nvr import EventFrameToScan, EventScanFrames
    from viseron.domains.camera import AbstractCamera
    from viseron.domains.camera.shared_frames import SharedFrame

    from .contours import Contours


CAMERA_SCHEMA = vol.Schema(
    {
        Deprecated(
            CONFIG_TRIGGER_RECORDER,
            description=DESC_TRIGGER_RECORDER,
            message=DEPRECATED_TRIGGER_RECORDER,
            warning=WARNING_TRIGGER_RECORDER,
        ): bool,
        vol.Optional(
            CONFIG_TRIGGER_EVENT_RECORDING,
            default=DEFAULT_TRIGGER_EVENT_RECORDING,
            description=DESC_TRIGGER_EVENT_RECORDING,
        ): bool,
        vol.Optional(
            CONFIG_RECORDER_KEEPALIVE,
            default=DEFAULT_RECORDER_KEEPALIVE,
            description=DESC_RECORDER_KEEPALIVE,
        ): bool,
        vol.Optional(
            CONFIG_MAX_RECORDER_KEEPALIVE,
            default=DEFAULT_MAX_RECORDER_KEEPALIVE,
            description=DESC_MAX_RECORDER_KEEPALIVE,
        ): vol.All(int, vol.Range(min=0)),
    }
)

BASE_CONFIG_SCHEMA = vol.Schema(
    {
        vol.Required(CONFIG_CAMERAS, description=DESC_CAMERAS): {
            CameraIdentifier(): CAMERA_SCHEMA
        },
    }
)


@dataclass
class EventMotionDetected(EventData):
    """Hold information on motion event."""

    camera_identifier: str
    motion_detected: bool
    shared_frame: SharedFrame | None = None
    motion_contours: Contours | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return event data as dict."""
        return {
            "camera_identifier": self.camera_identifier,
            "motion_detected": self.motion_detected,
            "max_area": (
                self.motion_contours.max_area if self.motion_contours else None
            ),
        }


@dataclass
class EventMotionDetectorScannerResult(EventData):
    """Hold information on motion detector scanner result event."""

    camera_identifier: str
    contours: Contours

    def as_dict(self) -> dict[str, Any]:
        """Return event data as dict."""
        return {
            "camera_identifier": self.camera_identifier,
            "max_area": self.contours.max_area,
        }


class AbstractMotionDetector(AbstractDomain):
    """Abstract motion detector."""

    def __init__(
        self,
        vis: Viseron,
        component: str,
        config: (
            dict[Any, Any]
            | MotionDetectorConfig
            | MotionDetectorScannerConfig
            | MotionDetectorExternalConfig
        ),
        camera_identifier: str,
    ) -> None:
        self._vis = vis
        self._config = config
        self._camera_identifier = camera_identifier
        self._storage = vis.data[STORAGE_COMPONENT]

        self._camera: AbstractCamera = vis.get_registered_domain(
            CAMERA_DOMAIN, camera_identifier
        )
        self._logger = logging.getLogger(f"{self.__module__}.{camera_identifier}")
        self._motion_detected = False
        self._motion_contours: Contours | None = None
        self._motion_id: int | None = None

        vis.add_entity(
            component,
            MotionDetectionBinarySensor(vis, self, self._camera),
            DOMAIN,
            camera_identifier,
        )

    def __post_init__(self, *args, **kwargs):
        """Post init hook."""
        self._vis.register_domain(DOMAIN, self._camera_identifier, self)

    @property
    def trigger_event_recording(self) -> bool:
        """Return if detected motion should start recorder."""
        if (
            CONFIG_TRIGGER_RECORDER
            in self._config[CONFIG_CAMERAS][self._camera.identifier]
        ):
            return self._config[CONFIG_CAMERAS][self._camera.identifier][
                CONFIG_TRIGGER_RECORDER
            ]

        return self._config[CONFIG_CAMERAS][self._camera.identifier][
            CONFIG_TRIGGER_EVENT_RECORDING
        ]

    @property
    def recorder_keepalive(self) -> bool:
        """Return if motion should keep a recording going."""
        return self._config[CONFIG_CAMERAS][self._camera.identifier][
            CONFIG_RECORDER_KEEPALIVE
        ]

    @property
    def max_recorder_keepalive(self) -> int:
        """Return max seconds that motion is allowed to keep a recording going."""
        return self._config[CONFIG_CAMERAS][self._camera.identifier][
            CONFIG_MAX_RECORDER_KEEPALIVE
        ]

    @property
    def motion_detected(self):
        """Return if motion is detected."""
        return self._motion_detected

    @property
    def motion_contours(self):
        """Return motion contours."""
        return self._motion_contours

    def _insert_motion(self, snapshot_path: str | None) -> None:
        """Insert motion event into database."""
        with self._storage.get_session() as session:
            stmt = (
                insert(Motion)
                .values(
                    camera_identifier=self._camera.identifier,
                    start_time=utcnow(),
                    end_time=None,
                    snapshot_path=snapshot_path,
                )
                .returning(Motion.id)
            )
            result = session.execute(stmt).scalars()
            self._motion_id = result.one()
            if self._motion_contours:
                for contour in self._motion_contours.contours:
                    stmt2 = insert(MotionContours).values(
                        motion_id=self._motion_id,
                        contour=contour,
                    )
                    session.execute(stmt2)

            session.commit()

    def _update_motion(self) -> None:
        """Update motion event to set end_time."""
        with self._storage.get_session() as session:
            stmt = (
                update(Motion)
                .values(
                    end_time=utcnow(),
                )
                .where(Motion.id == self._motion_id)
            )
            session.execute(stmt)
            session.commit()

    def _motion_detected_setter(
        self,
        motion_detected,
        shared_frame: SharedFrame | None = None,
        contours: Contours | None = None,
    ) -> None:
        self._motion_contours = contours
        if self._motion_detected == motion_detected:
            return

        if self._motion_id is None:
            snapshot_path = None
            if shared_frame:
                snapshot_path = self._camera.save_snapshot(
                    shared_frame,
                    SnapshotDomain.MOTION_DETECTOR,
                )
            self._insert_motion(snapshot_path)
            self._vis.dispatch_event(
                EVENT_CAMERA_EVENT_DB_OPERATION.format(
                    camera_identifier=self._camera.identifier,
                    operation=INSERT,
                    domain=DOMAIN,
                ),
                EventCameraEventData(
                    camera_identifier=self._camera.identifier,
                    domain=DOMAIN,
                    operation=INSERT,
                    data={},
                ),
            )
        else:
            self._update_motion()
            self._motion_id = None
            self._vis.dispatch_event(
                EVENT_CAMERA_EVENT_DB_OPERATION.format(
                    camera_identifier=self._camera.identifier,
                    domain=DOMAIN,
                    operation=UPDATE,
                ),
                EventCameraEventData(
                    camera_identifier=self._camera.identifier,
                    domain=DOMAIN,
                    operation=UPDATE,
                    data={},
                ),
            )

        self._motion_detected = motion_detected
        self._logger.debug("Motion detected" if motion_detected else "Motion stopped")
        self._vis.dispatch_event(
            EVENT_MOTION_DETECTED.format(camera_identifier=self._camera.identifier),
            EventMotionDetected(
                camera_identifier=self._camera.identifier,
                shared_frame=shared_frame,
                motion_detected=motion_detected,
                motion_contours=contours,
            ),
        )


CAMERA_SCHEMA_SCANNER = CAMERA_SCHEMA.extend(
    {
        vol.Optional(
            CONFIG_FPS, default=DEFAULT_FPS, description=DESC_FPS
        ): FLOAT_POSITIVE,
        vol.Optional(
            CONFIG_AREA, default=DEFAULT_AREA, description=DESC_AREA
        ): FLOAT_MIN_ZERO_MAX_ONE,
        vol.Optional(
            CONFIG_CONSECUTIVE_FRAMES,
            default=DEFAULT_CONSECUTIVE_FRAMES,
            description=DESC_CONSECUTIVE_FRAMES,
        ): vol.All(int, vol.Range(min=1)),
        vol.Optional(CONFIG_WIDTH, default=DEFAULT_WIDTH, description=DESC_WIDTH): int,
        vol.Optional(
            CONFIG_HEIGHT, default=DEFAULT_HEIGHT, description=DESC_HEIGHT
        ): int,
        vol.Optional(CONFIG_MASK, default=DEFAULT_MASK, description=DESC_MASK): [
            {
                vol.Required(
                    CONFIG_COORDINATES, description=DESC_COORDINATES
                ): COORDINATES_SCHEMA
            }
        ],
    }
)


class AbstractMotionDetectorScanner(AbstractMotionDetector):
    """Abstract motion detector that works by scanning frames."""

    def __init__(
        self,
        vis: Viseron,
        component: str,
        config: dict[Any, Any] | MotionDetectorScannerConfig,
        camera_identifier: str,
        color_format: str = "gray",
    ) -> None:
        super().__init__(vis, component, config, camera_identifier)

        self._get_frame_function: Callable[[SharedFrame], np.ndarray] = getattr(
            self, f"_get_decoded_frame_{color_format}"
        )

        self._resolution = (
            config[CONFIG_CAMERAS][camera_identifier][CONFIG_WIDTH],
            config[CONFIG_CAMERAS][camera_identifier][CONFIG_HEIGHT],
        )
        self._consecutive_frames: int = config[CONFIG_CAMERAS][camera_identifier][
            CONFIG_CONSECUTIVE_FRAMES
        ]
        self._consecutive_motion_frames = 0

        self._mask = None
        if config[CONFIG_CAMERAS][camera_identifier][CONFIG_MASK]:
            self._logger.debug("Creating mask")
            self._mask = generate_mask(
                config[CONFIG_CAMERAS][camera_identifier][CONFIG_MASK]
            )
            self._mask_image = generate_mask_image(self._mask, self._camera.resolution)

        self._kill_received = False
        self.motion_detection_queue: Queue[Event[EventFrameToScan]] = Queue(maxsize=1)
        self._motion_detection_thread = RestartableThread(
            target=self._motion_detection,
            name=f"{camera_identifier}.motion_detection",
            register=True,
            daemon=True,
        )
        self._motion_detection_thread.start()
        self._listeners: list[Callable] = []
        self._listeners.append(
            vis.listen_event(
                EVENT_MOTION_DETECTOR_SCAN.format(camera_identifier=camera_identifier),
                self.motion_detection_queue,
            )
        )
        self._listeners.append(
            vis.listen_event(
                EVENT_SCAN_FRAMES.format(
                    camera_identifier=camera_identifier, scanner_name=MOTION_DETECTOR
                ),
                self.handle_stop_scan,
            )
        )
        self._listeners.append(
            vis.register_signal_handler(VISERON_SIGNAL_SHUTDOWN, self.stop)
        )

    @abstractmethod
    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Perform preprocessing of frame before running detection."""

    def _apply_mask(self, frame: np.ndarray) -> np.ndarray:
        """Apply motion mask to frame."""
        frame[self._mask_image] = [0]
        return frame

    def _filter_motion(self, shared_frame: SharedFrame, contours: Contours) -> None:
        """Filter motion."""
        self._logger.debug("Max motion area: %s", contours.max_area)

        if contours.max_area > self.area:
            self._consecutive_motion_frames += 1
        else:
            self._consecutive_motion_frames = 0

        # Contours are always passed so draw_motion shows sub-threshold motion
        self._motion_detected_setter(
            self._consecutive_motion_frames >= self._consecutive_frames,
            shared_frame,
            contours,
        )

    def _get_decoded_frame_rgb(self, shared_frame) -> np.ndarray:
        """Return frame in rgb format."""
        return self._camera.shared_frames.get_decoded_frame_rgb(shared_frame)

    def _get_decoded_frame_gray(self, shared_frame) -> np.ndarray:
        """Return frame in gray format."""
        return self._camera.shared_frames.get_decoded_frame_gray(shared_frame)

    def _motion_detection(self) -> None:
        """Perform motion detection and publish the results."""
        while not self._kill_received:
            try:
                frame_to_scan = self.motion_detection_queue.get(timeout=1)
            except Empty:
                continue

            shared_frame = frame_to_scan.data.shared_frame
            decoded_frame = self._get_frame_function(shared_frame).copy()
            if self._mask:
                apply_mask(decoded_frame, self._mask_image)
            preprocessed_frame = self.preprocess(decoded_frame)

            contours = self.return_motion(preprocessed_frame)
            self._filter_motion(shared_frame, contours)
            self._vis.dispatch_event(
                EVENT_MOTION_DETECTOR_RESULT.format(
                    camera_identifier=shared_frame.camera_identifier
                ),
                EventMotionDetectorScannerResult(
                    camera_identifier=shared_frame.camera_identifier,
                    contours=contours,
                ),
                store=False,
            )
        self._logger.debug("Motion detection thread stopped")

    @abstractmethod
    def return_motion(self, frame) -> Contours:
        """Perform motion detection."""

    @property
    def fps(self):
        """Return motion detector fps."""
        return self._config[CONFIG_CAMERAS][self._camera.identifier][CONFIG_FPS]

    @property
    def mask(self):
        """Return motion detector mask."""
        return self._mask

    @property
    def area(self) -> float:
        """Return motion detector area."""
        return self._config[CONFIG_CAMERAS][self._camera.identifier][CONFIG_AREA]

    def handle_stop_scan(self, event_data: Event[EventScanFrames]) -> None:
        """Handle event when stopping frame scans."""
        if event_data.data.scan is False:
            self._consecutive_motion_frames = 0
            self._motion_detected_setter(False, None, None)

    def result_failed_callback(self):
        """Detector result failed callback.

        Called when the NVR component does not receive a result from the motion
        detector.
        """

    def unload(self) -> None:
        """Unload motion detector."""
        for unsubscribe in self._listeners:
            unsubscribe()
        self.stop()

    def stop(self) -> None:
        """Stop motion detector."""
        self._kill_received = True
        self._motion_detection_thread.stop()
        self._motion_detection_thread.join()


CAMERA_SCHEMA_EXTERNAL = CAMERA_SCHEMA.extend(
    {
        vol.Optional(
            CONFIG_MAX_MOTION_DURATION,
            default=DEFAULT_MAX_MOTION_DURATION,
            description=DESC_MAX_MOTION_DURATION,
        ): vol.All(int, vol.Range(min=0)),
    }
)


class AbstractMotionDetectorExternal(AbstractMotionDetector):
    """Abstract motion detector driven by an external source.

    Subclasses receive motion state from outside Viseron (e.g. MQTT, HTTP)
    and push state changes through :py:meth:`set_motion_detected` rather than
    scanning frames themselves.
    """

    def __init__(
        self,
        vis: Viseron,
        component: str,
        config: dict[Any, Any] | MotionDetectorExternalConfig,
        camera_identifier: str,
    ) -> None:
        super().__init__(vis, component, config, camera_identifier)
        self._max_motion_duration: int = config[CONFIG_CAMERAS][camera_identifier][
            CONFIG_MAX_MOTION_DURATION
        ]
        self._safety_timer: threading.Timer | None = None
        self._safety_timer_generation = 0
        self._timer_lock = threading.Lock()
        self._listeners: list[Callable] = []
        self._listeners.append(
            vis.register_signal_handler(VISERON_SIGNAL_SHUTDOWN, self.stop)
        )

    def set_motion_detected(
        self,
        detected: bool,
        shared_frame: SharedFrame | None = None,
        contours: Contours | None = None,
    ) -> None:
        """Set motion state from an external source.

        Cancels any pending safety auto-clear timer; if ``detected`` is true and
        ``max_motion_duration`` is greater than zero a new timer is scheduled to
        clear motion automatically.
        """
        with self._timer_lock:
            if self._safety_timer is not None:
                self._safety_timer.cancel()
                self._safety_timer = None

            self._motion_detected_setter(detected, shared_frame, contours)

            if detected and self._max_motion_duration > 0:
                generation = self._safety_timer_generation + 1
                self._safety_timer_generation = generation
                self._safety_timer = threading.Timer(
                    self._max_motion_duration,
                    self._safety_clear,
                    args=(generation,),
                )
                self._safety_timer.daemon = True
                self._safety_timer.start()

    def _safety_clear(self, generation: int = -1) -> None:
        """Auto-clear motion when the safety timer fires.

        Timer.cancel() cannot stop a callback that already started, so a timer
        that fired right before set_motion_detected registered a new one still
        runs its callback. Such stale fires are ignored; only the callback of
        the currently registered generation may clear motion.
        """
        self._logger.debug(
            "max_motion_duration (%ss) reached, clearing motion",
            self._max_motion_duration,
        )
        with self._timer_lock:
            if (
                self._safety_timer is None
                or generation != self._safety_timer_generation
            ):
                return
            self._safety_timer = None
            self._motion_detected_setter(False, None, None)

    @property
    def max_motion_duration(self) -> int:
        """Return the configured max motion duration in seconds."""
        return self._max_motion_duration

    def unload(self) -> None:
        """Unload motion detector."""
        for unsubscribe in self._listeners:
            unsubscribe()
        self.stop()

    def stop(self) -> None:
        """Stop motion detector, cancelling any pending safety timer."""
        with self._timer_lock:
            if self._safety_timer is not None:
                self._safety_timer.cancel()
                self._safety_timer = None
