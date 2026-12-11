"""CodeProjectAI face recognition tests."""

from unittest.mock import Mock, patch

import numpy as np
import pytest

from viseron import Viseron
from viseron.components.codeprojectai import CONFIG_SCHEMA
from viseron.components.codeprojectai.const import (
    COMPONENT,
    CONFIG_FACE_RECOGNITION,
    CONFIG_HOST,
    CONFIG_MIN_CONFIDENCE,
    CONFIG_PORT,
    CONFIG_TIMEOUT,
)
from viseron.components.codeprojectai.face_recognition import (
    FaceRecognition,
    setup as cpai_setup,
)
from viseron.domains.face_recognition.const import CONFIG_FACE_RECOGNITION_PATH

from tests.common import MockCamera, MockComponent
from tests.conftest import MockViseron

CAMERA_IDENTIFIER = "test_camera"


@pytest.fixture(name="config")
def fixture_config(tmp_path):
    """Fixture to provide a test configuration."""
    faces_dir = tmp_path / "faces"
    faces_dir.mkdir()
    (faces_dir / "alice").mkdir()
    return CONFIG_SCHEMA(
        {
            COMPONENT: {
                CONFIG_HOST: "localhost",
                CONFIG_PORT: 32168,
                CONFIG_TIMEOUT: 30,
                CONFIG_FACE_RECOGNITION: {
                    CONFIG_FACE_RECOGNITION_PATH: str(faces_dir),
                    CONFIG_MIN_CONFIDENCE: 0.5,
                    "cameras": {CAMERA_IDENTIFIER: {}},
                },
            }
        }
    )


@pytest.fixture
def face_recognition(vis: MockViseron, config):
    """Fixture to provide a FaceRecognition instance with a mocked client."""
    _ = MockComponent(vis, COMPONENT)
    _ = MockCamera(vis, identifier=CAMERA_IDENTIFIER)
    with (
        patch("viseron.components.codeprojectai.face_recognition.CodeProjectAIFace"),
        patch("viseron.domains.post_processor.RestartableThread"),
    ):
        recognizer = FaceRecognition(vis, config[COMPONENT], CAMERA_IDENTIFIER)
    recognizer._cpai = Mock()  # pylint: disable=protected-access
    return recognizer


@pytest.fixture
def post_processor_frame():
    """Fixture to provide a mocked PostProcessorFrame."""
    return Mock(
        frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        shared_frame=Mock(),
    )


def test_setup(vis: Viseron, config):
    """Test the setup function of the CodeProject.AI face recognizer."""
    with patch("viseron.components.codeprojectai.face_recognition.FaceRecognition"):
        assert cpai_setup(vis, config, CAMERA_IDENTIFIER) is True


@pytest.mark.parametrize(
    ("rel_coords", "prediction", "expected"),
    [
        pytest.param(
            # Absolute crop (960, 432, 1152, 540), 192x108, padded 42px top/bottom
            (0.5, 0.4, 0.6, 0.5),
            (10, 52, 50, 92),
            (970, 442, 1010, 482),
            id="wide_crop",
        ),
        pytest.param(
            # Absolute crop (960, 216, 1152, 864), 192x648, padded 228px left/right
            (0.5, 0.2, 0.6, 0.8),
            (238, 10, 278, 50),
            (970, 226, 1010, 266),
            id="tall_crop",
        ),
    ],
)
@pytest.mark.parametrize(
    ("userid", "callback", "coordinates_arg"),
    [
        pytest.param("alice", "known_face_found", 1, id="known"),
        pytest.param("unknown", "unknown_face_found", 0, id="unknown"),
    ],
)
def test_face_coordinates_mapped_from_letterboxed_crop(
    face_recognition: FaceRecognition,
    post_processor_frame: Mock,
    rel_coords: tuple[float, float, float, float],
    prediction: tuple[int, int, int, int],
    expected: tuple[int, int, int, int],
    userid: str,
    callback: str,
    coordinates_arg: int,
) -> None:
    """Predictions are in the letterboxed crop, so padding and crop origin apply.

    Each prediction is the crop-local face (10, 10, 50, 50) shifted by the
    letterbox padding.
    """
    face_recognition._cpai.recognize.return_value = {  # pylint: disable=protected-access
        "success": True,
        "predictions": [
            {
                "userid": userid,
                "confidence": 0.9,
                "x_min": prediction[0],
                "y_min": prediction[1],
                "x_max": prediction[2],
                "y_max": prediction[3],
            }
        ],
    }
    face_found = Mock()
    setattr(face_recognition, callback, face_found)
    detected_object = Mock(
        rel_x1=rel_coords[0],
        rel_y1=rel_coords[1],
        rel_x2=rel_coords[2],
        rel_y2=rel_coords[3],
    )

    face_recognition.face_recognition(post_processor_frame, detected_object)

    face_found.assert_called_once()
    assert face_found.call_args[0][coordinates_arg] == expected
