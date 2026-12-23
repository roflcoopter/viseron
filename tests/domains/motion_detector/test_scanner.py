"""Tests for AbstractMotionDetectorScanner."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, call

import numpy as np
import pytest

from viseron.domains.motion_detector import AbstractMotionDetectorScanner
from viseron.domains.motion_detector.const import (
    CONFIG_AREA,
    CONFIG_CAMERAS,
)
from viseron.domains.motion_detector.contours import Contours

CAMERA_IDENTIFIER = "test_camera"
MOTION = 0.1
NO_MOTION = 0.01


class ConcreteScanner(AbstractMotionDetectorScanner):
    """Concrete scanner for testing."""

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Return the frame without modification."""
        return frame

    def return_motion(self, frame: np.ndarray) -> Contours:
        """Return empty contours."""
        return Contours([], (100, 100))


def create_scanner(consecutive_frames: int) -> ConcreteScanner:
    """Create a scanner without starting its background thread."""
    detector = ConcreteScanner.__new__(ConcreteScanner)

    detector._logger = Mock()
    detector._config = {
        CONFIG_CAMERAS: {
            CAMERA_IDENTIFIER: {
                CONFIG_AREA: 0.08,
            }
        }
    }
    detector._camera = SimpleNamespace(identifier=CAMERA_IDENTIFIER)
    detector._consecutive_frames = consecutive_frames
    detector._consecutive_motion_frames = 0
    detector._motion_detected_setter = Mock()

    return detector


@pytest.mark.parametrize(
    "consecutive_frames, areas, expected_states",
    [
        pytest.param(1, [MOTION], [True], id="single_frame_triggers_immediately"),
        pytest.param(
            3,
            [MOTION, MOTION, MOTION],
            [False, False, True],
            id="triggers_after_consecutive_frames",
        ),
        pytest.param(
            3,
            [MOTION, MOTION, NO_MOTION, MOTION, MOTION, MOTION],
            [False, False, False, False, False, True],
            id="no_motion_resets_counter",
        ),
        pytest.param(
            2,
            [MOTION, MOTION, MOTION, NO_MOTION],
            [False, True, True, False],
            id="sustained_motion_stays_on_until_no_motion",
        ),
    ],
)
def test_filter_motion(
    consecutive_frames: int, areas: list[float], expected_states: list[bool]
) -> None:
    """Motion should trigger only after the required consecutive frames."""
    scanner = create_scanner(consecutive_frames)
    shared_frame = object()
    contours = [SimpleNamespace(max_area=area) for area in areas]

    for contour in contours:
        scanner._filter_motion(shared_frame, contour)

    # Frame and contours are passed on every call, including frames below the
    # threshold, since draw_motion renders sub-threshold contours
    assert scanner._motion_detected_setter.call_args_list == [
        call(state, shared_frame, contour)
        for state, contour in zip(expected_states, contours)
    ]


def test_stopping_scan_resets_consecutive_frame_counter() -> None:
    """Stopping frame scans should reset the counter and clear motion."""
    scanner = create_scanner(3)
    scanner._consecutive_motion_frames = 2

    scanner.handle_stop_scan(SimpleNamespace(data=SimpleNamespace(scan=False)))

    assert scanner._consecutive_motion_frames == 0
    scanner._motion_detected_setter.assert_called_once_with(False, None, None)
