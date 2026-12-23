"""Tests for fragmenter."""

from __future__ import annotations

import datetime
import errno
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from unittest.mock import ANY, MagicMock, Mock, patch

import pytest
from apscheduler.jobstores.base import JobLookupError

from viseron.components.storage.const import CleanupJobNames
from viseron.domains.camera import fragmenter
from viseron.domains.camera.const import MP4BOX_PATH
from viseron.domains.camera.fragmenter import (
    Fragment,
    Fragmenter,
    FragmenterSubProcessWorker,
    generate_playlist,
    get_available_timespans,
    get_skipped_segment_count,
)
from viseron.domains.camera.fragmenter_process import (
    MP4_RETRY_TIMEOUT,
    FragmenterWork,
    _extract_extinf_number,
    _extract_program_date_time,
    fragmenter_logger_names,
)
from viseron.helpers import utcnow
from viseron.helpers.child_process_context import get_child_process_context

from tests.common import (
    failing_copy,
    pickle_for_child_process,
    replace_across_devices,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

PLAYLIST_CONTENT = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:6
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-PLAYLIST-TYPE:EVENT
#EXT-X-MAP:URI="init.mp4"
#EXTINF:6.001628,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:00.229+0000
1723111140.m4s
#EXTINF:4.010498,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:06.231+0000
1723111146.m4s
#EXTINF:5.957438,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:10.241+0000
1723111150.m4s
#EXTINF:5.021240,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:16.199+0000
1723111156.m4s
#EXTINF:4.983073,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:21.220+0000
1723111161.m4s
#EXTINF:4.986003,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:26.203+0000
1723111166.m4s
#EXTINF:4.987305,
#EXT-X-PROGRAM-DATE-TIME:2024-08-08T09:59:31.189+0000
1723111171.m4s"""


def test_generate_playlist() -> None:
    """Test generate_playlist."""
    now = utcnow()
    fragments = [
        Fragment("test1.mp4", "/test/test1.mp4", 5.1, now),
        Fragment("test2.mp4", "/test/test2.mp4", 4.123, now),
    ]
    program_date_time = now.isoformat(timespec="milliseconds")

    playlist = generate_playlist(fragments, "/test/init.mp4", end=True)
    assert (
        playlist
        == f"""#EXTM3U
#EXT-X-VERSION:6
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-TARGETDURATION:6
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MAP:URI="/test/init.mp4"
#EXT-X-PROGRAM-DATE-TIME:{program_date_time}
#EXTINF:5.1,
/test/test1.mp4
#EXT-X-PROGRAM-DATE-TIME:{program_date_time}
#EXTINF:4.123,
/test/test2.mp4
#EXT-X-ENDLIST"""
    )


PLAYLIST_BASE_TIME = datetime.datetime(2024, 1, 1)


def _playlist_segment(index: int, program_date_time: str) -> list[str]:
    return [
        f"#EXT-X-PROGRAM-DATE-TIME:2024-01-01T{program_date_time}+00:00",
        "#EXTINF:5.0,",
        f"/test/{index}.m4s",
    ]


@pytest.mark.parametrize(
    ("offsets", "can_skip_until", "max_skipped_segments", "end", "expected"),
    [
        pytest.param(
            [0, 5, 10],
            10,
            0,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:6",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=10",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(1, "00:00:00.000"),
                *_playlist_segment(2, "00:00:05.000"),
                *_playlist_segment(3, "00:00:10.000"),
            ],
            id="server_control_without_skip",
        ),
        pytest.param(
            [0, 5, 10],
            10,
            3,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:9",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=10",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                "#EXT-X-SKIP:SKIPPED-SEGMENTS=1",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(2, "00:00:05.000"),
                *_playlist_segment(3, "00:00:10.000"),
            ],
            id="delta_update",
        ),
        pytest.param(
            [0, 20, 25],
            10,
            3,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:9",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=10",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                "#EXT-X-SKIP:SKIPPED-SEGMENTS=1",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                "#EXT-X-DISCONTINUITY",
                *_playlist_segment(2, "00:00:20.000"),
                *_playlist_segment(3, "00:00:25.000"),
            ],
            id="delta_update_keeps_discontinuity_after_skipped_segment",
        ),
        pytest.param(
            [0, 20, 25, 30],
            10,
            3,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:9",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=10",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                "#EXT-X-SKIP:SKIPPED-SEGMENTS=2",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(3, "00:00:25.000"),
                *_playlist_segment(4, "00:00:30.000"),
            ],
            # Skipped segments remain part of the playlist, so the discontinuity
            # sequence is not advanced and the client restores the skipped
            # discontinuity from its previous playlist
            id="delta_update_skips_discontinuity_in_skipped_segments",
        ),
        pytest.param(
            [0, 5, 10, 15],
            5,
            1,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:9",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=5",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                "#EXT-X-SKIP:SKIPPED-SEGMENTS=1",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(2, "00:00:05.000"),
                *_playlist_segment(3, "00:00:10.000"),
                *_playlist_segment(4, "00:00:15.000"),
            ],
            id="delta_update_limited_by_max_skipped_segments",
        ),
        pytest.param(
            [0, 5, 10],
            30,
            3,
            False,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:6",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-SERVER-CONTROL:CAN-SKIP-UNTIL=30",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(1, "00:00:00.000"),
                *_playlist_segment(2, "00:00:05.000"),
                *_playlist_segment(3, "00:00:10.000"),
            ],
            id="playlist_shorter_than_skip_boundary",
        ),
        pytest.param(
            [0, 5, 10],
            10,
            3,
            True,
            [
                "#EXTM3U",
                "#EXT-X-VERSION:6",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-TARGETDURATION:5",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                '#EXT-X-MAP:URI="/test/init.mp4"',
                *_playlist_segment(1, "00:00:00.000"),
                *_playlist_segment(2, "00:00:05.000"),
                *_playlist_segment(3, "00:00:10.000"),
                "#EXT-X-ENDLIST",
            ],
            id="ended_playlist_ignores_delta_updates",
        ),
    ],
)
def test_generate_playlist_delta_update(
    offsets: list[int],
    can_skip_until: float,
    max_skipped_segments: int,
    end: bool,
    expected: list[str],
) -> None:
    """Test generate_playlist with Playlist Delta Updates."""
    fragments = [
        Fragment(
            f"{index}.m4s",
            f"/test/{index}.m4s",
            5.0,
            PLAYLIST_BASE_TIME + datetime.timedelta(seconds=offset),
        )
        for index, offset in enumerate(offsets, start=1)
    ]

    playlist = generate_playlist(
        fragments,
        "/test/init.mp4",
        end=end,
        can_skip_until=can_skip_until,
        max_skipped_segments=max_skipped_segments,
    )

    assert playlist == "\n".join(expected)


@pytest.mark.parametrize(
    ("media_sequence", "discontinuity_sequence", "expected"),
    [
        pytest.param(0, 0, ["#EXT-X-MEDIA-SEQUENCE:0"], id="first_playlist"),
        pytest.param(
            3, 0, ["#EXT-X-MEDIA-SEQUENCE:3"], id="no_discontinuities_removed"
        ),
        pytest.param(
            3,
            1,
            ["#EXT-X-MEDIA-SEQUENCE:3", "#EXT-X-DISCONTINUITY-SEQUENCE:1"],
            id="discontinuities_removed",
        ),
    ],
)
def test_generate_playlist_sequence_numbers(
    media_sequence: int, discontinuity_sequence: int, expected: list[str]
) -> None:
    """Test that the media and discontinuity sequences are written independently."""
    fragments = [Fragment("1.m4s", "/test/1.m4s", 5.0, PLAYLIST_BASE_TIME)]

    playlist = generate_playlist(
        fragments,
        "/test/init.mp4",
        media_sequence=media_sequence,
        discontinuity_sequence=discontinuity_sequence,
    )

    assert [line for line in playlist.splitlines() if "-SEQUENCE:" in line] == expected


@pytest.mark.parametrize(
    ("durations", "skip_boundary", "expected"),
    [
        pytest.param([5.0] * 15, 30, 9, id="skips_segments_outside_boundary"),
        pytest.param([5.0] * 6, 30, 0, id="playlist_equal_to_boundary"),
        pytest.param([5.0] * 3, 30, 0, id="playlist_shorter_than_boundary"),
        pytest.param([], 30, 0, id="empty_playlist"),
        pytest.param(
            [10.0, 10.0, 4.0, 6.0, 5.0, 5.0, 5.0, 5.0], 30, 2, id="uneven_durations"
        ),
    ],
)
def test_get_skipped_segment_count(
    durations: list[float], skip_boundary: float, expected: int
) -> None:
    """Test that the fragments at the end of the playlist cover the skip boundary."""
    fragments = [
        Fragment(f"{index}.m4s", f"/test/{index}.m4s", duration, PLAYLIST_BASE_TIME)
        for index, duration in enumerate(durations)
    ]

    assert get_skipped_segment_count(fragments, skip_boundary) == expected


@pytest.mark.parametrize(
    ("segment_starts", "expected"),
    [
        pytest.param([], [], id="no_segments"),
        pytest.param(
            [0, 5, 10],
            [{"start": 0, "end": 15, "duration": 15}],
            id="contiguous",
        ),
        pytest.param(
            [0, 5, 15],
            [{"start": 0, "end": 20, "duration": 20}],
            id="gap_within_one_segment_duration",
        ),
        pytest.param(
            [0, 5, 10, 1000, 1005],
            [
                {"start": 0, "end": 15, "duration": 15},
                {"start": 1000, "end": 1010, "duration": 10},
            ],
            id="gap",
        ),
        pytest.param(
            [0, 5, 1000],
            [
                {"start": 0, "end": 10, "duration": 10},
                {"start": 1000, "end": 1005, "duration": 5},
            ],
            id="single_segment_after_gap",
        ),
    ],
)
def test_get_available_timespans(
    segment_starts: list[int], expected: list[dict[str, int]]
) -> None:
    """Test that segments are merged into timespans that split on gaps."""
    segments = [
        MagicMock(
            orig_ctime=datetime.datetime.fromtimestamp(start, tz=datetime.timezone.utc),
            duration=5,
        )
        for start in segment_starts
    ]
    with patch(
        "viseron.domains.camera.fragmenter.get_time_period_fragments",
        return_value=segments,
    ):
        assert get_available_timespans(MagicMock(), ["test"], 0) == expected


def _fragmenter_work(temp_segments_folder: str, segments_folder: str) -> FragmenterWork:
    return FragmenterWork(
        "test_camera",
        temp_segments_folder,
        segments_folder,
        None,
        None,
        get_child_process_context().Event(),
    )


def test_fragmenter_work_is_picklable() -> None:
    """The work crosses a forkserver boundary, so it must pickle."""
    restored = pickle_for_child_process(
        _fragmenter_work("/tmp/temp_segments", "/tmp/segments")
    )
    assert restored.temp_segments_folder == "/tmp/temp_segments"
    assert restored.segments_folder == "/tmp/segments"


def test_fragmenter_logger_names_match_the_fragmenter_module() -> None:
    """Log levels configured for the fragmenter module must reach the child."""
    for logger_name in fragmenter_logger_names("test_camera"):
        assert logger_name.startswith(f"{fragmenter.__name__}.")


class TestFragmenterWork:
    """Tests for FragmenterWork."""

    def setup_method(self) -> None:
        """Set up test method."""
        self.temp_segments_folder = tempfile.mkdtemp()
        self.segments_folder = tempfile.mkdtemp()
        self.work = _fragmenter_work(self.temp_segments_folder, self.segments_folder)
        self.work.initialize()

    def teardown_method(self) -> None:
        """Tear down test method."""
        self.work._log_pipe.close()
        shutil.rmtree(self.temp_segments_folder)
        shutil.rmtree(self.segments_folder)

    @patch("viseron.domains.camera.fragmenter_process.sp.run")
    def test_mp4box_command(self, mock_sp_run: Mock) -> None:
        """Test mp4box command generation."""
        mock_sp_run.return_value = MagicMock()
        self.work._mp4box_command("test.mp4")
        mock_sp_run.assert_called_once_with(
            [
                MP4BOX_PATH,
                "-logs",
                "dash@error:ncl",
                "-noprog",
                "-dash",
                "10000",
                "-rap",
                "-frag-rap",
                "-segment-name",
                "clip_",
                "-out",
                os.path.join(self.temp_segments_folder, "test", "master.m3u8"),
                os.path.join(self.temp_segments_folder, "test.mp4"),
            ],
            stdout=self.work._log_pipe,
            stderr=self.work._log_pipe,
            check=True,
        )


class TestFragmenter:
    """Tests for Fragmenter."""

    def setup_method(self) -> None:
        """Set up test method."""
        self.vis = MagicMock()
        self.camera = MagicMock()
        self.camera.identifier = "test_camera"
        self.camera.temp_segments_folder = tempfile.mkdtemp()
        self.camera.segments_folder = tempfile.mkdtemp()
        self.camera.timelapse_folder = None
        self.camera.temp_timelapse_folder = None
        self.fragmenter = Fragmenter(self.vis, self.camera)
        self.fragmenter.start()

    def teardown_method(self) -> None:
        """Tear down test method."""
        self.fragmenter.unload()
        shutil.rmtree(self.camera.temp_segments_folder)
        shutil.rmtree(self.camera.segments_folder)

    def test_drain_waits_for_child_process(self) -> None:
        """Drain returns once the child process has replied."""
        assert self.fragmenter._fragment_worker.drain(timeout=10)


@pytest.mark.parametrize(
    ("cmd", "expected_handled", "expected_result"),
    [
        pytest.param("fragment", 5, None, id="fragment_limits_batch"),
        pytest.param("drain", 7, {"drained": True}, id="drain_handles_all"),
        pytest.param("unknown", 0, None, id="unknown_cmd"),
    ],
)
def test_work_input(
    cmd: str, expected_handled: int, expected_result: dict | None
) -> None:
    """Drain fragments every pending segment and replies when done."""
    work = MagicMock()
    files = [f"{i}.m4s" for i in range(7)]

    with patch(
        "viseron.domains.camera.fragmenter_process._get_mp4_files_to_fragment",
        return_value=files,
    ):
        result = FragmenterWork.work_input(work, {"cmd": cmd})

    assert result == expected_result
    assert work._handle_m4s.call_count == expected_handled


def test_worker_does_not_stop_on_shutdown_signal() -> None:
    """Only the Fragmenter stops the worker, so it is never stopped concurrently."""
    vis = MagicMock()

    with (
        patch("viseron.helpers.child_process_worker.RestartableThread"),
        patch("viseron.helpers.child_process_worker.RestartableProcess"),
    ):
        FragmenterSubProcessWorker(
            vis, MagicMock(), MagicMock(), "/tmp/temp", "/tmp/segments", MagicMock()
        )

    vis.register_signal_handler.assert_not_called()


def test_no_space_left() -> None:
    """The limits are applied right away, and the metadata of the file is discarded.

    The file never appeared in storage, so nothing else removes its metadata.
    """
    path = "/segments/test_camera/1723111140.m4s"
    vis = MagicMock()
    storage = MagicMock(temporary_files_meta={path: MagicMock()})
    on_metadata = MagicMock()
    with (
        patch("viseron.helpers.child_process_worker.RestartableThread"),
        patch("viseron.helpers.child_process_worker.RestartableProcess"),
    ):
        worker = FragmenterSubProcessWorker(
            vis,
            storage,
            MagicMock(identifier="test_camera"),
            "/tmp/temp",
            "/segments",
            on_metadata,
        )

    worker.work_output({"error": "no_space_left", "path": path})

    vis.dispatch_event.assert_called_once_with(
        "check_tier/test_camera/0/recorder/segments", ANY, store=False
    )
    storage.cleanup_manager.run_job.assert_called_once_with(
        CleanupJobNames.ORPHANED_FILES
    )
    assert storage.temporary_files_meta == {}
    on_metadata.assert_not_called()
    # The child process waits for this before it continues
    assert worker._worker_event.is_set()


def test_worker_child_state() -> None:
    """The forkserver child receives the work pickled, without parent state."""
    camera = MagicMock()
    camera.identifier = "test_camera"
    camera.timelapse_folder = "/timelapse/test_camera"
    camera.temp_timelapse_folder = "/tmp/timelapse/test_camera"
    with (
        patch("viseron.helpers.child_process_worker.RestartableThread"),
        patch("viseron.helpers.child_process_worker.RestartableProcess"),
    ):
        worker = FragmenterSubProcessWorker(
            MagicMock(), MagicMock(), camera, "/tmp/temp", "/segments", MagicMock()
        )

    assert worker._mp_context.get_start_method() == "forkserver"
    work = pickle_for_child_process(worker._work)
    assert work.segments_folder == "/segments"
    assert work._timelapse_folder == "/timelapse/test_camera"


class TestFragmenterLifecycle:
    """Tests for starting and stopping the Fragmenter child process."""

    def setup_method(self) -> None:
        """Set up test method."""
        self.vis = MagicMock()
        self.camera = MagicMock()
        self.camera.identifier = "test_camera"
        self.camera.temp_segments_folder = tempfile.mkdtemp()
        self.camera.temp_timelapse_folder = None
        self.camera.stopped = threading.Event()
        self._worker_patcher = patch(
            "viseron.domains.camera.fragmenter.FragmenterSubProcessWorker"
        )
        self.mock_worker_cls = self._worker_patcher.start()
        self.mock_worker = self.mock_worker_cls.return_value
        self.mock_job = self.vis.background_scheduler.add_job.return_value
        self.fragmenter = Fragmenter(self.vis, self.camera)

    def teardown_method(self) -> None:
        """Tear down test method."""
        self._worker_patcher.stop()
        shutil.rmtree(self.camera.temp_segments_folder)

    def test_init_does_not_start_worker(self) -> None:
        """No child process is spawned until the camera is started."""
        self.mock_worker_cls.assert_not_called()
        self.vis.background_scheduler.add_job.assert_not_called()

    def test_start_is_idempotent(self) -> None:
        """Starting twice spawns a single worker and job."""
        self.fragmenter.start()
        self.fragmenter.start()

        self.mock_worker_cls.assert_called_once()
        self.vis.background_scheduler.add_job.assert_called_once()

    def test_stop_is_idempotent(self) -> None:
        """Stopping twice stops the worker and removes the job only once."""
        self.fragmenter.start()
        self.fragmenter.stop()
        self.fragmenter.stop()

        self.mock_worker.stop.assert_called_once_with()
        self.mock_job.remove.assert_called_once_with()

    @pytest.mark.parametrize(
        "drained",
        [
            pytest.param(True, id="drained"),
            pytest.param(False, id="drain_timed_out"),
        ],
    )
    def test_stop_drains_before_stopping_worker(self, drained: bool) -> None:
        """Pending segments are fragmented before the worker is stopped."""
        manager = MagicMock()
        manager.attach_mock(self.mock_job.remove, "remove_job")
        manager.attach_mock(self.mock_worker.drain, "drain")
        manager.attach_mock(self.mock_worker.stop, "stop")
        self.mock_worker.drain.return_value = drained
        self.fragmenter.start()

        self.fragmenter.stop()

        assert [name for name, _, _ in manager.mock_calls] == [
            "remove_job",
            "drain",
            "stop",
        ]

    def test_stop_after_scheduler_removed_job(self) -> None:
        """Viseron removes all jobs before shutdown, which must not skip the stop."""
        self.mock_job.remove.side_effect = JobLookupError("fragment_test_camera")
        self.fragmenter.start()

        self.fragmenter.stop()

        self.mock_worker.stop.assert_called_once_with()

    def test_shutdown_stops_worker(self) -> None:
        """The shutdown signal stops a worker whose camera was not stopped by NVR."""
        self.camera.stopped.set()
        self.fragmenter.start()

        self.fragmenter._shutdown()

        self.mock_worker.drain.assert_called_once()
        self.mock_worker.stop.assert_called_once_with()

    def test_shutdown_during_camera_stop_stops_worker_once(self) -> None:
        """The shutdown signal waits for a stop_camera() drain instead of racing it."""
        drain_started = threading.Event()
        release_drain = threading.Event()

        def blocking_drain(**_kwargs: float) -> bool:
            drain_started.set()
            return release_drain.wait(5)

        self.mock_worker.drain.side_effect = blocking_drain
        self.fragmenter.start()
        self.camera.stopped.set()
        camera_stop = threading.Thread(target=self.fragmenter.stop)
        shutdown = threading.Thread(target=self.fragmenter._shutdown)

        camera_stop.start()
        assert drain_started.wait(5)
        shutdown.start()
        shutdown.join(0.2)
        # Blocked on the lock held by the draining camera stop
        assert shutdown.is_alive()
        release_drain.set()
        camera_stop.join(5)
        shutdown.join(5)

        self.mock_worker.drain.assert_called_once()
        self.mock_worker.stop.assert_called_once_with()

    def test_stop_without_start(self) -> None:
        """Stopping a fragmenter that was never started does nothing."""
        self.fragmenter.stop()

        self.mock_worker.stop.assert_not_called()

    def test_restart_spawns_new_worker(self) -> None:
        """A stopped worker cannot be reused, so a new one is spawned on start."""
        self.fragmenter.start()
        self.fragmenter.stop()
        self.fragmenter.start()

        assert self.mock_worker_cls.call_count == 2
        assert self.vis.background_scheduler.add_job.call_count == 2

    def test_unload_stops_worker(self) -> None:
        """Unloading a started fragmenter stops the worker."""
        self.fragmenter.start()
        self.fragmenter.unload()

        self.mock_worker.stop.assert_called_once_with()
        self.mock_job.remove.assert_called_once_with()

    def test_fragment_command_after_stop(self) -> None:
        """A job run racing with stop does not send work to the stopped worker."""
        self.fragmenter.start()
        self.fragmenter.stop()

        self.fragmenter._fragment_command()

        self.mock_worker.input_queue.put.assert_not_called()

    def test_fragment_command_while_started(self) -> None:
        """A running fragmenter sends fragment commands to its worker."""
        self.fragmenter.start()

        self.fragmenter._fragment_command()

        self.mock_worker.input_queue.put.assert_called_once_with(
            {"cmd": "fragment"}, timeout=1
        )


def test_extract_extinf_number():
    """Test _extract_extinf_number."""
    extinf_number = _extract_extinf_number(PLAYLIST_CONTENT, "1723111150.m4s")
    assert extinf_number == 5.957438


def test_extract_program_date_time() -> None:
    """Test _extract_program_date_time."""
    date_time_tag = _extract_program_date_time(PLAYLIST_CONTENT, "1723111156.m4s")
    assert date_time_tag == datetime.datetime(
        2024, 8, 8, 9, 59, 16, 199000, tzinfo=datetime.timezone.utc
    )


SEGMENTS = {"1723111140": b"segment 1", "1723111146": b"segment 2"}
SEGMENT_FORMATS = [
    pytest.param("m4s", id="encoder_fragments"),
    pytest.param("mp4", id="mp4box_fragments"),
]


@dataclass
class WorkFolders:
    """Folders used by FragmenterWork."""

    temp: Path
    segments: Path
    temp_timelapse: Path
    timelapse: Path

    def published(self) -> dict[str, bytes]:
        """Return the content of the files in the segments folder."""
        return {path.name: path.read_bytes() for path in self.segments.iterdir()}

    def pending(self) -> list[str]:
        """Return the segments that are left in the temp folder."""
        return sorted(
            path.name
            for path in self.temp.iterdir()
            if path.name not in ("init.mp4", "index.m3u8")
        )


@pytest.fixture(name="folders")
def fixture_folders(tmp_path: Path) -> WorkFolders:
    """Return folders where one init file is published, and a new one is not."""
    folders = WorkFolders(
        temp=tmp_path / "temp",
        segments=tmp_path / "segments",
        temp_timelapse=tmp_path / "temp_timelapse",
        timelapse=tmp_path / "timelapse",
    )
    for folder in vars(folders).values():
        folder.mkdir()
    (folders.temp / "index.m3u8").write_text(PLAYLIST_CONTENT)
    (folders.temp / "init.mp4").write_bytes(b"new init")
    (folders.segments / "init.mp4").write_bytes(b"old init")
    return folders


@pytest.fixture(name="run_ffmpeg")
def fixture_run_ffmpeg() -> Iterator[Mock]:
    """Replace the extraction of a frame with a concatenation of the ffmpeg input."""

    def _run(cmd: list[str], **_kwargs: Any) -> Mock:
        init_path, segment_path, frame_path = re.findall(r"'([^']+)'", cmd[2])
        with (
            open(init_path, "rb") as init,
            open(segment_path, "rb") as segment,
            open(frame_path, "wb") as frame,
        ):
            frame.write(init.read() + segment.read())
        return Mock(returncode=0)

    with patch(
        "viseron.domains.camera.fragmenter_process.sp.run", side_effect=_run
    ) as run:
        yield run


@pytest.fixture(name="work")
def fixture_work(folders: WorkFolders, run_ffmpeg: Mock) -> Iterator[FragmenterWork]:
    """Return a work with its temp folder on another device than the storage."""
    del run_ffmpeg
    work = FragmenterWork(
        "test_camera",
        str(folders.temp),
        str(folders.segments),
        str(folders.timelapse),
        str(folders.temp_timelapse),
        MagicMock(),
    )
    work.output_queue = MagicMock()

    def _mp4box_command(file: str) -> bool:
        outdir = folders.temp / file.split(".", maxsplit=1)[0]
        outdir.mkdir(exist_ok=True)
        (outdir / "clip_init.mp4").write_bytes(b"new init")
        shutil.copyfile(folders.temp / file, outdir / "clip_1.m4s")
        (outdir / "master_1.m3u8").write_text("#EXTINF:5.0,\nclip_1.m4s\n")
        return True

    with (
        patch.object(work, "_mp4box_command", side_effect=_mp4box_command),
        patch.object(os, "replace", side_effect=replace_across_devices()),
        patch.object(os, "rename", side_effect=replace_across_devices()),
    ):
        yield work


def _create_segments(folders: WorkFolders, extension: str) -> list[str]:
    """Create segments in the temp folder, returning their names."""
    names = [f"{timestamp}.{extension}" for timestamp in SEGMENTS]
    for name, content in zip(names, SEGMENTS.values(), strict=True):
        (folders.temp / name).write_bytes(content)
    return names


def _failing_publish(
    folders: WorkFolders, error: OSError, suffix: str
) -> Callable[[str, str], None]:
    """Return a shutil.copyfile that fails to copy matching files into storage."""
    copyfile = shutil.copyfile

    def _copy(src: str, dst: str, **_kwargs: Any) -> None:
        in_storage = os.path.dirname(dst) in (
            str(folders.segments),
            str(folders.timelapse),
        )
        copy = failing_copy(error) if in_storage and src.endswith(suffix) else copyfile
        copy(src, dst)

    return _copy


def _messages(work: FragmenterWork) -> list[dict[str, Any]]:
    """Return the messages sent to the parent process."""
    return [
        message.args[0]
        for message in work.output_queue.put.call_args_list  # type: ignore[attr-defined]
    ]


def _no_space_left(folders: WorkFolders, suffix: str) -> Any:
    return patch.object(
        shutil,
        "copyfile",
        side_effect=_failing_publish(folders, OSError(errno.ENOSPC, "Full"), suffix),
    )


@pytest.mark.parametrize("extension", SEGMENT_FORMATS)
def test_segments_are_published(
    work: FragmenterWork, folders: WorkFolders, extension: str
) -> None:
    """Segments are moved to storage, along with the init file they need."""
    _create_segments(folders, extension)

    work.work_input({"cmd": "fragment"})

    assert folders.published() == {
        "init.mp4": b"new init",
        "1723111140.m4s": b"segment 1",
        "1723111146.m4s": b"segment 2",
    }
    assert not folders.pending()


@pytest.mark.parametrize("extension", SEGMENT_FORMATS)
@pytest.mark.parametrize(
    ("error", "full_for", "expected_init"),
    [
        pytest.param(errno.ENOSPC, "init.mp4", b"old init", id="no_space_for_init"),
        pytest.param(errno.ENOSPC, ".m4s", b"new init", id="no_space_for_segment"),
        pytest.param(errno.EDQUOT, ".m4s", b"new init", id="quota_exceeded"),
    ],
)
@pytest.mark.parametrize(
    ("cmd", "expected_result"),
    [
        pytest.param("fragment", None, id="fragment"),
        # The camera has to be able to stop
        pytest.param("drain", {"drained": True}, id="drain"),
    ],
)
def test_full_disk_keeps_segments_for_retry(
    work: FragmenterWork,
    folders: WorkFolders,
    extension: str,
    error: int,
    full_for: str,
    expected_init: bytes,
    cmd: str,
    expected_result: dict | None,
) -> None:
    """Nothing broken is published, and no segment is lost."""
    segments = _create_segments(folders, extension)

    with patch.object(
        shutil,
        "copyfile",
        side_effect=_failing_publish(folders, OSError(error, "Full"), full_for),
    ):
        result = work.work_input({"cmd": cmd})

    assert result == expected_result
    assert folders.published() == {"init.mp4": expected_init}
    assert folders.pending() == segments
    # Trying the second segment as well would fail just the same
    path = str(folders.segments / "1723111140.m4s")
    errors = [message for message in _messages(work) if "error" in message]
    assert errors == [{"error": "no_space_left", "path": path}]


@pytest.mark.parametrize("extension", SEGMENT_FORMATS)
def test_segments_are_published_once_there_is_space(
    work: FragmenterWork, folders: WorkFolders, extension: str
) -> None:
    """Segments that did not fit are retried."""
    _create_segments(folders, extension)
    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})
        work.work_input({"cmd": "fragment"})

    work.work_input({"cmd": "fragment"})

    assert folders.published() == {
        "init.mp4": b"new init",
        "1723111140.m4s": b"segment 1",
        "1723111146.m4s": b"segment 2",
    }
    assert not folders.pending()


def test_empty_init_file_is_not_published(
    work: FragmenterWork, folders: WorkFolders
) -> None:
    """A restarted encoder leaves its init file empty until the first new segment.

    Segments from before the restart still have to be published, but nothing in storage
    can be played with an empty init file.
    """
    _create_segments(folders, "m4s")
    (folders.temp / "init.mp4").write_bytes(b"")

    work.work_input({"cmd": "fragment"})

    assert folders.published() == {
        "init.mp4": b"old init",
        "1723111140.m4s": b"segment 1",
        "1723111146.m4s": b"segment 2",
    }


def test_m4s_is_dropped_once_out_of_playlist(
    work: FragmenterWork, folders: WorkFolders, caplog: pytest.LogCaptureFixture
) -> None:
    """The encoder removes segments from its playlist, which ends the retries."""
    _create_segments(folders, "m4s")
    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})
        caplog.clear()
        (folders.temp / "index.m3u8").write_text(
            PLAYLIST_CONTENT.replace("1723111140.m4s", "removed.m4s")
        )

        work.work_input({"cmd": "fragment"})

    assert folders.pending() == ["1723111146.m4s"]
    assert folders.published() == {"init.mp4": b"new init"}
    # The full disk is the problem to log, not the playlist
    assert not [record for record in caplog.records if record.levelno == logging.ERROR]


def test_mp4_is_dropped_after_retry_timeout(
    work: FragmenterWork, folders: WorkFolders
) -> None:
    """Nothing else removes mp4 files, so they would fill the temp folder."""
    expired, pending = _create_segments(folders, "mp4")
    created_at = time.time() - MP4_RETRY_TIMEOUT - 1
    os.utime(folders.temp / expired, (created_at, created_at))

    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})

    assert folders.pending() == [pending]
    assert folders.published() == {"init.mp4": b"new init"}


@pytest.mark.parametrize("extension", SEGMENT_FORMATS)
def test_segment_is_dropped_on_other_errors(
    work: FragmenterWork,
    folders: WorkFolders,
    caplog: pytest.LogCaptureFixture,
    extension: str,
) -> None:
    """Only a full disk is retried, other errors must be visible in the log."""
    _create_segments(folders, extension)

    with patch.object(
        shutil,
        "copyfile",
        side_effect=_failing_publish(folders, OSError(errno.EIO, "I/O"), ".m4s"),
    ):
        work.work_input({"cmd": "fragment"})

    assert folders.published() == {"init.mp4": b"new init"}
    assert not folders.pending()
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == len(SEGMENTS)


def test_full_disk_is_logged_once(
    work: FragmenterWork, folders: WorkFolders, caplog: pytest.LogCaptureFixture
) -> None:
    """The retries would otherwise fill the log every second."""
    first, second = _create_segments(folders, "m4s")
    (folders.temp / second).unlink()
    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})
        work.work_input({"cmd": "fragment"})
    work.work_input({"cmd": "fragment"})
    assert not folders.pending()

    # Running out of space again is a new problem
    (folders.temp / first).write_bytes(b"segment")
    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})

    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 2


@pytest.mark.parametrize("extension", SEGMENT_FORMATS)
def test_frame_is_extracted_from_segment_that_does_not_fit(
    work: FragmenterWork, folders: WorkFolders, run_ffmpeg: Mock, extension: str
) -> None:
    """The timelapse can be stored on another disk, which is not full."""
    _create_segments(folders, extension)

    with _no_space_left(folders, ".m4s"):
        work.work_input({"cmd": "fragment"})
        work.work_input({"cmd": "fragment"})

    assert {path.name: path.read_bytes() for path in folders.timelapse.iterdir()} == {
        "1723111140.jpg": b"new initsegment 1"
    }
    run_ffmpeg.assert_called_once()


def test_frame_that_does_not_fit_is_dropped(
    work: FragmenterWork, folders: WorkFolders
) -> None:
    """A frame must not hold up the segments."""
    _create_segments(folders, "m4s")

    with _no_space_left(folders, ".jpg"):
        work.work_input({"cmd": "fragment"})

    assert not folders.pending()
    assert not list(folders.timelapse.iterdir())
    assert not list(folders.temp_timelapse.iterdir())
    assert [message for message in _messages(work) if "error" in message] == [
        {"error": "no_space_left", "path": str(folders.timelapse / frame)}
        for frame in ("1723111140.jpg", "1723111146.jpg")
    ]


@pytest.mark.parametrize(
    ("extension", "expected_orig_ctime"),
    [
        pytest.param(
            "m4s",
            datetime.datetime(
                2024, 8, 8, 9, 59, 0, 229000, tzinfo=datetime.timezone.utc
            ),
            id="encoder_program_date_time",
        ),
        pytest.param(
            "mp4",
            datetime.datetime(2024, 8, 8, 9, 59, 0, tzinfo=datetime.timezone.utc),
            id="mp4box_filename_epoch",
        ),
    ],
)
def test_metadata_is_sent_before_files_are_published(
    work: FragmenterWork,
    folders: WorkFolders,
    extension: str,
    expected_orig_ctime: datetime.datetime,
) -> None:
    """Files are inserted with the metadata registered when they appear in storage.

    The frame is inserted with its segment's timestamp, not the DB insert time.
    """
    _create_segments(folders, extension)
    messages = {}
    work.output_queue.put.side_effect = (  # type: ignore[attr-defined]
        lambda item: messages.setdefault(
            os.path.basename(item["path"]), (item, os.path.exists(item["path"]))
        )
    )

    work.work_input({"cmd": "fragment"})

    segment_meta, segment_published = messages["1723111140.m4s"]
    assert segment_meta["orig_ctime"] == expected_orig_ctime
    assert not segment_published
    frame_meta, frame_published = messages["1723111140.jpg"]
    assert frame_meta == {
        "path": str(folders.timelapse / "1723111140.jpg"),
        "orig_ctime": expected_orig_ctime,
        "duration": None,
    }
    assert not frame_published
