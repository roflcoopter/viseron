"""Runtime tests for motion_detector base and scanner classes."""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from viseron.domains.motion_detector import (
    AbstractMotionDetector,
    AbstractMotionDetectorScanner,
)
from viseron.domains.motion_detector.config import (
    MotionDetectorCameraConfig,
    MotionDetectorConfig,
    MotionDetectorScannerConfig,
)
from viseron.domains.motion_detector.const import (
    CONFIG_AREA,
    CONFIG_CAMERAS,
    CONFIG_FPS,
    CONFIG_HEIGHT,
    CONFIG_MASK,
    CONFIG_MAX_RECORDER_KEEPALIVE,
    CONFIG_RECORDER_KEEPALIVE,
    CONFIG_TRIGGER_EVENT_RECORDING,
    CONFIG_TRIGGER_RECORDER,
    CONFIG_WIDTH,
)
from viseron.domains.motion_detector.contours import Contours
from viseron.helpers.config_model import LegacyConfigAccessWarning
from viseron.helpers.config_validation import validate_config

from tests.common import MockCamera, MockComponent

if TYPE_CHECKING:
    from tests.conftest import MockViseron

CAMERA_IDENTIFIER = "test_camera"
COMPONENT = "test_motion_detector"
MASK_POLYGON = [
    {"coordinates": [{"x": 0, "y": 0}, {"x": 50, "y": 0}, {"x": 50, "y": 50}]},
]


class ConcreteBase(AbstractMotionDetector):
    """Concrete AbstractMotionDetector for testing."""


class ConcreteScanner(AbstractMotionDetectorScanner):
    """Concrete AbstractMotionDetectorScanner for testing."""

    def preprocess(self, frame: np.ndarray) -> np.ndarray:
        """Return frame unchanged."""
        return frame

    def return_motion(self, frame: np.ndarray) -> Contours:
        """Return empty contours."""
        return Contours([], self._resolution)


@pytest.fixture(name="_setup_camera")
def fixture_setup_camera(vis: MockViseron) -> MockCamera:
    """Register a camera and test component."""
    MockComponent(vis, COMPONENT)
    return MockCamera(vis, identifier=CAMERA_IDENTIFIER, resolution=(100, 100))


def _dict_scanner_config(**overrides: Any) -> dict[str, Any]:
    camera_cfg: dict[str, Any] = {
        CONFIG_TRIGGER_EVENT_RECORDING: False,
        CONFIG_RECORDER_KEEPALIVE: True,
        CONFIG_MAX_RECORDER_KEEPALIVE: 30,
        CONFIG_FPS: 1,
        CONFIG_AREA: 0.08,
        CONFIG_WIDTH: 300,
        CONFIG_HEIGHT: 300,
        CONFIG_MASK: [],
    }
    camera_cfg.update(overrides)
    return {CONFIG_CAMERAS: {CAMERA_IDENTIFIER: camera_cfg}}


@pytest.mark.usefixtures("_setup_camera")
def test_scanner_runtime_with_pydantic_config_and_mask(vis: MockViseron) -> None:
    """Scanner accepts Pydantic config, converts masks, and emits no warnings."""
    config = validate_config(
        MotionDetectorScannerConfig,
        {
            CONFIG_CAMERAS: {
                CAMERA_IDENTIFIER: {
                    CONFIG_TRIGGER_EVENT_RECORDING: True,
                    CONFIG_RECORDER_KEEPALIVE: False,
                    CONFIG_MAX_RECORDER_KEEPALIVE: 45,
                    CONFIG_FPS: 2.5,
                    CONFIG_AREA: 0.15,
                    CONFIG_WIDTH: 320,
                    CONFIG_HEIGHT: 240,
                    CONFIG_MASK: MASK_POLYGON,
                }
            }
        },
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", LegacyConfigAccessWarning)
        warnings.simplefilter("always", DeprecationWarning)
        scanner = ConcreteScanner(vis, COMPONENT, config, CAMERA_IDENTIFIER)
        try:
            assert scanner.fps == 2.5
            assert scanner.area == 0.15
            assert scanner._resolution == (320, 240)
            assert scanner.trigger_event_recording is True
            assert scanner.recorder_keepalive is False
            assert scanner.max_recorder_keepalive == 45
            assert scanner.mask is not None
            assert len(scanner.mask) == 1
            assert np.array_equal(
                scanner.mask[0], np.array([[0, 0], [50, 0], [50, 50]])
            )
            assert scanner._mask_image is not None
        finally:
            scanner.unload()

    assert not [
        w
        for w in caught
        if issubclass(w.category, (LegacyConfigAccessWarning, DeprecationWarning))
    ]


@pytest.mark.usefixtures("_setup_camera")
def test_scanner_runtime_with_dict_config_and_mask(vis: MockViseron) -> None:
    """Scanner preserves existing dictionary-based behavior including masks."""
    config = _dict_scanner_config(
        fps=3,
        area=0.12,
        width=200,
        height=150,
        mask=MASK_POLYGON,
        trigger_event_recording=True,
    )
    scanner = ConcreteScanner(vis, COMPONENT, config, CAMERA_IDENTIFIER)
    try:
        assert scanner.fps == 3
        assert scanner.area == 0.12
        assert scanner._resolution == (200, 150)
        assert scanner.trigger_event_recording is True
        assert scanner.mask is not None
        assert len(scanner.mask) == 1
    finally:
        scanner.unload()


@pytest.mark.usefixtures("_setup_camera")
@pytest.mark.parametrize(
    ("camera_cfg", "expected"),
    [
        pytest.param({CONFIG_TRIGGER_EVENT_RECORDING: True}, True, id="new_true"),
        pytest.param({CONFIG_TRIGGER_EVENT_RECORDING: False}, False, id="new_false"),
        pytest.param(
            {CONFIG_TRIGGER_EVENT_RECORDING: False, CONFIG_TRIGGER_RECORDER: True},
            True,
            id="deprecated_true_overrides",
        ),
        pytest.param(
            {CONFIG_TRIGGER_EVENT_RECORDING: True, CONFIG_TRIGGER_RECORDER: False},
            False,
            id="deprecated_false_overrides",
        ),
    ],
)
def test_trigger_recorder_pydantic_and_dict_parity(
    vis: MockViseron,
    camera_cfg: dict[str, Any],
    expected: bool,
) -> None:
    """Deprecated trigger_recorder behaves identically for Pydantic and dict configs."""
    pydantic_cfg = validate_config(
        MotionDetectorConfig, {CONFIG_CAMERAS: {CAMERA_IDENTIFIER: camera_cfg}}
    )
    dict_cfg = {
        CONFIG_CAMERAS: {
            CAMERA_IDENTIFIER: {
                CONFIG_TRIGGER_EVENT_RECORDING: False,
                CONFIG_RECORDER_KEEPALIVE: True,
                CONFIG_MAX_RECORDER_KEEPALIVE: 30,
                **camera_cfg,
            }
        }
    }

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", LegacyConfigAccessWarning)
        warnings.simplefilter("always", DeprecationWarning)
        pydantic_detector = ConcreteBase(
            vis, COMPONENT, pydantic_cfg, CAMERA_IDENTIFIER
        )
        dict_detector = ConcreteBase(vis, COMPONENT, dict_cfg, CAMERA_IDENTIFIER)
        assert pydantic_detector.trigger_event_recording is expected
        assert dict_detector.trigger_event_recording is expected

    assert not [
        w
        for w in caught
        if issubclass(w.category, (LegacyConfigAccessWarning, DeprecationWarning))
    ]


@pytest.mark.usefixtures("_setup_camera")
def test_trigger_recorder_explicit_null_runtime_parity(vis: MockViseron) -> None:
    """Unvalidated explicit-null trigger_recorder matches dict behavior."""
    camera_model = MotionDetectorCameraConfig.model_construct(
        _fields_set={CONFIG_TRIGGER_RECORDER, CONFIG_TRIGGER_EVENT_RECORDING},
        trigger_recorder=None,
        trigger_event_recording=True,
    )
    pydantic_cfg = MotionDetectorConfig.model_construct(
        cameras={CAMERA_IDENTIFIER: camera_model}
    )
    dict_cfg = {
        CONFIG_CAMERAS: {
            CAMERA_IDENTIFIER: {
                CONFIG_TRIGGER_EVENT_RECORDING: True,
                CONFIG_TRIGGER_RECORDER: None,
                CONFIG_RECORDER_KEEPALIVE: True,
                CONFIG_MAX_RECORDER_KEEPALIVE: 30,
            }
        }
    }

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", LegacyConfigAccessWarning)
        warnings.simplefilter("always", DeprecationWarning)
        pydantic_detector = ConcreteBase(
            vis, COMPONENT, pydantic_cfg, CAMERA_IDENTIFIER
        )
        dict_detector = ConcreteBase(vis, COMPONENT, dict_cfg, CAMERA_IDENTIFIER)
        assert pydantic_detector.trigger_event_recording is None
        assert dict_detector.trigger_event_recording is None

    assert not [
        w
        for w in caught
        if issubclass(w.category, (LegacyConfigAccessWarning, DeprecationWarning))
    ]
