"""Teflon component."""

from __future__ import annotations

import logging
import threading
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from viseron.domains import RequireDomain, setup_domain
from viseron.domains.object_detector import (
    BASE_CONFIG_SCHEMA as OBJECT_DETECTOR_BASE_CONFIG_SCHEMA,
)
from viseron.domains.object_detector.const import CONFIG_CAMERAS
from viseron.domains.object_detector.detected_object import DetectedObject
from viseron.exceptions import ViseronError
from viseron.helpers import pop_if_full
from viseron.helpers.subprocess_worker import SubProcessWorker
from viseron.watchdog.subprocess_watchdog import RestartablePopen

from .const import (
    COMPONENT,
    CONFIG_LABEL_PATH,
    CONFIG_MODEL_PATH,
    CONFIG_OBJECT_DETECTOR,
    DEFAULT_LABEL_PATH,
    DEFAULT_MODEL_PATH,
    DESC_COMPONENT,
    DESC_LABEL_PATH,
    DESC_MODEL_PATH,
    DESC_OBJECT_DETECTOR,
    INIT_TIMEOUT,
)

if TYPE_CHECKING:
    import numpy as np

    from viseron import Viseron

LOGGER = logging.getLogger(__name__)

OBJECT_DETECTOR_SCHEMA = OBJECT_DETECTOR_BASE_CONFIG_SCHEMA.extend(
    {
        vol.Optional(
            CONFIG_MODEL_PATH,
            default=DEFAULT_MODEL_PATH,
            description=DESC_MODEL_PATH,
        ): str,
        vol.Optional(
            CONFIG_LABEL_PATH,
            default=DEFAULT_LABEL_PATH,
            description=DESC_LABEL_PATH,
        ): str,
    }
)

CONFIG_SCHEMA = vol.Schema(
    {
        vol.Required(COMPONENT, description=DESC_COMPONENT): vol.Schema(
            {
                vol.Required(
                    CONFIG_OBJECT_DETECTOR, description=DESC_OBJECT_DETECTOR
                ): OBJECT_DETECTOR_SCHEMA,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def setup(vis: Viseron, _config: dict[str, Any]) -> bool:
    """Set up the teflon component."""
    vis.data[COMPONENT] = {}
    return True


def setup_domains(vis: Viseron, config: dict[str, Any]) -> None:
    """Set up teflon domains."""
    config = config[COMPONENT]

    for camera_identifier in config[CONFIG_OBJECT_DETECTOR][CONFIG_CAMERAS]:
        setup_domain(
            vis,
            COMPONENT,
            CONFIG_OBJECT_DETECTOR,
            config,
            identifier=camera_identifier,
            require_domains=[
                RequireDomain(
                    domain="camera",
                    identifier=camera_identifier,
                )
            ],
        )


def unload(vis: Viseron) -> None:
    """Unload the teflon component."""
    vis.data.pop(COMPONENT, None)


def load_labels(label_path: str) -> list[str]:
    """Load labels from file."""
    with open(label_path, encoding="utf-8") as label_file:
        return [line.strip() for line in label_file]


class LoadTeflonError(ViseronError):
    """Error raised on all failures to load the model using Teflon."""


class TeflonDetector(SubProcessWorker):
    """Teflon object detector."""

    def __init__(self, vis: Viseron, config: dict[str, Any]) -> None:
        self._model_path = config[CONFIG_MODEL_PATH]
        self._labels = load_labels(config[CONFIG_LABEL_PATH])

        self._result_queues: dict[str, Queue] = {}
        self._initialized = threading.Event()
        self.model_width = 0
        self.model_height = 0

        super().__init__(vis, f"{COMPONENT}.{CONFIG_OBJECT_DETECTOR}")
        self._initialized.wait(INIT_TIMEOUT)
        if not self.model_width:
            LOGGER.error("Failed to load Teflon")
            self.stop()
            raise LoadTeflonError

    def spawn_subprocess(self) -> RestartablePopen:
        """Spawn subprocess."""
        return RestartablePopen(
            [
                "python3.9",
                "-u",
                "viseron/components/teflon/teflon_subprocess.py",
                "--manager-port",
                str(self._server_port),
                "--manager-authkey",
                self._authkey_store.authkey,
                "--model",
                self._model_path,
            ],
            name=self.subprocess_name,
            stdout=self._log_pipe,
            stderr=self._log_pipe,
        )

    def work_output(self, item: dict[str, Any]) -> None:
        """Handle output from the subprocess."""
        if "model_res" in item:
            if item["model_res"]:
                self.model_width, self.model_height = item["model_res"]
            self._initialized.set()
            return
        pop_if_full(self._result_queues[item["camera_identifier"]], item)

    def detect(
        self, frame: np.ndarray, camera_identifier: str, result_queue: Queue
    ) -> list[tuple[int, float, list[float]]] | None:
        """Run detection on frame and return the class, score and box of all objects."""
        self._result_queues[camera_identifier] = result_queue
        pop_if_full(
            self.input_queue,
            {"frame": frame, "camera_identifier": camera_identifier},
        )
        try:
            return result_queue.get(timeout=3)["result"]
        except Empty:
            return None

    def post_process(
        self,
        detections: list[tuple[int, float, list[float]]],
        camera_resolution: tuple[int, int],
        min_confidence: float,
    ) -> list[DetectedObject]:
        """Convert detections to detected objects."""
        return [
            DetectedObject.from_relative(
                self._labels[class_id],
                score,
                xmin,
                ymin,
                xmax,
                ymax,
                frame_res=camera_resolution,
            )
            for class_id, score, (ymin, xmin, ymax, xmax) in detections
            if score >= min_confidence
        ]
