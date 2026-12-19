"""Tests for viseron.components.storage.jobs."""

from __future__ import annotations

import datetime
import logging
import os
import pickle
import tempfile
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from viseron.components.storage.jobs import (
    BaseTableCleanupJob,
    CleanupJobConfig,
    EmptyFoldersCleanup,
    OrphanedDatabaseFilesCleanup,
    OrphanedEventClipsCleanup,
    OrphanedFilesCleanup,
    OrphanedThumbnailsCleanup,
)
from viseron.components.storage.models import Base, Files, Motion
from viseron.exceptions import DomainNotRegisteredError
from viseron.helpers import utcnow
from viseron.viseron_types import SnapshotDomain

if TYPE_CHECKING:
    from collections.abc import Iterator

    from viseron.components.storage.jobs import BaseCleanupJob

ALL_PATHS = [
    "/clips",
    "/segments",
    "/thumbnails",
    "/timelapse",
    *[f"/snapshots/{domain.value}" for domain in SnapshotDomain],
]


def _storage() -> MagicMock:
    """Return a storage that resolves one path per kind of file."""
    storage = MagicMock()
    storage.ignored_files = ["init.mp4"]
    storage.get_event_clips_path.return_value = ["/clips"]
    storage.get_segments_path.return_value = ["/segments"]
    storage.get_thumbnails_path.return_value = ["/thumbnails"]
    storage.get_timelapse_path.return_value = ["/timelapse"]
    storage.get_snapshots_path.side_effect = lambda _camera, domain, **_kwargs: [
        f"/snapshots/{domain.value}"
    ]
    return storage


def _vis() -> MagicMock:
    """Return a Viseron instance with a single camera."""
    vis = MagicMock()
    vis.get_registered_identifiers.return_value = {"camera": MagicMock()}
    return vis


@pytest.fixture(name="storage_dir")
def fixture_storage_dir() -> Iterator[str]:
    """Return a temporary storage directory."""
    with tempfile.TemporaryDirectory() as storage_dir:
        yield storage_dir


def test_config_is_picklable() -> None:
    """The config crosses a forkserver boundary, so it must pickle."""
    config = CleanupJobConfig(
        name="cleanup_test",
        paths=["/clips"],
        ignored_files=frozenset({"init.mp4"}),
        sensitive_strings=("hunter2",),
        log_level=logging.INFO,
    )
    assert pickle.loads(pickle.dumps(config)) == config  # noqa: S301


@pytest.mark.parametrize(
    ("job_class", "expected_paths"),
    [
        pytest.param(OrphanedFilesCleanup, ALL_PATHS, id="orphaned_files"),
        pytest.param(EmptyFoldersCleanup, ALL_PATHS, id="empty_folders"),
        pytest.param(
            OrphanedThumbnailsCleanup, ["/thumbnails"], id="orphaned_thumbnails"
        ),
        pytest.param(OrphanedEventClipsCleanup, ["/clips"], id="orphaned_clips"),
        pytest.param(OrphanedDatabaseFilesCleanup, [], id="orphaned_db_files"),
    ],
)
def test_paths_are_resolved_in_the_parent(
    job_class: type[BaseCleanupJob], expected_paths: list[str]
) -> None:
    """The child can't reach the cameras, so the parent resolves their paths."""
    job = job_class(_vis(), _storage(), CronTrigger(hour=0))
    assert job._get_paths() == expected_paths


def test_no_paths_without_cameras() -> None:
    """Jobs must not fail before any camera has been registered."""
    vis = MagicMock()
    vis.get_registered_identifiers.side_effect = DomainNotRegisteredError("camera")
    job = OrphanedFilesCleanup(vis, _storage(), CronTrigger(hour=0))
    assert job._get_paths() == []


def test_run_executes_the_job_in_a_child_process(storage_dir: str) -> None:
    """The empty folders job needs no database, so the whole round trip can run."""
    empty_folder = os.path.join(storage_dir, "empty")
    os.makedirs(empty_folder)
    kept_folder = os.path.join(storage_dir, "kept")
    os.makedirs(kept_folder)
    with open(os.path.join(kept_folder, "file"), "w", encoding="utf-8") as file:
        file.write("content")
    storage = _storage()
    storage.get_event_clips_path.return_value = [storage_dir]
    storage.get_segments_path.return_value = []
    storage.get_thumbnails_path.return_value = []
    storage.get_timelapse_path.return_value = None
    storage.get_snapshots_path.side_effect = None
    storage.get_snapshots_path.return_value = []
    job = EmptyFoldersCleanup(_vis(), storage, CronTrigger(hour=0))

    job.run()

    assert not os.path.exists(empty_folder)
    assert os.path.exists(kept_folder)
    assert job.running is False


def test_batch_delete_orphaned_keeps_rows_without_snapshot() -> None:
    """A row that never had a snapshot is not orphaned.

    Motion events triggered without a frame (an MQTT motion sensor, for example)
    are inserted with a NULL snapshot_path, and the events API serves them
    without a snapshot. Only rows whose snapshot file is gone are orphaned.
    """
    engine = create_engine("sqlite://")
    # SQLite cannot render the file_key sequence default nor the UTCNow server
    # defaults; the mirror only needs the plain columns, so the defaults are
    # dropped for the DDL and restored
    saved_defaults = []
    for table in Base.metadata.tables.values():
        for column in table.columns:
            if (
                column.server_default is not None
                and column.server_default.arg is not None
                and not isinstance(column.server_default.arg, str)
            ):
                saved_defaults.append((column, column.server_default))
                column.server_default = None
    try:
        Base.metadata.create_all(engine)
    finally:
        for column, default in saved_defaults:
            column.server_default = default
    get_session = sessionmaker(bind=engine)
    old = utcnow() - datetime.timedelta(days=1)
    kept_path = "/snapshots/motion_detector/cam/kept.jpg"

    with get_session() as session:
        session.add(
            Files(
                file_key=1,
                tier_id=0,
                tier_path="/",
                camera_identifier="cam",
                category="snapshots",
                subcategory="motion_detector",
                path=kept_path,
                directory="/snapshots/motion_detector/cam",
                filename="kept.jpg",
                size=10,
                orig_ctime=old,
            )
        )
        session.add(
            Motion(
                camera_identifier="cam",
                start_time=old,
                snapshot_path=None,
                created_at=old,
            )
        )
        session.add(
            Motion(
                camera_identifier="cam",
                start_time=old,
                snapshot_path=kept_path,
                created_at=old,
            )
        )
        session.add(
            Motion(
                camera_identifier="cam",
                start_time=old,
                snapshot_path="/snapshots/motion_detector/cam/gone.jpg",
                created_at=old,
            )
        )
        session.commit()

    def ignore_progress(message: str) -> None:
        """Ignore the progress log of the real implementation."""
        _ = message

    runner = SimpleNamespace(
        kill_event=threading.Event(),
        name="orphaned_motion_test",
        log_progress=ignore_progress,
    )
    with get_session() as session:
        BaseTableCleanupJob.batch_delete_orphaned(
            runner, session, Motion, Motion.snapshot_path
        )

    with get_session() as session:
        remaining = set(session.execute(select(Motion.snapshot_path)).scalars())
    assert remaining == {None, kept_path}
