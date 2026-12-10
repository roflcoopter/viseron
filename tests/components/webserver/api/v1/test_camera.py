"""Tests for CameraAPIHandler manual recording endpoint."""

from __future__ import annotations

import datetime
import json
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, PropertyMock, patch

import httpx
import pytest

from viseron.components.nvr.nvr import OperationState
from viseron.components.storage.models import TriggerTypes
from viseron.components.webserver.api.v1.camera import CameraAPIHandler
from viseron.components.webserver.auth import Role, User

from tests.common import MockCamera
from tests.components.ffmpeg.common import camera_config
from tests.components.webserver.common import TestAppBaseAuth

if TYPE_CHECKING:
    from collections.abc import Callable

    from viseron.domains.camera.recorder import ManualRecording


async def _fast_sleep(*_: object, **__: object) -> None:
    """Async no-op used to bypass real sleeping in wait loops."""


def _ticking_time(start: int = 0) -> Callable[[], float]:
    """Return a time.time replacement that increments on each call."""
    current = start

    def _time() -> float:
        nonlocal current
        current += 1
        return float(current)

    return _time


class TestCameraAPIHandlerManualRecording(TestAppBaseAuth):
    """Test manual recording start/stop flows."""

    def _build_camera_and_nvr(
        self,
        *,
        is_recording: bool,
        connected: bool = True,
        is_on: bool = True,
    ) -> tuple[MockCamera, MagicMock]:
        camera = MockCamera(identifier="test")
        camera.is_recording = is_recording
        camera.connected = connected
        camera.is_on = is_on
        camera.recorder.active_recording = (
            MagicMock(trigger_type=TriggerTypes.MANUAL) if is_recording else None
        )

        nvr = MagicMock()
        nvr.camera = camera
        return camera, nvr

    def test_manual_recording_start_success(self):
        """Start manual recording succeeds when NVR flips recording state."""
        camera, nvr = self._build_camera_and_nvr(is_recording=False)

        def start_manual_recording(_: ManualRecording) -> None:
            nvr.camera.is_recording = True
            nvr.camera.recorder.active_recording = MagicMock(
                trigger_type=TriggerTypes.MANUAL
            )

        nvr.start_manual_recording = MagicMock(side_effect=start_manual_recording)

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start", "duration": 5}),
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        assert nvr.start_manual_recording.call_count == 1
        assert nvr.camera.is_recording is True
        assert nvr.camera.recorder.active_recording.trigger_type == TriggerTypes.MANUAL

    def test_manual_recording_start_timeout(self):
        """Start manual recording returns 500 when recording never becomes active."""
        camera, nvr = self._build_camera_and_nvr(is_recording=False)
        nvr.start_manual_recording = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start"}),
            )

        assert response.code == 500
        assert json.loads(response.body) == {
            "error": "Failed to start manual recording",
            "status": 500,
        }
        assert nvr.start_manual_recording.call_count == 1
        assert nvr.camera.is_recording is False

    def test_manual_recording_stop_success(self):
        """Stop manual recording succeeds when NVR clears recording state."""
        camera, nvr = self._build_camera_and_nvr(is_recording=True)

        def stop_manual_recording() -> None:
            nvr.camera.is_recording = False
            nvr.camera.recorder.active_recording = None

        nvr.stop_manual_recording = MagicMock(side_effect=stop_manual_recording)

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "stop"}),
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        assert nvr.stop_manual_recording.call_count == 1
        assert nvr.camera.is_recording is False
        assert nvr.camera.recorder.active_recording is None

    def test_manual_recording_stop_timeout(self):
        """Stop manual recording returns 500 when recording never stops."""
        camera, nvr = self._build_camera_and_nvr(is_recording=True)
        nvr.stop_manual_recording = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "stop"}),
            )

        assert response.code == 500
        assert json.loads(response.body) == {
            "error": "Failed to stop manual recording",
            "status": 500,
        }
        assert nvr.stop_manual_recording.call_count == 1
        assert nvr.camera.is_recording is True

    def test_manual_recording_camera_not_found(self):
        """Returns 404 when camera is missing."""
        with patch(
            (
                "viseron.components.webserver.request_handler.ViseronRequestHandler."
                "_get_camera"
            ),
            return_value=None,
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start"}),
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "Camera test not found",
            "status": 404,
        }

    def test_manual_recording_camera_off(self):
        """Returns 400 when a connected camera is powered off."""
        camera, nvr = self._build_camera_and_nvr(
            is_recording=False, connected=True, is_on=False
        )
        nvr.start_manual_recording = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start"}),
            )

        assert response.code == 400
        assert json.loads(response.body) == {
            "error": "Camera is off or disconnected",
            "status": 400,
        }
        assert nvr.start_manual_recording.call_count == 0
        assert nvr.camera.is_recording is False

    def test_manual_recording_camera_disconnected(self):
        """Returns 400 when a powered-on camera is disconnected."""
        camera, nvr = self._build_camera_and_nvr(
            is_recording=False, connected=False, is_on=True
        )
        nvr.start_manual_recording = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start"}),
            )

        assert response.code == 400
        assert json.loads(response.body) == {
            "error": "Camera is off or disconnected",
            "status": 400,
        }
        assert nvr.start_manual_recording.call_count == 0
        assert nvr.camera.is_recording is False

    def test_manual_recording_nvr_not_found(self):
        """Returns 404 when NVR domain is missing."""
        camera = MockCamera(identifier="test")

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=None),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start"}),
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "NVR for camera test not found",
            "status": 404,
        }

    def test_manual_recording_start_when_idle(self):
        """Idle NVR accepts manual start once recording becomes active."""
        camera, nvr = self._build_camera_and_nvr(
            is_recording=False, connected=True, is_on=True
        )
        nvr.operation_state = OperationState.IDLE

        def start_manual_recording(_: ManualRecording) -> None:
            nvr.camera.is_recording = True
            nvr.camera.recorder.active_recording = MagicMock(
                trigger_type=TriggerTypes.MANUAL
            )

        nvr.start_manual_recording = MagicMock(side_effect=start_manual_recording)

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start", "duration": 5}),
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        assert nvr.start_manual_recording.call_count == 1
        assert nvr.start_manual_recording.call_args.args[0].duration == 5
        assert nvr.camera.is_recording is True
        assert nvr.camera.recorder.active_recording.trigger_type == TriggerTypes.MANUAL

    def test_manual_recording_start_timeout_when_idle(self):
        """Idle NVR start times out when recording never becomes active."""
        camera, nvr = self._build_camera_and_nvr(
            is_recording=False, connected=True, is_on=True
        )
        nvr.operation_state = OperationState.IDLE
        nvr.start_manual_recording = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=nvr),
            patch(
                "viseron.components.webserver.api.v1.camera.asyncio.sleep",
                new=_fast_sleep,
            ),
            patch(
                "viseron.components.webserver.api.v1.camera.time.time",
                new=_ticking_time(),
            ),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/manual_recording",
                method="POST",
                body=json.dumps({"action": "start", "duration": 5}),
            )

        assert response.code == 500
        assert json.loads(response.body) == {
            "error": "Failed to start manual recording",
            "status": 500,
        }
        assert nvr.start_manual_recording.call_count == 1
        assert nvr.start_manual_recording.call_args.args[0].duration == 5
        assert nvr.camera.is_recording is False

    def test_manual_recording_invalid_body(self):
        """Invalid action schema returns 400 without hitting handler logic."""
        response = self.fetch_with_auth(
            "/api/v1/camera/test/manual_recording",
            method="POST",
            body=json.dumps({"action": "invalid"}),
        )

        assert response.code == 400
        body = json.loads(response.body)
        assert body["status"] == 400
        assert "Invalid body" in body["error"]

    def test_start_camera_success(self):
        """Start camera triggers start_camera when off."""
        camera = MockCamera(identifier="test")
        camera.is_on = False

        def start_camera() -> None:
            camera.is_on = True

        camera.start_camera = MagicMock(side_effect=start_camera)

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=MagicMock()),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/start",
                method="POST",
                body="",
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        assert camera.start_camera.call_count == 1
        assert camera.is_on is True

    def test_start_camera_already_on(self):
        """Start camera is a no-op when already on."""
        camera = MockCamera(identifier="test")
        camera.is_on = True
        camera.start_camera = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=MagicMock()),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/start",
                method="POST",
                body="",
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        camera.start_camera.assert_not_called()

    def test_start_camera_not_found(self):
        """Start camera returns 404 when camera missing."""
        with patch(
            (
                "viseron.components.webserver.request_handler."
                "ViseronRequestHandler._get_camera"
            ),
            return_value=None,
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/start",
                method="POST",
                body="",
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "Camera test not found",
            "status": 404,
        }

    def test_start_camera_nvr_not_found(self):
        """Start camera returns 404 when NVR missing."""
        camera = MockCamera(identifier="test")
        camera.is_on = False

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=None),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/start",
                method="POST",
                body="",
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "NVR for camera test not found",
            "status": 404,
        }

    def test_stop_camera_success(self):
        """Stop camera triggers stop_camera when on."""
        camera = MockCamera(identifier="test")
        camera.is_on = True

        def stop_camera() -> None:
            camera.is_on = False

        camera.stop_camera = MagicMock(side_effect=stop_camera)

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=MagicMock()),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/stop",
                method="POST",
                body="",
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        assert camera.stop_camera.call_count == 1
        assert camera.is_on is False

    def test_stop_camera_already_off(self):
        """Stop camera is a no-op when already off."""
        camera = MockCamera(identifier="test")
        camera.is_on = False
        camera.stop_camera = MagicMock()

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=MagicMock()),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/stop",
                method="POST",
                body="",
            )

        assert response.code == 200
        assert json.loads(response.body) == {"success": True}
        camera.stop_camera.assert_not_called()

    def test_stop_camera_not_found(self):
        """Stop camera returns 404 when camera missing."""
        with patch(
            (
                "viseron.components.webserver.request_handler.ViseronRequestHandler."
                "_get_camera"
            ),
            return_value=None,
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/stop",
                method="POST",
                body="",
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "Camera test not found",
            "status": 404,
        }

    def test_stop_camera_nvr_not_found(self):
        """Stop camera returns 404 when NVR missing."""
        camera = MockCamera(identifier="test")
        camera.is_on = True

        with (
            patch(
                (
                    "viseron.components.webserver.request_handler."
                    "ViseronRequestHandler._get_camera"
                ),
                return_value=camera,
            ),
            patch.object(self.vis, "get_registered_domain", return_value=None),
        ):
            response = self.fetch_with_auth(
                "/api/v1/camera/test/stop",
                method="POST",
                body="",
            )

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "NVR for camera test not found",
            "status": 404,
        }


GET_CAMERA = (
    "viseron.components.webserver.request_handler.ViseronRequestHandler._get_camera"
)


NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class TestCameraAPIHandlerNotifications(TestAppBaseAuth):
    """Test pausing and resuming camera notifications."""

    def setUp(self) -> None:
        """Freeze the clock at NOW."""
        super().setUp()
        patcher = patch("viseron.helpers.notifications.utcnow", return_value=NOW)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, body: dict, camera: MockCamera | None):
        with patch(GET_CAMERA, return_value=camera):
            return self.fetch_with_auth(
                "/api/v1/camera/test/notifications",
                method="POST",
                body=json.dumps(body),
            )

    def test_pause_with_duration(self):
        """A duration pauses notifications for that many seconds."""
        camera = MockCamera(identifier="test")

        response = self._post({"action": "pause", "duration": 900}, camera)

        assert response.code == 200
        camera.pause_notifications.assert_called_once_with(
            NOW + datetime.timedelta(seconds=900)
        )

    def test_pause_until(self):
        """An until datetime pauses notifications until then."""
        camera = MockCamera(identifier="test")

        response = self._post(
            {"action": "pause", "until": "2026-01-01T16:00:00+02:00"}, camera
        )

        assert response.code == 200
        camera.pause_notifications.assert_called_once_with(
            NOW + datetime.timedelta(hours=2)
        )

    def test_pause_until_resumed(self):
        """No duration pauses notifications until resumed."""
        camera = MockCamera(identifier="test")

        response = self._post({"action": "pause"}, camera)

        assert response.code == 200
        camera.pause_notifications.assert_called_once_with(None)

    def test_resume(self):
        """Resume clears the pause."""
        camera = MockCamera(identifier="test")

        response = self._post({"action": "resume"}, camera)

        assert response.code == 200
        camera.resume_notifications.assert_called_once_with()
        camera.pause_notifications.assert_not_called()

    def test_invalid_body(self):
        """Invalid bodies are rejected."""
        for body in (
            {"action": "pause", "duration": 0},
            {"action": "mute"},
            {"action": "resume", "duration": 60},
            {"action": "pause", "duration": 60, "until": "2026-01-01T13:00:00Z"},
            {"action": "pause", "until": "2026-01-01T11:00:00Z"},
            {"action": "pause", "until": "2026-01-01T13:00:00"},
            {"action": "pause", "until": "tomorrow"},
        ):
            camera = MockCamera(identifier="test")

            response = self._post(body, camera)

            assert response.code == 400, body
            camera.pause_notifications.assert_not_called()
            camera.resume_notifications.assert_not_called()

    def test_camera_not_found(self):
        """Returns 404 when camera is missing."""
        response = self._post({"action": "pause"}, None)

        assert response.code == 404
        assert json.loads(response.body) == {
            "error": "Camera test not found",
            "status": 404,
        }

    def test_non_admin_forbidden(self):
        """Only admins can pause notifications."""
        for role in (Role.READ, Role.WRITE):
            camera = MockCamera(identifier="test")
            with (
                patch(
                    "viseron.components.webserver.request_handler.ViseronRequestHandler.current_user",  # pylint: disable=line-too-long
                    new_callable=PropertyMock,
                    return_value=User(
                        name="Test",
                        username="test",
                        password="test",
                        role=role,
                    ),
                ),
                patch(
                    "viseron.components.webserver.request_handler.ViseronRequestHandler.validate_access_token",  # pylint: disable=line-too-long
                    return_value=True,
                ),
            ):
                response = self._post({"action": "pause"}, camera)

            assert response.code == 403, role
            camera.pause_notifications.assert_not_called()


STILL_IMAGE = {"url": "http://camera/still.jpg", "username": "user", "password": "pass"}


def _auth(still_image: object) -> httpx.Auth | None:
    """Return the auth used to fetch the still image of a camera."""
    camera = MagicMock(still_image=still_image)
    return CameraAPIHandler._get_auth(MagicMock(), camera)


@pytest.mark.parametrize(
    "still_image",
    [
        pytest.param(
            camera_config(
                still_image={**STILL_IMAGE, "authentication": "basic"}
            ).still_image,
            id="model",
        ),
        # The GStreamer camera passes a dict, where the password is a string
        pytest.param({**STILL_IMAGE, "authentication": "basic"}, id="dict"),
    ],
)
def test_still_image_basic_auth(still_image: object) -> None:
    """The password that is sent is the real one, not the masked secret."""
    auth = _auth(still_image)

    assert auth is not None
    request = next(auth.auth_flow(httpx.Request("GET", STILL_IMAGE["url"])))
    assert request.headers["Authorization"] == "Basic dXNlcjpwYXNz"


def test_still_image_digest_auth() -> None:
    """Digest auth gets the real password."""
    config = camera_config(still_image={**STILL_IMAGE, "authentication": "digest"})

    auth = _auth(config.still_image)

    assert isinstance(auth, httpx.DigestAuth)
    assert auth._password == b"pass"


@pytest.mark.parametrize(
    "keys",
    [
        pytest.param({}, id="nothing_set"),
        pytest.param(STILL_IMAGE, id="no_authentication"),
        pytest.param({"authentication": "basic"}, id="no_credentials"),
    ],
)
def test_still_image_without_auth(keys: dict[str, str]) -> None:
    """No auth is sent unless both credentials and authentication are set."""
    assert _auth(camera_config(still_image=keys).still_image) is None
