"""Keep track of the disks that the storage tiers are on."""

from __future__ import annotations

import logging
import os
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from apscheduler.jobstores.base import JobLookupError

from viseron.components.storage.binary_sensor import StorageProblemBinarySensor
from viseron.components.storage.const import (
    COMPONENT,
    DISK_FULL_ERRNOS,
    EVENT_STORAGE_STATUS,
    CleanupJobNames,
)
from viseron.components.storage.disk import Disk, DiskStatus
from viseron.components.storage.util import get_device, get_mount_point
from viseron.events import EventData
from viseron.helpers import utcnow

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from apscheduler.schedulers.base import Job

    from viseron import Viseron
    from viseron.components.storage import Storage
    from viseron.components.storage.tier_handler import TierHandler

LOGGER = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 5


@dataclass
class EventStorageStatus(EventData):
    """Event data for when the status of a disk has changed."""

    disk: str
    status: str
    previous_status: str
    message: str | None


class DiskMonitor:
    """Checks the disks that the tiers are on, and tells the user about problems.

    A network mount that is down can make everything that uses it hang. Each disk is
    therefore checked by a job of its own, which is not the one that finds the disks.
    """

    def __init__(self, vis: Viseron, storage: Storage) -> None:
        self._vis = vis
        self._storage = storage
        self._tier_handlers: list[TierHandler] = []
        self._disks: dict[TierHandler, Disk] = {}
        self._devices: dict[int, Disk] = {}
        self._jobs: dict[Disk, Job] = {}
        self._sensors: dict[Disk, StorageProblemBinarySensor] = {}

    def start(self) -> None:
        """Start checking the disks."""
        self._add_job(self.update_disks, CHECK_INTERVAL_SECONDS)

    def _add_job(self, func: Callable, interval: int, *args: Any) -> Job:
        return self._vis.background_scheduler.add_job(
            func,
            "interval",
            args=args,
            seconds=interval,
            max_instances=1,
            coalesce=True,
            next_run_time=utcnow(),
        )

    def add_tier_handlers(self, tier_handlers: Sequence[TierHandler]) -> None:
        """Add the tiers of a camera."""
        self._tier_handlers += tier_handlers

    def update_disks(self) -> None:
        """Find out which disk each tier is on.

        This is done repeatedly, since a mount can appear or disappear at any time.
        """
        disks: dict[TierHandler, Disk] = {}
        for tier_handler in list(self._tier_handlers):
            disk = self._find_disk(tier_handler) or self._disks.get(tier_handler)
            if disk is not None:
                disks[tier_handler] = disk
        if disks == self._disks:
            return

        self._disks = disks
        for disk in list(self._jobs):
            if disk not in disks.values():
                self._remove_disk(disk)
        for disk in _unique(disks.values()):
            if disk not in self._jobs:
                self._add_disk(disk)

    def _find_disk(self, tier_handler: TierHandler) -> Disk | None:
        """Return the disk that a tier is on, or None if it cannot be reached."""
        try:
            device = get_device(tier_handler.path)
            if device not in self._devices:
                self._devices[device] = Disk(get_mount_point(tier_handler.path))
        except OSError as error:
            LOGGER.debug("Failed to find the disk of %s: %s", tier_handler.path, error)
            return None
        return self._devices[device]

    def _add_disk(self, disk: Disk) -> None:
        LOGGER.debug("Monitoring disk %s", disk.name)
        self._sensors[disk] = StorageProblemBinarySensor(self._vis, disk)
        self._vis.add_entity(COMPONENT, self._sensors[disk])
        self._jobs[disk] = self._add_job(self._check_disk, CHECK_INTERVAL_SECONDS, disk)

    def _remove_disk(self, disk: Disk) -> None:
        LOGGER.debug("No longer monitoring disk %s", disk.name)
        self._devices = {
            device: other for device, other in self._devices.items() if other != disk
        }
        with suppress(JobLookupError):
            self._jobs.pop(disk).remove()
        self._vis.states.unload_entity(self._sensors.pop(disk).entity_id)

    def _get_tier_handlers(self, disk: Disk) -> list[TierHandler]:
        return [
            tier_handler for tier_handler, other in self._disks.items() if other == disk
        ]

    def _check_disk(self, disk: Disk) -> None:
        """Check a disk, and tell if its status has changed."""
        previous_problem = disk.problem
        previous_status = disk.status
        disk.check(self._get_tier_handlers(disk))
        if disk.problem == previous_problem:
            return

        self._log_problem(disk)
        if disk.status is DiskStatus.ERROR and previous_status is not DiskStatus.ERROR:
            self._storage.cleanup_manager.run_job(CleanupJobNames.ORPHANED_FILES)
        self._sensors[disk].set_state()
        self._vis.dispatch_event(
            EVENT_STORAGE_STATUS,
            EventStorageStatus(
                disk.name, disk.status.value, previous_status.value, disk.message
            ),
            store=False,
        )

    def _log_problem(self, disk: Disk) -> None:
        if disk.problem is None:
            LOGGER.info("There is enough space on disk %s again", disk.name)
            return
        LOGGER.error(
            "Problem with disk %s: %s %s",
            disk.name,
            disk.message,
            disk.suggestion,
        )

    def report_write_error(self, path: str, error: OSError) -> None:
        """Handle a file that could not be saved."""
        if error.errno in DISK_FULL_ERRNOS:
            self.report_disk_full(path)

    def report_disk_full(self, path: str) -> None:
        """Handle a file that could not be saved because the disk is full.

        The disk is checked at once, so that the next attempt has a chance to succeed.
        """
        tier_handler = _find_tier_handler(self._disks, path)
        if tier_handler is None:
            LOGGER.debug("The disk of %s is full, but it is not monitored", path)
            return
        disk = self._disks[tier_handler]
        if disk.report_full():
            # The jobs are removed before the last files are written on shutdown
            with suppress(JobLookupError):
                self._jobs[disk].modify(next_run_time=utcnow())


def _unique(disks: Iterable[Disk]) -> list[Disk]:
    return list(dict.fromkeys(disks))


def _is_in_folder(path: str, folder: str) -> bool:
    """Return if path is a folder, or anything in it."""
    return os.path.join(path, "").startswith(os.path.join(folder, ""))


def _find_tier_handler(
    tier_handlers: Iterable[TierHandler], path: str
) -> TierHandler | None:
    """Return the tier handler that a file or folder belongs to."""
    for tier_handler in tier_handlers:
        if _is_in_folder(path, tier_handler.path):
            return tier_handler
    return None
