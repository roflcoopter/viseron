"""Tests for the camera domain."""

from __future__ import annotations

import datetime
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from apscheduler.jobstores.base import JobLookupError

from viseron.components.storage.models import TriggerTypes
from viseron.domain_registry import DomainEntry
from viseron.domains.camera import AbstractCamera, setup_failed
from viseron.domains.camera.const import DEFAULT_LOOKBACK, DEFAULT_OUTPUT_FPS
from viseron.domains.camera.entity.sensor import CameraNotificationsPausedSensor
from viseron.domains.camera.shared_frames import SharedFrame
from viseron.viseron_types import SnapshotDomain

if TYPE_CHECKING:
    from collections.abc import Callable

    import numpy.typing as npt

    from tests.conftest import MockViseron


RESOLUTION = (1920, 1080)
SNAPSHOTS_FOLDER = "/snapshots/face_recognition/test_camera"


def _calculate_output_fps(scan_fps: list[int]) -> int:
    """Run AbstractCamera.calculate_output_fps against a lightweight stub.

    Using a SimpleNamespace as ``self`` avoids the heavy camera ``__init__`` and
    the abstract ``output_fps`` property while still exercising the real logic.
    """
    stub = SimpleNamespace(output_fps=None)
    scanners = [SimpleNamespace(scan_fps=fps) for fps in scan_fps]
    AbstractCamera.calculate_output_fps(stub, scanners)  # type: ignore[arg-type]
    return stub.output_fps


class TestCalculateOutputFps:
    """Tests for AbstractCamera.calculate_output_fps."""

    def test_no_scanners_uses_default_output_fps(self):
        """No scanners -> output fps falls back to the default."""
        assert _calculate_output_fps([]) == DEFAULT_OUTPUT_FPS

    def test_single_scanner_uses_its_scan_fps(self):
        """Single scanner -> output fps equals its scan fps."""
        assert _calculate_output_fps([5]) == 5

    @pytest.mark.parametrize(
        ("scan_fps", "expected"),
        [
            ([1, 5, 3], 5),
            ([10, 2], 10),
            ([4, 4], 4),
        ],
    )
    def test_multiple_scanners_use_highest_scan_fps(
        self, scan_fps: list[int], expected: int
    ):
        """Multiple scanners -> output fps equals the highest scan fps."""
        assert _calculate_output_fps(scan_fps) == expected


@pytest.mark.parametrize(
    ("is_recording", "trigger_type", "expected"),
    [
        pytest.param(False, None, False, id="idle"),
        pytest.param(True, TriggerTypes.MANUAL, True, id="manual"),
        pytest.param(True, TriggerTypes.OBJECT, False, id="object_event"),
        pytest.param(True, TriggerTypes.MOTION, False, id="motion_event"),
    ],
)
def test_is_manual_recording(
    is_recording: bool, trigger_type: TriggerTypes | None, expected: bool
) -> None:
    """Only a manually triggered recording counts as a manual recording.

    The frontend reads the value from as_dict, so check it is exposed there too.
    """
    active_recording = (
        SimpleNamespace(trigger_type=trigger_type) if trigger_type else None
    )
    stub = MagicMock(
        is_recording=is_recording,
        recorder=SimpleNamespace(active_recording=active_recording),
    )
    assert AbstractCamera.is_manual_recording.fget(stub) is expected  # type: ignore[attr-defined]

    stub.is_manual_recording = expected
    assert AbstractCamera.as_dict(stub)["is_manual_recording"] is expected


@pytest.mark.parametrize(
    ("method", "expected_order"),
    [
        pytest.param(
            AbstractCamera.start_camera,
            ["fragmenter.start", "_start_camera"],
            id="start_camera",
        ),
        pytest.param(
            AbstractCamera.stop_camera,
            ["_stop_camera", "fragmenter.stop"],
            id="stop_camera",
        ),
    ],
)
def test_fragmenter_follows_camera_lifecycle(
    method: Callable[[AbstractCamera], None], expected_order: list[str]
) -> None:
    """The fragmenter runs only while the camera does, so no process is left behind.

    It starts before the stream so segments are picked up right away, and stops
    after the stream so no new segments are written without a fragmenter.
    """
    stub = MagicMock()

    method(stub)

    calls = [name for name, _, _ in stub.mock_calls if name in expected_order]
    assert calls == expected_order


def _build_snapshot_frame(
    frame: npt.NDArray[np.uint8], **kwargs
) -> npt.NDArray[np.uint8]:
    """Run AbstractCamera.build_snapshot_frame against a lightweight stub."""
    stub = SimpleNamespace(
        shared_frames=SimpleNamespace(
            get_decoded_frame_rgb=lambda _shared_frame: frame
        ),
        resolution=RESOLUTION,
    )
    return AbstractCamera.build_snapshot_frame(
        stub,  # type: ignore[arg-type]
        MagicMock(spec=SharedFrame),
        **kwargs,
    )


def _write_snapshot(frame: npt.NDArray[np.uint8], **kwargs) -> tuple[str, MagicMock]:
    """Run AbstractCamera.write_snapshot against a lightweight stub."""
    stub = SimpleNamespace(
        _get_folder=lambda _domain: SNAPSHOTS_FOLDER,
        _logger=MagicMock(),
    )
    with (
        patch("viseron.domains.camera.cv2.imwrite") as mock_imwrite,
        patch("viseron.domains.camera.create_directory"),
    ):
        path = AbstractCamera.write_snapshot(
            stub,  # type: ignore[arg-type]
            frame,
            SnapshotDomain.FACE_RECOGNITION,
            **kwargs,
        )
    return path, mock_imwrite


class TestBuildSnapshotFrame:
    """Tests for AbstractCamera.build_snapshot_frame."""

    def test_plain_frame_is_returned_unchanged(self) -> None:
        """No annotations -> the decoded frame is returned as-is."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        assert _build_snapshot_frame(frame) is frame

    def test_detected_object_is_drawn(self) -> None:
        """A detected object is drawn onto the frame."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        detected_object = MagicMock()

        with patch("viseron.domains.camera.draw_objects") as mock_draw_objects:
            result = _build_snapshot_frame(frame, detected_object=detected_object)

        mock_draw_objects.assert_called_once_with(frame, [detected_object])
        assert result is frame

    def test_bbox_is_annotated_with_absolute_coords(self) -> None:
        """A relative bbox is annotated using absolute coordinates."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        with patch("viseron.domains.camera.annotate_frame") as mock_annotate_frame:
            _build_snapshot_frame(frame, bbox=(0.1, 0.1, 0.2, 0.2), text="ABC123 90%")

        mock_annotate_frame.assert_called_once_with(
            frame, (192, 108, 384, 216), "ABC123 90%"
        )

    def test_zoom_crops_the_frame(self) -> None:
        """Zoom coordinates crop the frame down to the zoomed region."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

        result = _build_snapshot_frame(frame, zoom_coordinates=(0.1, 0.1, 0.2, 0.2))

        # zoom_boundingbox enforces a 300px minimum crop size
        assert result.shape == (300, 300, 3)


class TestWriteSnapshot:
    """Tests for AbstractCamera.write_snapshot."""

    @pytest.mark.parametrize(
        ("kwargs", "expected_path"),
        [
            pytest.param(
                {"filename": "snapshot.jpg"},
                f"{SNAPSHOTS_FOLDER}/snapshot.jpg",
                id="fixed_filename",
            ),
            pytest.param(
                {"subfolder": "alice", "filename": "snapshot.jpg"},
                f"{SNAPSHOTS_FOLDER}/alice/snapshot.jpg",
                id="subfolder",
            ),
            pytest.param(
                {"filename": "latest_snapshot.jpg"},
                f"{SNAPSHOTS_FOLDER}/latest_snapshot.jpg",
                id="latest_snapshot_stays_in_domain_root",
            ),
        ],
    )
    def test_path_is_built_from_folder_subfolder_and_filename(
        self, kwargs: dict[str, str], expected_path: str
    ) -> None:
        """The returned path combines the domain folder, subfolder and filename."""
        frame = np.zeros((10, 10, 3), dtype=np.uint8)

        path, mock_imwrite = _write_snapshot(frame, **kwargs)

        assert path == expected_path
        mock_imwrite.assert_called_once_with(path, frame, [1, 100])

    def test_filename_is_generated_when_not_given(self) -> None:
        """Without a filename a unique one is generated in the domain folder."""
        frame = np.zeros((10, 10, 3), dtype=np.uint8)

        first, _ = _write_snapshot(frame)
        second, _ = _write_snapshot(frame)

        assert first.startswith(f"{SNAPSHOTS_FOLDER}/")
        assert first.endswith(".jpg")
        assert first != second


@pytest.mark.parametrize(
    ("timelapse_folder", "expected"),
    [
        pytest.param("/timelapse/test_camera", True, id="enabled"),
        pytest.param(None, False, id="disabled"),
    ],
)
def test_as_dict_exposes_timelapse(
    timelapse_folder: str | None, expected: bool
) -> None:
    """The frontend uses the flag to decide whether to show the timelapse page."""
    camera = MagicMock()
    camera.resolution = RESOLUTION
    camera.mainstream_resolution = RESOLUTION
    camera.timelapse_folder = timelapse_folder

    assert AbstractCamera.as_dict(camera)["timelapse"] is expected


NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class _NotificationsStub:
    """Carries only the camera's notification pause logic."""

    notifications_paused = AbstractCamera.notifications_paused
    notifications_paused_until = AbstractCamera.notifications_paused_until
    pause_notifications = AbstractCamera.pause_notifications
    resume_notifications = AbstractCamera.resume_notifications
    _cancel_notifications_resume_job = (
        AbstractCamera._cancel_notifications_resume_job  # noqa: SLF001
    )

    def __init__(self) -> None:
        self._vis = MagicMock()
        self._logger = MagicMock()
        self._notifications_paused = False
        self._notifications_paused_until: datetime.datetime | None = None
        self._notifications_resume_job = None
        self._notifications_pause_lock = threading.Lock()
        self._notifications_paused_entity = MagicMock()


def _sensor_state(camera: _NotificationsStub) -> str:
    sensor = SimpleNamespace(_camera=camera)
    return CameraNotificationsPausedSensor.state.fget(sensor)


@pytest.fixture(name="utcnow")
def fixture_utcnow():
    """Freeze the camera domain's clock at NOW."""
    with patch("viseron.domains.camera.utcnow", return_value=NOW) as mock_utcnow:
        yield mock_utcnow


@pytest.mark.usefixtures("utcnow")
class TestNotificationsPause:
    """Tests for pausing camera notifications."""

    def test_not_paused_by_default(self) -> None:
        """A new camera sends notifications."""
        camera = _NotificationsStub()

        assert camera.notifications_paused is False
        assert camera.notifications_paused_until is None
        assert _sensor_state(camera) == "off"

    def test_pause_until_time(self) -> None:
        """A timed pause schedules its own resume."""
        camera = _NotificationsStub()

        camera.pause_notifications(NOW + datetime.timedelta(minutes=15))

        until = NOW + datetime.timedelta(minutes=15)
        assert camera.notifications_paused is True
        assert camera.notifications_paused_until == until
        assert _sensor_state(camera) == until.isoformat()
        camera._vis.background_scheduler.add_job.assert_called_once_with(
            camera.resume_notifications, "date", run_date=until
        )
        camera._notifications_paused_entity.set_state.assert_called_once()

    def test_pause_until_resumed(self) -> None:
        """A pause without an end lasts until resumed."""
        camera = _NotificationsStub()

        camera.pause_notifications()

        assert camera.notifications_paused is True
        assert camera.notifications_paused_until is None
        assert _sensor_state(camera) == "on"
        camera._vis.background_scheduler.add_job.assert_not_called()

    def test_resume(self) -> None:
        """Resuming clears the pause and cancels the resume job."""
        camera = _NotificationsStub()
        camera.pause_notifications(NOW + datetime.timedelta(minutes=15))
        job = camera._vis.background_scheduler.add_job.return_value

        camera.resume_notifications()

        assert camera.notifications_paused is False
        assert camera.notifications_paused_until is None
        job.remove.assert_called_once()
        assert camera._notifications_paused_entity.set_state.call_count == 2

    def test_repause_replaces_resume_job(self) -> None:
        """Pausing again cancels the earlier resume job."""
        camera = _NotificationsStub()
        first_job, second_job = MagicMock(), MagicMock()
        camera._vis.background_scheduler.add_job.side_effect = [
            first_job,
            second_job,
        ]

        camera.pause_notifications(NOW + datetime.timedelta(minutes=15))
        camera.pause_notifications(NOW + datetime.timedelta(hours=1))

        first_job.remove.assert_called_once()
        assert camera._notifications_resume_job is second_job
        assert camera.notifications_paused_until == NOW + datetime.timedelta(hours=1)

    def test_resume_after_job_ran(self) -> None:
        """A resume job that already ran is not an error."""
        camera = _NotificationsStub()
        camera.pause_notifications(NOW + datetime.timedelta(minutes=15))
        job = camera._vis.background_scheduler.add_job.return_value
        job.remove.side_effect = JobLookupError("gone")

        camera.resume_notifications()

        assert camera.notifications_paused is False

    def test_expired_pause_is_not_paused(self, utcnow: MagicMock) -> None:
        """A pause past its deadline no longer applies, even before the job runs."""
        camera = _NotificationsStub()
        camera.pause_notifications(NOW + datetime.timedelta(minutes=15))

        utcnow.return_value = NOW + datetime.timedelta(minutes=15)

        assert camera.notifications_paused is False
        assert camera.notifications_paused_until is None
        assert _sensor_state(camera) == "off"

    def test_concurrent_pause_cancels_earlier_resume_job(self) -> None:
        """An overlapping pause must not leave the earlier resume job alive.

        Two overlapping pause requests (e.g. the per-camera button and the
        pause-all button run on separate worker threads) interleave between
        cancelling the old job and assigning the new one, and the earlier
        scheduled resume survives uncancellable.
        """
        camera = _NotificationsStub()
        first_job, second_job = MagicMock(), MagicMock()
        first_add_entered = threading.Event()
        release_first_add = threading.Event()
        add_job_calls = 0

        def add_job_side_effect(*_args: Any, **_kwargs: Any) -> MagicMock:
            nonlocal add_job_calls
            add_job_calls += 1
            if add_job_calls == 1:
                first_add_entered.set()
                assert release_first_add.wait(timeout=10)
                return first_job
            return second_job

        camera._vis.background_scheduler.add_job.side_effect = add_job_side_effect

        pause_first = threading.Thread(
            target=camera.pause_notifications,
            args=(NOW + datetime.timedelta(minutes=15),),
        )
        pause_first.start()
        try:
            assert first_add_entered.wait(timeout=10)
            # Second pause runs while the first is inside add_job
            pause_second = threading.Thread(
                target=camera.pause_notifications,
                args=(NOW + datetime.timedelta(hours=1),),
            )
            pause_second.start()
        finally:
            release_first_add.set()
            pause_first.join(timeout=10)
            pause_second.join(timeout=10)
        assert not pause_first.is_alive()
        assert not pause_second.is_alive()

        first_job.remove.assert_called_once()
        assert camera._notifications_resume_job is second_job
        assert camera.notifications_paused_until == NOW + datetime.timedelta(hours=1)


@pytest.mark.parametrize(
    ("camera_config", "name", "lookback"),
    [
        pytest.param(
            {"name": "Front", "recorder": {"lookback": 10}}, "Front", 10, id="set"
        ),
        pytest.param({}, "test_camera", DEFAULT_LOOKBACK, id="nothing_set"),
        pytest.param(None, "test_camera", DEFAULT_LOOKBACK, id="blank_camera"),
        pytest.param("rtsp", "test_camera", DEFAULT_LOOKBACK, id="camera_not_a_map"),
        pytest.param({"name": None}, "test_camera", DEFAULT_LOOKBACK, id="blank_name"),
        pytest.param(
            {"recorder": None}, "test_camera", DEFAULT_LOOKBACK, id="blank_recorder"
        ),
        pytest.param(
            {"recorder": "off"},
            "test_camera",
            DEFAULT_LOOKBACK,
            id="recorder_not_a_map",
        ),
        pytest.param(
            {"recorder": {"lookback": None}},
            "test_camera",
            DEFAULT_LOOKBACK,
            id="blank_lookback",
        ),
        pytest.param(
            {"recorder": {"lookback": "soon"}},
            "test_camera",
            DEFAULT_LOOKBACK,
            id="lookback_not_a_number",
        ),
        pytest.param(
            {"recorder": {"lookback": -1}},
            "test_camera",
            DEFAULT_LOOKBACK,
            id="lookback_negative",
        ),
        pytest.param(
            {"recorder": {"schedule": "always"}},
            "test_camera",
            DEFAULT_LOOKBACK,
            id="schedule_not_a_map",
        ),
    ],
)
def test_failed_camera_with_a_config_that_is_not_valid(
    vis: MockViseron, camera_config: object, name: str, lookback: int
) -> None:
    """A failed camera gets the raw config, and must still expose its recordings."""
    entry = DomainEntry(
        component_name="ffmpeg",
        component_path="viseron.components.ffmpeg",
        domain="camera",
        identifier="test_camera",
        config={"test_camera": camera_config},
    )

    camera = setup_failed(vis, entry)

    assert camera.name == name
    assert camera.recorder.lookback == lookback
