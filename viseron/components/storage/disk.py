"""A disk that storage tiers are on."""

from __future__ import annotations

import random
from datetime import timedelta
from enum import Enum
from typing import TYPE_CHECKING, NamedTuple

from viseron.components.storage.tier_handler import SegmentsTierHandler
from viseron.helpers import utcnow

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from viseron.components.storage.tier_handler import TierHandler

# Files have to fail for this long to be a problem, with gaps shorter than the timeout
WRITE_ERROR_PERIOD = timedelta(seconds=30)
WRITE_ERROR_TIMEOUT = timedelta(minutes=2)


class DiskStatus(Enum):
    """The status of a disk."""

    OK = "ok"
    # New files are not saved
    ERROR = "error"


class DiskProblem(NamedTuple):
    """What is wrong with a disk, and what can be done about it."""

    status: DiskStatus
    message: str
    suggestion: str


class Disk:
    """A disk that storage tiers are on.

    name is the folder that the disk is mounted on.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.problem: DiskProblem | None = None
        self.last_write_error: datetime | None = None

        self._first_write_error: datetime | None = None
        self._write_failed = False

    @property
    def status(self) -> DiskStatus:
        """Return the status of the disk."""
        return self.problem.status if self.problem else DiskStatus.OK

    @property
    def message(self) -> str | None:
        """Return what is wrong with the disk."""
        return self.problem.message if self.problem else None

    @property
    def suggestion(self) -> str | None:
        """Return what can be done about the problem."""
        return self.problem.suggestion if self.problem else None

    def report_full(self) -> bool:
        """Remember that a file could not be saved because the disk is full.

        Returns if this is the first time since the last check.
        """
        now = utcnow()
        if (
            self.last_write_error is None
            or now - self.last_write_error >= WRITE_ERROR_TIMEOUT
        ):
            self._first_write_error = now
        self.last_write_error = now
        previously_failed, self._write_failed = self._write_failed, True
        return not previously_failed

    def check(self, tier_handlers: Sequence[TierHandler]) -> None:
        """Check the limits of the tiers if a file could not be saved."""
        write_failed, self._write_failed = self._write_failed, False
        if write_failed:
            # Is otherwise only done when a file is saved. Only one tier of a camera is
            # checked at a time and the others are skipped, so they have to take turns.
            for tier_handler in random.sample(tier_handlers, len(tier_handlers)):
                tier_handler.check_tier()
        self.problem = self._get_problem(tier_handlers)

    def _get_problem(self, tier_handlers: Sequence[TierHandler]) -> DiskProblem | None:
        if (
            self.last_write_error is None
            or self._first_write_error is None
            or utcnow() - self.last_write_error >= WRITE_ERROR_TIMEOUT
            or self.last_write_error - self._first_write_error < WRITE_ERROR_PERIOD
        ):
            return None

        files = "files"
        if any(
            isinstance(tier_handler, SegmentsTierHandler) and tier_handler.first_tier
            for tier_handler in tier_handlers
        ):
            files = "recordings"
        return DiskProblem(
            DiskStatus.ERROR,
            f"Storage is full. New {files} are not being saved.",
            "Free up space on the disk, or lower the limits of the tiers on it.",
        )
