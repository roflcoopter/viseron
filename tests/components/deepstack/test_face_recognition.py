"""DeepStack face recognition tests."""

from unittest.mock import Mock, patch

import deepstack.core as ds
import numpy as np
import pytest

from viseron import Viseron
from viseron.components.deepstack import CONFIG_SCHEMA
from viseron.components.deepstack.const import (
    COMPONENT,
    CONFIG_FACE_RECOGNITION,
    CONFIG_HOST,
    CONFIG_MIN_CONFIDENCE,
    CONFIG_PORT,
)
from viseron.components.deepstack.face_recognition import (
    DeepstackFace,
    FaceRecognition,
    setup,
)
from viseron.domains.face_recognition.const import CONFIG_FACE_RECOGNITION_PATH

from tests.common import MockCamera, MockComponent
from tests.conftest import MockViseron

CAMERA_IDENTIFIER = "test_camera"


@pytest.fixture
def config(tmp_path):
    """Fixture to provide a test configuration."""
    faces_dir = tmp_path / "faces"
    faces_dir.mkdir()
    (faces_dir / "alice").mkdir()
    return CONFIG_SCHEMA(
        {
            COMPONENT: {
                CONFIG_HOST: "localhost",
                CONFIG_PORT: 8080,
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
        patch("viseron.components.deepstack.face_recognition.DeepstackFace"),
        patch("viseron.domains.post_processor.RestartableThread"),
    ):
        recognizer = FaceRecognition(vis, config[COMPONENT], CAMERA_IDENTIFIER)
    recognizer._ds = Mock()  # pylint: disable=protected-access
    return recognizer


@pytest.fixture
def post_processor_frame():
    """Fixture to provide a mocked PostProcessorFrame."""
    return Mock(
        frame=np.zeros((1080, 1920, 3), dtype=np.uint8),
        shared_frame=Mock(),
    )


@pytest.fixture
def detected_object():
    """Fixture to provide a mocked DetectedObject.

    Relative (0.5, 0.4, 0.6, 0.5) on a 1920x1080 frame resolves to the absolute
    crop (960, 432, 1152, 540).
    """
    return Mock(rel_x1=0.5, rel_y1=0.4, rel_x2=0.6, rel_y2=0.5)


def test_setup(vis: Viseron, config):
    """Test the setup function of the DeepStack face recognizer."""
    with patch("viseron.components.deepstack.face_recognition.FaceRecognition"):
        assert setup(vis, config, CAMERA_IDENTIFIER) is True


def test_face_recognition_returns_after_deepstack_error(
    face_recognition, post_processor_frame, detected_object
):
    """A DeepstackException must not crash the recognizer with an UnboundLocalError."""
    face_recognition._ds.recognize.side_effect = ds.DeepstackException(
        "connection refused"  # pylint: disable=protected-access
    )

    # Must log the error and return instead of raising UnboundLocalError
    face_recognition.face_recognition(post_processor_frame, detected_object)


@pytest.mark.parametrize(
    ("userid", "callback", "coordinates_arg"),
    [
        pytest.param("alice", "known_face_found", 1, id="known"),
        pytest.param("unknown", "unknown_face_found", 0, id="unknown"),
    ],
)
def test_face_coordinates_offset_by_crop_origin(
    face_recognition: FaceRecognition,
    post_processor_frame: Mock,
    detected_object: Mock,
    userid: str,
    callback: str,
    coordinates_arg: int,
) -> None:
    """The detected face box is crop-local, so both corners are offset by the origin.

    A prediction of (10, 10, 50, 50) inside the crop at (960, 432) must map to
    (970, 442, 1010, 482), not to (970, 442, 1202, 590).
    """
    face_recognition._ds.recognize.return_value = [  # pylint: disable=protected-access
        {
            "userid": userid,
            "confidence": 0.9,
            "x_min": 10,
            "y_min": 10,
            "x_max": 50,
            "y_max": 50,
        }
    ]
    face_found = Mock()
    setattr(face_recognition, callback, face_found)

    face_recognition.face_recognition(post_processor_frame, detected_object)

    face_found.assert_called_once()
    assert face_found.call_args[0][coordinates_arg] == (970, 442, 1010, 482)


@pytest.fixture
def mock_post():
    """Fixture to patch requests.post with a successful JSON response."""
    with patch("viseron.components.deepstack.face_recognition.requests.post") as post:
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"success": True}
        yield post


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        pytest.param(None, {"api_key": "k1"}, id="no_data"),
        pytest.param(
            {"userid": "alice"}, {"userid": "alice", "api_key": "k1"}, id="with_data"
        ),
    ],
)
def test_post_request_sends_api_key(
    mock_post: Mock, data: dict | None, expected: dict
) -> None:
    """Test that the api key is merged into the posted data."""
    DeepstackFace.post_request("http://deepstack", api_key="k1", data=data)
    assert mock_post.call_args.kwargs["data"] == expected


def test_post_request_does_not_share_state_between_calls(mock_post: Mock) -> None:
    """Test that data-less calls do not reuse a dict mutated by an earlier call."""
    DeepstackFace.post_request("http://deepstack", api_key="k1")
    first = mock_post.call_args.kwargs["data"]
    DeepstackFace.post_request("http://deepstack", api_key="k2")
    second = mock_post.call_args.kwargs["data"]
    assert first is not second
    assert first == {"api_key": "k1"}


def test_post_request_does_not_mutate_caller_data(mock_post: Mock) -> None:
    """Test that a caller-provided data dict is not modified."""
    data = {"userid": "alice"}
    DeepstackFace.post_request("http://deepstack", api_key="k1", data=data)
    assert data == {"userid": "alice"}
    assert mock_post.call_args.kwargs["data"] is not data
