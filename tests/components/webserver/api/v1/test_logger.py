
"""Tests for the Logger API handler."""

from __future__ import annotations

import datetime
import os
import time
from zoneinfo import ZoneInfo

import pytest

from viseron.components.webserver.api.v1.logger import _parse_log_line


@pytest.mark.skipif(
    not hasattr(time, "tzset"),
    reason="time.tzset() is not available on this platform",
)
def test_parse_log_line_handles_dst_correctly(monkeypatch):
    """Test that log timestamps use the correct timezone offset for their date."""
    monkeypatch.setenv("TZ", "Europe/Helsinki")
    time.tzset()

    try:
        winter_line = (
            "2024-01-15 12:00:00.000 [INFO    ] "
            "[test] - Winter log"
        )
        summer_line = (
            "2024-07-15 12:00:00.000 [INFO    ] "
            "[test] - Summer log"
        )

        winter_result = _parse_log_line(winter_line, 0)
        summer_result = _parse_log_line(summer_line, 1)

        winter_expected = datetime.datetime(
            2024, 1, 15, 12, 0, tzinfo=ZoneInfo("Europe/Helsinki")
        )
        summer_expected = datetime.datetime(
            2024, 7, 15, 12, 0, tzinfo=ZoneInfo("Europe/Helsinki")
        )

        assert winter_result["timestamp_unix_ms"] == int(
            winter_expected.timestamp() * 1000
        )
        assert summer_result["timestamp_unix_ms"] == int(
            summer_expected.timestamp() * 1000
        )
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()
