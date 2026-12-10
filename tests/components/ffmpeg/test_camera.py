"""Tests for viseron.components.ffmpeg.camera."""

from __future__ import annotations

import logging
import multiprocessing as mp
from typing import TYPE_CHECKING, cast
from unittest.mock import MagicMock, patch

import pytest

from viseron.components.ffmpeg.camera import Camera
from viseron.components.ffmpeg.frame_reader import frame_reader_logger_name
from viseron.components.ffmpeg.stream import Stream
from viseron.components.storage.const import COMPONENT as STORAGE_COMPONENT
from viseron.helpers.logs import SensitiveInformationFilter, refresh_child_log_levels
from viseron.watchdog.process_watchdog import ProcessWatchDog
from viseron.watchdog.thread_watchdog import ThreadWatchDog

from tests.components.ffmpeg.common import camera_config

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.conftest import MockViseron

LOGGER_NAME = frame_reader_logger_name("cam")


@pytest.fixture(name="camera")
def camera_fixture() -> Iterator[Camera]:
    """Return a camera with only what the frame reader methods need."""
    camera = object.__new__(Camera)
    camera._identifier = "cam"
    camera._logger = MagicMock()
    camera._mp_context = cast("mp.context.ForkServerContext", mp.get_context())
    camera._frame_queue = None  # type: ignore[assignment]
    camera._capture_frames = MagicMock()
    camera.decode_error = MagicMock()
    camera._frame_reader = None
    camera._frame_relay = None
    camera._check_segment_process_thread = None
    camera.stream = MagicMock()
    camera._config = camera_config()

    registered_processes = ProcessWatchDog.registered_items[:]
    registered_threads = ThreadWatchDog.registered_items[:]
    try:
        yield camera
    finally:
        camera._stop_camera()
        ProcessWatchDog.registered_items[:] = registered_processes
        ThreadWatchDog.registered_items[:] = registered_threads
        logging.getLogger(LOGGER_NAME).setLevel(logging.NOTSET)


def test_create_frame_reader_registers_the_child_log_levels(camera: Camera) -> None:
    """A running frame reader must follow the log level of its camera."""
    frame_reader, _ = camera._create_frame_reader()
    child_log_levels = frame_reader._child_log_levels

    logging.getLogger(LOGGER_NAME).setLevel(logging.DEBUG)
    refresh_child_log_levels()
    # The child is still on the level it started with.
    logging.getLogger(LOGGER_NAME).setLevel(logging.INFO)

    assert (
        child_log_levels.wait_and_apply(  # type: ignore[attr-defined]
            timeout=5,
        )
        is True
    )
    assert logging.getLogger(LOGGER_NAME).level == logging.DEBUG


def test_stop_camera_unregisters_the_child_log_levels(camera: Camera) -> None:
    """A stopped camera must not be kept alive by the registry."""
    camera._frame_reader, _ = camera._create_frame_reader()
    camera._frame_relay = MagicMock()
    child_log_levels = camera._frame_reader._child_log_levels

    camera._stop_camera()
    refresh_child_log_levels()

    assert (
        child_log_levels.wait_and_apply(  # type: ignore[attr-defined]
            timeout=0.01,
        )
        is False
    )


@pytest.fixture(name="configured_camera")
def configured_camera_fixture(vis: MockViseron) -> Iterator[Camera]:
    """Return a camera that is set up from a validated config."""
    config = camera_config(
        name="Front door",
        username="user",
        password="s3cr@t",
        width=1920,
        height=1080,
        fps=30,
        codec="h264",
        audio_codec="aac",
        frame_timeout=20,
        mjpeg_streams={"small": {"width": 100}},
        still_image={"url": "http://camera/still.jpg", "width": 640, "height": 360},
        recorder={
            "lookback": 7,
            "idle_timeout": 8,
            "max_recording_time": 90,
            "schedule": {"timezone": "Europe/Stockholm"},
        },
    )
    vis.data[STORAGE_COMPONENT] = MagicMock(
        **{
            "get_event_clips_path.return_value": "/clips",
            "get_segments_path.return_value": "/segments",
            "get_thumbnails_path.return_value": "/thumbnails",
            "get_snapshots_path.return_value": "/snapshots",
            "get_timelapse_path.return_value": None,
        }
    )

    sensitive_strings = set(SensitiveInformationFilter.sensitive_strings)
    with (
        patch.object(Stream, "create_symlink"),
        patch("viseron.domains.camera.Fragmenter"),
        patch("viseron.domains.camera.recorder.create_directory"),
    ):
        camera = Camera(vis, config, "cam", 1)
    try:
        yield camera
    finally:
        SensitiveInformationFilter.sensitive_strings.intersection_update(
            sensitive_strings
        )


def test_camera_reads_its_config(configured_camera: Camera) -> None:
    """The properties of a camera come from its config."""
    assert configured_camera.name == "Front door"
    assert configured_camera.resolution == (1920, 1080)
    assert configured_camera.mjpeg_streams["small"].width == 100
    assert configured_camera.still_image_configured
    assert configured_camera.still_image_width == 640
    assert configured_camera.still_image_height == 360
    assert configured_camera.as_dict()["still_image"]["refresh_interval"] == 10
    assert configured_camera.recorder.lookback == 7
    assert configured_camera.recorder.idle_timeout == 8
    assert configured_camera.recorder.max_recording_time == 90


@pytest.mark.usefixtures("configured_camera")
def test_camera_password_is_redacted() -> None:
    """The password is redacted from logs, also as it is written in a URL."""
    assert {"s3cr@t", "s3cr%40t"} <= SensitiveInformationFilter.sensitive_strings


def test_camera_logs_the_schedule_timezone(
    caplog: pytest.LogCaptureFixture, request: pytest.FixtureRequest
) -> None:
    """The recorder tells which timezone a schedule is evaluated in."""
    caplog.set_level(logging.INFO)

    request.getfixturevalue("configured_camera")

    assert "using timezone: Europe/Stockholm" in caplog.text


@pytest.mark.parametrize(
    ("seconds_since_frame", "timed_out"),
    [pytest.param(15, False, id="within"), pytest.param(25, True, id="after")],
)
def test_camera_frame_timeout(
    configured_camera: Camera, seconds_since_frame: int, timed_out: bool
) -> None:
    """A connected camera times out after frame_timeout without a frame."""
    configured_camera._connected = True
    with patch("viseron.components.ffmpeg.camera.utcnow") as now:
        now.return_value.timestamp.return_value = (
            configured_camera._poll_timer + seconds_since_frame
        )
        assert configured_camera.poll_method() is timed_out
