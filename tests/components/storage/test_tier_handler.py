"""Test the TierHandler class."""

from __future__ import annotations

import datetime
import logging
import os
import pickle
import shutil
import threading
import time
from dataclasses import dataclass
from queue import Queue
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast
from unittest.mock import MagicMock, Mock, patch

import numpy as np
import pytest
from sqlalchemy import event, insert, select, text
from watchdog.events import (
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
)

from viseron.components.storage import TIER_CATEGORIES, Storage
from viseron.components.storage.config import RecorderTier, Tier
from viseron.components.storage.const import (
    COMPONENT as STORAGE_COMPONENT,
    CONFIG_RECORDER,
    LATEST_SNAPSHOT_FILENAME,
    TEMP_FILE_PREFIX,
    TIER_CATEGORY_RECORDER,
    TIER_CATEGORY_SNAPSHOTS,
    TIER_SUBCATEGORY_EVENT_CLIPS,
    TIER_SUBCATEGORY_FACE_RECOGNITION,
    TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
    TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
    TIER_SUBCATEGORY_MOTION_DETECTOR,
    TIER_SUBCATEGORY_OBJECT_DETECTOR,
    TIER_SUBCATEGORY_SEGMENTS,
    TIER_SUBCATEGORY_THUMBNAILS,
)
from viseron.components.storage.models import (
    Files,
    FilesMeta,
    Motion,
    Objects,
    PostProcessorResults,
    Recordings,
)
from viseron.components.storage.storage_subprocess import (
    DataItemDeleteFile,
    DataItemMoveFile,
)
from viseron.components.storage.tier_handler import (
    CHECK_TIER_TIMEOUT,
    SNAPSHOT_REFERENCE_MODELS,
    EventClipTierHandler,
    RetentionTierHandler,
    SegmentsTierHandler,
    SnapshotTierHandler,
    ThumbnailTierHandler,
    TierHandler,
    find_next_tier_segments,
    handle_file,
    move_file,
)
from viseron.components.storage.util import EventFileCreated, RequestedFilesCount
from viseron.domains.camera.const import (
    CONFIG_CONTINUOUS_RECORDING,
    CONFIG_LOOKBACK,
    CONFIG_SCHEDULE,
    CONFIG_SCHEDULE_CONTINUOUS,
    CONFIG_SCHEDULE_TIMEZONE,
)
from viseron.domains.camera.schedule import schedule_active
from viseron.helpers import utcnow

from tests.common import BaseTestWithRecordings
from tests.components.ffmpeg.common import camera_config
from tests.components.storage.common import as_mock, wait_for_check_tier_threads

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from numpy._typing._array_like import NDArray
    from sqlalchemy.engine import ExceptionContext
    from sqlalchemy.orm import Session, sessionmaker

    from viseron import Viseron

    from tests.conftest import MockViseron

_TierHandlerT = TypeVar("_TierHandlerT", bound=TierHandler)


@patch("viseron.components.storage.tier_handler.delete_file")
def test_handle_file_delete(mock_delete_file: Mock, vis: MockViseron) -> None:
    """Test handle_file."""
    file = "/tmp/tier1/file1"
    tier_1 = Tier(path="/tmp/tier1")
    tier_2 = None
    session = MagicMock()
    logger = MagicMock()
    storage = MagicMock()
    handle_file(
        vis,
        session,
        storage,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        tier_1,
        tier_2,
        file,
        "/tmp/tier1/",
        logger,
    )
    mock_delete_file.assert_called_once_with(storage, file)


@patch("viseron.components.storage.tier_handler.move_file")
def test_handle_file_move(mock_move_file: Mock, vis: MockViseron) -> None:
    """Test handle_file."""
    tier_1_file = "/tmp/tier1/file1"
    tier_2_file = "/tmp/tier2/file1"
    tier_1 = Tier(path="/tmp/tier1/", retry_failed_moves=True)
    tier_2 = Tier(path="/tmp/tier2/")
    storage = MagicMock()
    session = MagicMock()
    logger = MagicMock()
    handle_file(
        vis,
        session,
        storage,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        tier_1,
        tier_2,
        tier_1_file,
        "/tmp/tier1/",
        logger,
    )
    mock_move_file.assert_called_once_with(
        vis,
        storage,
        session,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        tier_1_file,
        tier_2_file,
        "/tmp/tier2/",
        logger,
        retry_failed_moves=True,
    )


def test_snapshot_tier_handler_ignores_the_latest_snapshot() -> None:
    """Test that latest_snapshot.jpg is exempt from the database and tier moves."""
    tier_handler = SnapshotTierHandler.__new__(SnapshotTierHandler)
    tier_handler._path = "/snapshots/face_recognition/test_camera"
    tier_handler._storage = MagicMock(spec=Storage)
    tier_handler.add_file_handler = MagicMock()  # type: ignore[method-assign]

    with patch.object(RetentionTierHandler, "initialize"):
        tier_handler.initialize()

    tier_handler._storage.ignore_file.assert_called_once_with(LATEST_SNAPSHOT_FILENAME)


@dataclass
class MockRecordingsQueryResult:
    """Mock query result."""

    recording_id: int | None
    file_id: int
    path: str
    tier_path: str


@dataclass
class MockFilesQueryResult:
    """Mock query result."""

    id: int
    path: str
    tier_path: str


def _get_tier_config(events: bool, continuous: bool) -> RecorderTier:
    """Get tier config for test."""
    return RecorderTier.model_validate(
        {
            "path": "/",
            "events": {"max_age": {"days": 1 if events else None}},
            "continuous": {"max_age": {"minutes": 1 if continuous else None}},
        }
    )


class TestSegmentsTierHandler(BaseTestWithRecordings):
    """Test the SegmentsTierHandler class."""

    @pytest.mark.parametrize(
        ("tier", "data", "recordings_amount", "first_recording_id"),
        [
            (
                _get_tier_config(events=True, continuous=False),
                np.array(
                    [
                        (
                            1,
                            1,
                            "/tmp/test1.mp4",
                            "/tmp/",
                        ),
                        (
                            1,
                            2,
                            "/tmp/test2.mp4",
                            "/tmp/",
                        ),
                    ],
                    dtype=(
                        [
                            ("recording_id", np.int64),
                            ("id", np.int64),
                            ("path", "U512"),
                            ("tier_path", "U512"),
                        ]
                    ),
                ),
                2,
                3,
            ),
            (
                _get_tier_config(events=True, continuous=True),
                np.array(
                    [
                        (
                            1,
                            1,
                            "/tmp/test1.mp4",
                            "/tmp/",
                        ),
                        (
                            1,
                            2,
                            "/tmp/test2.mp4",
                            "/tmp/",
                        ),
                    ],
                    dtype=(
                        [
                            ("recording_id", np.int64),
                            ("id", np.int64),
                            ("path", "U512"),
                            ("tier_path", "U512"),
                        ]
                    ),
                ),
                2,
                3,
            ),
            (
                _get_tier_config(events=False, continuous=True),
                np.array(
                    [
                        (
                            -1,
                            1,
                            "/tmp/test1.mp4",
                            "/tmp/",
                        ),
                        (
                            -1,
                            2,
                            "/tmp/test2.mp4",
                            "/tmp/",
                        ),
                    ],
                    dtype=(
                        [
                            ("recording_id", np.int64),
                            ("id", np.int64),
                            ("path", "U512"),
                            ("tier_path", "U512"),
                        ]
                    ),
                ),
                3,
                1,
            ),
        ],
    )
    def test__check_tier(
        self,
        vis: MockViseron,
        tier: RecorderTier,
        data: NDArray[Any],
        recordings_amount: Literal[2, 3],
        first_recording_id: Literal[3, 1],
    ) -> None:
        """Test _check_tier."""
        mock_camera = Mock()
        mock_camera.identifier = "test"
        mock_camera.config = {
            CONFIG_RECORDER: {
                CONFIG_LOOKBACK: 5,
                CONFIG_CONTINUOUS_RECORDING: True,
                CONFIG_SCHEDULE: None,
            }
        }

        tier_handler = SegmentsTierHandler(
            vis,
            mock_camera,
            0,
            "recorder",
            "segments",
            tier,
            None,
        )

        with patch("viseron.components.storage.tier_handler.handle_file"):
            tier_handler._check_tier(self._get_db_session, data)

        with self._get_db_session() as session:
            stmt = select(Recordings).where(
                Recordings.camera_identifier == mock_camera.identifier
            )
            recordings = session.execute(stmt).scalars().fetchall()
            assert len(recordings) == recordings_amount
            assert recordings[0].id == first_recording_id

    @pytest.mark.parametrize(
        (
            "tiers_config",
            "recording_id",
            "force_delete",
            "next_tier_index",
            "move_thumbnail_called",
            "move_event_clip_called",
        ),
        [
            (  # Test that check_tier deletes the file if next tier is None
                [_get_tier_config(events=True, continuous=True)],
                1,
                True,
                None,
                True,
                True,
            ),
            # Test that check_tier deletes the file if its not part of a recording and
            # next tier does not store continuous
            (
                [
                    _get_tier_config(events=True, continuous=True),
                    _get_tier_config(events=True, continuous=False),
                ],
                None,
                True,
                None,
                False,
                False,
            ),
            # Test that check_tier moves the file if its part of a recording and
            # the next tier stores events
            (
                [
                    _get_tier_config(events=True, continuous=True),
                    _get_tier_config(events=True, continuous=False),
                ],
                1,
                False,
                1,
                True,
                True,
            ),
            # Test that check_tier moves the file to the correct tier when the next tier
            # does not store events but the next next tier does
            (
                [
                    _get_tier_config(events=True, continuous=True),
                    _get_tier_config(events=False, continuous=False),
                    _get_tier_config(events=True, continuous=False),
                    _get_tier_config(events=False, continuous=True),
                ],
                1,
                False,
                2,
                True,
                True,
            ),
        ],
    )
    def test__check_tier_next_tier(
        self,
        vis: Viseron,
        tiers_config: list[RecorderTier],
        recording_id: int,
        force_delete: bool,
        next_tier_index: int | None,
        move_thumbnail_called: bool,
        move_event_clip_called: bool,
    ):
        """Test that check_tier finds the correct tier."""
        mock_camera = Mock()
        mock_camera.identifier = "test"
        mock_camera.config = {
            CONFIG_RECORDER: {
                CONFIG_LOOKBACK: 5,
                CONFIG_CONTINUOUS_RECORDING: True,
                CONFIG_SCHEDULE: None,
            }
        }

        tier_handlers = []
        for i, tier_config in enumerate(tiers_config):
            tier_handler = SegmentsTierHandler(
                vis,
                mock_camera,
                i,
                TIER_CATEGORY_RECORDER,
                TIER_SUBCATEGORY_SEGMENTS,
                tier_config,
                None,
            )
            tier_handlers.append(tier_handler)
        recordings_tier_handler = MagicMock(spec=EventClipTierHandler)
        thumbnail_tier_handler = MagicMock(spec=ThumbnailTierHandler)
        vis.data[STORAGE_COMPONENT].camera_tier_handlers = {  # type: ignore[misc]
            "test": {
                "recorder": [
                    {
                        "segments": tier_handler,
                        "thumbnails": thumbnail_tier_handler,
                        "event_clips": recordings_tier_handler,
                    }
                    for tier_handler in tier_handlers
                ]
            }
        }

        with patch(
            "viseron.components.storage.tier_handler.handle_file"
        ) as mock_handle_file:
            data = np.array(
                [
                    (
                        recording_id if recording_id is not None else -1,
                        1,
                        "/tmp/test1.mp4",
                        "/tmp/",
                    )
                ],
                dtype=[
                    ("recording_id", np.int64),
                    ("id", np.int64),
                    ("path", "U512"),
                    ("tier_path", "U512"),
                ],
            )
            tier_handlers[0]._check_tier(self._get_db_session, data)
            mock_handle_file.assert_called_once_with(
                tier_handlers[0]._vis,
                self._get_db_session,
                tier_handlers[0]._storage,
                tier_handlers[0]._camera.identifier,
                tier_handlers[0].tier_id,
                TIER_CATEGORY_RECORDER,
                TIER_SUBCATEGORY_SEGMENTS,
                tier_handlers[0].tier,
                tier_handlers[next_tier_index].tier if next_tier_index else None,
                "/tmp/test1.mp4",
                "/tmp/",
                tier_handlers[0]._logger,
                force_delete=force_delete,
            )
            if move_thumbnail_called:
                thumbnail_tier_handler.move_thumbnail.assert_called_once_with(
                    1, tier_handlers[next_tier_index].tier if next_tier_index else None
                )
            if move_event_clip_called:
                recordings_tier_handler.move_event_clip.assert_called_once_with(
                    1, tier_handlers[next_tier_index].tier if next_tier_index else None
                )


class TestCheckTierCallbackLifecycle:
    """Test that every check_tier request is matched by exactly one release."""

    def _make_tier_handler(self, vis: MockViseron) -> SegmentsTierHandler:
        mock_camera = Mock()
        mock_camera.identifier = "test"
        mock_camera.recorder.lookback = 5
        mock_camera.config = {
            CONFIG_RECORDER: {
                CONFIG_LOOKBACK: 5,
                CONFIG_CONTINUOUS_RECORDING: True,
                CONFIG_SCHEDULE: None,
            }
        }
        tier_config = _get_tier_config(events=True, continuous=True)

        tier_handler = SegmentsTierHandler(
            vis,
            mock_camera,
            0,
            "recorder",
            "segments",
            tier_config,
            None,
        )
        tier_handler._storage = Mock(spec=Storage)
        # No throttling, so only the in-flight guard can suppress a request.
        tier_handler._throttle_period = datetime.timedelta(0)
        tier_handler._time_of_last_call = utcnow() - datetime.timedelta(hours=1)
        return tier_handler

    def test_check_tier_sends_once_while_in_flight(self, vis: MockViseron) -> None:
        """Only one request is sent until the reply releases the slot."""
        tier_handler = self._make_tier_handler(vis)
        send = cast("Mock", tier_handler._storage.tier_check_worker_send_command)

        # Simulates the burst of file events seen during startup.
        for _ in range(50):
            tier_handler.check_tier()

        assert send.call_count == 1

    def test_no_op_reply_releases_slot(self, vis: MockViseron) -> None:
        """A reply with no data releases the slot and advances the throttle."""
        tier_handler = self._make_tier_handler(vis)
        send = cast("Mock", tier_handler._storage.tier_check_worker_send_command)

        tier_handler.check_tier()
        assert send.call_count == 1

        item = tier_handler._create_dataitem()
        item.data = None
        before = tier_handler._time_of_last_call
        tier_handler.on_check_tier_result(item)

        # Slot released and throttle advanced even though data was None.
        assert tier_handler._tier_check_in_progress is False
        assert tier_handler._time_of_last_call > before

        # A later event can now send again.
        tier_handler.check_tier()
        assert send.call_count == 2

    def test_empty_result_releases_slot_without_thread(self, vis: MockViseron) -> None:
        """An empty array releases the slot without spawning a worker thread."""
        tier_handler = self._make_tier_handler(vis)

        tier_handler.check_tier()
        item = tier_handler._create_dataitem()
        item.data = np.empty(0, dtype=[("id", np.int64)])

        with patch(
            "viseron.components.storage.tier_handler.RestartableThread"
        ) as mock_thread:
            tier_handler.on_check_tier_result(item)

        mock_thread.assert_not_called()
        assert tier_handler._tier_check_in_progress is False

    @pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
    def test_slot_released_when_check_tier_raises(self, vis: MockViseron) -> None:
        """The slot is released even if processing the payload raises.

        The RuntimeError is raised on purpose inside the worker thread, so the
        resulting unhandled-thread-exception warning is expected.
        """
        tier_handler = self._make_tier_handler(vis)
        tier_handler.check_tier()

        item = tier_handler._create_dataitem()
        item.data = np.array(
            [(1, 1, "/tmp/test1.mp4", "/tmp/")],
            dtype=[
                ("recording_id", np.int64),
                ("id", np.int64),
                ("path", "U512"),
                ("tier_path", "U512"),
            ],
        )

        with patch.object(
            tier_handler, "_check_tier", side_effect=RuntimeError("boom")
        ):
            tier_handler.on_check_tier_result(item)
            # on_check_tier_result offloads to a thread; wait for it to finish.
            for thread in threading.enumerate():
                if thread.name.startswith("storage.tier_handler.check_tier."):
                    thread.join(timeout=5)

        assert tier_handler._tier_check_in_progress is False

    def test_check_is_repeated_if_the_reply_is_lost(self, vis: MockViseron) -> None:
        """The limits still apply after the storage subprocess has been killed."""
        tier_handler = self._make_tier_handler(vis)
        send = as_mock(tier_handler._storage.tier_check_worker_send_command)
        now = utcnow()

        sent = []
        for elapsed in (0, 0.9, 1, 1.9, 2):
            with patch(
                "viseron.components.storage.tier_handler.utcnow",
                return_value=now + elapsed * CHECK_TIER_TIMEOUT,
            ):
                tier_handler.check_tier()
            sent.append(send.call_count)

        assert sent == [1, 1, 2, 2, 3]

    def test_check_is_not_repeated_while_files_are_moved(
        self, vis: MockViseron
    ) -> None:
        """It can take hours to handle the result, which does not mean it is lost."""
        tier_handler = self._make_tier_handler(vis)
        send = as_mock(tier_handler._storage.tier_check_worker_send_command)
        tier_handler.check_tier()
        item = tier_handler._create_dataitem()
        item.data = np.zeros(1, dtype=[("id", np.int64)])
        moved = threading.Event()

        with patch.object(
            tier_handler, "_check_tier", side_effect=lambda *_args: moved.wait(5)
        ):
            tier_handler.on_check_tier_result(item)
            with patch(
                "viseron.components.storage.tier_handler.utcnow",
                return_value=utcnow() + datetime.timedelta(days=1),
            ):
                tier_handler.check_tier()
            moved.set()
            wait_for_check_tier_threads()

        assert send.call_count == 1

    def test_slot_released_if_send_raises(self, vis: MockViseron) -> None:
        """The slot is released if the command never leaves the process."""
        tier_handler = self._make_tier_handler(vis)
        cast(
            "Mock", tier_handler._storage.tier_check_worker_send_command
        ).side_effect = RuntimeError("queue gone")

        with pytest.raises(RuntimeError):
            tier_handler.check_tier()

        assert tier_handler._tier_check_in_progress is False


def test_find_next_tier_segments(vis: Viseron):
    """Test find_next_tier_segments."""
    mock_storage = Mock(spec=Storage)
    mock_camera = Mock()
    mock_camera.identifier = "test_camera"
    mock_camera.config = {
        CONFIG_RECORDER: {
            CONFIG_LOOKBACK: 5,
            CONFIG_CONTINUOUS_RECORDING: True,
            CONFIG_SCHEDULE: None,
        }
    }

    tier_handler_0 = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        _get_tier_config(events=True, continuous=True),
        None,
    )
    tier_handler_1 = SegmentsTierHandler(
        vis,
        mock_camera,
        1,
        "recorder",
        "segments",
        _get_tier_config(events=False, continuous=False),
        None,
    )
    tier_handler_2 = SegmentsTierHandler(
        vis,
        mock_camera,
        2,
        "recorder",
        "segments",
        _get_tier_config(events=True, continuous=False),
        None,
    )

    tier_handler_3 = SegmentsTierHandler(
        vis,
        mock_camera,
        3,
        "recorder",
        "segments",
        _get_tier_config(events=False, continuous=True),
        None,
    )

    mock_camera.identifier = "test_camera"
    mock_storage.camera_tier_handlers = {
        "test_camera": {
            "recorder": [
                {"segments": tier_handler_0},
                {"segments": tier_handler_1},
                {"segments": tier_handler_2},
                {"segments": tier_handler_3},
            ]
        }
    }

    result = find_next_tier_segments(mock_storage, 0, mock_camera, "events")
    assert result == tier_handler_2

    result = find_next_tier_segments(mock_storage, 0, mock_camera, "continuous")
    assert result == tier_handler_3

    result = find_next_tier_segments(mock_storage, 2, mock_camera, "events")
    assert result is None


def test_continuous_enabled_is_structural_only(vis: MockViseron) -> None:
    """continuous_enabled reflects config only, never live schedule state.

    The schedule is applied per-file inside the storage subprocess (see
    get_continuous_files_to_move), not by disabling the whole continuous
    retention path here.
    Disabling it here would route orphan continuous
    files through the events-only force_delete path and destroy already
    -retained footage the moment the schedule closes.
    """
    mock_camera = Mock()
    mock_camera.identifier = "test"
    mock_camera.recorder.lookback = 5
    mock_camera.config = {
        CONFIG_RECORDER: {
            CONFIG_LOOKBACK: 5,
            CONFIG_CONTINUOUS_RECORDING: True,
            CONFIG_SCHEDULE: {
                CONFIG_SCHEDULE_CONTINUOUS: [
                    {"start": "0 22 * * *", "end": "0 6 * * *"}
                ],
                CONFIG_SCHEDULE_TIMEZONE: "UTC",
            },
        }
    }

    tier = _get_tier_config(events=True, continuous=True)
    tier_handler = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        tier,
        None,
    )

    assert tier_handler.continuous_enabled is True
    assert tier_handler._create_dataitem().files_enabled is True


def test_create_dataitem_passes_continuous_schedule_entries(
    vis: MockViseron,
) -> None:
    """_create_dataitem forwards the configured continuous schedule and lookback."""
    mock_camera = Mock()
    mock_camera.identifier = "test"
    mock_camera.recorder.lookback = 7
    schedule_entries = [{"start": "0 22 * * *", "end": "0 6 * * *"}]
    mock_camera.config = {
        CONFIG_RECORDER: {
            CONFIG_LOOKBACK: 7,
            CONFIG_CONTINUOUS_RECORDING: True,
            CONFIG_SCHEDULE: {
                CONFIG_SCHEDULE_CONTINUOUS: schedule_entries,
                CONFIG_SCHEDULE_TIMEZONE: "Europe/Stockholm",
            },
        }
    }

    tier = _get_tier_config(events=True, continuous=True)
    tier_handler = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        tier,
        None,
    )

    item = tier_handler._create_dataitem()
    assert item.continuous_schedule == schedule_entries
    assert item.continuous_schedule_timezone == "Europe/Stockholm"
    assert item.continuous_lookback_seconds == 7


def test_create_dataitem_continuous_schedule_none_when_omitted(
    vis: MockViseron,
) -> None:
    """Omitting the schedule preserves the pre-existing always-on behavior."""
    mock_camera = Mock()
    mock_camera.identifier = "test"
    mock_camera.recorder.lookback = 5
    mock_camera.config = {
        CONFIG_RECORDER: {
            CONFIG_LOOKBACK: 5,
            CONFIG_CONTINUOUS_RECORDING: True,
            CONFIG_SCHEDULE: None,
        }
    }

    tier = _get_tier_config(events=True, continuous=True)
    tier_handler = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        tier,
        None,
    )

    assert tier_handler.continuous_enabled is True
    item = tier_handler._create_dataitem()
    assert item.continuous_schedule is None
    assert item.continuous_schedule_timezone is None
    assert item.files_enabled is True


def test_continuous_enabled_now_false_when_continuous_recording_disabled(
    vis: MockViseron,
) -> None:
    """continuous_recording: false still disables continuous regardless of schedule."""
    mock_camera = Mock()
    mock_camera.identifier = "test"
    mock_camera.config = {
        CONFIG_RECORDER: {
            CONFIG_LOOKBACK: 5,
            CONFIG_CONTINUOUS_RECORDING: False,
            CONFIG_SCHEDULE: None,
        }
    }

    tier_handler = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        _get_tier_config(events=True, continuous=True),
        None,
    )

    assert tier_handler.continuous_enabled is False


def _make_bare_tier_handler(
    handler_class: type[_TierHandlerT],
    vis: MockViseron,
    storage: Mock,
    tier_id: int,
    tier_path: str,
    category: str,
    subcategory: str,
) -> _TierHandlerT:
    """Build a tier handler without starting its watchdog observer."""
    tier_handler = handler_class.__new__(handler_class)
    tier_handler._logger = logging.getLogger(__name__)
    tier_handler._vis = vis
    tier_handler._storage = storage
    tier_handler._camera = Mock(identifier="test")
    tier_handler._tier_id = tier_id
    tier_handler._tier = Tier(path=tier_path)
    tier_handler._category = category
    tier_handler._subcategory = subcategory
    tier_handler.check_tier = Mock()  # type: ignore[method-assign]
    return tier_handler


@pytest.fixture(name="db_storage")
def fixture_db_storage(get_db_session: sessionmaker[Session]) -> Mock:
    """Storage mock backed by the test database."""
    storage = Mock(spec=Storage)
    storage.get_session = get_db_session
    storage.temporary_files_meta = {}
    storage.pending_moves = {}
    return storage


def _create_file(path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as file:
        file.write(b"data")
    return path


def _file_keys(storage: Mock) -> dict[str, int]:
    with storage.get_session() as session:
        rows = session.execute(select(Files.path, Files.file_key)).all()
    return {row.path: row.file_key for row in rows}


def _two_tiers(
    handler_class: type[_TierHandlerT],
    vis: MockViseron,
    storage: Mock,
    tmp_path: Path,
    category: str,
    subcategory: str,
) -> tuple[_TierHandlerT, _TierHandlerT]:
    return (
        _make_bare_tier_handler(
            handler_class,
            vis,
            storage,
            0,
            os.path.join(tmp_path, "tier0"),
            category,
            subcategory,
        ),
        _make_bare_tier_handler(
            handler_class,
            vis,
            storage,
            1,
            os.path.join(tmp_path, "tier1"),
            category,
            subcategory,
        ),
    )


def _tier_file(tier_handler: TierHandler, filename: str) -> str:
    return os.path.join(
        tier_handler.tier.path,
        tier_handler._category,
        tier_handler._subcategory,
        "test",
        filename,
    )


def _start_move(
    vis: MockViseron,
    storage: Mock,
    src_handler: TierHandler,
    dst_handler: TierHandler,
    filename: str,
) -> tuple[str, str]:
    """Run move_file, then replay the copy and delete done by the subprocess."""
    src = _tier_file(src_handler, filename)
    dst = _tier_file(dst_handler, filename)
    move_file(
        vis,
        storage,
        storage.get_session,
        "test",
        src_handler.tier_id,
        src_handler._category,
        src_handler._subcategory,
        src,
        dst,
        dst_handler.tier.path,
        logging.getLogger(__name__),
    )
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy(src, dst)
    os.remove(src)
    return src, dst


def _simulate_move(
    vis: MockViseron,
    storage: Mock,
    src_handler: TierHandler,
    dst_handler: TierHandler,
    filename: str,
    observer_order: tuple[str, str],
) -> None:
    """Run a move and both observers.

    The source and destination observers drain separate event queues, so the
    order in which their callbacks run is not guaranteed.
    """
    src, dst = _start_move(vis, storage, src_handler, dst_handler, filename)
    observers = {
        "created": lambda: dst_handler._on_created(FileCreatedEvent(dst)),
        "deleted": lambda: src_handler._on_deleted(FileDeletedEvent(src)),
    }
    for observer in observer_order:
        observers[observer]()


OBSERVER_ORDERS = [
    pytest.param(("created", "deleted"), id="created_first"),
    pytest.param(("deleted", "created"), id="deleted_first"),
]


@pytest.mark.parametrize("observer_order", OBSERVER_ORDERS)
def test_file_key_survives_move(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    observer_order: tuple[str, str],
) -> None:
    """Test that the destination row inherits the file_key of the source row."""
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    original_key = _file_keys(db_storage)[src]

    _simulate_move(vis, db_storage, tier0, tier1, "1.m4s", observer_order)

    assert _file_keys(db_storage) == {_tier_file(tier1, "1.m4s"): original_key}
    assert db_storage.temporary_files_meta == {}
    assert db_storage.pending_moves == {}


def test_file_key_resolvable_before_destination_is_observed(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that the key still resolves when the source row is deleted first.

    A polled destination tier can observe the new file seconds after the source
    tier observes the delete.
    """
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    original_key = _file_keys(db_storage)[src]

    src, dst = _start_move(vis, db_storage, tier0, tier1, "1.m4s")
    tier0._on_deleted(FileDeletedEvent(src))

    assert _file_keys(db_storage) == {dst: original_key}


@pytest.mark.parametrize("observer_order", OBSERVER_ORDERS)
def test_move_past_a_tier(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    observer_order: tuple[str, str],
) -> None:
    """A file that skips a tier is registered in the tier that it ends up in.

    A tier is skipped when it does not store that type of recording.
    """
    tier0, tier2 = (
        _make_bare_tier_handler(
            TierHandler,
            vis,
            db_storage,
            tier_id,
            os.path.join(tmp_path, f"tier{tier_id}"),
            TIER_CATEGORY_RECORDER,
            TIER_SUBCATEGORY_SEGMENTS,
        )
        for tier_id in (0, 2)
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))

    _simulate_move(vis, db_storage, tier0, tier2, "1.m4s", observer_order)

    with db_storage.get_session() as session:
        rows = session.execute(select(Files.path, Files.tier_id, Files.tier_path)).all()
    assert rows == [(_tier_file(tier2, "1.m4s"), 2, tier2.tier.path)]


@pytest.mark.parametrize("observer_order", OBSERVER_ORDERS)
def test_move_dispatches_file_created(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    observer_order: tuple[str, str],
) -> None:
    """Test that the destination still announces the file once it is observed."""
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    vis.dispatch_event.reset_mock()

    _simulate_move(vis, db_storage, tier0, tier1, "1.m4s", observer_order)

    created_paths = [
        call.args[1].path
        for call in vis.dispatch_event.call_args_list
        if isinstance(call.args[1], EventFileCreated)
    ]
    assert created_paths == [_tier_file(tier1, "1.m4s")]


def _wait_for_lock_waiter(storage: Mock) -> None:
    """Block until a backend is waiting on a database lock."""
    stmt = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with storage.get_session() as session:
            if session.execute(stmt).scalar_one():
                return
        time.sleep(0.01)
    pytest.fail("No backend started waiting on a lock")


def test_hand_over_row_concurrent_with_destination_insert(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that the hand-over does not violate files_path_key.

    The destination observer can insert its row while the source observer hands
    over the source row. Postgres logs every unique violation, even caught ones.
    """
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    original_key = _file_keys(db_storage)[src]
    src, dst = _start_move(vis, db_storage, tier0, tier1, "1.m4s")

    db_errors: list[BaseException] = []

    def on_db_error(context: ExceptionContext) -> None:
        db_errors.append(context.original_exception)

    engine = db_storage.get_session.kw["bind"]
    event.listen(engine, "handle_error", on_db_error)

    inserted = threading.Event()
    release_commit = threading.Event()

    def get_gated_session() -> Session:
        session = db_storage.get_session()
        commit = session.commit

        def gated_commit() -> None:
            inserted.set()
            release_commit.wait(10)
            commit()

        session.commit = gated_commit  # type: ignore[method-assign]
        return session

    dst_storage = Mock(spec=Storage)
    dst_storage.get_session = get_gated_session
    dst_storage.temporary_files_meta = db_storage.temporary_files_meta
    dst_storage.pending_moves = db_storage.pending_moves
    tier1._storage = dst_storage

    created = threading.Thread(target=tier1._on_created, args=(FileCreatedEvent(dst),))
    deleted = threading.Thread(target=tier0._on_deleted, args=(FileDeletedEvent(src),))
    try:
        created.start()
        assert inserted.wait(10)
        deleted.start()
        _wait_for_lock_waiter(db_storage)
    finally:
        release_commit.set()
        created.join(10)
        deleted.join(10)
        event.remove(engine, "handle_error", on_db_error)

    assert not db_errors
    assert _file_keys(db_storage) == {dst: original_key}


def test_failed_move_does_not_hand_over_row(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that the row is not moved to the destination after a failed move."""
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    dst = _tier_file(tier1, "1.m4s")

    move_file(
        vis,
        db_storage,
        db_storage.get_session,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        src,
        dst,
        tier1.tier.path,
        logging.getLogger(__name__),
    )
    callback = db_storage.tier_check_worker_send_command.call_args.kwargs["callback"]
    callback(DataItemMoveFile(cmd="move_file", src=src, dst=dst, error="boom"))
    # The source is later removed by something else, such as retention
    os.remove(src)
    tier0._on_deleted(FileDeletedEvent(src))

    assert not _file_keys(db_storage)


def test_move_file_without_row_only_deletes(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that a file without a database row is deleted instead of moved."""
    src = os.path.join(tmp_path, "tier0", "1.m4s")
    dst = os.path.join(tmp_path, "tier1", "1.m4s")

    move_file(
        vis,
        db_storage,
        db_storage.get_session,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        src,
        dst,
        os.path.join(tmp_path, "tier1"),
        logging.getLogger(__name__),
    )

    # A move sent as well would race the delete in the worker threads
    db_storage.tier_check_worker_send_command.assert_called_once_with(
        DataItemDeleteFile(cmd="delete_file", src=src), callback=None
    )


@pytest.mark.parametrize(
    "retry_failed_moves",
    [pytest.param(True, id="retry"), pytest.param(False, id="no_retry")],
)
def test_move_file_sends_retry_setting(
    vis: MockViseron, db_storage: Mock, tmp_path: Path, retry_failed_moves: bool
) -> None:
    """Test that the subprocess is told what to do with a file it fails to move."""
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    dst = _tier_file(tier1, "1.m4s")

    move_file(
        vis,
        db_storage,
        db_storage.get_session,
        "test",
        0,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
        src,
        dst,
        tier1.tier.path,
        logging.getLogger(__name__),
        retry_failed_moves=retry_failed_moves,
    )

    assert db_storage.tier_check_worker_send_command.call_args.args[0] == (
        DataItemMoveFile(
            cmd="move_file", src=src, dst=dst, retry_failed_moves=retry_failed_moves
        )
    )


def test_atomic_move_events(vis: MockViseron, db_storage: Mock) -> None:
    """Test that a temporary file is only seen as its destination being created."""
    tier = _make_bare_tier_handler(
        TierHandler,
        vis,
        db_storage,
        1,
        "/tier1",
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    tier._event_queue = Queue()
    db_storage.ignored_files = ["init.mp4"]
    tmp = f"/tier1/{TEMP_FILE_PREFIX}1.m4s.abc"

    tier.on_any_event(FileCreatedEvent(tmp))
    tier.on_any_event(FileModifiedEvent(tmp))
    tier.on_any_event(FileMovedEvent(tmp, "/tier1/1.m4s"))
    tier.on_any_event(FileDeletedEvent(tmp))
    # Ignored files are replaced the same way
    tier.on_any_event(FileMovedEvent(tmp, "/tier1/init.mp4"))

    event = tier._event_queue.get_nowait()
    assert isinstance(event, FileCreatedEvent)
    assert event.src_path == "/tier1/1.m4s"
    assert tier._event_queue.empty()


def test_created_file_already_gone(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that a file removed before its created event is handled gets no row."""
    tier = _make_bare_tier_handler(
        TierHandler,
        vis,
        db_storage,
        1,
        os.path.join(tmp_path, "tier1"),
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )

    tier._on_created(FileCreatedEvent(_tier_file(tier, "1.m4s")))

    assert not _file_keys(db_storage)


@pytest.mark.parametrize("observer_order", OBSERVER_ORDERS)
def test_failed_duplicate_move_keeps_file_key(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    observer_order: tuple[str, str],
) -> None:
    """Test that a second move of a file failing does not strip the first of its key.

    A tier check can queue a file again while its move is still pending. The duplicate
    fails on the missing source, possibly before the destination is observed.
    """
    tier0, tier1 = _two_tiers(
        TierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    src = _create_file(_tier_file(tier0, "1.m4s"))
    tier0._on_created(FileCreatedEvent(src))
    original_key = _file_keys(db_storage)[src]
    dst = _tier_file(tier1, "1.m4s")
    observers = {
        "created": lambda: tier1._on_created(FileCreatedEvent(dst)),
        "deleted": lambda: tier0._on_deleted(FileDeletedEvent(src)),
    }

    _start_move(vis, db_storage, tier0, tier1, "1.m4s")
    callback = db_storage.tier_check_worker_send_command.call_args.kwargs["callback"]
    callback(DataItemMoveFile(cmd="move_file", src=src, dst=dst, error="boom"))
    for observer in observer_order:
        observers[observer]()

    assert _file_keys(db_storage) == {dst: original_key}


RECORDING_FILE_MOVERS = [
    pytest.param(
        ThumbnailTierHandler,
        ThumbnailTierHandler.move_thumbnail,
        TIER_SUBCATEGORY_THUMBNAILS,
        "thumbnail_path",
        id="thumbnail",
    ),
    pytest.param(
        EventClipTierHandler,
        EventClipTierHandler.move_event_clip,
        TIER_SUBCATEGORY_EVENT_CLIPS,
        "clip_path",
        id="event_clip",
    ),
]


@pytest.mark.parametrize(
    ("handler_class", "mover", "subcategory", "column"), RECORDING_FILE_MOVERS
)
@pytest.mark.parametrize(
    ("file_tier", "moving_tier", "next_tier", "expected_commands"),
    [
        pytest.param(0, 0, 1, ["move_file"], id="in_tier_is_moved"),
        # Reported again by a later tier check, as some of its segments failed to move
        pytest.param(1, 0, 1, [], id="already_moved_is_left_alone"),
        # Left behind by a failed move, and removed once the recording expires
        pytest.param(0, 1, None, ["delete_file"], id="left_behind_is_deleted"),
    ],
)
def test_move_recording_file(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    handler_class: type[ThumbnailTierHandler | EventClipTierHandler],
    mover: Callable[..., None],
    subcategory: str,
    column: str,
    file_tier: int,
    moving_tier: int,
    next_tier: int | None,
    expected_commands: list[str],
) -> None:
    """Test that the thumbnail and event clip of a recording only move from its tier."""
    tiers = _two_tiers(
        handler_class, vis, db_storage, tmp_path, TIER_CATEGORY_RECORDER, subcategory
    )
    tier_configs = {0: tiers[0].tier, 1: tiers[1].tier, None: None}
    db_storage.camera_requested_files_count = {"test": Mock(filenames=[])}
    path = _create_file(_tier_file(tiers[file_tier], "1.jpg"))
    TierHandler._on_created(tiers[file_tier], FileCreatedEvent(path))
    with db_storage.get_session() as session:
        recording_id = session.execute(
            insert(Recordings)
            .values(
                camera_identifier="test",
                start_time=utcnow(),
                adjusted_start_time=utcnow(),
                **{column: path},
            )
            .returning(Recordings.id)
        ).scalar_one()
        session.commit()

    mover(tiers[moving_tier], recording_id, tier_configs[next_tier])

    commands = [
        call.args[0].cmd
        for call in db_storage.tier_check_worker_send_command.call_args_list
    ]
    assert commands == expected_commands
    assert list(_file_keys(db_storage)) == [path]


def test_new_files_get_distinct_file_keys(
    vis: MockViseron, db_storage: Mock, tmp_path: Path
) -> None:
    """Test that new files get fresh keys, including those with fragmenter meta."""
    tier0 = _make_bare_tier_handler(
        TierHandler,
        vis,
        db_storage,
        0,
        os.path.join(tmp_path, "tier0"),
        TIER_CATEGORY_RECORDER,
        TIER_SUBCATEGORY_SEGMENTS,
    )
    with_meta = _create_file(_tier_file(tier0, "1.m4s"))
    without_meta = _create_file(_tier_file(tier0, "2.m4s"))
    db_storage.temporary_files_meta[with_meta] = FilesMeta(
        orig_ctime=utcnow(), duration=5.0
    )

    tier0._on_created(FileCreatedEvent(with_meta))
    tier0._on_created(FileCreatedEvent(without_meta))

    keys = _file_keys(db_storage)
    assert set(keys) == {with_meta, without_meta}
    assert keys[with_meta] != keys[without_meta]


SNAPSHOT_REFERENCES = [
    pytest.param(
        TIER_SUBCATEGORY_MOTION_DETECTOR,
        Motion,
        {"start_time": datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)},
        id="motion_detector",
    ),
    pytest.param(
        TIER_SUBCATEGORY_OBJECT_DETECTOR,
        Objects,
        {
            "label": "person",
            "confidence": 0.9,
            "width": 1.0,
            "height": 1.0,
            "x1": 0.0,
            "y1": 0.0,
            "x2": 1.0,
            "y2": 1.0,
        },
        id="object_detector",
    ),
    pytest.param(
        TIER_SUBCATEGORY_FACE_RECOGNITION,
        PostProcessorResults,
        {"domain": TIER_SUBCATEGORY_FACE_RECOGNITION, "data": {}},
        id="face_recognition",
    ),
    pytest.param(
        TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
        PostProcessorResults,
        {"domain": TIER_SUBCATEGORY_IMAGE_CLASSIFICATION, "data": {}},
        id="image_classification",
    ),
    pytest.param(
        TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
        PostProcessorResults,
        {"domain": TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION, "data": {}},
        id="license_plate_recognition",
    ),
]

SnapshotModel = type[Motion] | type[Objects] | type[PostProcessorResults]


def _create_snapshot(
    tier_handler: SnapshotTierHandler,
    model: SnapshotModel,
    values: dict[str, Any],
) -> str:
    """Create a snapshot file with a Files row and a detector row referencing it."""
    path = _create_file(_tier_file(tier_handler, "1.jpg"))
    tier_handler._on_created(FileCreatedEvent(path))
    with tier_handler._storage.get_session() as session:
        session.execute(
            insert(model).values(camera_identifier="test", snapshot_path=path, **values)
        )
        session.commit()
    return path


def _snapshot_paths(storage: Mock, model: SnapshotModel) -> list[str]:
    with storage.get_session() as session:
        return list(session.execute(select(model.snapshot_path)).scalars())


def test_snapshot_reference_models_cover_all_snapshot_subcategories() -> None:
    """Test that every snapshot subcategory has a model to re-point on a move."""
    assert set(SNAPSHOT_REFERENCE_MODELS) == {
        subcategory["subcategory"]
        for subcategory in TIER_CATEGORIES[TIER_CATEGORY_SNAPSHOTS]
    }


@pytest.mark.parametrize("observer_order", OBSERVER_ORDERS)
@pytest.mark.parametrize(("subcategory", "model", "values"), SNAPSHOT_REFERENCES)
def test_snapshot_references_follow_move(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    subcategory: str,
    model: SnapshotModel,
    values: dict[str, Any],
    observer_order: tuple[str, str],
) -> None:
    """Test that detector rows are re-pointed, not deleted, when a snapshot moves."""
    tier0, tier1 = _two_tiers(
        SnapshotTierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_SNAPSHOTS,
        subcategory,
    )
    _create_snapshot(tier0, model, values)

    _simulate_move(vis, db_storage, tier0, tier1, "1.jpg", observer_order)

    assert _snapshot_paths(db_storage, model) == [_tier_file(tier1, "1.jpg")]


@pytest.mark.parametrize(("subcategory", "model", "values"), SNAPSHOT_REFERENCES)
def test_snapshot_references_deleted_with_snapshot(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    subcategory: str,
    model: SnapshotModel,
    values: dict[str, Any],
) -> None:
    """Test that detector rows are deleted when their snapshot leaves the last tier."""
    tier0 = _make_bare_tier_handler(
        SnapshotTierHandler,
        vis,
        db_storage,
        0,
        os.path.join(tmp_path, "tier0"),
        TIER_CATEGORY_SNAPSHOTS,
        subcategory,
    )
    path = _create_snapshot(tier0, model, values)

    os.remove(path)
    tier0._on_deleted(FileDeletedEvent(path))

    assert not _snapshot_paths(db_storage, model)


@pytest.mark.parametrize(("subcategory", "model", "values"), SNAPSHOT_REFERENCES)
def test_snapshot_references_untouched_on_move_failure(
    vis: MockViseron,
    db_storage: Mock,
    tmp_path: Path,
    subcategory: str,
    model: SnapshotModel,
    values: dict[str, Any],
) -> None:
    """Test that a failed move leaves detector rows pointing at the source."""
    tier0, tier1 = _two_tiers(
        SnapshotTierHandler,
        vis,
        db_storage,
        tmp_path,
        TIER_CATEGORY_SNAPSHOTS,
        subcategory,
    )
    src = _create_snapshot(tier0, model, values)
    dst = _tier_file(tier1, "1.jpg")

    move_file(
        vis,
        db_storage,
        db_storage.get_session,
        "test",
        0,
        TIER_CATEGORY_SNAPSHOTS,
        subcategory,
        src,
        dst,
        tier1.tier.path,
        logging.getLogger(__name__),
    )
    assert _snapshot_paths(db_storage, model) == [src]

    callback = db_storage.tier_check_worker_send_command.call_args.kwargs["callback"]
    callback(DataItemMoveFile(cmd="move_file", src=src, dst=dst, error="boom"))

    assert _snapshot_paths(db_storage, model) == [src]


@pytest.mark.parametrize(
    ("hour", "active"),
    [pytest.param(12, True, id="inside"), pytest.param(20, False, id="outside")],
)
def test_create_dataitem_schedule_from_a_camera_model(
    vis: MockViseron, hour: int, active: bool
) -> None:
    """The schedule of a camera model can be evaluated by the tier check subprocess."""
    mock_camera = Mock()
    mock_camera.identifier = "test"
    mock_camera.recorder.lookback = 7
    mock_camera.config = camera_config(
        recorder={
            "continuous_recording": True,
            "schedule": {
                "continuous": [{"start": "0 8 * * *", "end": "0 18 * * *"}],
                "timezone": "UTC",
            },
        }
    )
    tier_handler = SegmentsTierHandler(
        vis,
        mock_camera,
        0,
        "recorder",
        "segments",
        _get_tier_config(events=True, continuous=True),
        None,
    )

    # The item is pickled when it is sent to the subprocess
    item = pickle.loads(pickle.dumps(tier_handler._create_dataitem()))  # noqa: S301

    now = datetime.datetime(2026, 1, 1, hour, tzinfo=datetime.timezone.utc)
    assert item.continuous_schedule is not None
    assert item.continuous_schedule_timezone == "UTC"
    assert (
        schedule_active(
            item.continuous_schedule, item.continuous_schedule_timezone, now
        )
        is active
    )


@patch("viseron.components.storage.tier_handler.delete_file")
def test_handle_file_skips_recently_requested_file(
    mock_delete_file: Mock, vis: MockViseron
) -> None:
    """A file a client requested is skipped, whatever tier it currently sits in.

    TieredFileHandler registers the basename of the requested file, and
    handle_file is given the path the file has in its current tier.
    """
    file = "/tmp/tier1/file1"
    tier_1 = Tier(path="/tmp/tier1")
    session = MagicMock()
    logger = MagicMock()
    storage = MagicMock()
    requested = RequestedFilesCount()
    storage.camera_requested_files_count = {"test": requested}
    with requested(os.path.basename(file)):
        handle_file(
            vis,
            session,
            storage,
            "test",
            0,
            TIER_CATEGORY_RECORDER,
            TIER_SUBCATEGORY_SEGMENTS,
            tier_1,
            None,
            file,
            "/tmp/tier1/",
            logger,
        )
    mock_delete_file.assert_not_called()
