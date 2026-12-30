"""Tests for the teflon component."""

from __future__ import annotations

from queue import Empty, Queue
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from viseron.components import teflon
from viseron.components.teflon import LoadTeflonError, TeflonDetector
from viseron.components.teflon.const import CONFIG_LABEL_PATH, CONFIG_MODEL_PATH
from viseron.helpers.subprocess_worker import SubProcessWorker


def _create_detector(model_res: tuple[int, int] | None) -> TeflonDetector:
    """Create a detector whose subprocess answers with model_res."""

    def init(self: TeflonDetector, *_args: Any) -> None:
        self.input_queue = Queue()
        self.work_output({"model_res": model_res})

    with (
        patch.object(SubProcessWorker, "__init__", init),
        patch.object(teflon, "load_labels", return_value=["person", "n/a", "cat"]),
    ):
        return TeflonDetector(
            MagicMock(),
            {CONFIG_MODEL_PATH: "/model.tflite", CONFIG_LABEL_PATH: "/labels.txt"},
        )


def test_model_resolution() -> None:
    """The model resolution is reported by the subprocess."""
    detector = _create_detector((320, 240))

    assert (detector.model_width, detector.model_height) == (320, 240)


def test_failure_to_load() -> None:
    """The subprocess is stopped if it fails to load the model."""
    with (
        patch.object(TeflonDetector, "stop") as stop,
        pytest.raises(LoadTeflonError),
    ):
        _create_detector(None)

    stop.assert_called_once()


@pytest.mark.parametrize(
    ("get_side_effect", "expected"),
    [
        pytest.param([{"result": "detections"}], "detections", id="result"),
        pytest.param(Empty, None, id="no_result"),
    ],
)
def test_detect_does_not_block_without_result(
    get_side_effect: list[dict[str, str]] | type[Empty],
    expected: str | None,
) -> None:
    """detect() gives up when the subprocess never answers."""
    detector = _create_detector((320, 320))
    result_queue = MagicMock()
    result_queue.get.side_effect = get_side_effect

    assert detector.detect(MagicMock(), "camera", result_queue) == expected
    result_queue.get.assert_called_once_with(timeout=3)


def test_post_process() -> None:
    """Boxes are converted and objects with low confidence are dropped."""
    detector = _create_detector((320, 320))

    objects = detector.post_process(
        [(2, 0.9, [0.1, 0.2, 0.3, 0.4]), (0, 0.4, [0.5, 0.6, 0.7, 0.8])],
        (1920, 1080),
        0.5,
    )

    assert len(objects) == 1
    assert objects[0].label == "cat"
    assert (
        objects[0].rel_x1,
        objects[0].rel_y1,
        objects[0].rel_x2,
        objects[0].rel_y2,
    ) == (0.2, 0.1, 0.4, 0.3)
