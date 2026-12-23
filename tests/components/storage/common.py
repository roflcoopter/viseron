"""Common helpers for the storage tests."""

from __future__ import annotations

import threading
from unittest.mock import Mock


def as_mock(mocked: object) -> Mock:
    """Return a mock as what it is, instead of as what it replaces."""
    assert isinstance(mocked, Mock)
    return mocked


def wait_for_check_tier_threads() -> None:
    """Wait for the threads that move or delete the files of a tier."""
    for thread in threading.enumerate():
        if thread.name.startswith("storage.tier_handler.check_tier."):
            thread.join(timeout=5)
