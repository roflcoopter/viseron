"""Tests for AbstractMotionDetectorScanner."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from viseron.domains.motion_detector import AbstractMotionDetectorScanner
from viseron.domains.motion_detector.const import (
    CONFIG_AREA,
    CONFIG_CAMERAS,
)
from viseron.domains.motion_detector.contours import Contours


CAMERA_IDENTIFIER = "test_camera"


class ConcreteScanner(AbstractMotionDetectorScanner):
    """Concrete scanner for testing."""

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Return the frame without modification."""
        return frame

    def return_motion(self, frame: np.ndarray) -> Contours:
        """Return empty contours."""
        return Contours([], (100, 100))


@pytest.fixture
def scanner() -> ConcreteScanner:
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
    detector._consecutive_frames = 3
    detector._consecutive_motion_frames = 0
    detector._motion_detected_setter = Mock()

    return detector


def test_motion_requires_consecutive_frames(scanner: ConcreteScanner) -> None:
    """Motion should trigger only after the required consecutive frames."""
    shared_frame = object()
    contours = SimpleNamespace(max_area=0.1)

    scanner._filter_motion(shared_frame, contours)
    assert scanner._consecutive_motion_frames == 1
    scanner._motion_detected_setter.assert_called_with(False, None, None)

    scanner._filter_motion(shared_frame, contours)
    assert scanner._consecutive_motion_frames == 2
    scanner._motion_detected_setter.assert_called_with(False, None, None)

    scanner._filter_motion(shared_frame, contours)
    assert scanner._consecutive_motion_frames == 3
    scanner._motion_detected_setter.assert_called_with(True, shared_frame, contours)


def test_no_motion_resets_consecutive_frame_counter(
    scanner: ConcreteScanner,
) -> None:
    """A frame without motion should reset the consecutive frame counter."""
    shared_frame = object()
    motion_contours = SimpleNamespace(max_area=0.1)
    no_motion_contours = SimpleNamespace(max_area=0.01)

    scanner._filter_motion(shared_frame, motion_contours)
    scanner._filter_motion(shared_frame, motion_contours)

    assert scanner._consecutive_motion_frames == 2

    scanner._filter_motion(shared_frame, no_motion_contours)

    assert scanner._consecutive_motion_frames == 0
    scanner._motion_detected_setter.assert_called_with(False, None, None)

    scanner._filter_motion(shared_frame, motion_contours)
    scanner._filter_motion(shared_frame, motion_contours)

    assert scanner._consecutive_motion_frames == 2
    scanner._motion_detected_setter.assert_called_with(False, None, None)

    scanner._filter_motion(shared_frame, motion_contours)

    assert scanner._consecutive_motion_frames == 3
    scanner._motion_detected_setter.assert_called_with(
        True, shared_frame, motion_contours
    )


def test_stopping_scan_resets_consecutive_frame_counter(
    scanner: ConcreteScanner,
) -> None:
    """Stopping frame scans should reset the counter and clear motion."""
    scanner._consecutive_motion_frames = 2

    event_data = SimpleNamespace(data=SimpleNamespace(scan=False))

    scanner.handle_stop_scan(event_data)

    assert scanner._consecutive_motion_frames == 0
    scanner._motion_detected_setter.assert_called_once_with(False, None, None)
