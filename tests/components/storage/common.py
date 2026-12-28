"""Common helpers for the storage tests."""

from __future__ import annotations

import datetime
import errno
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

from viseron.components.storage.const import (
    CONFIG_RECORDER,
    TIER_CATEGORY_RECORDER,
    TIER_SUBCATEGORY_SEGMENTS,
)
from viseron.components.storage.tier_handler import SegmentsTierHandler
from viseron.domains.camera.const import CONFIG_CONTINUOUS_RECORDING, CONFIG_SCHEDULE
from viseron.helpers import utcnow

from tests.common import MockCamera

if TYPE_CHECKING:
    from collections.abc import Iterator

    from viseron.components.storage.config import RecorderTier

    from tests.conftest import MockViseron


def as_mock(mocked: object) -> Mock:
    """Return a mock as what it is, instead of as what it replaces."""
    assert isinstance(mocked, Mock)
    return mocked


class Clock:
    """A clock that only moves when it is told to."""

    def __init__(self) -> None:
        self.now = utcnow()

    def advance(self, **delta: float) -> None:
        """Move the clock forward."""
        self.now += datetime.timedelta(**delta)


class FakeDisk:
    """A disk that can be mounted."""


@contextmanager
def mount_disks(disks: dict[str, FakeDisk]) -> Iterator[None]:
    """Pretend that disks are mounted on the given folders.

    A path in any other folder is on a disk that cannot be reached.
    """

    def _get_mount_point(path: str) -> str:
        for folder in disks:
            if f"{path}/".startswith(f"{folder}/"):
                return folder
        raise OSError(errno.EHOSTDOWN, "Host is down")

    with (
        patch(
            "viseron.components.storage.disk_monitor.get_device",
            lambda path: id(disks[_get_mount_point(path)]),
        ),
        patch(
            "viseron.components.storage.disk_monitor.get_mount_point", _get_mount_point
        ),
    ):
        yield


def make_segments_handlers(
    vis: MockViseron, *tiers: RecorderTier
) -> list[SegmentsTierHandler]:
    """Return the handlers of the recorder tiers of a camera.

    The folders of the tiers are neither created nor observed.
    """
    camera = MockCamera(
        identifier="test",
        config={
            CONFIG_RECORDER: {
                CONFIG_CONTINUOUS_RECORDING: True,
                CONFIG_SCHEDULE: None,
            }
        },
    )
    with (
        patch("viseron.components.storage.tier_handler.Observer"),
        patch("viseron.components.storage.tier_handler.os.makedirs"),
    ):
        handlers = [
            SegmentsTierHandler(
                vis,
                camera,
                tier_id,
                TIER_CATEGORY_RECORDER,
                TIER_SUBCATEGORY_SEGMENTS,
                tier,
                None,
            )
            for tier_id, tier in enumerate(tiers)
        ]
    return handlers


def wait_for_check_tier_threads() -> None:
    """Wait for the threads that move or delete the files of a tier."""
    for thread in threading.enumerate():
        if thread.name.startswith("storage.tier_handler.check_tier."):
            thread.join(timeout=5)
