"""Tests for the storage utility functions."""

from __future__ import annotations

import builtins
import errno
import os
import shutil
from typing import TYPE_CHECKING
from unittest.mock import patch

import cv2
import numpy as np
import pytest

from viseron.components.storage.util import (
    copy_file_atomic,
    get_device,
    get_mount_point,
    move_file_atomic,
    write_jpeg_atomic,
)

from tests.common import failing_copy, failing_open, replace_across_devices

if TYPE_CHECKING:
    from pathlib import Path

FILE_CONTENT = b"data"


@pytest.fixture(name="src")
def fixture_src(tmp_path: Path) -> Path:
    """Return a source file."""
    src = tmp_path / "temp" / "1.m4s"
    src.parent.mkdir()
    src.write_bytes(FILE_CONTENT)
    return src


@pytest.fixture(name="dst")
def fixture_dst(tmp_path: Path) -> Path:
    """Return the path of a file that already exists in the destination."""
    dst = tmp_path / "tier" / "1.m4s"
    dst.parent.mkdir()
    dst.write_bytes(b"old")
    return dst


def test_copy_file_atomic(src: Path, dst: Path) -> None:
    """The destination is replaced, and the source is kept."""
    copy_file_atomic(str(src), str(dst))

    assert src.read_bytes() == FILE_CONTENT
    assert dst.read_bytes() == FILE_CONTENT
    assert os.listdir(dst.parent) == [dst.name]


def test_move_file_atomic_renames_within_a_device(src: Path, dst: Path) -> None:
    """A rename needs no free space, so it has to work when nothing can be copied."""
    with patch.object(
        shutil, "copyfile", side_effect=failing_copy(OSError(errno.ENOSPC, "Full"))
    ):
        move_file_atomic(str(src), str(dst))

    assert not src.exists()
    assert dst.read_bytes() == FILE_CONTENT


def test_move_file_atomic_copies_across_devices(src: Path, dst: Path) -> None:
    """A file can't be renamed onto another device."""
    with patch.object(os, "replace", side_effect=replace_across_devices()):
        move_file_atomic(str(src), str(dst))

    assert not src.exists()
    assert dst.read_bytes() == FILE_CONTENT
    assert os.listdir(dst.parent) == [dst.name]


def test_move_file_atomic_failed_copy_changes_nothing(src: Path, dst: Path) -> None:
    """The source is kept, and the destination does not see a partial file."""
    with (
        patch.object(os, "replace", side_effect=replace_across_devices()),
        patch.object(
            shutil, "copyfile", side_effect=failing_copy(OSError(errno.ENOSPC, "Full"))
        ),
        pytest.raises(OSError, match="Full"),
    ):
        move_file_atomic(str(src), str(dst))

    assert src.read_bytes() == FILE_CONTENT
    assert dst.read_bytes() == b"old"
    assert os.listdir(dst.parent) == [dst.name]


def test_move_file_atomic_missing_source(src: Path, dst: Path) -> None:
    """A source that is gone is reported as such."""
    src.unlink()

    with pytest.raises(FileNotFoundError):
        move_file_atomic(str(src), str(dst))

    assert dst.read_bytes() == b"old"


def test_write_jpeg_atomic(tmp_path: Path) -> None:
    """The image is saved with the highest quality, in a folder that is created."""
    image = np.random.default_rng(0).integers(0, 255, (32, 32, 3), dtype=np.uint8)
    dst = tmp_path / "snapshots" / "1.jpg"

    write_jpeg_atomic(image, str(dst))

    _, expected = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 100])
    assert dst.read_bytes() == expected.tobytes()
    assert os.listdir(dst.parent) == [dst.name]


def test_write_jpeg_atomic_failure_changes_nothing(dst: Path) -> None:
    """A partial image is not left behind when the disk is full."""
    error = OSError(errno.ENOSPC, "Full")

    with (
        patch.object(builtins, "open", side_effect=failing_open(error)),
        pytest.raises(OSError, match="Full"),
    ):
        write_jpeg_atomic(np.zeros((8, 8, 3), dtype=np.uint8), str(dst))

    assert dst.read_bytes() == b"old"
    assert os.listdir(dst.parent) == [dst.name]


def test_get_device_of_missing_folder() -> None:
    """A folder that is not created yet is on the device of its closest parent."""
    assert get_device("/proc/missing/folder") == os.stat("/proc").st_dev


def test_get_mount_point(tmp_path: Path) -> None:
    """A folder can be on another disk than it looks like, and not be created yet."""
    (tmp_path / "link").symlink_to("/proc")

    assert get_mount_point(f"{tmp_path}/link/missing/folder") == "/proc"
    assert get_mount_point("/") == "/"
