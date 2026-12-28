"""Tier handler."""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import timedelta
from queue import Queue
from threading import Timer
from typing import TYPE_CHECKING, Literal, cast

from sqlalchemy import Delete, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import NoResultFound
from watchdog.events import (
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
    FileSystemEvent,
    FileSystemEventHandler,
)
from watchdog.observers import Observer
from watchdog.observers.polling import PollingObserverVFS

from viseron.components.storage.const import (
    COMPONENT,
    EVENT_CHECK_TIER,
    EVENT_FILE_CREATED,
    EVENT_FILE_DELETED,
    LATEST_SNAPSHOT_FILENAME,
    TEMP_FILE_PREFIX,
    TIER_CATEGORY_RECORDER,
    TIER_SUBCATEGORY_EVENT_CLIPS,
    TIER_SUBCATEGORY_FACE_RECOGNITION,
    TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
    TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
    TIER_SUBCATEGORY_MOTION_DETECTOR,
    TIER_SUBCATEGORY_OBJECT_DETECTOR,
    TIER_SUBCATEGORY_SEGMENTS,
    TIER_SUBCATEGORY_THUMBNAILS,
    CleanupJobNames,
)
from viseron.components.storage.models import (
    FILE_KEY_SEQUENCE,
    Files,
    FilesMeta,
    Motion,
    MotionContours,
    Objects,
    PendingMove,
    PostProcessorResults,
    Recordings,
)
from viseron.components.storage.storage_subprocess import (
    DataItem,
    DataItemDeleteFile,
    DataItemMoveFile,
)
from viseron.components.storage.util import (
    EventFileCreated,
    EventFileDeleted,
    get_event_clips_path,
    get_segments_path,
    get_thumbnails_path,
    get_timelapse_path,
)
from viseron.components.webserver.const import COMPONENT as WEBSERVER_COMPONENT
from viseron.const import VISERON_SIGNAL_LAST_WRITE, VISERON_SIGNAL_STOPPING
from viseron.domains.camera import FailedCamera
from viseron.domains.camera.const import (
    CONFIG_CONTINUOUS_RECORDING,
    CONFIG_RECORDER,
    CONFIG_RETAIN,
    CONFIG_SCHEDULE,
    CONFIG_SCHEDULE_CONTINUOUS,
)
from viseron.domains.camera.schedule import resolve_timezone
from viseron.events import Event, EventEmptyData
from viseron.helpers import utcnow
from viseron.helpers.named_timer import NamedTimer
from viseron.helpers.validators import UNDEFINED
from viseron.watchdog.thread_watchdog import RestartableThread

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    import numpy as np
    from sqlalchemy.orm import Session
    from sqlalchemy.sql.dml import ReturningDelete

    from viseron import Viseron
    from viseron.components.storage import Storage
    from viseron.components.storage.config import (
        RecorderTier,
        SnapshotsTier,
        Tier,
        TimelapseTier,
    )
    from viseron.components.webserver import Webserver
    from viseron.domains.camera import AbstractCamera


# How long to wait for the subprocess to find out which files to move
CHECK_TIER_TIMEOUT = timedelta(minutes=10)


def _src_path(event: FileSystemEvent) -> str:
    """Return the source path of a watchdog event as a str.

    watchdog types ``src_path`` as ``bytes | str`` because a watched path may be
    given as bytes. Viseron always schedules str paths, so it is always a str.
    """
    return cast("str", event.src_path)


class TierHandler(FileSystemEventHandler):
    """Moves files up configured tiers."""

    def __init__(
        self,
        vis: Viseron,
        camera: AbstractCamera,
        tier_id: int,
        category: str,
        subcategory: str,
        tier: Tier,
        next_tier: Tier | None,
    ) -> None:
        self._logger = logging.getLogger(
            f"{__name__}.{camera.identifier}.tier_{tier_id}.{category}.{subcategory}"
        )
        super().__init__()

        self._vis = vis
        self._storage = vis.data[COMPONENT]
        self._webserver = self._vis.data[WEBSERVER_COMPONENT]
        self._camera = camera
        self._tier_id = tier_id
        self._category = category
        self._subcategory = subcategory
        self._tier = tier
        self._next_tier = next_tier

        self.initialize()
        vis.register_signal_handler(VISERON_SIGNAL_LAST_WRITE, self._shutdown)
        vis.register_signal_handler(VISERON_SIGNAL_STOPPING, self._stop_observer)
        vis.listen_event(
            EVENT_CHECK_TIER.format(
                camera_identifier=camera.identifier,
                tier_id=tier_id,
                category=category,
                subcategory=subcategory,
            ),
            self._check_tier_event_handler,
        )
        self._check_tier_lock = threading.Lock()
        self._tier_check_in_progress = False
        # When the check was sent that is still waiting for a reply
        self._tier_check_sent_at: datetime | None = None

        self._pending_updates: dict[str, Timer] = {}
        self._event_queue: Queue[FileSystemEvent | None] = Queue()
        self._event_thread = RestartableThread(
            target=self._process_events,
            daemon=True,
            name=f"tier_handler_{camera.identifier}",
            stage=VISERON_SIGNAL_LAST_WRITE,
        )
        self._event_thread.start()

        self._throttle_period = tier.check_interval.to_timedelta()
        self._time_of_last_call = utcnow() - self._throttle_period

        self._logger.debug("Tier %s monitoring path: %s", tier_id, self._path)
        os.makedirs(self._path, exist_ok=True)
        self._observer = (
            PollingObserverVFS(stat=os.stat, listdir=os.scandir, polling_interval=1)
            if tier.poll
            else Observer()
        )
        self._observer.schedule(
            self,
            self._path,
            recursive=True,
        )
        self._observer.start()

    @property
    def tier(self) -> Tier:
        """Tier configuration."""
        return self._tier

    @property
    def first_tier(self) -> bool:
        """Return if first tier."""
        return self._tier_id == 0

    @property
    def tier_id(self) -> int:
        """Return tier id."""
        return self._tier_id

    @property
    def path(self) -> str:
        """Return the folder that the files are stored in."""
        return self._path

    def add_file_handler(self, path: str, pattern: str) -> None:
        """Add file handler to webserver."""
        self._logger.debug(f"Adding handler for /files{pattern}")
        add_file_handler(
            self._vis,
            self._webserver,
            path,
            pattern,
            self._camera,
            self._category,
            self._subcategory,
        )

    def initialize(self) -> None:
        """Tier handler specific initialization."""
        self._path = os.path.join(
            self._tier.path,
            self._category,
            self._subcategory,
            self._camera.identifier,
        )

    def _create_dataitem(
        self,
    ) -> DataItem:
        """Create a DataItem for the check tier command."""
        raise NotImplementedError

    def _check_tier_event_handler(self, _event: Event) -> None:
        """Handle check tier event."""
        self._storage.cleanup_manager.run_job(CleanupJobNames.ORPHANED_FILES)
        self.check_tier()

    def check_tier(self) -> None:
        """Check if file should be moved to next tier."""
        with self._check_tier_lock:
            now = utcnow()
            # There is no reply if the subprocess is killed. Without a timeout, the
            # tier would never be checked again and fill up the disk.
            is_lost = (
                self._tier_check_sent_at is not None
                and now - self._tier_check_sent_at >= CHECK_TIER_TIMEOUT
            )
            if self._tier_check_in_progress and not is_lost:
                return
            # Throttling is also done in the worker process, but we do the same here
            # in order to not spam the workers with unneeded requests.
            time_since_last_call = now - self._time_of_last_call
            if time_since_last_call < self._throttle_period:
                return
            # Claim the in-flight slot before sending. The reply can take tens of
            # seconds, and every file event in that window would otherwise pass
            # the guard above and send a duplicate request, each one registering
            # a callback in the subprocess worker. The subprocess dedupes those
            # duplicates, so only one reply comes back and the rest of the
            # callbacks would leak. Marking in-flight here collapses the flood at
            # the source. Cleared in on_check_tier_result.
            self._tier_check_in_progress = True
            self._tier_check_sent_at = now

        try:
            self._storage.tier_check_worker_send_command(
                self._create_dataitem(),
                self.on_check_tier_result,
            )
        except Exception:
            # Release the slot if the command never made it out, otherwise this
            # tier would never be checked again.
            with self._check_tier_lock:
                self._tier_check_in_progress = False
            raise

    def _check_tier(self, get_session: Callable[[], Session], data: np.ndarray) -> None:
        files_processed = 0
        for file in data:
            if files_processed >= self._storage.file_batch_size:
                time.sleep(self._storage.sleep_between_batches)
                files_processed = 0

            handle_file(
                self._vis,
                get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                self._next_tier,
                file["path"],
                file["tier_path"],
                self._logger,
            )
            files_processed += 1

    def _release_check_tier(self) -> None:
        """Advance the throttle and release the in-flight slot.

        The throttle is advanced on every reply, including no-op replies where
        data is None (subprocess-side throttling, a check already in progress for
        the camera, or a job superseded in the dedup queue). Advancing only on
        replies that carried data would leave _time_of_last_call permanently
        stale, so a stream of no-op replies would keep the throttle open and let
        every file event send a fresh request.
        """
        with self._check_tier_lock:
            self._time_of_last_call = utcnow()
            self._tier_check_in_progress = False

    def on_check_tier_result(self, item: DataItem) -> None:
        """Handle the result of the check tier command."""
        with self._check_tier_lock:
            self._tier_check_sent_at = None

        if item.error:
            self._logger.error("Error in tier check process: %s", item.error)

        # No payload to process: the subprocess throttled the job, a check was
        # already running for this camera, or the job was superseded in the dedup
        # queue. Release the slot immediately so the next event can send again.
        if item.data is None or len(item.data) == 0:
            self._release_check_tier()
            return

        # Bind to a local so the closure below keeps the non-None narrowing.
        data = item.data

        def run() -> None:
            """Run in a thread to not block the output queue handler that calls this."""
            try:
                self._check_tier(
                    self._storage.get_session,
                    data,
                )
            finally:
                self._release_check_tier()

        try:
            RestartableThread(
                target=run,
                name=(
                    "storage.tier_handler.check_tier."
                    f"{item.camera_identifier}.{item.tier_id}"
                ),
                register=False,
                daemon=True,
            ).start()
        except Exception:
            # The thread never started, so run()'s finally will not fire.
            self._release_check_tier()
            raise

    def _process_events(self) -> None:
        while True:
            event = self._event_queue.get()
            if event is None:
                self._logger.debug("Stopping event handler")
                break
            if isinstance(event, FileDeletedEvent):
                self._on_deleted(event)
            elif isinstance(event, FileCreatedEvent):
                self._on_created(event)
            elif isinstance(event, FileModifiedEvent):
                self._on_modified(event)

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Handle file system events."""
        filename = os.path.basename(_src_path(event))
        if filename.startswith(TEMP_FILE_PREFIX):
            # Renaming the temporary file is what creates its destination
            if isinstance(event, FileMovedEvent):
                self.on_any_event(FileCreatedEvent(event.dest_path))
            return
        if filename in self._storage.ignored_files:
            return
        self._event_queue.put(event)

    def _on_created(self, event: FileCreatedEvent) -> None:
        """Insert into database when file is created."""
        src_path = _src_path(event)

        self._logger.debug("File created: %s", src_path)
        file_meta = self._storage.temporary_files_meta.pop(src_path, None)
        try:
            size = os.path.getsize(src_path)
        except FileNotFoundError:
            self._logger.debug("File not found: %s", src_path)
            return
        with self._storage.get_session() as session:
            _lock_path(session, src_path)
            stmt = (
                insert(Files)
                .values(
                    tier_id=self._tier_id,
                    tier_path=self._tier.path,
                    camera_identifier=self._camera.identifier,
                    category=self._category,
                    subcategory=self._subcategory,
                    path=src_path,
                    directory=os.path.dirname(src_path),
                    filename=os.path.basename(src_path),
                    size=size,
                    orig_ctime=file_meta.orig_ctime if file_meta else utcnow(),
                    duration=file_meta.duration if file_meta else None,
                    file_key=(
                        file_meta.file_key
                        if file_meta and file_meta.file_key is not None
                        else FILE_KEY_SEQUENCE.next_value()
                    ),
                )
                # The source row is handed over when its delete is observed first. That
                # assumes that the file was moved to the tier right after it
                .on_conflict_do_update(
                    index_elements=[Files.path],
                    set_={"size": size, "tier_id": self._tier_id},
                )
            )
            session.execute(stmt)
            session.commit()

        self._vis.dispatch_event(
            EVENT_FILE_CREATED.format(
                camera_identifier=self._camera.identifier,
                category=self._category,
                subcategory=self._subcategory,
            ),
            EventFileCreated(
                camera_identifier=self._camera.identifier,
                category=self._category,
                subcategory=self._subcategory,
                file_name=os.path.basename(src_path),
                path=src_path,
            ),
            store=False,
        )

        self.check_tier()

    def _on_modified(self, event: FileModifiedEvent) -> None:
        """Update database when file is moved."""
        src_path = _src_path(event)

        def _update_size() -> None:
            """Update the size of a file in the database.

            Runs in a Timer to avoid spamming updates on duplicate events.
            """
            self._logger.debug("File modified (delayed event): %s", src_path)
            self._pending_updates.pop(src_path, None)
            try:
                size = os.path.getsize(src_path)
            except FileNotFoundError:
                self._logger.debug("File not found: %s", src_path)
                return

            with self._storage.get_session() as session:
                stmt = update(Files).where(Files.path == src_path).values(size=size)
                session.execute(stmt)
                session.commit()

            self.check_tier()

        if src_path in self._pending_updates:
            self._pending_updates[src_path].cancel()
        self._pending_updates[src_path] = NamedTimer(
            1,
            _update_size,
            name=f"update_size for {src_path}",
            daemon=False,  # We want to wait for the update to finish on shutdown
        )
        self._pending_updates[src_path].start()

    def _on_deleted(self, event: FileDeletedEvent) -> None:
        """Remove file from database when it is deleted."""
        src_path = _src_path(event)

        self._logger.debug("File deleted: %s", src_path)
        pending_move = self._storage.pending_moves.pop(src_path, None)
        with self._storage.get_session() as session:
            if pending_move:
                _hand_over_row(session, src_path, pending_move)
            stmt = delete(Files).where(Files.path == src_path)
            session.execute(stmt)
            session.commit()

        self._vis.dispatch_event(
            EVENT_FILE_DELETED.format(
                camera_identifier=self._camera.identifier,
                category=self._category,
                subcategory=self._subcategory,
            ),
            EventFileDeleted(
                camera_identifier=self._camera.identifier,
                category=self._category,
                subcategory=self._subcategory,
                file_name=os.path.basename(src_path),
                path=src_path,
            ),
            store=False,
        )

    def _shutdown(self) -> None:
        """Shutdown the observer and event handler."""
        self._logger.debug("Initiating observer shutdown")
        if self._tier.move_on_shutdown:
            self._logger.debug("Forcing move of files")
            force_move_files(
                self._vis,
                self._storage,
                self._storage.get_session,
                self._category,
                self._subcategory,
                self._tier_id,
                self._camera.identifier,
                self._tier,
                self._next_tier,
                self._logger,
            )

    def _stop_observer(self) -> None:
        """Stop the observer."""
        self._logger.debug("Stopping observer")
        for pending_update in self._pending_updates.copy().values():
            pending_update.join()
        self._event_queue.put(None)
        self._event_thread.join()
        self._observer.stop()
        self._observer.join()


class RetentionTierHandler(TierHandler):
    """Handle a tier whose max/min age and size decide when files move."""

    _tier: SnapshotsTier

    def initialize(self) -> None:
        """Initialize the retention rules of the tier."""
        super().initialize()
        self._max_bytes = self._tier.max_size.to_bytes()
        self._min_bytes = self._tier.min_size.to_bytes()
        self._max_age = self._tier.max_age.to_timedelta()
        self._min_age = self._tier.min_age.to_timedelta()

        if self._next_tier is None and not self._max_age and not self._max_bytes:
            self._logger.warning(
                "Last tier '%s' has no max_age or max_size configured; "
                "files on this tier will accumulate indefinitely.",
                self._tier.path,
            )

    def _create_dataitem(
        self,
    ) -> DataItem:
        """Create a DataItem for the check tier command."""
        return DataItem(
            cmd="check_tier",
            camera_identifier=self._camera.identifier,
            tier_id=self._tier_id,
            category=self._category,
            subcategories=[self._subcategory],
            throttle_period=self._throttle_period,
            max_bytes=self._max_bytes,
            min_age=self._min_age,
            max_age=self._max_age,
            min_bytes=self._min_bytes,
            drain=self._tier.drain,
        )


class SegmentsTierHandler(TierHandler):
    """Handle the recorder tiers."""

    _tier: RecorderTier

    def initialize(self) -> None:
        """Initialize recorder tier."""
        self._path = get_segments_path(self._tier, self._camera)

        continuous = self._tier.continuous
        self._continuous_max_bytes = continuous.max_size.to_bytes()
        self._continuous_min_bytes = continuous.min_size.to_bytes()
        self._continuous_max_age = continuous.max_age.to_timedelta()
        self._continuous_min_age = continuous.min_age.to_timedelta()
        self._continuous_params = [
            self._continuous_max_bytes,
            self._continuous_min_age,
            self._continuous_min_bytes,
            self._continuous_max_age,
        ]

        events = self._tier.events
        self._events_max_bytes = events.max_size.to_bytes()
        self._events_min_bytes = events.min_size.to_bytes()
        self._events_min_age = events.min_age.to_timedelta()

        if self.first_tier and self._camera.config.get(CONFIG_RECORDER, {}).get(
            CONFIG_RETAIN, None
        ):
            self._logger.warning(
                f"Camera {self._camera.identifier} is using 'retain' for 'recorder' "
                "which has been deprecated and will be removed in a future release. "
                "Please use the new 'storage' component with the 'max_age' config "
                "option instead. For now, the value of 'retain' will be used as "
                "'max_age' for the first tier, but this WILL change and might cause "
                "you to lose data."
            )
            self._events_max_age = timedelta(
                days=self._camera.config[CONFIG_RECORDER][CONFIG_RETAIN]
            )
        else:
            self._events_max_age = events.max_age.to_timedelta()
        self._events_params = [
            self._events_max_bytes,
            self._events_max_age,
            self._events_min_bytes,
            self._events_min_age,
        ]

        self._events_enabled = any(self._events_params)
        self._continuous_configured = (
            any(self._continuous_params)
            and self._camera.config[CONFIG_RECORDER][CONFIG_CONTINUOUS_RECORDING]
        )

        if (
            self._next_tier is None
            and not any(self._events_params)
            and not any(self._continuous_params)
        ):
            self._logger.warning(
                "Last recorder tier '%s' has no retention (max_age/max_size) "
                "configured for events or continuous; files on this tier will "
                "accumulate indefinitely.",
                self._path,
            )

        self.add_file_handler(self._path, rf"{self._path}/(.*.m4s$)")
        self.add_file_handler(self._path, rf"{self._path}/(.*.mp4$)")

    def _continuous_schedule_entries(self) -> list[dict[str, str]] | None:
        """Return the configured continuous-recording schedule entries, if any.

        None means continuous recording is unrestricted by a schedule (either
        no schedule is configured, or the schedule doesn't restrict
        continuous).
        """
        schedule = self._camera.config[CONFIG_RECORDER][CONFIG_SCHEDULE]
        if not schedule or schedule == UNDEFINED:
            return None
        entries = schedule[CONFIG_SCHEDULE_CONTINUOUS]
        if not entries or entries == UNDEFINED:
            return None
        return entries

    def _continuous_schedule_timezone(self) -> str | None:
        """Return the timezone the continuous-recording schedule is evaluated in.

        None when there is no continuous schedule to evaluate.
        """
        if self._continuous_schedule_entries() is None:
            return None
        schedule = self._camera.config[CONFIG_RECORDER][CONFIG_SCHEDULE]
        return resolve_timezone(schedule)

    def _create_dataitem(self) -> DataItem:
        """Create a DataItem for the check tier command."""
        return DataItem(
            cmd="check_tier",
            camera_identifier=self._camera.identifier,
            tier_id=self._tier_id,
            category=self._category,
            subcategories=[
                self._subcategory,
                TIER_SUBCATEGORY_THUMBNAILS,
                TIER_SUBCATEGORY_EVENT_CLIPS,
            ],
            throttle_period=self._throttle_period,
            files_enabled=self._continuous_configured,
            max_bytes=self._continuous_max_bytes,
            min_age=max(
                self._continuous_min_age,
                timedelta(seconds=self._camera.recorder.lookback),
            ),
            max_age=self._continuous_max_age,
            min_bytes=self._continuous_min_bytes,
            drain=self._tier.drain,
            events_enabled=self._events_enabled,
            events_max_bytes=self._events_max_bytes,
            events_min_age=self._events_min_age,
            events_max_age=self._events_max_age,
            events_min_bytes=self._events_min_bytes,
            continuous_schedule=self._continuous_schedule_entries(),
            continuous_schedule_timezone=self._continuous_schedule_timezone(),
            continuous_lookback_seconds=self._camera.recorder.lookback,
        )

    @property
    def events_enabled(self) -> bool:
        """Return if events are enabled."""
        return self._events_enabled

    @property
    def continuous_enabled(self) -> bool:
        """Return if continuous is enabled."""
        return self._continuous_configured

    def _handle_events(
        self,
        get_session: Callable[[], Session],
        data: np.ndarray,
        events_next_tier: SegmentsTierHandler | None,
    ) -> list[int]:
        # A file can be in multiple recordings, so we need to keep track of which
        # files we have already processed using processed_paths
        files_processed = 0
        processed_paths: list[str] = []
        recording_ids: list[int] = []
        for file in data:
            if file["path"] in processed_paths:
                continue

            if files_processed >= self._storage.file_batch_size:
                time.sleep(self._storage.sleep_between_batches)
                files_processed = 0

            if file["recording_id"] >= 0 and file["recording_id"] not in recording_ids:
                recording_ids.append(int(file["recording_id"]))

            force_delete = bool(file["recording_id"] == -1)
            handle_file(
                self._vis,
                get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                events_next_tier.tier if events_next_tier else None,
                file["path"],
                file["tier_path"],
                self._logger,
                force_delete=force_delete,
            )
            processed_paths.append(file["path"])
            files_processed += 1
        return recording_ids

    def _handle_continuous(
        self,
        get_session: Callable[[], Session],
        data: np.ndarray,
        continuous_next_tier: SegmentsTierHandler | None,
    ) -> None:
        files_processed = 0
        for file in data:
            if files_processed >= self._storage.file_batch_size:
                time.sleep(self._storage.sleep_between_batches)
                files_processed = 0

            handle_file(
                self._vis,
                get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                continuous_next_tier.tier if continuous_next_tier else None,
                file["path"],
                file["tier_path"],
                self._logger,
            )
            files_processed += 1

    def _handle_events_and_continuous(
        self,
        get_session: Callable[[], Session],
        data: np.ndarray,
        events_next_tier: SegmentsTierHandler | None,
        continuous_next_tier: SegmentsTierHandler | None,
    ) -> list[int]:
        # A file can be in multiple recordings, so we need to keep track of which
        # files we have already processed using processed_paths
        files_processed = 0
        processed_paths: list[str] = []
        recording_ids: list[int] = []
        for file in data:
            if file["path"] in processed_paths:
                continue

            if files_processed >= self._storage.file_batch_size:
                time.sleep(self._storage.sleep_between_batches)
                files_processed = 0

            if file["recording_id"] >= 0 and file["recording_id"] not in recording_ids:
                recording_ids.append(int(file["recording_id"]))

            force_delete = False
            next_tier = None
            # If the file is not part of a recording, and no succeeding tiers
            # store continuous recordings we can delete the file
            if file["recording_id"] == -1 and continuous_next_tier is None:
                force_delete = True
            # If no succeeding tier stores either events or continuous
            # recordings, we can delete the file
            elif events_next_tier is None and continuous_next_tier is None:
                force_delete = True
            elif events_next_tier and continuous_next_tier is None:
                next_tier = events_next_tier
            elif continuous_next_tier and events_next_tier is None:
                next_tier = continuous_next_tier
            elif events_next_tier and continuous_next_tier:
                # Find the lowest tier_id for the two next tiers
                next_tier = (
                    events_next_tier
                    if events_next_tier.tier_id < continuous_next_tier.tier_id
                    else continuous_next_tier
                )

            handle_file(
                self._vis,
                get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                next_tier.tier if next_tier else None,
                file["path"],
                file["tier_path"],
                self._logger,
                force_delete=force_delete,
            )
            processed_paths.append(file["path"])
            files_processed += 1
        return recording_ids

    def _check_tier(self, get_session: Callable[[], Session], data: np.ndarray) -> None:
        events_next_tier = None
        recording_ids: list[int] = []
        if self._events_enabled and not self.continuous_enabled:
            events_next_tier = find_next_tier_segments(
                self._storage, self._tier_id, self._camera, "events"
            )
            recording_ids = self._handle_events(get_session, data, events_next_tier)
        elif self.continuous_enabled and not self._events_enabled:
            continuous_next_tier = find_next_tier_segments(
                self._storage, self._tier_id, self._camera, "continuous"
            )
            self._handle_continuous(get_session, data, continuous_next_tier)
        else:
            events_next_tier = find_next_tier_segments(
                self._storage, self._tier_id, self._camera, "events"
            )
            continuous_next_tier = find_next_tier_segments(
                self._storage, self._tier_id, self._camera, "continuous"
            )
            recording_ids = self._handle_events_and_continuous(
                get_session, data, events_next_tier, continuous_next_tier
            )

        # Signal to the thumbnail tier that the recording has been moved
        if recording_ids:
            self._logger.debug("Handle thumbnails for recordings: %s", recording_ids)
            for recording_id in recording_ids:
                thumbnail_tier_handler: ThumbnailTierHandler = (
                    self._storage.camera_tier_handlers[self._camera.identifier][
                        self._category
                    ][self._tier_id][TIER_SUBCATEGORY_THUMBNAILS]
                )
                thumbnail_tier_handler.move_thumbnail(
                    recording_id,
                    events_next_tier.tier if events_next_tier else None,
                )

        # Signal to the event clips tier that the recording has been moved
        if recording_ids:
            self._logger.debug("Handle event clip for recordings: %s", recording_ids)
            for recording_id in recording_ids:
                recordings_tier_handler: EventClipTierHandler = (
                    self._storage.camera_tier_handlers[self._camera.identifier][
                        self._category
                    ][self._tier_id][TIER_SUBCATEGORY_EVENT_CLIPS]
                )
                recordings_tier_handler.move_event_clip(
                    recording_id,
                    events_next_tier.tier if events_next_tier else None,
                )

        # Delete recordings from Recordings table if this is the last tier
        if recording_ids and events_next_tier is None:
            self._logger.debug("Deleting recordings: %s", recording_ids)
            with get_session() as _session:
                stmt = delete(Recordings).where(Recordings.id.in_(recording_ids))
                _session.execute(stmt)
                _session.commit()


SNAPSHOT_REFERENCE_MODELS: dict[str, type[Motion | Objects | PostProcessorResults]] = {
    TIER_SUBCATEGORY_MOTION_DETECTOR: Motion,
    TIER_SUBCATEGORY_OBJECT_DETECTOR: Objects,
    TIER_SUBCATEGORY_FACE_RECOGNITION: PostProcessorResults,
    TIER_SUBCATEGORY_IMAGE_CLASSIFICATION: PostProcessorResults,
    TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION: PostProcessorResults,
}


class SnapshotTierHandler(RetentionTierHandler):
    """Handle the snapshot tiers."""

    def initialize(self) -> None:
        """Initialize snapshot tier."""
        super().initialize()
        self.add_file_handler(self._path, rf"{self._path}/(.*.jpg$)")
        self._storage.ignore_file(LATEST_SNAPSHOT_FILENAME)

    def _on_deleted(self, event: FileDeletedEvent) -> None:
        src_path = _src_path(event)

        pending_move = self._storage.pending_moves.get(src_path)
        if pending_move:
            self._follow_move(src_path, pending_move)
            super()._on_deleted(event)
            return

        stmt: Delete | ReturningDelete[tuple[int]]
        if self._subcategory == TIER_SUBCATEGORY_MOTION_DETECTOR:
            with self._storage.get_session() as session:
                stmt = (
                    delete(Motion)
                    .where(Motion.snapshot_path == src_path)
                    .returning(Motion.id)
                )
                result = session.execute(stmt)
                motion_ids = [row[0] for row in result]

                if motion_ids:
                    stmt2 = delete(MotionContours).where(
                        MotionContours.motion_id.in_(motion_ids)
                    )
                    session.execute(stmt2)

                session.commit()

        elif self._subcategory == TIER_SUBCATEGORY_OBJECT_DETECTOR:
            with self._storage.get_session() as session:
                stmt = delete(Objects).where(Objects.snapshot_path == src_path)
                session.execute(stmt)
                session.commit()

        elif self._subcategory in [
            TIER_SUBCATEGORY_FACE_RECOGNITION,
            TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
            TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
        ]:
            with self._storage.get_session() as session:
                stmt = delete(PostProcessorResults).where(
                    PostProcessorResults.snapshot_path == src_path
                )
                session.execute(stmt)
                session.commit()

        super()._on_deleted(event)

    def _follow_move(self, src_path: str, pending_move: PendingMove) -> None:
        """Point detector rows at the new location of a snapshot that moved tier."""
        model = SNAPSHOT_REFERENCE_MODELS[self._subcategory]
        with self._storage.get_session() as session:
            session.execute(
                update(model)
                .where(model.snapshot_path == src_path)
                .values(snapshot_path=pending_move.dst)
            )
            session.commit()


class ThumbnailTierHandler(TierHandler):
    """Handle thumbnails."""

    _tier: RecorderTier

    def initialize(self) -> None:
        """Initialize thumbnail tier."""
        self._path = get_thumbnails_path(self._tier, self._camera)
        self.add_file_handler(self._path, rf"{self._path}/(.*.jpg$)")
        self._storage.ignore_file("latest_thumbnail.jpg")

    def check_tier(self) -> None:
        """Do nothing, as we don't want to move thumbnails."""

    def _on_created(self, event: FileCreatedEvent) -> None:
        src_path = _src_path(event)

        try:
            with self._storage.get_session() as session:
                stmt = (
                    update(Recordings)
                    .where(Recordings.id == os.path.basename(src_path).split(".")[0])
                    .values(thumbnail_path=src_path)
                )
                session.execute(stmt)
                session.commit()
        except Exception as error:  # pylint: disable=broad-except # noqa: BLE001
            self._logger.error(
                "Failed to update thumbnail path for recording with path: "
                f"{src_path}: {error}"
            )
        super()._on_created(event)

    def move_thumbnail(self, recording_id: int, next_tier: Tier | None) -> None:
        """Move thumbnail to next tier."""
        with self._storage.get_session() as session:
            sel = select(Recordings).where(Recordings.id == recording_id)
            try:
                recording = session.execute(sel).scalar_one()
            except NoResultFound as err:
                self._logger.error(
                    "Failed to move thumbnail for recording with id %s: %s",
                    recording_id,
                    err,
                )
                return

            if next_tier and _outside_tier(recording.thumbnail_path, self._tier):
                return

            handle_file(
                self._vis,
                self._storage.get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                next_tier,
                recording.thumbnail_path,
                self._tier.path,
                self._logger,
            )
            session.commit()


class EventClipTierHandler(TierHandler):
    """Handle event clips created by create_event_clip."""

    _tier: RecorderTier

    def initialize(self) -> None:
        """Initialize event clips tier."""
        self._path = get_event_clips_path(self._tier, self._camera)
        self.add_file_handler(
            self._path, rf"{self._path}/(.*.{self._camera.identifier}$)"
        )

    def check_tier(self) -> None:
        """Do nothing, as we move event clips manually."""

    def _update_clip_path(self, event: FileCreatedEvent) -> None:
        src_path = _src_path(event)

        try:
            with self._storage.get_session() as session:
                stmt = (
                    update(Recordings)
                    .where(Recordings.camera_identifier == self._camera.identifier)
                    .where(
                        Recordings.clip_path.like(
                            f"%{src_path.split('/')[-2]}/{os.path.basename(src_path)}"
                        )
                    )
                    .values(clip_path=src_path)
                )
                session.execute(stmt)
                session.commit()
        except Exception as error:  # pylint: disable=broad-except # noqa: BLE001
            self._logger.error(
                "Failed to update clip path for recording with path: "
                f"{src_path}: {error}"
            )

    def _on_created(self, event: FileCreatedEvent) -> None:
        if not self.first_tier:
            self._update_clip_path(event)
        super()._on_created(event)

    def move_event_clip(self, recording_id: int, next_tier: Tier | None) -> None:
        """Move event clip to next tier."""
        with self._storage.get_session() as session:
            sel = (
                select(Recordings)
                .where(Recordings.id == recording_id)
                .where(Recordings.clip_path.is_not(None))
            )
            recording = session.execute(sel).scalar()
            if recording is None:
                return

            if next_tier and _outside_tier(recording.clip_path, self._tier):
                return

            handle_file(
                self._vis,
                self._storage.get_session,
                self._storage,
                self._camera.identifier,
                self._tier_id,
                self._category,
                self._subcategory,
                self._tier,
                next_tier,
                recording.clip_path,
                self._tier.path,
                self._logger,
            )
            session.commit()


def _outside_tier(path: str, tier: Tier) -> bool:
    """Return if the file of a recording is not in tier.

    A recording is reported by every tier check that finds one of its segments, so
    its thumbnail and event clip can already have been moved. Moving them from the
    wrong tier would be taken for a row that is stuck, and the row deleted.
    """
    return not path.startswith(tier.path)


def find_next_tier_segments(
    storage: Storage,
    tier_id: int,
    camera: AbstractCamera,
    file_type: Literal["events", "continuous"],
) -> SegmentsTierHandler | None:
    """Find the next tier for segments."""
    next_tier = None
    for tier in storage.camera_tier_handlers[camera.identifier][TIER_CATEGORY_RECORDER][
        tier_id + 1 :
    ]:
        segments_tier_handler: SegmentsTierHandler = tier[TIER_SUBCATEGORY_SEGMENTS]
        if segments_tier_handler.events_enabled and file_type == "events":
            next_tier = segments_tier_handler
            break
        if segments_tier_handler.continuous_enabled and file_type == "continuous":
            next_tier = segments_tier_handler
            break
    return next_tier


def handle_file(
    vis: Viseron,
    get_session: Callable[..., Session],
    storage: Storage,
    camera_identifier: str,
    curr_tier_id: int,
    curr_tier_category: str,
    curr_tier_subcategory: str,
    curr_tier: Tier,
    next_tier: Tier | None,
    path: str,
    tier_path: str,
    logger: logging.Logger,
    *,
    force_delete: bool = False,
) -> None:
    """Move file if there is a succeeding tier, else delete the file."""
    # TieredFileHandler registers the basename of the file a client requested,
    # while path is the location the file has in its current tier
    if (
        os.path.basename(path)
        in storage.camera_requested_files_count[camera_identifier].filenames
    ):
        logger.debug("File %s is recently requested, skipping", path)
        return

    stuck_row = False
    if force_delete or next_tier is None:
        delete_file(
            storage,
            path,
        )
    else:
        new_path = path.replace(tier_path, next_tier.path, 1)
        if new_path == path:
            logger.warning(
                "Failed to move file %s to next tier, new path is the same as old. "
                "Viseron tries to mitigate this, but it can happen if you recently "
                "changed the tier paths or a previous move failed.",
                path,
            )
            stuck_row = True
        else:
            move_file(
                vis,
                storage,
                get_session,
                camera_identifier,
                curr_tier_id,
                curr_tier_category,
                curr_tier_subcategory,
                path,
                new_path,
                next_tier.path,
                logger,
                retry_failed_moves=curr_tier.retry_failed_moves,
            )

    # Delete the file from the database if:
    # - tier_path is not the same as curr_tier.path. This is an
    #   indication that the tier configuration has changed and since the old
    #   path is not monitored, the delete signal will not be received by
    #   Viseron.
    # - the move target equals the source (stuck_row). The row points at a
    #   path this handler can never move or delete, so each tier-check pass
    #   would re-process it and slowly leak SQLAlchemy connection objects in
    #   the storage subprocess. Drop the row; OrphanedFilesCleanup will sweep
    #   the on-disk file if it still exists.
    if stuck_row or tier_path != curr_tier.path:
        logger.debug(
            "Deleting file %s from database since tier paths are different. "
            "file tier_path: %s, current tier_path: %s, stuck_row: %s",
            path,
            tier_path,
            curr_tier.path,
            stuck_row,
        )
        with get_session() as session:
            stmt = delete(Files).where(Files.path == path)
            session.execute(stmt)
            session.commit()


def delete_file(
    storage: Storage,
    path: str,
) -> None:
    """Delete file from storage."""
    storage.tier_check_worker_send_command(
        DataItemDeleteFile(
            cmd="delete_file",
            src=path,
        ),
        callback=None,
    )


def move_file(
    vis: Viseron,
    storage: Storage,
    get_session: Callable[..., Session],
    camera_identifier: str,
    curr_tier_id: int,
    curr_tier_category: str,
    curr_tier_subcategory: str,
    src: str,
    dst: str,
    dst_tier_path: str,
    logger: logging.Logger,
    *,
    retry_failed_moves: bool = False,
) -> None:
    """Move file from src to dst.

    To avoid race conditions where a file is referenced at the same time as it is being
    moved, causing a 404 in the browser, we copy the file to the new location and then
    delete the old one.
    """
    logger.debug("Moving file from %s to %s", src, dst)
    try:
        with get_session() as session:
            sel = select(Files).where(Files.path == src)
            res = session.execute(sel).scalar_one()
            storage.temporary_files_meta[dst] = FilesMeta(
                orig_ctime=res.orig_ctime,
                duration=res.duration,
                file_key=res.file_key,
            )
            storage.pending_moves[src] = PendingMove(
                dst=dst, tier_id=curr_tier_id + 1, tier_path=dst_tier_path
            )
    except NoResultFound as error:
        logger.debug(f"Failed to find metadata for {src}: {error}")
        with get_session() as session:
            stmt = delete(Files).where(Files.path == src)
            session.execute(stmt)
            session.commit()
        delete_file(
            storage,
            src,
        )
        return

    def _move_file_callback(
        item: DataItemMoveFile,
    ) -> None:
        if item.error:
            logger.error(f"Error moving file {src} to {dst}: {item.error}")
            storage.pending_moves.pop(src, None)
            vis.dispatch_event(
                EVENT_CHECK_TIER.format(
                    camera_identifier=camera_identifier,
                    # It is fine if the next tier does not exist since there will be no
                    # listeners for this event in that case
                    tier_id=curr_tier_id + 1,
                    category=curr_tier_category,
                    subcategory=curr_tier_subcategory,
                ),
                EventEmptyData(),
                store=False,
            )

    storage.tier_check_worker_send_command(
        DataItemMoveFile(
            cmd="move_file",
            src=src,
            dst=dst,
            retry_failed_moves=retry_failed_moves,
        ),
        callback=_move_file_callback,
    )


def _lock_path(session: Session, path: str) -> None:
    """Serialize writers of the row for path until the transaction ends.

    Without it, the NOT EXISTS guard in _hand_over_row cannot see a destination
    row that is inserted but not yet committed, so the UPDATE waits for it and then
    fails on files_path_key, which Postgres logs as an error.
    """
    session.execute(select(func.pg_advisory_xact_lock(func.hashtext(path))))


def _hand_over_row(session: Session, src: str, pending_move: PendingMove) -> None:
    """Point the row of a moved file at its destination.

    The destination observer can see the new file long after the source observer
    sees the delete, for instance when it polls, and the file key has to resolve
    in between. The copy has finished once the source is deleted.
    """
    _lock_path(session, pending_move.dst)
    dst_row_exists = select(Files.id).where(Files.path == pending_move.dst).exists()
    stmt = (
        update(Files)
        .where(Files.path == src, ~dst_row_exists)
        .values(
            path=pending_move.dst,
            directory=os.path.dirname(pending_move.dst),
            tier_id=pending_move.tier_id,
            tier_path=pending_move.tier_path,
        )
    )
    session.execute(stmt)


def force_move_files(
    vis: Viseron,
    storage: Storage,
    get_session: Callable[..., Session],
    category: str,
    subcategory: str,
    tier_id: int,
    camera_identifier: str,
    curr_tier: Tier,
    next_tier: Tier | None,
    logger: logging.Logger,
) -> None:
    """Get and move/delete all files in tier."""
    with get_session(expire_on_commit=False) as session:
        stmt = (
            select(Files.path, Files.tier_path)
            .where(Files.camera_identifier == camera_identifier)
            .where(Files.tier_id == tier_id)
            .where(Files.category == category)
            .where(Files.subcategory == subcategory)
        )
        result = session.execute(stmt).all()
        for file in result:
            handle_file(
                vis,
                get_session,
                storage,
                camera_identifier,
                tier_id,
                category,
                subcategory,
                curr_tier,
                next_tier,
                file[0],
                file[1],
                logger,
            )
        session.commit()


def add_file_handler(
    vis: Viseron,
    webserver: Webserver,
    path: str,
    pattern: str,
    camera: AbstractCamera | FailedCamera,
    category: str,
    subcategory: str,
) -> None:
    """Add file handler to webserver."""
    # We have to import this here to avoid circular imports
    # pylint: disable-next=import-outside-toplevel
    from viseron.components.webserver.tiered_file_handler import (  # noqa: PLC0415
        TieredFileHandler,
    )

    webserver.application.add_handlers(
        r".*",
        [
            (
                (rf"/files{pattern}"),
                TieredFileHandler,
                {
                    "path": path,
                    "vis": vis,
                    "camera_identifier": camera.identifier,
                    "failed": bool(isinstance(camera, FailedCamera)),
                    "category": category,
                    "subcategory": subcategory,
                },
            )
        ],
    )


class TimelapseTierHandler(RetentionTierHandler):
    """Handle timelapse files."""

    _tier: TimelapseTier

    def initialize(self) -> None:
        """Initialize timelapse tier."""
        super().initialize()

        self._path = get_timelapse_path(self._tier, self._camera)
        self._interval = self._tier.interval.to_timedelta()
        self.add_file_handler(self._path, rf"{self._path}/(.*.jpg$)")

    def _on_created(self, event: FileCreatedEvent) -> None:
        """Handle file creation with interval-based cleanup."""
        src_path = _src_path(event)

        super()._on_created(event)

        # If no interval is set, keep all files
        if not self._interval:
            return

        # Check if there's already a file within the interval
        try:
            with self._storage.get_session() as session:
                current_file_stmt = select(Files.orig_ctime).where(
                    Files.path == src_path
                )
                current_file_result = session.execute(current_file_stmt).scalar_one()
                current_file_datetime = current_file_result

                interval_start = current_file_datetime - self._interval
                interval_end = current_file_datetime

                stmt = select(Files).where(
                    Files.tier_id == self._tier_id,
                    Files.camera_identifier == self._camera.identifier,
                    Files.category == self._category,
                    Files.subcategory == self._subcategory,
                    Files.path != src_path,
                    Files.orig_ctime >= interval_start,
                    Files.orig_ctime <= interval_end,
                )

                result = session.execute(stmt).scalars().all()

                if result:
                    self._logger.debug(
                        f"File within interval already exists, removing current file: "
                        f"{src_path}"
                    )
                    delete_file(self._storage, src_path)

                    delete_stmt = delete(Files).where(Files.path == src_path)
                    session.execute(delete_stmt)
                    session.commit()

        except Exception as e:  # pylint: disable=broad-except # noqa: BLE001
            self._logger.error(f"Error during timelapse interval cleanup: {e}")
