"""CompreFace face recognition."""

from __future__ import annotations

import logging
import os
import threading
from typing import TYPE_CHECKING, Any

import cv2

try:
    from compreface import CompreFace

    HAS_COMPREFACE = True
except ModuleNotFoundError:
    HAS_COMPREFACE = False

from viseron.domains.face_recognition import AbstractFaceRecognition
from viseron.domains.face_recognition.binary_sensor import FaceDetectionBinarySensor
from viseron.domains.face_recognition.const import CONFIG_FACE_RECOGNITION_PATH, DOMAIN
from viseron.helpers import calculate_absolute_coords, get_image_files_in_folder

from .const import (
    COMPONENT,
    CONFIG_API_KEY,
    CONFIG_DET_PROB_THRESHOLD,
    CONFIG_FACE_PLUGINS,
    CONFIG_FACE_RECOGNITION,
    CONFIG_HOST,
    CONFIG_LIMIT,
    CONFIG_PORT,
    CONFIG_PREDICTION_COUNT,
    CONFIG_SIMILARITTY_THRESHOLD,
    CONFIG_STATUS,
    CONFIG_TRAIN,
    CONFIG_USE_SUBJECTS,
    SUBJECTS,
)

if TYPE_CHECKING:
    import numpy as np
    from compreface.service.recognition_service import RecognitionService

    from viseron import Viseron
    from viseron.domains.object_detector.detected_object import DetectedObject
    from viseron.domains.post_processor import PostProcessorFrame

LOGGER = logging.getLogger(__name__)

SETUP_LOCK = threading.Lock()


def setup(vis: Viseron, config: dict[str, Any], identifier: str) -> bool:
    """Set up the CompreFace face_recognition domain."""
    if not HAS_COMPREFACE:
        raise ModuleNotFoundError("No module named 'compreface'")
    with SETUP_LOCK:
        if not vis.data[COMPONENT].get(CONFIG_FACE_RECOGNITION, None):
            vis.data[COMPONENT][CONFIG_FACE_RECOGNITION] = CompreFaceService(config)
            if config[CONFIG_FACE_RECOGNITION][CONFIG_TRAIN]:
                CompreFaceTrain(vis, config)
        else:
            LOGGER.debug("CompreFace service has already been created")

    FaceRecognition(vis, config, identifier)

    return True


def unload(vis: Viseron) -> None:
    """Unload the compreface face_recognition domain."""
    vis.data[COMPONENT].pop(CONFIG_FACE_RECOGNITION, None)


class FaceRecognition(AbstractFaceRecognition):
    """CompreFace face recognition processor."""

    def __init__(
        self, vis: Viseron, config: dict[str, Any], camera_identifier: str
    ) -> None:
        super().__init__(
            vis,
            COMPONENT,
            config[CONFIG_FACE_RECOGNITION],
            camera_identifier,
            generate_entities=not config[CONFIG_FACE_RECOGNITION][CONFIG_USE_SUBJECTS],
        )

        if COMPONENT not in self._vis.data:
            raise RuntimeError(
                "CompreFace face recognition not initialized. "
                "Make sure the component is set up correctly."
            )

        self._compreface_service = self._vis.data[COMPONENT][CONFIG_FACE_RECOGNITION]

        if config[CONFIG_FACE_RECOGNITION][CONFIG_USE_SUBJECTS]:
            self.update_subject_entities()

    @property
    def compreface(self) -> CompreFace:
        """Return the CompreFace instance."""
        return self._compreface_service.compreface

    @property
    def recognition_service(self) -> RecognitionService:
        """Return the CompreFace recognition service."""
        return self._compreface_service.recognition_service

    def update_subject_entities(self) -> list:
        """Update entities with binary face recognition subjects from compreface."""
        subjects = self.recognition_service.get_subjects().list()
        if SUBJECTS not in subjects:
            self._logger.error(f"Failed to get subjects from CompreFace: {subjects} ")
            return []

        added_subjects = []
        for subject in subjects[SUBJECTS]:
            binary_sensor = FaceDetectionBinarySensor(self._vis, self._camera, subject)
            if not self._vis.states.entity_exists(binary_sensor):
                added_subjects.append(f"{self._camera.identifier}_{subject}")
                self._vis.add_entity(
                    COMPONENT,
                    binary_sensor,
                    DOMAIN,
                    self._camera.identifier,
                )
        return added_subjects

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Preprocess frame."""
        return frame

    def face_recognition(
        self, post_processor_frame: PostProcessorFrame, detected_object: DetectedObject
    ) -> None:
        """Perform face recognition."""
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

        try:
            detections = self.recognition_service.recognize(
                cv2.imencode(".jpg", cropped_frame)[1].tobytes(),
            )
        except Exception:  # pylint: disable=broad-except
            self._logger.exception("Error calling compreface")
            return

        self._logger.debug(f"CompreFace response: {detections}")
        if "result" not in detections:
            return

        for result in detections["result"]:
            subject = result[SUBJECTS][0]
            if subject["similarity"] >= self._config[CONFIG_SIMILARITTY_THRESHOLD]:
                self._logger.debug(f"Face found: {subject}")
                self.known_face_found(
                    subject["subject"],
                    (
                        result["box"]["x_min"] + x1,
                        result["box"]["y_min"] + y1,
                        result["box"]["x_max"] + x1,
                        result["box"]["y_max"] + y1,
                    ),
                    post_processor_frame.shared_frame,
                    confidence=subject["similarity"],
                    extra_attributes=result,
                )
            else:
                self.unknown_face_found(
                    (
                        result["box"]["x_min"] + x1,
                        result["box"]["y_min"] + y1,
                        result["box"]["x_max"] + x1,
                        result["box"]["y_max"] + y1,
                    ),
                    post_processor_frame.shared_frame,
                    confidence=subject["similarity"],
                    extra_attributes=result,
                )


class CompreFaceService:
    """CompreFace service."""

    def __init__(self, config: dict[str, Any]) -> None:
        options = {
            CONFIG_LIMIT: config[CONFIG_FACE_RECOGNITION][CONFIG_LIMIT],
            CONFIG_DET_PROB_THRESHOLD: config[CONFIG_FACE_RECOGNITION][
                CONFIG_DET_PROB_THRESHOLD
            ],
            CONFIG_PREDICTION_COUNT: config[CONFIG_FACE_RECOGNITION][
                CONFIG_PREDICTION_COUNT
            ],
            CONFIG_STATUS: config[CONFIG_FACE_RECOGNITION][CONFIG_STATUS],
        }
        if config[CONFIG_FACE_RECOGNITION][CONFIG_FACE_PLUGINS]:
            options[CONFIG_FACE_PLUGINS] = config[CONFIG_FACE_RECOGNITION][
                CONFIG_FACE_PLUGINS
            ]

        self._compreface = CompreFace(
            domain=f"http://{config[CONFIG_FACE_RECOGNITION][CONFIG_HOST]}",
            port=str(config[CONFIG_FACE_RECOGNITION][CONFIG_PORT]),
            options=options,
        )
        self._recognition_service = self._compreface.init_face_recognition(
            config[CONFIG_FACE_RECOGNITION][CONFIG_API_KEY]
        )

    @property
    def compreface(self) -> CompreFace:
        """Return the CompreFace instance."""
        return self._compreface

    @property
    def recognition_service(self) -> RecognitionService:
        """Return the CompreFace recognition service."""
        return self._recognition_service


class CompreFaceTrain:
    """Train CompreFace to recognize faces."""

    def __init__(self, vis: Viseron, config: dict[str, Any]) -> None:
        self._config = config
        self._vis = vis

        if COMPONENT not in self._vis.data:
            raise RuntimeError(
                "CompreFace face recognition not initialized. "
                "Make sure the component is set up correctly."
            )

        self._compreface_service = self._vis.data[COMPONENT][CONFIG_FACE_RECOGNITION]
        self._face_collection = (
            self._compreface_service.recognition_service.get_face_collection()
        )

        self.train()

    def train(self) -> None:
        """Train CompreFace to recognize faces."""
        train_dir = self._config[CONFIG_FACE_RECOGNITION][CONFIG_FACE_RECOGNITION_PATH]
        try:
            faces_dirs = os.listdir(train_dir)
        except FileNotFoundError:
            LOGGER.error(
                f"{train_dir} does not exist. "
                "Make sure its created properly. "
                "See the documentation for the proper folder structure"
            )
            return

        for face_dir in faces_dirs:
            if face_dir == "unknown":
                continue

            LOGGER.debug(f"Training face {face_dir}")

            # Loop through each training image for the current person
            try:
                img_paths = get_image_files_in_folder(os.path.join(train_dir, face_dir))
            except NotADirectoryError as error:
                LOGGER.error(
                    f"{train_dir} can only contain directories. "
                    "Please remove any other files"
                )
                LOGGER.error(error)
                return

            if not img_paths:
                LOGGER.warning(
                    f"No images were found for face {face_dir} "
                    f"in folder {os.path.join(train_dir, face_dir)}. Please provide "
                    f"some images of this person."
                )
                continue

            self._face_collection.delete_all(face_dir)
            for img_path in img_paths:
                face_image = cv2.imencode(".jpg", cv2.imread(img_path))[1].tobytes()
                result = self._face_collection.add(
                    image_path=face_image, subject=face_dir
                )
                LOGGER.debug(f"CompreFace response: {result}")
                if "message" in result:
                    LOGGER.warning(
                        f"Image {img_path} not suitable for training: {result}"
                    )
