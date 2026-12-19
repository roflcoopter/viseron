"""Test the ONVIF PTZ helpers."""

import asyncio
from unittest.mock import AsyncMock, Mock

from viseron.components.onvif.ptz import PTZ
from viseron.domains.camera.const import CONFIG_RECORDER, CONFIG_STORAGE

from tests.common import MockCamera

CONFIG = {CONFIG_RECORDER: {}, CONFIG_STORAGE: None}


def _ptz() -> PTZ:
    """Return a PTZ instance whose ONVIF services are mocked."""
    camera = MockCamera(config=CONFIG)
    ptz = PTZ(camera, Mock(), {}, auto_config=True, media_service=None)
    ptz._onvif_ptz_service = Mock()  # pylint: disable=protected-access
    return ptz


def test_do_patrol_tolerates_a_status_error() -> None:
    """get_status returns False when the ONVIF call fails, not None.

    The patrol must then keep the default position instead of raising
    AttributeError on the response.
    """
    ptz = _ptz()
    ptz.get_status = AsyncMock(return_value=False)
    ptz.absolute_move = AsyncMock(return_value=True)
    ptz._stop_patrol_event.set()  # pylint: disable=protected-access

    asyncio.run(ptz._do_patrol())

    ptz.absolute_move.assert_awaited_once_with(x_position=0.0, y_position=0.0)


def test_full_swing_tolerates_a_status_error() -> None:
    """A full swing is aborted when the camera status cannot be read."""
    ptz = _ptz()
    ptz.get_status = AsyncMock(return_value=False)
    ptz.relative_move = AsyncMock(return_value=True)

    asyncio.run(ptz.full_swing())

    ptz.relative_move.assert_not_awaited()
