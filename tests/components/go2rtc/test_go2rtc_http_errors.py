"""Regression tests for go2rtc HTTP error handling.

Defect: ``Go2RTC.configured_cameras`` and ``Go2RTC.restart`` only catch
``requests.exceptions.ConnectionError``. Every other failure mode of the two
requests calls escapes:

- ``response.raise_for_status()`` raises ``requests.exceptions.HTTPError``
  when go2rtc answers with an error status (e.g. 401 when go2rtc runs with
  HTTP basic auth, or 502 from a proxy while go2rtc restarts).
- ``requests.get``/``post`` raise ``requests.exceptions.ReadTimeout`` when
  go2rtc accepts the connection but stalls (ConnectTimeout is a
  ConnectionError and is handled; ReadTimeout is not).
- ``response.json()`` raises ``requests.exceptions.JSONDecodeError`` when the
  response body is not JSON.

``configured_cameras`` is called from ``AbstractCamera.as_dict`` (via the
``live_stream_available`` property) and from the cameras API, so any of these
exceptions turns the camera endpoints into server errors until go2rtc
answers properly again. The other failure modes should be handled the same
way the ConnectionError case already is: log and return empty data.
"""

# pylint: disable=redefined-outer-name

from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest
import requests

from viseron.components.go2rtc import Go2RTC

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(name="go2rtc")
def fixture_go2rtc(tmp_path: "Path") -> Go2RTC:
    """Return a Go2RTC instance that does not touch the network on init."""
    with (
        patch("viseron.components.go2rtc.GO2RTC_CONFIG", str(tmp_path / "go2rtc.yaml")),
        patch("viseron.components.go2rtc.Go2RTC.restart"),
    ):
        return Go2RTC(Mock(), {"go2rtc": {"streams": {}}})


def _response(status=200, json_error=None):
    """Return a mocked requests response."""
    response = Mock()
    if json_error is not None:
        response.json.side_effect = json_error
    else:
        response.json.return_value = {"cam": {}}
    response.status_code = status
    response.text = "error body"
    if status >= 400:
        response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            f"{status} error", response=response
        )
    else:
        response.raise_for_status.return_value = None
    return response


def _get_side_effect(status=200, json_error=None, get_exception=None):
    """Return a side_effect function for requests.get."""

    def _side_effect(_url, timeout=None):
        if get_exception is not None:
            raise get_exception
        return _response(status=status, json_error=json_error)

    return _side_effect


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"status": 401}, id="http-401-unauthorized"),
        pytest.param({"status": 502}, id="http-502-bad-gateway"),
        pytest.param(
            {
                "json_error": requests.exceptions.JSONDecodeError(
                    "Expecting value", "<html>", 0
                )
            },
            id="non-json-body",
        ),
        pytest.param(
            {
                "get_exception": requests.exceptions.ReadTimeout(
                    "timed out"
                )
            },
            id="read-timeout",
        ),
    ],
)
def test_configured_cameras_tolerates_go2rtc_errors(
    go2rtc: Go2RTC, kwargs: dict
) -> None:
    """HTTP errors, timeouts and non-JSON bodies mean 'no cameras', not a crash.

    Before the fix each of these escapes configured_cameras and propagates
    into AbstractCamera.as_dict, failing the cameras API.
    """
    with patch(
        "viseron.components.go2rtc.requests.get",
        side_effect=_get_side_effect(**kwargs),
    ):
        assert go2rtc.configured_cameras() == []


def test_restart_tolerates_http_error(
    go2rtc: Go2RTC, caplog: "pytest.LogCaptureFixture"
) -> None:
    """A failing restart endpoint is logged, not raised."""
    with patch(
        "viseron.components.go2rtc.requests.post",
        return_value=_response(status=500),
    ):
        assert go2rtc.restart() is None
    assert "Failed to restart go2rtc" in caplog.text


def test_restart_tolerates_read_timeout(
    go2rtc: Go2RTC, caplog: "pytest.LogCaptureFixture"
) -> None:
    """A hanging restart endpoint is logged, not raised."""
    with patch(
        "viseron.components.go2rtc.requests.post",
        side_effect=requests.exceptions.ReadTimeout("timed out"),
    ):
        assert go2rtc.restart() is None
    assert "Failed to restart go2rtc" in caplog.text
