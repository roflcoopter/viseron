"""Tests for recorder."""

from __future__ import annotations

import builtins
import datetime
import errno
import os
import shutil
import time
from typing import TYPE_CHECKING, Any, Literal
from unittest.mock import ANY, MagicMock, Mock, call, patch

import cv2
import numpy as np
import pytest
from sqlalchemy import insert

from viseron.components.storage.models import Files, Recordings, TriggerTypes
from viseron.domains.camera.const import (
    CONFIG_CREATE_EVENT_CLIP,
    CONFIG_RECORDER,
    CONFIG_SAVE_TO_DISK,
    CONFIG_THUMBNAIL,
)
from viseron.domains.camera.recorder import (
    AbstractRecorder,
    RecorderBase,
    Recording,
    delete_recordings,
    get_recordings,
)

from tests.common import (
    MockCamera,
    failing_copy,
    failing_open,
    replace_across_devices,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from types import ModuleType

    from sqlalchemy.orm import Session

    from viseron import Viseron
    from viseron.domains.camera import AbstractCamera

DISK_FULL_ERROR = OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture(scope="function")
def get_db_session_recordings(get_db_session: Callable[[], Session]):
    """Fixture to test recordings with timezone edge cases."""
    with get_db_session() as session:
        # Create recordings across midnight UTC to test timezone handling
        session.execute(
            insert(Recordings).values(
                camera_identifier="test1",
                start_time=datetime.datetime(
                    2023, 3, 1, 23, 30, tzinfo=datetime.timezone.utc
                ),  # 23:30 UTC March 1
                adjusted_start_time=datetime.datetime(
                    2023, 3, 1, 23, 30, tzinfo=datetime.timezone.utc
                ),
                end_time=datetime.datetime(
                    2023, 3, 2, 0, 30, tzinfo=datetime.timezone.utc
                ),  # 00:30 UTC March 2
                thumbnail_path="test",
            )
        )
        # Mid-day recording
        session.execute(
            insert(Recordings).values(
                camera_identifier="test1",
                start_time=datetime.datetime(
                    2023, 3, 2, 12, 0, tzinfo=datetime.timezone.utc
                ),  # 12:00 UTC March 2
                adjusted_start_time=datetime.datetime(
                    2023, 3, 2, 12, 0, tzinfo=datetime.timezone.utc
                ),
                end_time=datetime.datetime(
                    2023, 3, 2, 13, 0, tzinfo=datetime.timezone.utc
                ),  # 13:00 UTC March 2
                thumbnail_path="test",
            )
        )
        # Recording near day boundary
        session.execute(
            insert(Recordings).values(
                camera_identifier="test1",
                start_time=datetime.datetime(
                    2023, 3, 2, 22, 45, tzinfo=datetime.timezone.utc
                ),  # 22:45 UTC March 2
                adjusted_start_time=datetime.datetime(
                    2023, 3, 2, 22, 45, tzinfo=datetime.timezone.utc
                ),
                end_time=datetime.datetime(
                    2023, 3, 2, 23, 45, tzinfo=datetime.timezone.utc
                ),  # 23:45 UTC March 2
                thumbnail_path="test",
            )
        )
        session.commit()
    yield get_db_session


def test_get_recordings_utc(get_db_session_recordings: Callable[[], Session]) -> None:
    """Test get_recordings in UTC."""
    recordings = get_recordings(
        get_db_session_recordings, "test1", utc_offset=datetime.timedelta(hours=0)
    )
    assert len(recordings) == 2  # March 1 and 2
    assert "2023-03-01" in recordings
    assert "2023-03-02" in recordings
    assert len(recordings["2023-03-02"]) == 2  # Two recordings on March 2 UTC


def test_get_recordings_positive_offset(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test get_recordings in UTC+5:30 (India)."""
    recordings = get_recordings(
        get_db_session_recordings,
        "test1",
        utc_offset=datetime.timedelta(hours=5, minutes=30),
    )
    # The 23:30 UTC March 1 recording should appear as 05:00 March 2 local time
    assert "2023-03-02" in recordings
    assert len(recordings["2023-03-02"]) == 2
    assert "2023-03-03" in recordings
    assert len(recordings["2023-03-03"]) == 1


def test_get_recordings_negative_offset(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test get_recordings in UTC-5 (Eastern)."""
    recordings = get_recordings(
        get_db_session_recordings, "test1", utc_offset=datetime.timedelta(hours=-5)
    )
    # The 23:30 UTC March 1 recording should appear as 18:30 March 1 local time
    assert "2023-03-01" in recordings
    assert len(recordings["2023-03-01"]) == 1


def test_get_recordings_date_specific_timezone(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test get_recordings with specific date in different timezone."""
    # Test in UTC+1
    recordings = get_recordings(
        get_db_session_recordings,
        "test1",
        utc_offset=datetime.timedelta(hours=1),
        date="2023-03-02",
    )
    # Should include recordings from 00:00 to 23:59 local time on March 2
    assert len(recordings) == 1
    assert "2023-03-02" in recordings

    # The 22:45 UTC recording should be 23:45 local time and still included
    recording_times = [rec["start_time"] for rec in recordings["2023-03-02"].values()]
    assert (
        datetime.datetime(2023, 3, 2, 22, 45, tzinfo=datetime.timezone.utc)
        in recording_times
    )


def test_get_recordings_latest_with_timezone(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test get_recordings latest flag with timezone consideration."""
    # Test in UTC-7 (PDT)
    recordings = get_recordings(
        get_db_session_recordings,
        "test1",
        utc_offset=datetime.timedelta(hours=-7),
        latest=True,
    )
    assert len(recordings) == 1
    # Latest recording (22:45 UTC) should appear as 15:45 local time
    latest_date = list(recordings.keys())[0]
    latest_recording = list(recordings[latest_date].values())[0]
    assert latest_recording["start_time"] == datetime.datetime(
        2023, 3, 2, 22, 45, tzinfo=datetime.timezone.utc
    )


def test_get_recordings_latest_daily_with_timezone(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test get_recordings latest daily flag with timezone consideration."""
    # Test in UTC+9 (Japan)
    recordings = get_recordings(
        get_db_session_recordings,
        "test1",
        utc_offset=datetime.timedelta(hours=9),
        latest=True,
        daily=True,
    )
    # Should get the latest recording for each day in the local timezone
    assert len(recordings) >= 1
    for _date, date_recordings in recordings.items():
        assert len(date_recordings) == 1  # Only one (latest) recording per day


def test_delete_recordings_with_timezone(
    get_db_session_recordings: Callable[[], Session],
) -> None:
    """Test delete_recordings with timezone consideration."""
    # Test deleting recordings for a specific date in UTC+1
    recordings = delete_recordings(
        get_db_session_recordings,
        "test1",
        date="2023-03-02",
        utc_offset=datetime.timedelta(hours=1),
    )
    # Should delete all recordings that fall within March 2 in UTC+1
    assert len(recordings) >= 1
    for recording in recordings:
        # Convert UTC time to local time and verify it falls within the specified date
        local_time = recording.start_time + datetime.timedelta(hours=1)
        assert local_time.date() == datetime.date(2023, 3, 2)


class Recorder(RecorderBase):
    """Recorder class."""

    @property
    def lookback(self) -> Literal[5]:
        """Return lookback."""
        return 5


class TestRecorderBase:
    """Test the RecorderBase class."""

    @patch("viseron.domains.camera.recorder.delete_recordings")
    def test_delete_recording(
        self,
        mock_delete_recording: Mock,
        vis: Viseron,
    ):
        """Test delete_recording."""
        mock_delete_recording.return_value = []
        recorder_base = Recorder(vis, MagicMock(), MockCamera())
        result = recorder_base.delete_recording(
            datetime.timedelta(seconds=time.localtime().tm_gmtoff)
        )
        assert result is False

        mock_delete_recording.return_value = [
            MagicMock(spec=Recordings),
            MagicMock(spec=Recordings),
        ]
        result = recorder_base.delete_recording(
            datetime.timedelta(seconds=time.localtime().tm_gmtoff)
        )
        assert result is True


#
# Test cases that work with segments
#
# Note: In production, _concatenate_fragments sleeps before querying to allow
#       segments still being written to complete. In tests, we mock the sleep
#       and insert all segments upfront. The query matches segments purely by
#       time range, so insertion timing does not affect the results.
#


@pytest.mark.parametrize(
    "segments, expected",
    [
        ((-4), 1),
        ((-6, -3), 2),
        ((-20), 0),
    ],
)
class ConcreteTestRecorder(AbstractRecorder):
    """Test recorder class that implements abstract methods."""

    def __init__(self, vis: Viseron, config, camera: AbstractCamera) -> None:
        super().__init__(vis, "test", config, camera)

    def _start(self, recording, shared_frame, objects_in_fov) -> None:
        pass

    def _stop(self, recording) -> None:
        pass

    @property
    def lookback(self) -> Literal[5]:
        """Return lookback."""
        return 5


@pytest.fixture(name="add_recording_to_session")
def fixture_add_recording_to_session(
    get_db_session: Callable[[], Session],
) -> Callable[
    [int, datetime.datetime, datetime.datetime, datetime.datetime, str, str], None
]:
    """Fixture to add a recording to the session."""

    def _add_recording(
        recording_id: int,
        start_time: datetime.datetime,
        adjusted_start_time: datetime.datetime,
        end_time: datetime.datetime,
        camera_identifier: str,
        thumbnail_path: str,
    ) -> None:
        """Add a recording to the session."""
        with get_db_session() as session:
            session.execute(
                insert(Recordings).values(
                    id=recording_id,
                    camera_identifier=camera_identifier,
                    start_time=start_time,
                    adjusted_start_time=adjusted_start_time,
                    end_time=end_time,
                    thumbnail_path=thumbnail_path,
                )
            )
            session.commit()

    return _add_recording


@pytest.fixture(name="add_segment_to_session")
def fixture_add_segment_to_session(
    get_db_session: Callable[[], Session],
) -> Callable[[datetime.datetime, float], None]:
    """Fixture to add a segment to the session with an incrementing variable."""

    counter = {"value": 0}

    def _add_segment(segment_start: datetime.datetime, duration: float) -> None:
        """Add a segment to the session, incrementing counter."""
        counter["value"] += 1
        segment_number = counter["value"]

        with get_db_session() as session:
            session.execute(
                insert(Files).values(
                    path=f"/tmp/fragment{segment_number}.mp4",
                    tier_id=1,
                    tier_path="/tmp/tier1",
                    camera_identifier="test1",
                    category="recorder",
                    subcategory="segments",
                    duration=duration,
                    directory="/tmp",
                    filename=f"fragment{segment_number}.mp4",
                    size=1024,
                    orig_ctime=segment_start,
                )
            )
            session.commit()

    return _add_segment


@pytest.fixture(name="recorder")
def fixture_patched_recorder(vis: Viseron):
    """Fixture to create a test recorder with mocked vis.add_entity."""
    with patch.object(vis, "add_entity") as mock_add_entity:
        config = MagicMock()
        nested_dict = {"filename_pattern": "%H-%M-%S"}
        config.__getitem__.return_value.__getitem__.side_effect = nested_dict.get
        recorder = ConcreteTestRecorder(vis, config, MockCamera())
        # pylint: disable=protected-access
        recorder._logger = MagicMock()
        assert mock_add_entity.call_count == 2

        yield recorder


@pytest.fixture(name="recording_params")
def fixture_recording_params():
    """Fixture to provide common recording parameters."""
    return {
        "record_id": 1,
        "start_time": datetime.datetime(
            2023, 3, 2, 12, 0, tzinfo=datetime.timezone.utc
        ),
        "adjusted_start_time": datetime.datetime(
            2023, 3, 2, 12, 0, tzinfo=datetime.timezone.utc
        ),
        "end_time": datetime.datetime(2023, 3, 2, 12, 0, tzinfo=datetime.timezone.utc)
        + datetime.timedelta(seconds=6.0),
        "camera_identifier": "test1",
        "thumbnail_path": "/tmp/thumbnail.jpg",
        "date": "2023-03-02",
    }


@pytest.fixture(name="create_recording")
def fixture_create_recording(recording_params):
    """Fixture to create a Recording object from params."""

    def _create_recording(**overrides) -> Recording:
        params = {**recording_params, **overrides}
        return Recording(
            id=params["record_id"],
            start_time=params["start_time"],
            start_timestamp=params["start_time"].timestamp(),
            end_time=params["end_time"],
            end_timestamp=params["end_time"].timestamp(),
            date=params.get("date", params["start_time"].strftime("%Y-%m-%d")),
            thumbnail=None,
            thumbnail_path=params["thumbnail_path"],
            clip_path=None,
            objects=[],
            trigger_type=TriggerTypes.MANUAL,
        )

    return _create_recording


@pytest.fixture(name="add_db_recording")
def fixture_add_db_recording(add_recording_to_session, recording_params):
    """Fixture to add a recording to the DB."""

    def _add_db_recording(**overrides):
        params = {**recording_params, **overrides}
        add_recording_to_session(
            params["record_id"],
            params["start_time"],
            params["adjusted_start_time"],
            params["end_time"],
            params["camera_identifier"],
            params["thumbnail_path"],
        )

    return _add_db_recording


class TestAbstractRecorder:
    """Test the AbstractRecorder class."""

    def test_no_active_recording(self, recorder: ConcreteTestRecorder):
        """Test no active recording."""
        recording = None

        recorder.stop(recording)

        # pylint: disable=protected-access
        recorder._logger.error.assert_called_with(  # type: ignore [attr-defined]
            "No active recording to stop"
        )
        assert recorder.active_recording is None

    @pytest.mark.parametrize(
        ("shutting_down", "expected_daemon_flags", "expected_warnings"),
        [
            pytest.param(False, [True], [], id="running"),
            pytest.param(
                True,
                [],
                [call("Skipping event clip creation since Viseron is shutting down")],
                id="shutting_down",
            ),
        ],
    )
    def test_stop_event_clip_thread(
        self,
        vis: Viseron,
        recorder: ConcreteTestRecorder,
        create_recording: Callable[..., Recording],
        shutting_down: bool,
        expected_daemon_flags: list[bool],
        expected_warnings: list[Any],
    ) -> None:
        """Event clip creation never blocks interpreter exit.

        The concatenation thread must be a daemon, and it is not started during
        shutdown since the fragmenter is stopping and the clip cannot be finished.
        """
        recorder._config = {CONFIG_RECORDER: {CONFIG_CREATE_EVENT_CLIP: True}}
        with (
            patch.object(recorder._storage, "get_session"),
            patch.object(vis, "shutdown_event") as shutdown_event,
            patch(
                "viseron.domains.camera.recorder.RestartableThread"
            ) as restartable_thread,
        ):
            shutdown_event.is_set.return_value = shutting_down
            recorder.stop(create_recording())

        assert [
            thread_call.kwargs["daemon"]
            for thread_call in restartable_thread.call_args_list
        ] == expected_daemon_flags
        assert recorder._logger.warning.call_args_list == expected_warnings
        assert recorder.is_recording is False

    @pytest.mark.parametrize(  # start of segments relative to start of recording
        "segment_offsets, expected",
        [
            ([-2], 1),
            ([-7, 3], 2),
            ([-16, 7], None),
        ],
        ids=[
            "recording bounded by single segment",
            "one segment ends and another starts while recording",
            "segments outside of recording",
        ],
    )
    def test_segment_cases(
        self,
        get_db_session: Callable[[], Session],
        recorder: ConcreteTestRecorder,
        add_db_recording,
        create_recording,
        add_segment_to_session: Callable[[datetime.datetime, float], None],
        segment_offsets,
        expected,
    ):
        """Handle different cases where segments are being concatenated."""
        add_db_recording()
        recording = create_recording()

        segment_duration = 10.0

        for offset in segment_offsets:
            segment_start = recording.start_time + datetime.timedelta(seconds=offset)
            add_segment_to_session(segment_start, segment_duration)

        with (
            patch.object(recorder._storage, "get_session") as mock_get_session,
            patch("viseron.domains.camera.recorder.move_file_atomic"),
            patch("viseron.domains.camera.recorder.sleep"),
        ):
            mock_get_session.return_value = get_db_session()

            result = recorder._concatenate_fragments(recording)

            assert result == expected
            assert result == expected

    @pytest.mark.parametrize(
        ("module", "function", "side_effect"),
        [
            pytest.param(os, "makedirs", DISK_FULL_ERROR, id="folder"),
            pytest.param(shutil, "copyfile", failing_copy(DISK_FULL_ERROR), id="clip"),
        ],
    )
    def test_event_clip_that_does_not_fit_is_dropped(
        self,
        module: ModuleType,
        function: str,
        side_effect: OSError | Callable[..., None],
        tmp_path: Path,
        get_db_session: Callable[[], Session],
        recorder: ConcreteTestRecorder,
        add_db_recording: Callable[..., None],
        create_recording: Callable[..., Recording],
        add_segment_to_session: Callable[[datetime.datetime, float], None],
    ) -> None:
        """The clip must not pile up in the temp folder, which is often in memory."""
        add_db_recording()
        recording = create_recording()
        add_segment_to_session(recording.start_time, 5.0)
        event_clip = tmp_path / "temp" / "clip.mp4"
        event_clip.parent.mkdir()
        event_clip.write_bytes(b"event clip")
        event_clips_folder = tmp_path / "event_clips"
        recorder._camera.fragmenter = MagicMock()
        recorder._camera.fragmenter.concatenate_fragments.return_value = str(event_clip)
        recorder._camera.event_clips_folder = str(event_clips_folder)

        with (
            patch.object(recorder._storage, "get_session", get_db_session),
            patch("viseron.domains.camera.recorder.sleep"),
            patch.object(os, "rename", side_effect=replace_across_devices()),
            patch.object(os, "replace", side_effect=replace_across_devices()),
            patch.object(module, function, side_effect=side_effect),
        ):
            result = recorder._concatenate_fragments(recording)

        assert result is None
        assert recording.clip_path is None
        assert not [path for path in tmp_path.rglob("*") if path.is_file()]
        recorder._logger.error.assert_called_once()  # type: ignore[attr-defined]
        report = recorder._storage.disk_monitor.report_write_error
        report.assert_called_once_with(ANY, DISK_FULL_ERROR)
        assert report.call_args.args[0].startswith(str(event_clips_folder))

    def test_thumbnail_is_saved(
        self, tmp_path: Path, recorder: ConcreteTestRecorder
    ) -> None:
        """The thumbnail is saved by recording, and as the latest one if configured."""
        recorder._config = {
            CONFIG_RECORDER: {CONFIG_THUMBNAIL: {CONFIG_SAVE_TO_DISK: True}}
        }
        recorder._camera.thumbnails_folder = str(tmp_path)

        _, path = recorder.create_thumbnail(1, np.zeros((10, 20, 3), np.uint8), [])

        assert path == str(tmp_path / "1.jpg")
        assert cv2.imread(path).shape == (10, 20, 3)
        assert sorted(os.listdir(tmp_path)) == ["1.jpg", "latest_thumbnail.jpg"]

    def test_thumbnail_failure_does_not_stop_the_recording(
        self, tmp_path: Path, recorder: ConcreteTestRecorder
    ) -> None:
        """Segments might still fit when the thumbnail does not."""
        recorder._config = {
            CONFIG_RECORDER: {CONFIG_THUMBNAIL: {CONFIG_SAVE_TO_DISK: False}}
        }
        recorder._camera.thumbnails_folder = str(tmp_path)

        with patch.object(builtins, "open", side_effect=failing_open(DISK_FULL_ERROR)):
            _, path = recorder.create_thumbnail(1, np.zeros((10, 20, 3), np.uint8), [])

        assert path == str(tmp_path / "1.jpg")
        assert not list(tmp_path.iterdir())
        recorder._logger.error.assert_called_once()  # type: ignore[attr-defined]
        recorder._storage.disk_monitor.report_write_error.assert_called_once_with(
            path, DISK_FULL_ERROR
        )
