"""Tests for the ONVIF Device (Core) service."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from viseron.components.onvif.const import (
    CONFIG_DEVICE_DATETIME_TYPE,
    CONFIG_DEVICE_DAYLIGHT_SAVINGS,
    CONFIG_DEVICE_TIMEZONE,
)
from viseron.components.onvif.device import Device

TIMEZONE = "CET-1CEST,M3.5.0,M10.5.0/3"


def _make_device(config: dict) -> Device:
    """Create a Device instance with a mocked ONVIF device service."""
    camera = MagicMock()
    camera.identifier = "cam"
    device = Device(
        camera=camera,
        client=MagicMock(),
        config=config,
        auto_config=False,
    )
    device._onvif_device_service = MagicMock()  # noqa: SLF001
    return device


def test_apply_config_sends_timezone_once_wrapped() -> None:
    """apply_config must not wrap the timezone in {"TZ": ...} twice.

    `Device.set_system_date_and_time` expects a plain timezone string and
    wraps it in the ONVIF TimeZone structure itself. apply_config passed an
    already wrapped {"TZ": ...} dict, producing
    TimeZone={"TZ": {"TZ": ...}} on the wire, which the camera rejects.
    """
    device = _make_device(
        {
            CONFIG_DEVICE_DATETIME_TYPE: "NTP",
            CONFIG_DEVICE_DAYLIGHT_SAVINGS: True,
            CONFIG_DEVICE_TIMEZONE: TIMEZONE,
        }
    )

    assert asyncio.run(device.apply_config()) is True

    device._onvif_device_service.SetSystemDateAndTime.assert_called_once()  # noqa: SLF001
    kwargs = device._onvif_device_service.SetSystemDateAndTime.call_args.kwargs  # noqa: SLF001
    assert kwargs["DateTimeType"] == "NTP"
    assert kwargs["DaylightSavings"] is True
    assert kwargs["TimeZone"] == {"TZ": TIMEZONE}
