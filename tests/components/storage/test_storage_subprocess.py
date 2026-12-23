"""Test the storage subprocess helpers."""

from __future__ import annotations

import datetime
import threading
from contextlib import suppress
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock, patch

import pytest

from viseron.components.storage.check_tier import Worker
from viseron.components.storage.storage_subprocess import (
    DataItem,
    DataItemDeleteFile,
    DataItemMoveFile,
    DedupCheckQueue,
    start_workers,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

MODULE = "viseron.components.storage.storage_subprocess"


def _make_item(
    camera_identifier: str = "test",
    subcategory: str = "segments",
    callback_id: str | None = "1",
) -> DataItem:
    """Create a check_tier DataItem for tests."""
    return DataItem(
        cmd="check_tier",
        camera_identifier=camera_identifier,
        tier_id=0,
        category="recorder",
        subcategories=[subcategory],
        throttle_period=datetime.timedelta(seconds=0),
        max_bytes=0,
        min_age=datetime.timedelta(seconds=0),
        max_age=datetime.timedelta(seconds=0),
        min_bytes=0,
        drain=False,
        callback_id=callback_id,
    )


class TestDedupCheckQueue:
    """Test DedupCheckQueue."""

    def test_dedupes_by_throttle_key(self) -> None:
        """Only the most recent job for a throttle_key is kept."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        first = _make_item(callback_id="1")
        second = _make_item(callback_id="2")
        queue.put(first)
        queue.put(second)

        assert queue.qsize() == 1
        assert queue.get(timeout=1) is second

    def test_superseded_job_is_acknowledged(self) -> None:
        """A superseded job is returned so the parent can release its callback."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        first = _make_item(callback_id="1")
        second = _make_item(callback_id="2")
        queue.put(first)
        queue.put(second)

        acked = output_queue.get(timeout=1)
        assert acked is first
        assert acked.callback_id == "1"
        # data is None so on_check_tier_result treats it as a no-op reply.
        assert acked.data is None
        # Only the superseded job is acknowledged, the live one is not.
        with pytest.raises(Empty):
            output_queue.get_nowait()

    def test_no_ack_without_callback_id(self) -> None:
        """Jobs sent without a callback need no acknowledgement."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        queue.put(_make_item(callback_id=None))
        queue.put(_make_item(callback_id=None))

        assert queue.qsize() == 1
        with pytest.raises(Empty):
            output_queue.get_nowait()

    def test_every_superseded_job_is_acknowledged(self) -> None:
        """A burst of duplicates leaks no callbacks."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        total = 50
        for i in range(total):
            queue.put(_make_item(callback_id=str(i)))

        # One job remains queued, every other one was acknowledged, so all
        # callback ids are accounted for exactly once.
        assert queue.qsize() == 1
        remaining = queue.get(timeout=1)
        acked_ids = []
        while True:
            try:
                acked_ids.append(output_queue.get_nowait().callback_id)
            except Empty:
                break

        assert sorted([*acked_ids, remaining.callback_id], key=int) == [
            str(i) for i in range(total)
        ]

    def test_distinct_keys_are_not_deduped(self) -> None:
        """Jobs with different throttle_keys coexist and are not acknowledged."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        queue.put(_make_item(camera_identifier="cam1", callback_id="1"))
        queue.put(_make_item(camera_identifier="cam2", callback_id="2"))
        queue.put(_make_item(subcategory="thumbnails", callback_id="3"))

        assert queue.qsize() == 3
        with pytest.raises(Empty):
            output_queue.get_nowait()

    def test_fifo_order_preserved_across_keys(self) -> None:
        """Jobs for distinct keys are returned in arrival order."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        queue.put(_make_item(camera_identifier="cam1", callback_id="1"))
        queue.put(_make_item(camera_identifier="cam2", callback_id="2"))

        assert queue.get(timeout=1).camera_identifier == "cam1"
        assert queue.get(timeout=1).camera_identifier == "cam2"

    def test_replacement_moves_to_tail(self) -> None:
        """A replacement is processed after keys that arrived before it."""
        output_queue: Queue = Queue()
        queue = DedupCheckQueue(output_queue)

        queue.put(_make_item(camera_identifier="cam1", callback_id="1"))
        queue.put(_make_item(camera_identifier="cam2", callback_id="2"))
        # Supersedes cam1, which should now be processed after cam2.
        queue.put(_make_item(camera_identifier="cam1", callback_id="3"))

        assert queue.get(timeout=1).camera_identifier == "cam2"
        assert queue.get(timeout=1).camera_identifier == "cam1"

    def test_get_raises_empty_on_timeout(self) -> None:
        """Get raises queue.Empty when no job arrives in time."""
        queue = DedupCheckQueue(Queue())

        with pytest.raises(Empty):
            queue.get(timeout=0.01)


class StoppableQueue(Queue):
    """A queue that ends the threads that use it when the test is done."""

    def __init__(self, stopped: threading.Event) -> None:
        super().__init__()
        self._stopped = stopped

    def get(self, block: bool = True, timeout: float | None = None) -> Any:
        """Return the next item."""
        if self._stopped.is_set():
            raise SystemExit
        return super().get(block, timeout)


class StoppableThread(threading.Thread):
    """A thread that can be ended by a StoppableQueue."""

    def run(self) -> None:
        """Run the target."""
        with suppress(SystemExit):
            super().run()


@pytest.fixture(name="stopped")
def fixture_stopped() -> Iterator[threading.Event]:
    """Return an event that ends the threads of the subprocess when it is set."""
    stopped = threading.Event()
    with (
        patch(f"{MODULE}.Queue", lambda: StoppableQueue(stopped)),
        patch(f"{MODULE}.RestartableThread", StoppableThread),
    ):
        yield stopped
    stopped.set()


def _move(number: int) -> DataItemMoveFile:
    return DataItemMoveFile(
        cmd="move_file", src=f"/ssd/{number}.m4s", dst=f"/nas/{number}.m4s"
    )


def _delete(number: int) -> DataItemDeleteFile:
    return DataItemDeleteFile(cmd="delete_file", src=f"/ssd/{number}.m4s")


def _hang_on(
    jobs: list[DataItem | DataItemMoveFile | DataItemDeleteFile],
    hangs: threading.Semaphore,
    stopped: threading.Event,
) -> Callable[[DataItem | DataItemMoveFile | DataItemDeleteFile], None]:
    """Return a work_input that does not finish some of the jobs until it is stopped."""

    def work_input(item: DataItem | DataItemMoveFile | DataItemDeleteFile) -> None:
        if item in jobs:
            hangs.release()
            stopped.wait()

    return work_input


CHECKS = [_make_item(camera_identifier=f"camera_{number}") for number in range(10)]
MOVES = [_move(number) for number in range(10)]


@pytest.mark.parametrize(
    ("hanging", "hanging_workers", "job"),
    [
        pytest.param(CHECKS, 4, _move(10), id="move_and_checks"),
        pytest.param(CHECKS, 4, _delete(10), id="delete_and_checks"),
        pytest.param(MOVES, 5, _delete(10), id="delete_and_moves"),
        pytest.param([_move(0)], 1, _move(1), id="simultaneous_moves"),
        pytest.param([_delete(0)], 1, _delete(1), id="simultaneous_deletes"),
    ],
)
def test_job_is_not_blocked(
    stopped: threading.Event,
    hanging: list[DataItem | DataItemMoveFile | DataItemDeleteFile],
    hanging_workers: int,
    job: DataItemMoveFile | DataItemDeleteFile,
) -> None:
    """Files are deleted even if all moves hang because the next tier is down.

    A tier check can take tens of seconds, which must not block the files either.
    """
    hangs = threading.Semaphore(0)
    worker = Mock(spec=Worker, work_input=_hang_on(hanging, hangs, stopped))
    process_queue = StoppableQueue(stopped)
    output_queue: Queue = Queue()
    for item in hanging:
        process_queue.put(item)

    start_workers(worker, 4, process_queue, output_queue)
    assert all(hangs.acquire(timeout=2) for _ in range(hanging_workers))
    process_queue.put(job)

    assert output_queue.get(timeout=2) is job
