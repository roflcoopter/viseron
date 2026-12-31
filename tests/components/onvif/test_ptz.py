"""Tests for the ONVIF PTZ service."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from viseron.components.onvif.const import (
    CONFIG_PTZ_MAX_PAN,
    CONFIG_PTZ_MAX_TILT,
    CONFIG_PTZ_MIN_PAN,
    CONFIG_PTZ_MIN_TILT,
)
from viseron.components.onvif.ptz import PTZ


def _fake_status(pan: float, tilt: float):
    """Return a fake PTZ status response."""
    return SimpleNamespace(
        Position=SimpleNamespace(
            PanTilt=SimpleNamespace(x=pan, y=tilt),
            Zoom=SimpleNamespace(x=1.0),
        ),
    )


def _make_ptz(config: dict) -> PTZ:
    """Create a PTZ instance with mocked services."""
    camera = MagicMock()
    camera.identifier = "cam"
    ptz = PTZ(
        camera=camera,
        client=MagicMock(),
        config=config,
        auto_config=False,
        media_service=MagicMock(),
    )
    return ptz


def _run_single_swing(ptz: PTZ, pan: float, tilt: float):
    """Run one patrol swing and return the is_left argument it was called with."""
    swing_calls = []

    async def _fake_swing(*, is_left, **_kwargs):
        swing_calls.append(is_left)
        # Stop the patrol loop after the first swing
        ptz._stop_patrol_event.set()  # noqa: SLF001

    ptz.get_status = AsyncMock(return_value=_fake_status(pan, tilt))
    ptz.full_swing = AsyncMock(side_effect=_fake_swing)
    ptz.absolute_move = AsyncMock(return_value=True)

    asyncio.run(
        ptz._do_patrol(  # noqa: SLF001
            step_size=0.3,
            step_sleep_time=0,
            sleep_after_swing=0,
        )
    )
    return swing_calls


@pytest.mark.parametrize(
    ("min_pan", "max_pan", "pan", "expected_is_left"),
    [
        # Pan limit of 0 is valid: the camera is closer to the max limit, so it
        # should swing towards the min limit first
        (0, 100, 80, True),
        # Max pan limit of 0 is valid: the camera is closer to the min limit,
        # so it should swing towards the max limit first
        (-100, 0, -80, False),
        # Both limits non-zero: more room towards min, swing left first
        (-100, 100, 50, True),
    ],
)
def test_patrol_swing_direction_respects_zero_limits(
    min_pan: float, max_pan: float, pan: float, expected_is_left: bool
) -> None:
    """Patrol starts swinging towards the limit with the most room, even at 0.

    A pan limit of 0 is a perfectly valid FOV boundary, but the direction
    decision treated it as "no limit configured" and fell back to a distance
    of 0, picking the wrong swing direction.
    """
    ptz = _make_ptz(
        {
            CONFIG_PTZ_MIN_PAN: min_pan,
            CONFIG_PTZ_MAX_PAN: max_pan,
            CONFIG_PTZ_MIN_TILT: -10,
            CONFIG_PTZ_MAX_TILT: 10,
        }
    )

    swing_calls = _run_single_swing(ptz, pan=pan, tilt=0)

    assert len(swing_calls) == 1
    assert swing_calls[0] is expected_is_left
