"""Storage component constants."""

from __future__ import annotations

import errno
import os
from enum import Enum
from typing import Any, Final

from sqlalchemy import create_engine, make_url

COMPONENT: Final = "storage"

TEMP_FILE_PREFIX: Final = ".viseron-tmp-"

DISK_FULL_ERRNOS: Final = (errno.ENOSPC, errno.EDQUOT)


def _database_url(url: str) -> str:
    """Pin plain postgresql:// URLs to psycopg2, the driver Viseron ships."""
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        # SQLAlchemy 2.1 changed the default postgresql driver to psycopg 3
        parsed = parsed.set(drivername="postgresql+psycopg2")
    return parsed.render_as_string(hide_password=False)


DATABASE_URL = _database_url(
    os.getenv("POSTGRES_DATABASE_URL", "postgresql://postgres@localhost/viseron")
)
ENGINE = create_engine(
    DATABASE_URL,
    connect_args={"options": "-c timezone=UTC"},
    pool_size=10,
    max_overflow=90,
)


class CleanupJobNames(Enum):
    """Enum for job names."""

    ORPHANED_FILES = "cleanup_orphaned_files"
    ORPHANED_DB_FILES = "cleanup_orphaned_db_files"
    ZERO_SIZE_FILES = "cleanup_zero_size_files"
    EMPTY_FOLDERS = "cleanup_empty_folders"
    ORPHANED_THUMBNAILS = "cleanup_orphaned_thumbnails"
    ORPHANED_EVENT_CLIPS = "cleanup_orphaned_clips"
    ORPHANED_RECORDINGS = "cleanup_orphaned_recordings"
    ORPHANED_POSTPROCESSOR_RESULTS = "cleanup_orphaned_postprocessor_results"
    ORPHANED_OBJECTS = "cleanup_orphaned_objects"
    ORPHANED_MOTION = "cleanup_orphaned_motion"
    OLD_EVENTS = "cleanup_old_events"


EVENT_FILE_CREATED = "file_created/{camera_identifier}/{category}/{subcategory}"
EVENT_FILE_DELETED = "file_deleted/{camera_identifier}/{category}/{subcategory}"
EVENT_CHECK_TIER = "check_tier/{camera_identifier}/{tier_id}/{category}/{subcategory}"
EVENT_STORAGE_STATUS: Final = "storage/status"

# Tier categories
TIER_CATEGORY_RECORDER: Final = "recorder"
TIER_CATEGORY_SNAPSHOTS: Final = "snapshots"
TIER_CATEGORY_TIMELAPSE: Final = "timelapse"

# Tier subcategories
TIER_SUBCATEGORY_SEGMENTS: Final = "segments"
TIER_SUBCATEGORY_EVENT_CLIPS: Final = "event_clips"
TIER_SUBCATEGORY_THUMBNAILS: Final = "thumbnails"
TIER_SUBCATEGORY_FACE_RECOGNITION: Final = "face_recognition"
TIER_SUBCATEGORY_IMAGE_CLASSIFICATION: Final = "image_classification"
TIER_SUBCATEGORY_OBJECT_DETECTOR: Final = "object_detector"
TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION: Final = "license_plate_recognition"
TIER_SUBCATEGORY_MOTION_DETECTOR: Final = "motion_detector"
TIER_SUBCATEGORY_TIMELAPSE: Final = "timelapse"

LATEST_SNAPSHOT_FILENAME: Final = "latest_snapshot.jpg"

TIMELAPSE_RENDER_MANAGER: Final = "timelapse_render_manager"
TIMELAPSE_SEGMENT_ENCODER: Final = "timelapse_segment_encoder"
TIMELAPSE_MAX_CONCURRENT_RENDERS = 2
TIMELAPSE_MAX_QUEUED_RENDERS = 8
TIMELAPSE_RENDER_TIMEOUT = 1800
TIMELAPSE_STREAM_FPS = 15
TIMELAPSE_SEGMENT_FRAMES = 60
TIMELAPSE_SEGMENT_CACHE_PATH = "/tmp/timelapse_segments"
TIMELAPSE_SEGMENT_CACHE_MAX_BYTES = 256 * 1024 * 1024
# Segments used this recently are about to be read, so they are never evicted
TIMELAPSE_SEGMENT_CACHE_MIN_AGE = 60
TIMELAPSE_SEGMENT_ENCODE_WORKERS = 2
TIMELAPSE_SEGMENT_MAX_PENDING_ENCODES = 32
TIMELAPSE_SEGMENT_ENCODE_TIMEOUT = 60


# Storage configuration
DESC_COMPONENT = "Storage configuration."
DEFAULT_COMPONENT: dict[str, Any] = {}
CONFIG_PATH: Final = "path"
CONFIG_POLL: Final = "poll"
CONFIG_MOVE_ON_SHUTDOWN: Final = "move_on_shutdown"
CONFIG_DRAIN: Final = "drain"
CONFIG_RETRY_FAILED_MOVES: Final = "retry_failed_moves"
CONFIG_CHECK_INTERVAL: Final = "check_interval"
CONFIG_MIN_SIZE: Final = "min_size"
CONFIG_MAX_SIZE: Final = "max_size"
CONFIG_MAX_AGE: Final = "max_age"
CONFIG_MIN_AGE: Final = "min_age"
CONFIG_GB: Final = "gb"
CONFIG_MB: Final = "mb"
CONFIG_DAYS: Final = "days"
CONFIG_HOURS: Final = "hours"
CONFIG_MINUTES: Final = "minutes"
CONFIG_SECONDS: Final = "seconds"
CONFIG_RECORDER: Final = "recorder"
CONFIG_CONTINUOUS: Final = "continuous"
CONFIG_EVENTS: Final = "events"
CONFIG_SNAPSHOTS: Final = "snapshots"
CONFIG_FACE_RECOGNITION: Final = "face_recognition"
CONFIG_IMAGE_CLASSIFICATION: Final = "image_classification"
CONFIG_OBJECT_DETECTOR: Final = "object_detector"
CONFIG_LICENSE_PLATE_RECOGNITION: Final = "license_plate_recognition"
CONFIG_MOTION_DETECTOR: Final = "motion_detector"
CONFIG_TIMELAPSE: Final = "timelapse"
CONFIG_TIERS: Final = "tiers"
CONFIG_INTERVAL: Final = "interval"


DEFAULT_TIER_CHECK_CPU_LIMIT: Final = 10
DEFAULT_TIER_CHECK_WORKERS: Final = 4
DEFAULT_TIER_CHECK_BATCH_SIZE: Final = 5
DEFAULT_TIER_CHECK_SLEEP_BETWEEN_BATCHES: Final = 0.5
DEFAULT_RECORDER: dict[str, Any] = {}
DEFAULT_RECORDER_TIERS = [
    {
        CONFIG_PATH: "/",
        CONFIG_EVENTS: {
            CONFIG_MAX_AGE: {
                CONFIG_DAYS: 7,
            },
        },
    },
]
DEFAULT_SNAPSHOTS: dict[str, Any] = {}
DEFAULT_SNAPSHOTS_TIERS = [
    {
        CONFIG_PATH: "/",
        CONFIG_MAX_AGE: {
            CONFIG_DAYS: 7,
        },
    },
]
DEFAULT_TIMELAPSE: Final = None
DEFAULT_FACE_RECOGNITION: Final = None
DEFAULT_IMAGE_CLASSIFICATION: Final = None
DEFAULT_OBJECT_DETECTOR: Final = None
DEFAULT_LICENSE_PLATE_RECOGNITION: Final = None
DEFAULT_MOTION_DETECTOR: Final = None

DEFAULT_POLL = False
DEFAULT_MOVE_ON_SHUTDOWN = False
DEFAULT_DRAIN = False
DEFAULT_RETRY_FAILED_MOVES = False
DEFAULT_CHECK_INTERVAL: Final = {
    CONFIG_MINUTES: 1,
}
DEFAULT_CHECK_INTERVAL_DAYS: Final = 0
DEFAULT_CHECK_INTERVAL_HOURS: Final = 0
DEFAULT_CHECK_INTERVAL_MINUTES: Final = 0
DEFAULT_CHECK_INTERVAL_SECONDS: Final = 0
DEFAULT_GB: Final = None
DEFAULT_MB: Final = None
DEFAULT_DAYS: Final = None
DEFAULT_HOURS: Final = None
DEFAULT_MINUTES: Final = None
DEFAULT_SECONDS: Final = None
DEFAULT_MIN_SIZE: dict[str, Any] = {}
DEFAULT_MAX_SIZE: dict[str, Any] = {}
DEFAULT_MIN_AGE: dict[str, Any] = {}
DEFAULT_MAX_AGE: dict[str, Any] = {}
DEFAULT_CONTINUOUS: Final = None
DEFAULT_EVENTS: Final = None
DEFAULT_INTERVAL: dict[str, Any] = {}

DESC_TIER_CHECK_CPU_LIMIT = (
    "CPU limit for the tier check process. "
    "This is used to limit the CPU usage of the process that checks for files to move "
    "or delete. "
    "This is useful to not overload the system with the tier check process. "
    "The value is an integer between 1 and 100, where 100 is 100% CPU usage. "
)
DESC_TIER_CHECK_WORKERS = (
    "The number of worker threads to use for checking tiers. "
    "This can be used to speed up the tier check process by using multiple threads "
    "to check for files to move or delete."
)
DESC_TIER_CHECK_BATCH_SIZE = (
    "The number of files to move/delete in each batch. "
    "This can be used to limit the number of files moved/deleted at once, reducing "
    "the load on the system. "
)
DESC_TIER_CHECK_SLEEP_BETWEEN_BATCHES = (
    "The number of seconds to sleep between batches. "
    "This can be used to reduce the load on the system by sleeping between batches. "
)
DESC_RECORDER = "Configuration for recordings."
DESC_TYPE = (
    "<code>continuous</code>: Will save everything but highlight Events.<br>"
    "<code>events</code>: Will only save Events.<br>"
    "Events are started by <code>trigger_event_recording</code>, and ends when either "
    "no objects or no motion (or both) is detected, depending on the configuration."
)
DESC_RECORDER_TIERS = (
    "Tiers are used to move files between different storage locations. "
    "When a file reaches the max age or max size of a tier, it will be moved to the "
    "next tier. "
    "If the file is already in the last tier, it will be deleted. "
)
DESC_SNAPSHOTS = (
    "Snapshots are images taken when events are triggered or post processors finds "
    "anything. "
    "Snapshots will be taken for object detection, motion detection, and any post "
    "processor that scans the image, for example face and license plate recognition."
)
DESC_TIMELAPSE = (
    "Configuration for timelapse videos. "
    "Timelapse videos are created by combining images or video segments over time "
    "to show changes in a compressed time format."
)
DESC_SNAPSHOTS_TIERS = (
    "Default tiers for all domains, unless overridden in the domain configuration.<br>"
    f"{DESC_RECORDER_TIERS} "
)
DESC_TIMELAPSE_TIERS = f"Tiers for timelapse videos. {DESC_RECORDER_TIERS} "
DESC_DOMAIN_TIERS = DESC_RECORDER_TIERS
DESC_FACE_RECOGNITION = (
    "Override the default snapshot tiers for face recognition. "
    "If not set, the default tiers will be used."
)
DESC_IMAGE_CLASSIFICATION = (
    "Override the default snapshot tiers for image classification. "
    "If not set, the default tiers will be used."
)
DESC_OBJECT_DETECTOR = (
    "Override the default snapshot tiers for object detection. "
    "If not set, the default tiers will be used."
)
DESC_LICENSE_PLATE_RECOGNITION = (
    "Override the default snapshot tiers for license plate recognition. "
    "If not set, the default tiers will be used."
)
DESC_MOTION_DETECTOR = (
    "Override the default snapshot tiers for motion detection. "
    "If not set, the default tiers will be used."
)
DESC_MIN_GB = "Min size in GB. Added together with <code>min_mb</code>."
DESC_MIN_MB = "Min size in MB. Added together with <code>min_gb</code>."
DESC_MAX_GB = "Max size in GB. Added together with <code>max_mb</code>."
DESC_MAX_MB = "Max size in MB. Added together with <code>max_gb</code>."

DESC_MIN_DAYS = "Min age in days."
DESC_MIN_HOURS = "Min age in hours."
DESC_MIN_MINUTES = "Min age in minutes."
DESC_MAX_DAYS = "Max age in days."
DESC_MAX_HOURS = "Max age in hours."
DESC_MAX_MINUTES = "Max age in minutes."
DESC_PATH = (
    "Path to store files in. Cannot be <code>/tmp</code> or <code>/tmp/viseron</code>."
)
DESC_POLL = (
    "Poll the file system for new files. "
    "Much slower than non-polling but required for some file systems like NTFS mounts."
)
DESC_MOVE_ON_SHUTDOWN = (
    "Move/delete files to the next tier when Viseron shuts down. "
    "Useful to not lose files when shutting down Viseron if using a RAM disk."
)
DESC_DRAIN = (
    "When a tier limit is reached, move all files to the next tier. "
    "If disabled, only move the files that exceed the limit. "
    "By using drain together with a smaller RAM disk as the first tier, you reduce the "
    "stress on storage devices by moving files in larger batches. "
    "Note that when using drain together with event recordings, partial moves of files "
    "will still occur."
)
DESC_RETRY_FAILED_MOVES = (
    "Keep a file in this tier when it fails to move to the next tier, for instance "
    "during a network outage, and try again on the next tier check. "
    "If disabled, the file is deleted. "
    "Note that if enabled, this tier grows past its limits for as long as the next "
    "tier is unreachable, which can fill up the disk and stop new recordings."
)
DESC_CHECK_INTERVAL = "How often to check for files to move to the next tier."
DESC_CHECK_INTERVAL_DAYS = "Days between checks for files to move/delete."
DESC_CHECK_INTERVAL_HOURS = "Hours between checks for files to move/delete."
DESC_CHECK_INTERVAL_MINUTES = "Minutes between checks for files to move/delete."
DESC_CHECK_INTERVAL_SECONDS = "Seconds between checks for files to move/delete."
DESC_MIN_SIZE = "Minimum size of files to keep in this tier."
DESC_MAX_SIZE = "Maximum size of files to keep in this tier."
DESC_MIN_AGE = "Minimum age of files to keep in this tier."
DESC_MAX_AGE = "Maximum age of files to keep in this tier."
DESC_CONTINUOUS = "Retention rules for continuous recordings."
DESC_EVENTS = "Retention rules for event recordings."
DESC_INTERVAL = "Time interval between timelapse frame extractions."
DESC_INTERVAL_DAYS = "Days between timelapse frame extractions."
DESC_INTERVAL_HOURS = "Hours between timelapse frame extractions."
DESC_INTERVAL_MINUTES = "Minutes between timelapse frame extractions."
DESC_INTERVAL_SECONDS = "Seconds between timelapse frame extractions."
