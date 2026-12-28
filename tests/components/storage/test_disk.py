"""Tests for the state of a disk."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from viseron.components.storage.disk import Disk, DiskStatus
from viseron.components.storage.tier_handler import (
    SegmentsTierHandler,
    SnapshotTierHandler,
)

from tests.components.storage.common import Clock, as_mock

if TYPE_CHECKING:
    from collections.abc import Iterator

    from viseron.components.storage.tier_handler import TierHandler


@pytest.fixture(name="clock")
def fixture_clock() -> Iterator[Clock]:
    """Control the time."""
    clock = Clock()
    with patch("viseron.components.storage.disk.utcnow", lambda: clock.now):
        yield clock


def _segments_tier(first_tier: bool = True) -> SegmentsTierHandler:
    return MagicMock(spec=SegmentsTierHandler, first_tier=first_tier)


def _snapshots_tier() -> SnapshotTierHandler:
    return MagicMock(spec=SnapshotTierHandler, first_tier=True)


def test_checks_the_limits_when_files_cannot_be_saved() -> None:
    """A tier checks its limits when a file is saved, which a full disk prevents."""
    tier_handlers = [_segments_tier(), _snapshots_tier()]
    disk = Disk("/segments")

    def _count_checks() -> list[int]:
        disk.check(tier_handlers)
        return [
            as_mock(tier_handler.check_tier).call_count
            for tier_handler in tier_handlers
        ]

    assert _count_checks() == [0, 0]

    disk.report_full()
    assert _count_checks() == [1, 1]
    assert _count_checks() == [1, 1]


def test_tiers_take_turns_to_check_their_limits() -> None:
    """Only one tier of a camera is checked at a time, which has to be any of them."""
    tier_handlers = [_segments_tier(), _snapshots_tier(), _snapshots_tier()]
    checked: list[TierHandler] = []
    for tier_handler in tier_handlers:
        as_mock(tier_handler.check_tier).side_effect = partial(
            checked.append, tier_handler
        )
    disk = Disk("/segments")

    first = set()
    for _ in range(100):
        disk.report_full()
        disk.check(tier_handlers)
        assert len(checked) == len(tier_handlers)
        first.add(checked[0])
        checked.clear()

    assert first == set(tier_handlers)


def test_status_of_failing_writes(clock: Clock) -> None:
    """The user is alerted when files keep failing, until they are saved again.

    A single failure is not worth an alert, since checking the limits can free up
    space in time for the next attempt.
    """
    tier_handlers = [_segments_tier()]
    disk = Disk("/segments")
    statuses = []
    for _ in range(4):
        disk.report_full()
        disk.check(tier_handlers)
        statuses.append(disk.status)
        clock.advance(seconds=10)
    assert statuses == [DiskStatus.OK] * 3 + [DiskStatus.ERROR]
    assert disk.message == "Storage is full. New recordings are not being saved."
    assert disk.suggestion is not None

    clock.advance(seconds=109)
    disk.check(tier_handlers)
    assert disk.status is DiskStatus.ERROR

    clock.advance(seconds=1)
    disk.check(tier_handlers)
    assert disk.status is DiskStatus.OK
    assert disk.message is None
    assert disk.suggestion is None


def test_occasional_write_errors_are_not_a_problem(clock: Clock) -> None:
    """Failures that are far apart do not add up."""
    tier_handlers = [_segments_tier()]
    disk = Disk("/segments")

    for _ in range(3):
        disk.report_full()
        disk.check(tier_handlers)
        assert disk.status is DiskStatus.OK
        clock.advance(minutes=2)


@pytest.mark.parametrize(
    "tier_handlers",
    [
        pytest.param([_snapshots_tier()], id="snapshots"),
        pytest.param([_segments_tier(first_tier=False)], id="last_tier"),
    ],
)
def test_message_without_new_recordings(
    clock: Clock, tier_handlers: list[TierHandler]
) -> None:
    """New recordings are not at risk if they are saved on another disk."""
    disk = Disk("/snapshots")
    disk.report_full()
    clock.advance(seconds=30)
    disk.report_full()
    disk.check(tier_handlers)
    assert disk.message == "Storage is full. New files are not being saved."
