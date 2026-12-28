"""dlib face recognition."""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

from viseron.components.darknet.object_detector import SETUP_LOCK as DARKNET_SETUP_LOCK
from viseron.domains.face_recognition import AbstractFaceRecognition
from viseron.domains.face_recognition.const import CONFIG_FACE_RECOGNITION_PATH
from viseron.helpers import calculate_absolute_coords

from .const import CLASSIFIER, COMPONENT, CONFIG_FACE_RECOGNITION, CONFIG_MODEL
from .predict import predict
from .train import train

if TYPE_CHECKING:
    import numpy as np
    from sklearn.neighbors import KNeighborsClassifier

    from viseron import Viseron
    from viseron.domains.object_detector.detected_object import DetectedObject
    from viseron.domains.post_processor import PostProcessorFrame

LOGGER = logging.getLogger(__name__)

TRAIN_LOCK = threading.Lock()


def setup(vis: Viseron, config: dict[str, Any], identifier: str) -> bool:
    """Set up the dlib face_recognition domain."""
    # We have to train after darknet has been setup because of a race
    # condition between darknet and dlib. Darknet has to be setup first.
    with DARKNET_SETUP_LOCK, TRAIN_LOCK:
        if not vis.data[COMPONENT].get(CLASSIFIER, None):
            classifier, _tracked_faces = train(
                config[CONFIG_FACE_RECOGNITION][CONFIG_FACE_RECOGNITION_PATH],
                model=config[CONFIG_FACE_RECOGNITION][CONFIG_MODEL],
            )
            vis.data[COMPONENT][CLASSIFIER] = classifier

    FaceRecognition(vis, config, identifier, vis.data[COMPONENT][CLASSIFIER])

    return True


def unload(vis: Viseron) -> None:
    """Unload the dlib face_recognition domain."""
    vis.data[COMPONENT].pop(CLASSIFIER, None)


class FaceRecognition(AbstractFaceRecognition):
    """dlib face recognition processor."""

    def __init__(
        self,
        vis: Viseron,
        config: dict[str, Any],
        camera_identifier: str,
        classifier: KNeighborsClassifier,
    ) -> None:
        super().__init__(
            vis, COMPONENT, config[CONFIG_FACE_RECOGNITION], camera_identifier
        )
        self._classifier = classifier

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Preprocess frame."""
        return frame

    def face_recognition(
        self, post_processor_frame: PostProcessorFrame, detected_object: DetectedObject
    ) -> None:
        """Perform face recognition."""
        if not self._classifier:
            self._logger.error(
                "Classifier has not been trained, "
                "make sure the folder structure of faces is correct"
            )
            return

        x1, y1, x2, y2 = calculate_absolute_coords(
            (
                detected_object.rel_x1,
                detected_object.rel_y1,
                detected_object.rel_x2,
                detected_object.rel_y2,
            ),
            self._camera.resolution,
        )
        cropped_frame = post_processor_frame.frame[y1:y2, x1:x2].copy()

        faces = predict(
            cropped_frame,
            self._classifier,
            model=self._config[CONFIG_MODEL],
        )
        self._logger.debug(f"Faces found: {faces}")

        for face, (top, right, bottom, left) in faces:
            # Dlib reports face locations relative to the crop.
            coordinates = (left + x1, top + y1, right + x1, bottom + y1)
            if face != "unknown":
                self.known_face_found(
                    face, coordinates, post_processor_frame.shared_frame
                )
            else:
                self.unknown_face_found(coordinates, post_processor_frame.shared_frame)
