"""Image classification module."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
import threading
from threading import Timer
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from viseron.domains.post_processor import BASE_CONFIG_SCHEMA, AbstractPostProcessor
from viseron.events import EventData
from viseron.helpers.schemas import FLOAT_MIN_ZERO
from viseron.viseron_types import SnapshotDomain

from .const import (
    CONFIG_EXPIRE_AFTER,
    DEFAULT_EXPIRE_AFTER,
    DESC_EXPIRE_AFTER,
    DOMAIN,
    EVENT_IMAGE_CLASSIFICATION_EXPIRED,
    EVENT_IMAGE_CLASSIFICATION_RESULT,
)
from .sensor import ImageClassificationSensor

if TYPE_CHECKING:
    from viseron import Viseron
    from viseron.domains.post_processor import PostProcessorFrame


BASE_CONFIG_SCHEMA = BASE_CONFIG_SCHEMA.extend(
    {
        vol.Optional(
            CONFIG_EXPIRE_AFTER,
            default=DEFAULT_EXPIRE_AFTER,
            description=DESC_EXPIRE_AFTER,
        ): FLOAT_MIN_ZERO,
    }
)


@dataclass
class ImageClassificationResult:
    """Object that holds information on image classification."""

    camera_identifier: str
    label: str
    confidence: float

    def as_dict(self) -> dict[str, Any]:
        """Convert to dict."""
        return {
            "camera_identifier": self.camera_identifier,
            "label": self.label,
            "confidence": round(float(self.confidence), 3),
        }


@dataclass
class EventImageClassification(EventData):
    """Hold information on image classification event."""

    camera_identifier: str
    result: list[ImageClassificationResult] | None


class AbstractImageClassification(AbstractPostProcessor):
    """Abstract image classification."""

    domain = DOMAIN
    snapshot_domain = SnapshotDomain.IMAGE_CLASSIFICATION

    def __init__(
        self, vis: Viseron, component: str, config: dict, camera_identifier: str
    ) -> None:
        super().__init__(vis, component, config, camera_identifier)
        self._expire_timer: Timer | None = None
        vis.add_entity(
            component,
            ImageClassificationSensor(vis, self._camera),
            DOMAIN,
            self._camera_identifier,
        )

    def __post_init__(self, *args, **kwargs) -> None:
        """Post init hook."""
        self._vis.register_domain(DOMAIN, self._camera_identifier, self)

    @abstractmethod
    def image_classification(
        self, post_processor_frame: PostProcessorFrame
    ) -> list[ImageClassificationResult]:
        """Perform image classification."""

    def process(self, post_processor_frame: PostProcessorFrame) -> None:
        """Process frame and run image classification."""
        if self._expire_timer:
            self._expire_timer.cancel()

        result = self.image_classification(post_processor_frame)

        if result and post_processor_frame.shared_frame:
            snapshot_path = self._save_snapshot(post_processor_frame.shared_frame)
            for classification in result:
                self._insert_result(DOMAIN, snapshot_path, classification.as_dict())

        self._vis.dispatch_event(
            EVENT_IMAGE_CLASSIFICATION_RESULT.format(
                camera_identifier=self._camera.identifier
            ),
            EventImageClassification(
                camera_identifier=self._camera.identifier,
                result=result,
            ),
        )
        if self._config[CONFIG_EXPIRE_AFTER] and result:
            self._expire_timer = Timer(
                self._config[CONFIG_EXPIRE_AFTER], self.expire_result, (result,)
            )
            self._expire_timer.start()

    def expire_result(self, result: ImageClassificationResult) -> None:
        """Expire result after a given number of seconds.

        The timer may fire after a new classification was already processed -
        cancel() cannot stop a callback that is already running - so only
        expire while the stored timer is still the calling one, like the
        face_recognition domain does.
        """
        if self._expire_timer is not threading.current_thread():
            self._logger.debug(
                "Not expiring image classification result, classified again"
            )
            return
        self._logger.debug(f"Expiring image classification result {result}")
        self._vis.dispatch_event(
            EVENT_IMAGE_CLASSIFICATION_EXPIRED.format(
                camera_identifier=self._camera.identifier, result=result
            ),
            EventImageClassification(
                camera_identifier=self._camera.identifier,
                result=None,
            ),
        )
