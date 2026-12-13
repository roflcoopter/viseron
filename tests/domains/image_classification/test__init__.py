"""Tests for AbstractImageClassification."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar
from threading import Event, Timer as RealTimer
from unittest.mock import MagicMock, call, patch

import numpy as np
import numpy.typing as npt
import pytest

from viseron.components.storage.const import LATEST_SNAPSHOT_FILENAME
from viseron.domains.camera.shared_frames import SharedFrame
from viseron.domains.image_classification import (
    AbstractImageClassification,
    ImageClassificationResult,
)
from viseron.domains.image_classification.const import (
    CONFIG_EXPIRE_AFTER,
    EVENT_IMAGE_CLASSIFICATION_EXPIRED,
)
from viseron.domains.post_processor import PostProcessorFrame
from viseron.domains.post_processor.const import (
    CONFIG_CAMERAS,
    CONFIG_LABELS,
    CONFIG_MASK,
)
from viseron.viseron_types import SnapshotDomain

from tests.common import MockCamera, MockComponent

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.conftest import MockViseron


CAMERA_IDENTIFIER = "test_camera"
COMPONENT = "test_image_classification"
SNAPSHOT_PATH = "/snapshots/image_classification/test.jpg"
LATEST_SNAPSHOT_PATH = f"/snapshots/image_classification/{LATEST_SNAPSHOT_FILENAME}"


class ConcreteImageClassification(AbstractImageClassification):
    """Concrete implementation for testing AbstractImageClassification.

    Tests control the classification results via set_result().
    """

    def __init__(
        self,
        vis: MockViseron,
        config: dict[str, Any],
        camera_identifier: str,
    ) -> None:
        super().__init__(vis, COMPONENT, config, camera_identifier)
        self._result: list[ImageClassificationResult] = []

    def preprocess(self, frame: npt.NDArray[np.uint8]) -> npt.NDArray[np.uint8]:
        """Return the frame unchanged."""
        return frame

    def image_classification(
        self, _post_processor_frame: PostProcessorFrame
    ) -> list[ImageClassificationResult]:
        """Getter for the classification result."""
        return self._result

    def set_result(self, result: list[ImageClassificationResult]) -> None:
        """Configure what image_classification() returns on subsequent calls."""
        self._result = result


@pytest.fixture(autouse=True)
def patch_restartable_thread() -> Iterator[MagicMock]:
    """Patch RestartableThread so no live thread is spawned by the constructor."""
    with patch(
        "viseron.domains.post_processor.RestartableThread", autospec=True
    ) as mock_thread_cls:
        mock_thread_cls.return_value = MagicMock()
        yield mock_thread_cls


@pytest.fixture(name="mock_camera")
def fixture_mock_camera(vis: MockViseron) -> MockCamera:
    """Return a registered mock camera with mocked snapshots."""
    camera = MockCamera(vis, identifier=CAMERA_IDENTIFIER)
    # The unique snapshot is written first, the latest snapshot second
    camera.write_snapshot.side_effect = [SNAPSHOT_PATH, LATEST_SNAPSHOT_PATH]
    return camera


@pytest.fixture(name="post_processor")
def fixture_post_processor(
    vis: MockViseron,
    mock_camera: MockCamera,  # noqa: ARG001  # pylint: disable=unused-argument
) -> ConcreteImageClassification:
    """Return a post processor with a registered camera, which must exist first."""
    MockComponent(vis, COMPONENT)
    config = {
        CONFIG_CAMERAS: {CAMERA_IDENTIFIER: {CONFIG_MASK: [], CONFIG_LABELS: []}},
        CONFIG_EXPIRE_AFTER: 0,
    }
    return ConcreteImageClassification(vis, config, CAMERA_IDENTIFIER)


@pytest.fixture(name="mock_shared_frame")
def fixture_mock_shared_frame() -> SharedFrame:
    """Return a mock SharedFrame."""
    shared_frame = MagicMock(spec=SharedFrame)
    shared_frame.camera_identifier = CAMERA_IDENTIFIER
    return shared_frame


def _post_processor_frame(shared_frame: SharedFrame | None) -> PostProcessorFrame:
    """Return a PostProcessorFrame for the given shared frame."""
    return PostProcessorFrame(
        camera_identifier=CAMERA_IDENTIFIER,
        shared_frame=shared_frame,  # type: ignore[arg-type]
        frame=np.zeros((10, 10, 3), dtype=np.uint8),
        detected_objects=[],
        filtered_objects=[],
    )


class ControlledTimer(RealTimer):
    """Real timer with a short interval whose callback parks on a hold gate."""

    instances: ClassVar[list[ControlledTimer]] = []

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(0.05, *args[1:], **kwargs)
        self.daemon = True
        self.pre_gate = Event()
        self.hold = Event()
        self._wrapped_function = self.function
        self.function = self._gated_function
        self.instances.append(self)

    def _gated_function(self, *args, **kwargs):
        self.pre_gate.set()
        self.hold.wait(timeout=5)
        return self._wrapped_function(*args, **kwargs)

    def release(self) -> None:
        """Let the parked callback proceed to completion."""
        self.hold.set()
        self.join(timeout=5)


class TestAbstractImageClassification:
    """Test AbstractImageClassification."""

    def test_stale_expiry_does_not_expire_newer_result(
        self,
        post_processor: ConcreteImageClassification,
        mock_camera: MockCamera,  # noqa: ARG002  # pylint: disable=unused-argument
        mock_shared_frame: SharedFrame,
        vis: MockViseron,
    ) -> None:
        """A timer firing after a new classification must not expire the new result.

        Timer.cancel() cannot stop a callback that is already running, so the
        stale expiry must recognize it no longer belongs to the stored timer.
        """
        post_processor._config[CONFIG_EXPIRE_AFTER] = 60  # noqa: SLF001
        try:
            with (
                patch("viseron.domains.image_classification.Timer", ControlledTimer),
                patch.object(post_processor, "_insert_result"),
                patch.object(
                    post_processor, "_save_snapshot", return_value=SNAPSHOT_PATH
                ),
            ):
                first_result = [
                    ImageClassificationResult(CAMERA_IDENTIFIER, "package", 0.87)
                ]
                post_processor.set_result(first_result)
                post_processor.process(_post_processor_frame(mock_shared_frame))

                # The first expiry timer fires and parks inside the callback.
                first_timer = ControlledTimer.instances[0]
                assert first_timer.pre_gate.wait(timeout=5)

                # A new classification replaces the stored timer - but the
                # stale callback is already running.
                post_processor.set_result(
                    [ImageClassificationResult(CAMERA_IDENTIFIER, "person", 0.4)]
                )
                post_processor.process(_post_processor_frame(mock_shared_frame))

                # The stale callback must not expire the new result.
                first_timer.release()
                assert not [
                    c
                    for c in vis.dispatch_event.call_args_list
                    if c.args[0]
                    == EVENT_IMAGE_CLASSIFICATION_EXPIRED.format(
                        camera_identifier=CAMERA_IDENTIFIER, result=first_result
                    )
                ]

                # The second result's timer expires normally.
                second_timer = ControlledTimer.instances[1]
                assert second_timer.pre_gate.wait(timeout=5)
                second_timer.release()
                assert (
                    len(
                        [
                            c
                            for c in vis.dispatch_event.call_args_list
                            if c.args[0]
                            == EVENT_IMAGE_CLASSIFICATION_EXPIRED.format(
                                camera_identifier=CAMERA_IDENTIFIER,
                                result=post_processor._result,  # noqa: SLF001
                            )
                        ]
                    )
                    == 1
                )
        finally:
            ControlledTimer.instances.clear()

    def test_process_inserts_one_result_per_classification(
        self,
        post_processor: ConcreteImageClassification,
        mock_camera: MockCamera,
        mock_shared_frame: SharedFrame,
    ) -> None:
        """Test that each classification is stored as its own row."""
        post_processor.set_result(
            [
                ImageClassificationResult(CAMERA_IDENTIFIER, "package", 0.87),
                ImageClassificationResult(CAMERA_IDENTIFIER, "person", 0.412),
            ]
        )

        with patch.object(post_processor, "_insert_result") as mock_insert_result:
            post_processor.process(_post_processor_frame(mock_shared_frame))

        mock_camera.build_snapshot_frame.assert_called_once_with(
            mock_shared_frame,
            zoom_coordinates=None,
            detected_object=None,
            bbox=None,
            text=None,
        )
        frame = mock_camera.build_snapshot_frame.return_value
        assert mock_camera.write_snapshot.call_args_list == [
            call(frame, SnapshotDomain.IMAGE_CLASSIFICATION, subfolder=None),
            call(
                frame,
                SnapshotDomain.IMAGE_CLASSIFICATION,
                filename=LATEST_SNAPSHOT_FILENAME,
            ),
        ]
        assert mock_insert_result.call_count == 2
        assert [args for args, _ in mock_insert_result.call_args_list] == [
            (
                "image_classification",
                SNAPSHOT_PATH,
                {
                    "camera_identifier": CAMERA_IDENTIFIER,
                    "label": "package",
                    "confidence": 0.87,
                },
            ),
            (
                "image_classification",
                SNAPSHOT_PATH,
                {
                    "camera_identifier": CAMERA_IDENTIFIER,
                    "label": "person",
                    "confidence": 0.412,
                },
            ),
        ]

    @pytest.mark.parametrize(
        ("result", "shared_frame"),
        [
            pytest.param([], MagicMock(spec=SharedFrame), id="no_classifications"),
            pytest.param(
                [ImageClassificationResult(CAMERA_IDENTIFIER, "package", 0.87)],
                None,
                id="no_shared_frame",
            ),
        ],
    )
    def test_process_does_not_store_snapshot(
        self,
        post_processor: ConcreteImageClassification,
        mock_camera: MockCamera,
        result: list[ImageClassificationResult],
        shared_frame: SharedFrame | None,
    ) -> None:
        """Test that nothing is stored without a classification or a frame."""
        post_processor.set_result(result)

        with patch.object(post_processor, "_insert_result") as mock_insert_result:
            post_processor.process(_post_processor_frame(shared_frame))

        # build_snapshot_frame must not run either, otherwise the latest snapshot
        # would add per-frame work where none was done before
        mock_camera.build_snapshot_frame.assert_not_called()
        mock_camera.write_snapshot.assert_not_called()
        mock_insert_result.assert_not_called()
