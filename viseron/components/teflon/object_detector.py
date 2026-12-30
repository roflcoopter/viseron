"""Teflon object detector."""

from __future__ import annotations

import logging
import threading
from queue import Queue
from typing import TYPE_CHECKING, Any

import cv2

from viseron.domains.object_detector import AbstractObjectDetector
from viseron.exceptions import DomainNotReady

from . import LoadTeflonError, TeflonDetector
from .const import COMPONENT, CONFIG_OBJECT_DETECTOR

if TYPE_CHECKING:
    import numpy as np

    from viseron import Viseron
    from viseron.domains.object_detector.detected_object import DetectedObject

LOGGER = logging.getLogger(__name__)

SETUP_LOCK = threading.Lock()


def setup(vis: Viseron, config: dict[str, Any], identifier: str) -> bool:
    """Set up the teflon object_detector domain."""
    with SETUP_LOCK:
        if not vis.data[COMPONENT].get(CONFIG_OBJECT_DETECTOR, None):
            try:
                vis.data[COMPONENT][CONFIG_OBJECT_DETECTOR] = TeflonDetector(
                    vis, config[CONFIG_OBJECT_DETECTOR]
                )
            except (LoadTeflonError, FileNotFoundError) as error:
                raise DomainNotReady from error
        else:
            LOGGER.debug("Teflon detector has already been created")

    ObjectDetector(vis, config[CONFIG_OBJECT_DETECTOR], identifier)

    return True


def unload(vis: Viseron) -> None:
    """Unload the teflon object_detector domain."""
    if detector := vis.data.get(COMPONENT, {}).get(CONFIG_OBJECT_DETECTOR, None):
        detector.stop()
        vis.data[COMPONENT].pop(CONFIG_OBJECT_DETECTOR, None)


class ObjectDetector(AbstractObjectDetector):
    """Teflon object detection."""

    def __init__(
        self, vis: Viseron, config: dict[str, Any], camera_identifier: str
    ) -> None:
        self._teflon: TeflonDetector = vis.data[COMPONENT][CONFIG_OBJECT_DETECTOR]
        self._object_result_queue: Queue[dict[str, Any]] = Queue(maxsize=1)
        super().__init__(vis, COMPONENT, config, camera_identifier)

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Preprocess frame before detection."""
        return cv2.resize(
            frame,
            (self._teflon.model_width, self._teflon.model_height),
            interpolation=cv2.INTER_LINEAR,
        )

    def return_objects(self, frame: np.ndarray) -> list[DetectedObject] | None:
        """Perform object detection."""
        detections = self._teflon.detect(
            frame, self._camera_identifier, self._object_result_queue
        )
        if detections is None:
            return None
        return self._teflon.post_process(
            detections, self._camera.resolution, self.min_confidence
        )
