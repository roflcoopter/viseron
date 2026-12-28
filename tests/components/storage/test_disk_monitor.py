"""Tests for the disk monitor."""

from __future__ import annotations

import datetime
import errno
import logging
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest

from viseron.components.storage.binary_sensor import StorageProblemBinarySensor
from viseron.components.storage.config import RecorderTier
from viseron.components.storage.const import (
    COMPONENT as STORAGE_COMPONENT,
    EVENT_STORAGE_STATUS,
    CleanupJobNames,
)
from viseron.components.storage.disk import Disk
from viseron.components.storage.disk_monitor import DiskMonitor, EventStorageStatus
from viseron.components.storage.jobs import CleanupManager

from tests.components.storage.common import (
    Clock,
    FakeDisk,
    as_mock,
    make_segments_handlers,
    mount_disks,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from apscheduler.schedulers.base import Job

    from tests.conftest import MockViseron

MODULE = "viseron.components.storage.disk_monitor"
SEGMENT = "/ssd/segments/test/1.m4s"


@pytest.fixture(name="disks")
def fixture_disks() -> Iterator[dict[str, FakeDisk]]:
    """Mount two disks."""
    disks = {"/ssd": FakeDisk(), "/hdd": FakeDisk()}
    with mount_disks(disks):
        yield disks


@pytest.fixture(name="clock")
def fixture_clock() -> Iterator[Clock]:
    """Control the time."""
    clock = Clock()
    with (
        patch("viseron.components.storage.disk.utcnow", lambda: clock.now),
        patch(f"{MODULE}.utcnow", lambda: clock.now),
    ):
        yield clock


@pytest.fixture(name="disk_monitor")
def fixture_disk_monitor(vis: MockViseron) -> DiskMonitor:
    """Disk monitor that is used by the storage component."""
    storage = as_mock(vis.data[STORAGE_COMPONENT])
    storage.cleanup_manager = Mock(spec=CleanupManager)
    storage.disk_monitor = DiskMonitor(vis, storage)
    storage.disk_monitor.start()
    return storage.disk_monitor


def _tier(path: str) -> RecorderTier:
    return RecorderTier.model_validate(
        {"path": path, "events": {"max_age": {"days": 7}}}
    )


def _run_jobs(vis: MockViseron) -> None:
    """Run the scheduled jobs, including the ones they add."""
    jobs = vis.background_scheduler.get_jobs()
    for job in jobs:
        job.func(*job.args)
    for job in vis.background_scheduler.get_jobs():
        if job not in jobs:
            job.func(*job.args)


def _update_disks(vis: MockViseron, disk_monitor: DiskMonitor) -> list[Job]:
    """Find the disks, and return the jobs that check them."""
    jobs = vis.background_scheduler.get_jobs()
    disk_monitor.update_disks()
    return [job for job in vis.background_scheduler.get_jobs() if job not in jobs]


def _status_events(vis: MockViseron) -> list[EventStorageStatus]:
    return [
        event.args[1]
        for event in vis.dispatch_event.call_args_list
        if event.args[0] == EVENT_STORAGE_STATUS
    ]


def _log_levels(caplog: pytest.LogCaptureFixture) -> list[int]:
    return [record.levelno for record in caplog.records if record.name == MODULE]


def _sensors(vis: MockViseron) -> list[StorageProblemBinarySensor]:
    return [added.args[1] for added in vis.add_entity.call_args_list]


def _monitored_disks(vis: MockViseron) -> list[str]:
    """Return the names of the disks that have got a sensor."""
    return [sensor.extra_attributes["disk"] for sensor in _sensors(vis)]


def _fail_to_save(
    vis: MockViseron, clock: Clock, disk_monitor: DiskMonitor, path: str
) -> None:
    """Fail to save a file for long enough to be a problem."""
    for _ in range(5):
        disk_monitor.report_disk_full(path)
        _run_jobs(vis)
        clock.advance(seconds=10)


@pytest.mark.usefixtures("disks")
def test_groups_tiers_by_disk(vis: MockViseron, disk_monitor: DiskMonitor) -> None:
    """Tiers with different paths can be on the same disk."""
    disk_monitor.add_tier_handlers(
        make_segments_handlers(vis, _tier("/ssd/"), _tier("/ssd/2/"), _tier("/hdd/"))
    )
    _run_jobs(vis)

    assert _monitored_disks(vis) == ["/ssd", "/hdd"]


def test_disk_that_becomes_unreachable(
    vis: MockViseron,
    disks: dict[str, FakeDisk],
    clock: Clock,
    disk_monitor: DiskMonitor,
) -> None:
    """A network mount that is down for a while does not lose its sensor and status."""
    disk_monitor.add_tier_handlers(make_segments_handlers(vis, _tier("/hdd/")))
    _run_jobs(vis)
    (sensor,) = _sensors(vis)
    _fail_to_save(vis, clock, disk_monitor, "/hdd/segments/test/1.m4s")
    assert sensor.is_on is True

    nas = disks.pop("/hdd")
    _run_jobs(vis)
    disks["/hdd"] = nas
    _run_jobs(vis)

    assert _sensors(vis) == [sensor]
    assert sensor.is_on is True


def test_disk_is_replaced(
    vis: MockViseron, disks: dict[str, FakeDisk], disk_monitor: DiskMonitor
) -> None:
    """A mount can appear while Viseron is running, on a folder that is in use."""
    hdd = disks.pop("/hdd")
    disk_monitor.add_tier_handlers(make_segments_handlers(vis, _tier("/ssd/hdd/")))
    _run_jobs(vis)
    (sensor,) = _sensors(vis)
    assert sensor.extra_attributes["disk"] == "/ssd"
    sensor.entity_id = "binary_sensor.storage_ssd_problem"
    jobs = len(vis.background_scheduler.get_jobs())

    disks.clear()
    disks["/ssd/hdd"] = hdd
    with patch.object(vis.states, "unload_entity") as unload_entity:
        _run_jobs(vis)

    unload_entity.assert_called_once_with(sensor.entity_id)
    assert _monitored_disks(vis) == ["/ssd", "/ssd/hdd"]
    assert len(vis.background_scheduler.get_jobs()) == jobs


def test_device_number_is_reused(
    vis: MockViseron, disks: dict[str, FakeDisk], disk_monitor: DiskMonitor
) -> None:
    """The number of a disk that is gone can be given to another one."""
    hdd = disks.pop("/hdd")
    disk_monitor.add_tier_handlers(make_segments_handlers(vis, _tier("/ssd/hdd/")))
    _run_jobs(vis)
    device = disks.pop("/ssd")
    disks["/ssd/hdd"] = hdd
    _run_jobs(vis)

    disks["/ssd/hdd"] = device
    _run_jobs(vis)

    assert _monitored_disks(vis) == ["/ssd", "/ssd/hdd", "/ssd/hdd"]


@pytest.mark.usefixtures("disks")
def test_each_disk_has_its_own_job(vis: MockViseron, disk_monitor: DiskMonitor) -> None:
    """A network mount that is down can make a check hang, but not all of them."""
    ssd, other, hdd = make_segments_handlers(
        vis, _tier("/ssd/"), _tier("/ssd/2/"), _tier("/hdd/")
    )
    disk_monitor.add_tier_handlers([ssd, other, hdd])
    ssd_job, hdd_job = _update_disks(vis, disk_monitor)

    with patch.object(Disk, "check") as check:
        ssd_job.func(*ssd_job.args)
        check.assert_called_once_with([ssd, other])
        hdd_job.func(*hdd_job.args)
        check.assert_called_with([hdd])


@pytest.mark.usefixtures("disks")
@pytest.mark.parametrize(
    ("path", "error", "expected"),
    [
        pytest.param(SEGMENT, errno.ENOSPC, True, id="full"),
        pytest.param(SEGMENT, errno.EDQUOT, True, id="quota"),
        pytest.param(SEGMENT, errno.EACCES, False, id="other_error"),
        pytest.param("/hdd/segments/test/1.m4s", errno.ENOSPC, False, id="other_disk"),
        pytest.param("/tmp/1.m4s", errno.ENOSPC, False, id="unknown_disk"),
        pytest.param(
            "/ssd/segments/test2/1.m4s", errno.ENOSPC, False, id="unknown_camera"
        ),
    ],
)
def test_write_error_is_handled_at_once(
    vis: MockViseron,
    clock: Clock,
    disk_monitor: DiskMonitor,
    path: str,
    error: int,
    expected: bool,
) -> None:
    """The next check could be too late for the file that failed."""
    disk_monitor.add_tier_handlers(
        make_segments_handlers(vis, _tier("/ssd/"), _tier("/hdd/"))
    )
    ssd_job, _ = _update_disks(vis, disk_monitor)
    ssd_job.modify(next_run_time=clock.now + datetime.timedelta(seconds=5))

    disk_monitor.report_write_error(path, OSError(error, "Failed"))

    assert (ssd_job.next_run_time == clock.now) is expected


@pytest.mark.usefixtures("disks")
def test_repeated_write_errors_do_not_pile_up(
    vis: MockViseron, clock: Clock, disk_monitor: DiskMonitor
) -> None:
    """Every camera reports an error each second, but one check is enough."""
    disk_monitor.add_tier_handlers(make_segments_handlers(vis, _tier("/ssd/")))
    (job,) = _update_disks(vis, disk_monitor)

    disk_monitor.report_disk_full(SEGMENT)
    later = clock.now + datetime.timedelta(seconds=5)
    job.modify(next_run_time=later)
    disk_monitor.report_disk_full(SEGMENT)
    assert job.next_run_time == later

    job.func(*job.args)
    disk_monitor.report_disk_full(SEGMENT)
    assert job.next_run_time == clock.now


@pytest.mark.usefixtures("disks")
def test_write_error_during_shutdown(
    vis: MockViseron, disk_monitor: DiskMonitor
) -> None:
    """The jobs are gone before the last files are written."""
    disk_monitor.add_tier_handlers(make_segments_handlers(vis, _tier("/ssd/")))
    disk_monitor.update_disks()
    vis.background_scheduler.remove_all_jobs()

    disk_monitor.report_disk_full(SEGMENT)


@pytest.mark.usefixtures("disks")
def test_problem_is_announced(
    vis: MockViseron,
    clock: Clock,
    disk_monitor: DiskMonitor,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The user is told once when there is a problem, and when it is gone."""
    caplog.set_level(logging.INFO, logger=MODULE)
    run_job = as_mock(vis.data[STORAGE_COMPONENT]).cleanup_manager.run_job
    disk_monitor.add_tier_handlers(
        make_segments_handlers(vis, _tier("/ssd/"), _tier("/hdd/"))
    )
    _run_jobs(vis)
    sensor, other_sensor = _sensors(vis)
    assert sensor.is_on is False
    assert _status_events(vis) == []

    message = "Storage is full. New recordings are not being saved."
    with patch.object(sensor, "set_state") as set_state:
        _fail_to_save(vis, clock, disk_monitor, SEGMENT)
    set_state.assert_called_once_with()
    assert sensor.is_on is True
    assert other_sensor.is_on is False
    assert sensor.extra_attributes == {
        "disk": "/ssd",
        "status": "error",
        "message": message,
        "suggestion": (
            "Free up space on the disk, or lower the limits of the tiers on it."
        ),
    }
    assert _status_events(vis) == [EventStorageStatus("/ssd", "error", "ok", message)]
    vis.dispatch_event.assert_called_with(
        EVENT_STORAGE_STATUS, _status_events(vis)[0], store=False
    )
    run_job.assert_called_once_with(CleanupJobNames.ORPHANED_FILES)
    assert _log_levels(caplog) == [logging.ERROR]
    assert message in caplog.text
    assert "lower the limits" in caplog.text

    caplog.clear()
    clock.advance(minutes=2)
    with patch.object(sensor, "set_state") as set_state:
        _run_jobs(vis)
        _run_jobs(vis)
    set_state.assert_called_once_with()
    assert sensor.is_on is False
    assert _status_events(vis)[1:] == [EventStorageStatus("/ssd", "ok", "error", None)]
    run_job.assert_called_once()
    assert _log_levels(caplog) == [logging.INFO]


@pytest.mark.parametrize(
    ("name", "object_id"),
    [
        pytest.param("/mnt/nas", "storage_mnt_nas_problem", id="folder"),
        pytest.param("/", "storage_root_problem", id="root"),
    ],
)
def test_sensor_name(vis: MockViseron, name: str, object_id: str) -> None:
    """The sensors of different disks can be told apart."""
    sensor = StorageProblemBinarySensor(vis, Disk(name))
    assert sensor.object_id == object_id
    assert sensor.device_class == "problem"
