"""Storage component utility functions."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

import cv2

from viseron.components.storage.const import (
    TEMP_FILE_PREFIX,
    TIER_CATEGORY_SNAPSHOTS,
    TIER_SUBCATEGORY_EVENT_CLIPS,
    TIER_SUBCATEGORY_SEGMENTS,
    TIER_SUBCATEGORY_THUMBNAILS,
    TIER_SUBCATEGORY_TIMELAPSE,
)
from viseron.events import EventData

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import TracebackType

    import numpy as np

    from viseron.components.storage.config import Tier
    from viseron.domains.camera import AbstractCamera, FailedCamera
    from viseron.viseron_types import SnapshotDomain


def get_segments_path(tier: Tier, camera: AbstractCamera | FailedCamera) -> str:
    """Get segments path for camera."""
    return os.path.join(tier.path, TIER_SUBCATEGORY_SEGMENTS, camera.identifier)


def get_event_clips_path(tier: Tier, camera: AbstractCamera | FailedCamera) -> str:
    """Get event clips path for camera."""
    return os.path.join(tier.path, TIER_SUBCATEGORY_EVENT_CLIPS, camera.identifier)


def get_thumbnails_path(tier: Tier, camera: AbstractCamera | FailedCamera) -> str:
    """Get thumbnails path for camera."""
    return os.path.join(tier.path, TIER_SUBCATEGORY_THUMBNAILS, camera.identifier)


def get_snapshots_path(
    tier: Tier,
    camera: AbstractCamera | FailedCamera,
    domain: SnapshotDomain,
) -> str:
    """Get snapshots path for camera."""
    return os.path.join(
        tier.path, TIER_CATEGORY_SNAPSHOTS, domain.value, camera.identifier
    )


def get_timelapse_path(tier: Tier, camera: AbstractCamera | FailedCamera) -> str:
    """Get timelapse path for camera."""
    return os.path.join(tier.path, TIER_SUBCATEGORY_TIMELAPSE, camera.identifier)


def get_device(path: str) -> int:
    """Return the device that path is on.

    A folder that has not been created yet is on the device of its closest parent.
    """
    while True:
        try:
            return os.stat(path).st_dev
        except FileNotFoundError:
            parent = os.path.dirname(path)
            if parent == path:
                raise
            path = parent


def get_mount_point(path: str) -> str:
    """Return the folder that the disk of path is mounted on."""
    path = os.path.realpath(path)
    while not os.path.ismount(path):
        path = os.path.dirname(path)
    return path


def _raise_on_size_mismatch(src: str, dst: str) -> None:
    """Raise if a copy is not complete, soft mounts can truncate without an error."""
    src_size, dst_size = os.path.getsize(src), os.path.getsize(dst)
    if src_size != dst_size:
        raise OSError(f"Copied {dst_size} of {src_size} bytes from {src} to {dst}")


@contextlib.contextmanager
def _replace_when_written(dst: str) -> Iterator[str]:
    """Yield a temporary file to write, which then replaces dst.

    A rename is only atomic within a filesystem, so the temporary file has to be next
    to dst. Should it be left behind by a crash, OrphanedFilesCleanup removes it.
    """
    directory, filename = os.path.split(dst)
    os.makedirs(directory, exist_ok=True)
    tmp_dst = os.path.join(
        directory, f"{TEMP_FILE_PREFIX}{filename}.{uuid.uuid4().hex}"
    )
    try:
        yield tmp_dst
        os.replace(tmp_dst, dst)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp_dst)
        raise


def copy_file_atomic(src: str, dst: str) -> None:
    """Copy src to dst so that dst can only be seen complete."""
    with _replace_when_written(dst) as tmp_dst:
        shutil.copyfile(src, tmp_dst)
        _raise_on_size_mismatch(src, tmp_dst)


def move_file_atomic(src: str, dst: str) -> None:
    """Move src to dst so that dst can only be seen complete.

    A rename needs no free space, so src is only copied when it is on another device.
    """
    try:
        os.replace(src, dst)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        copy_file_atomic(src, dst)
        os.remove(src)


def write_jpeg_atomic(image: np.ndarray, dst: str) -> None:
    """Write image to dst so that dst can only be seen complete.

    Raises an OSError on failure, while cv2.imwrite does not tell what went wrong.
    """
    _, jpg = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 100])
    with _replace_when_written(dst) as tmp_dst, open(tmp_dst, "wb") as file:
        file.write(jpg.tobytes())


@dataclass
class EventFile(EventData):
    """Event data for file events."""

    camera_identifier: str
    category: str
    subcategory: str
    file_name: str
    path: str


class EventFileCreated(EventFile):
    """Event data for file created events."""


class EventFileDeleted(EventFile):
    """Event data for file deleted events."""


class RequestedFilesCount:
    """Context manager for keeping track of recently requested files."""

    def __init__(self) -> None:
        self.count = 0
        self.filenames: list[str] = []

    def remove_filename(self, filename: str) -> None:
        """Remove a filename from the list of active filenames."""
        self.filenames.remove(filename)

    def __call__(self, filename: str) -> RequestedFilesCount:
        """Add a filename to the list of active filenames."""
        self.filenames.append(filename)
        timer = threading.Timer(2, self.remove_filename, args=(filename,))
        timer.start()
        return self

    def __enter__(self) -> int:
        """Increment the counter when entering the context."""
        self.count += 1
        return self.count

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Decrement the counter when exiting the context."""
        self.count -= 1
