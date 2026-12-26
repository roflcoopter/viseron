"""dlib face recognition tests."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import numpy as np
import pytest

from viseron.components.dlib import CONFIG_SCHEMA
from viseron.components.dlib.const import COMPONENT, CONFIG_FACE_RECOGNITION
from viseron.components.dlib.face_recognition import FaceRecognition
from viseron.domains.face_recognition.const import CONFIG_FACE_RECOGNITION_PATH
from viseron.domains.post_processor.const import CONFIG_CAMERAS

from tests.common import MockCamera, MockComponent

if TYPE_CHECKING:
    from pathlib import Path

    from tests.conftest import MockViseron

CAMERA_IDENTIFIER = "test_camera"


@pytest.fixture(name="face_recognition")
def fixture_face_recognition(vis: MockViseron, tmp_path: Path) -> FaceRecognition:
    """Return a face recognizer with a mocked classifier."""
    MockComponent(vis, COMPONENT)
    MockCamera(vis, identifier=CAMERA_IDENTIFIER)
    (tmp_path / "alice").mkdir()
    config = CONFIG_SCHEMA(
        {
            COMPONENT: {
                CONFIG_FACE_RECOGNITION: {
                    CONFIG_FACE_RECOGNITION_PATH: str(tmp_path),
                    CONFIG_CAMERAS: {CAMERA_IDENTIFIER: {}},
                },
            }
        }
    )
    with patch("viseron.domains.post_processor.RestartableThread"):
        return FaceRecognition(vis, config[COMPONENT], CAMERA_IDENTIFIER, Mock())


@pytest.mark.parametrize(
    ("face", "callback", "coordinates_arg"),
    [
        pytest.param("alice", "known_face_found", 1, id="known"),
        pytest.param("unknown", "unknown_face_found", 0, id="unknown"),
    ],
)
def test_face_coordinates_mapped_from_crop(
    face_recognition: FaceRecognition,
    face: str,
    callback: str,
    coordinates_arg: int,
) -> None:
    """Map both corners of the face box from the crop at (960, 432) to the frame."""
    detected_object = Mock(rel_x1=0.5, rel_y1=0.4, rel_x2=0.6, rel_y2=0.5)
    post_processor_frame = Mock(frame=np.zeros((1080, 1920, 3), dtype=np.uint8))

    with (
        patch(
            "viseron.components.dlib.face_recognition.predict",
            return_value=[(face, (10, 60, 50, 20))],
        ),
        patch.object(face_recognition, callback) as face_found,
    ):
        face_recognition.face_recognition(post_processor_frame, detected_object)

    face_found.assert_called_once()
    assert face_found.call_args.args[coordinates_arg] == (980, 442, 1020, 482)
