"""Tests for the snapshot endpoint's use_last_snapshot_on_error cache."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from viseron.components.webserver.api.v1.camera import CameraAPIHandler
from viseron.domains.camera.const import CONFIG_USE_LAST_SNAPSHOT_ON_ERROR

if TYPE_CHECKING:
    from viseron.domains.camera import AbstractCamera


class _SnapshotHandlerStub:
    """Provide the attributes CameraAPIHandler.get_snapshot uses from self."""

    def __init__(self, camera: AbstractCamera) -> None:
        self._camera = camera  # noqa: SLF001
        self.request_arguments = {"width": -1, "height": -1}
        self.success_calls: list[Any] = []
        self.error_calls: list[HTTPStatus] = []

    async def run_in_executor(self, func, *args):
        return func(*args)

    def _get_camera(self, _camera_identifier, failed=None):
        return self._camera

    def response_error(self, status, reason=None):
        self.error_calls.append(status)

    async def response_success(self, response=None, headers=None):
        self.success_calls.append(response)


def _still_camera() -> MagicMock:
    """Return a camera with a still-image URL and the fallback option on."""
    camera = MagicMock()
    camera.still_image_configured = True
    camera.still_image = {CONFIG_USE_LAST_SNAPSHOT_ON_ERROR: True}
    return camera


async def _fetch_and_fall_back() -> None:
    """Verify a transient still-image failure does not poison the fallback cache.

    _snapshot_from_url returns None (without raising) when the camera answers
    a still-image request with a non-200 status; caching that None would
    destroy the last good frame and the next failure would serve a 500
    instead of it.
    """
    camera = _still_camera()
    handler = _SnapshotHandlerStub(camera)

    handler._snapshot_from_url = lambda _camera: None  # noqa: SLF001
    await CameraAPIHandler.get_snapshot(handler, "cam")

    assert handler.error_calls == [HTTPStatus.INTERNAL_SERVER_ERROR]
    assert CameraAPIHandler.camera_snapshots["cam"] == b"GOOD-FRAME"

    # A subsequent hard failure serves the cached frame
    def _raise(_camera: AbstractCamera) -> bytes:
        raise RuntimeError("camera down")

    handler._snapshot_from_url = _raise  # noqa: SLF001
    await CameraAPIHandler.get_snapshot(handler, "cam")
    assert handler.success_calls == [b"GOOD-FRAME"]


def test_snapshot_cache_keeps_last_good_frame_on_none() -> None:
    """Run the transient-failure fallback flow."""
    CameraAPIHandler.camera_snapshots.clear()
    CameraAPIHandler.camera_snapshots["cam"] = b"GOOD-FRAME"
    try:
        asyncio.run(_fetch_and_fall_back())
    finally:
        CameraAPIHandler.camera_snapshots.clear()
