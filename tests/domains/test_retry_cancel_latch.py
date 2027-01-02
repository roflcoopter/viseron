"""Regression tests for the domain retry cancellation latch.

Defect: ``DomainRegistry.cancel_all_retries`` sets ``cancel_event`` on every
registered domain entry, not only on the ones that are retrying, and no code
path ever clears the event again. ``reload_config`` calls
``cancel_all_retries`` unconditionally, so a single config reload permanently
latches the cancel flag of every untouched domain entry in the registry.

Consequence: when such a domain later raises ``DomainNotReady`` during setup
(e.g. the ffmpeg camera cannot reach the stream and ``setup`` re-raises
``FFprobeError`` as ``DomainNotReady``), ``_setup_single_domain`` interprets
the stale flag as a cancellation and fails the domain immediately, logging
"aborted due to cancellation", instead of waiting ``DOMAIN_RETRY_INTERVAL``
and retrying. The camera is never retried and stays FAILED until Viseron is
restarted or the domain is otherwise unloaded and re-registered.
"""

# pylint: disable=protected-access,redefined-outer-name

import logging
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from viseron.domain_registry import DomainState
from viseron.domains import _setup_single_domain
from viseron.exceptions import DomainNotReady

from tests.common import MockDomainModule
from tests.conftest import MockViseron

if TYPE_CHECKING:
    import pytest as pytest_typing


@pytest.fixture(name="not_ready_then_ready_domain")
def fixture_not_ready_then_ready_domain() -> MockDomainModule:
    """Return a domain module whose first setup raises, second succeeds."""
    return MockDomainModule(
        setup_side_effects=[
            (None, DomainNotReady("Not ready")),
            (True, None),
        ]
    )


@pytest.fixture(name="registered_entry")
def fixture_registered_entry(vis: MockViseron):
    """Register a camera domain and return its registry entry."""
    vis.domain_registry.register(
        component_name="test_comp",
        component_path="viseron.components.test_comp",
        domain="camera",
        identifier="cam1",
        config={},
    )
    entry = vis.domain_registry.get("camera", "cam1")
    assert entry is not None
    return entry


def test_cancel_all_retries_does_not_latch_a_pending_domain(
    vis: MockViseron, registered_entry
) -> None:
    """A domain that is not retrying must not be marked cancelled by a reload.

    reload_config calls cancel_all_retries on every reload, including reloads
    that do not touch this domain at all. Latching its cancel_event here
    disables the DomainNotReady retry for every later setup attempt.
    """
    assert registered_entry.cancel_event.is_set() is False

    vis.domain_registry.cancel_all_retries()

    assert registered_entry.cancel_event.is_set() is False


def test_setup_retries_after_an_unrelated_reload(
    vis: MockViseron,
    registered_entry,
    not_ready_then_ready_domain: MockDomainModule,
    caplog: "pytest_typing.LogCaptureFixture",
) -> None:
    """A pending domain still retries after cancel_all_retries ran.

    Mirrors test_setup_domain_not_ready_retry_success, but with the reload
    performed first. The domain must be retried and load, not be failed on
    the first attempt with "aborted due to cancellation".
    """
    caplog.set_level(logging.INFO)
    # Any config reload runs this unconditionally
    vis.domain_registry.cancel_all_retries()

    with (
        patch("viseron.domains.DOMAIN_RETRY_INTERVAL", 0),
        patch(
            "viseron.components.importlib.import_module",
            return_value=not_ready_then_ready_domain,
        ),
    ):
        result: bool = _setup_single_domain(vis, registered_entry)

    assert result is True
    assert not_ready_then_ready_domain.setup_call_count == 2
    assert registered_entry.state == DomainState.LOADED
    assert "aborted due to cancellation" not in caplog.text


def test_shutdown_still_aborts_the_retry(
    vis: MockViseron,
    registered_entry,
    caplog: "pytest_typing.LogCaptureFixture",
) -> None:
    """Cancellation of an in-flight retry during shutdown is still honoured.

    The minimal fix (clearing cancel_event when a setup attempt starts) must
    not reintroduce a hang or a retry during shutdown: shutdown_event alone
    aborts the retry.
    """
    caplog.set_level(logging.INFO)
    vis.shutdown_event.set()
    mock_domain = MockDomainModule(setup_exception=DomainNotReady("Not ready"))

    with patch(
        "viseron.components.importlib.import_module", return_value=mock_domain
    ):
        result: bool = _setup_single_domain(vis, registered_entry)

    assert result is False
    assert registered_entry.state == DomainState.FAILED
    assert "aborted due to shutdown" in caplog.text
