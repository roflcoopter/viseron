"""WebSocket API commands."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import enum
import inspect
import logging
import os
import shutil
import signal
import time
import uuid
from functools import wraps
from typing import TYPE_CHECKING, Any, overload

import voluptuous as vol
from debouncer import DebounceOptions, debounce
from sqlalchemy import select
from sqlalchemy.exc import NoResultFound

from viseron.components.storage.const import (
    EVENT_FILE_CREATED,
    EVENT_FILE_DELETED,
    TIER_CATEGORY_RECORDER,
    TIER_SUBCATEGORY_SEGMENTS,
    TIMELAPSE_RENDER_MANAGER,
)
from viseron.components.storage.models import (
    Motion,
    Objects,
    PostProcessorResults,
    Recordings,
)
from viseron.components.storage.queries import (
    get_recording_fragments,
    get_time_period_fragments,
)
from viseron.components.storage.timelapse_render import (
    TimelapseNoFramesError,
    TimelapseRenderBusyError,
    TimelapseRenderCancelled,
    TimelapseRenderError,
    TimelapseRenderRequest,
)
from viseron.components.webserver.auth import Role
from viseron.components.webserver.const import (
    DOWNLOAD_PATH,
    TIMELAPSE_DEFAULT_MAX_FRAMES,
    TIMELAPSE_MAX_RENDER_FRAMES,
    TIMELAPSE_RENDER_WIDTHS,
    WS_ERROR_INVALID_FORMAT,
    WS_ERROR_NOT_FOUND,
    WS_ERROR_RELOAD_CONFIG_FAILED,
    WS_ERROR_SAVE_CONFIG_FAILED,
    WS_ERROR_UNKNOWN_ERROR,
)
from viseron.components.webserver.download_token import DownloadToken
from viseron.const import CONFIG_PATH, EVENT_STATE_CHANGED, RESTART_EXIT_CODE
from viseron.domains.camera.const import DOMAIN as CAMERA_DOMAIN
from viseron.domains.camera.fragmenter import (
    Fragment,
    Timespan,
    get_available_timespans,
)
from viseron.exceptions import DomainNotRegisteredError, Unauthorized
from viseron.helpers import create_directory, daterange_to_utc, get_utc_offset
from viseron.helpers.template import render_template
from viseron.helpers.validators import TIMESTAMP, jinja2_template
from viseron.reload import reload_config

from .messages import (
    BASE_MESSAGE_SCHEMA,
    cancel_subscription_message,
    error_message,
    pong_message,
    result_message,
    subscription_error_message,
    subscription_result_message,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from viseron import Event, Viseron
    from viseron.components.storage.util import EventFileCreated, EventFileDeleted
    from viseron.states import EventStateChangedData

    from . import WebSocketHandler

LOGGER = logging.getLogger(__name__)


@overload
def websocket_command(schema: dict[Any, Any]) -> Callable: ...


@overload
def websocket_command(schema: dict[Any, Any], command: str) -> Callable: ...


@overload
def websocket_command(schema: vol.Schema, command: str) -> Callable: ...


def websocket_command(
    schema: dict[Any, Any] | vol.Schema, command: str | None = None
) -> Callable:
    """Websocket command decorator."""
    if isinstance(schema, dict):
        if command is None:
            command = schema["type"]

    def decorate(func):
        """Decorate websocket command function."""
        setattr(func, "command", command)
        setattr(func, "schema", BASE_MESSAGE_SCHEMA.extend(schema))
        return func

    return decorate


def require_admin(func):
    """Websocket decorator to require user to be an admin."""

    if inspect.iscoroutinefunction(func):

        @wraps(func)
        async def async_with_admin(
            connection: WebSocketHandler, message: dict[str, Any]
        ) -> None:
            """Check admin and call async function."""
            if connection.webserver.auth:
                user = connection.current_user
                if user is None or not user.role == Role.ADMIN:
                    raise Unauthorized()

            await func(connection, message)

        return async_with_admin

    @wraps(func)
    def with_admin(connection: WebSocketHandler, message: dict[str, Any]) -> None:
        """Check admin and call function."""
        if connection.webserver.auth:
            user = connection.current_user
            if user is None or not user.role == Role.ADMIN:
                raise Unauthorized()

        func(connection, message)

    return with_admin


def _camera_identifier_from_event(vis: Viseron, event: Event) -> str | None:
    """Return the identifier of the camera an event belongs to, if any.

    A camera-scoped event either carries the identifier in its data or embeds it
    in the topic. The position within the topic differs between event types
    ("{camera_identifier}/objects", "object_detector/{camera_identifier}/result",
    "domain/setup/{status}/{domain}/{identifier}"), so every segment is resolved
    against the registered cameras instead of assuming a fixed one.
    """
    camera_identifier = getattr(event.data, "camera_identifier", None)
    if isinstance(camera_identifier, str):
        return camera_identifier

    try:
        cameras = vis.get_registered_identifiers(CAMERA_DOMAIN)
    except DomainNotRegisteredError:
        return None

    for segment in event.name.split("/"):
        if segment in cameras:
            return segment
    return None


def _assigned_cameras(connection: WebSocketHandler) -> list[str] | None:
    """Return the cameras the connection is limited to.

    None means unrestricted: no authenticated user, an admin, or a user with an
    empty assignment, which the admin UI documents as access to all cameras.
    """
    user = connection.current_user
    if user is None or user.role == Role.ADMIN:
        return None
    return user.assigned_cameras


def _event_allowed(connection: WebSocketHandler, event: Event) -> bool:
    """Return whether the connection may receive an event."""
    assigned_cameras = _assigned_cameras(connection)
    if assigned_cameras is None:
        return True

    camera_identifier = _camera_identifier_from_event(connection.vis, event)
    if camera_identifier is None:
        return True

    return camera_identifier in assigned_cameras


def _entity_allowed(connection: WebSocketHandler, entity_id: str) -> bool:
    """Return whether the connection may see an entity.

    The states registry records the identifier an entity was registered under,
    which for entities belonging to a camera is the camera identifier.
    """
    assigned_cameras = _assigned_cameras(connection)
    if assigned_cameras is None:
        return True

    identifier = connection.vis.states.get_entity_identifier(entity_id)
    if identifier is None:
        return True

    try:
        cameras = connection.vis.get_registered_identifiers(CAMERA_DOMAIN)
    except DomainNotRegisteredError:
        return True

    if identifier not in cameras:
        return True

    return identifier in assigned_cameras


def _state_changed_allowed(
    connection: WebSocketHandler, event: Event[EventStateChangedData]
) -> bool:
    """Return whether the connection may receive a state change."""
    return _entity_allowed(connection, event.data.entity_id)


@websocket_command({vol.Required("type"): "ping"})
async def ping(connection: WebSocketHandler, message) -> None:
    """Respond to ping."""
    await connection.async_send_message(pong_message(message["command_id"]))


@websocket_command(
    {
        vol.Required("type"): "subscribe_event",
        vol.Required("event"): str,
        # Use only when not consuming the data, as the debounced events will be lost
        vol.Optional("debounce", default=None): vol.Maybe(vol.Any(float, int)),
    }
)
async def subscribe_event(connection: WebSocketHandler, message) -> None:
    """Subscribe to an event."""

    async def forward_event(event: Event) -> None:
        """Forward event to WebSocket connection."""
        if not _event_allowed(connection, event):
            return

        await connection.async_send_message(
            subscription_result_message(message["command_id"], event)
        )

    @debounce(
        wait=message["debounce"],
        options=DebounceOptions(  # pylint: disable=unexpected-keyword-arg
            time_window=message["debounce"],
        ),
    )
    async def debounced_forward_event(event: Event) -> None:
        """Debounce forward event to WebSocket connection.

        Use only when the data is not of importance as information may be lost!
        """
        await forward_event(event)

    connection.subscriptions[message["command_id"]] = connection.vis.listen_event(
        message["event"],
        debounced_forward_event if message["debounce"] else forward_event,
        ioloop=connection.ioloop,
    )
    await connection.async_send_message(result_message(message["command_id"]))


@websocket_command(
    {
        vol.Required("type"): "unsubscribe_event",
        vol.Required("subscription"): int,
    }
)
async def unsubscribe_event(connection: WebSocketHandler, message) -> None:
    """Unsubscribe to an event."""
    subscription = message["subscription"]
    if subscription in connection.subscriptions:
        connection.subscriptions.pop(subscription)()
        await connection.async_send_message(result_message(message["command_id"]))
        return

    await connection.async_send_message(
        error_message(
            message["command_id"],
            WS_ERROR_NOT_FOUND,
            f"Subscription with command_id {message['subscription']} not found.",
        )
    )


@websocket_command(
    {
        vol.Required("type"): "subscribe_states",
        vol.Exclusive("entity_id", "entity"): str,
        vol.Exclusive("entity_ids", "entity"): [str],
    }
)
async def subscribe_states(connection: WebSocketHandler, message) -> None:
    """Subscribe to state changes for one or multiple entities."""

    async def forward_state_change(event: Event[EventStateChangedData]) -> None:
        """Forward state_changed event to WebSocket connection."""
        if not _state_changed_allowed(connection, event):
            return

        if "entity_id" in message:
            if event.data.entity_id == message["entity_id"]:
                await connection.async_send_message(
                    subscription_result_message(message["command_id"], event)
                )
            return
        if "entity_ids" in message:
            if event.data.entity_id in message["entity_ids"]:
                await connection.async_send_message(
                    subscription_result_message(message["command_id"], event)
                )
            return
        await connection.async_send_message(
            subscription_result_message(message["command_id"], event)
        )

    connection.subscriptions[message["command_id"]] = connection.vis.listen_event(
        EVENT_STATE_CHANGED,
        forward_state_change,
        ioloop=connection.ioloop,
    )
    await connection.async_send_message(result_message(message["command_id"]))


@websocket_command(
    {
        vol.Required("type"): "unsubscribe_states",
        vol.Required("subscription"): int,
    }
)
async def unsubscribe_states(connection: WebSocketHandler, message) -> None:
    """Unsubscribe to state changes."""
    message["type"] = "unsubscribe_event"
    await unsubscribe_event(connection, message)


@websocket_command({vol.Required("type"): "get_cameras"})
async def get_cameras(connection: WebSocketHandler, message) -> None:
    """Get all registered cameras."""
    await connection.async_send_message(
        result_message(
            message["command_id"],
            connection.get_cameras(),
        ),
    )


@require_admin
@websocket_command({vol.Required("type"): "get_config"})
async def get_config(connection: WebSocketHandler, message) -> None:
    """Return config in text format."""

    def read_config() -> str:
        with open(CONFIG_PATH, encoding="utf-8") as config_file:
            return config_file.read()

    config = await connection.run_in_executor(read_config)

    await connection.async_send_message(
        result_message(
            message["command_id"],
            {"config": config},
        )
    )


@require_admin
@websocket_command({vol.Required("type"): "save_config", vol.Required("config"): str})
async def save_config(connection: WebSocketHandler, message) -> None:
    """Save config to file."""

    def _save_config():
        with open(CONFIG_PATH, "w", encoding="utf-8") as config_file:
            config_file.write(message["config"])

    try:
        await connection.run_in_executor(_save_config)
    except Exception as exception:  # pylint: disable=broad-except
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_SAVE_CONFIG_FAILED,
                str(exception),
            )
        )
        return

    await connection.async_send_message(
        result_message(
            message["command_id"],
        )
    )


@require_admin
@websocket_command({vol.Required("type"): "restart_viseron"})
async def restart_viseron(connection: WebSocketHandler, message) -> None:
    """Restart Viseron."""
    connection.vis.exit_code = RESTART_EXIT_CODE
    os.kill(os.getpid(), signal.SIGINT)
    await connection.async_send_message(
        result_message(
            message["command_id"],
        )
    )


@require_admin
@websocket_command({vol.Required("type"): "reload_config"})
async def handle_reload_config(connection: WebSocketHandler, message) -> None:
    """Reload configuration."""
    try:
        result = await connection.run_in_executor(reload_config, connection.vis)
    except Exception as exception:  # pylint: disable=broad-except # noqa: BLE001
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_RELOAD_CONFIG_FAILED,
                str(exception),
            )
        )
        return

    await connection.async_send_message(
        result_message(
            message["command_id"],
            {
                "success": result.success,
                "restart_required": result.restart_required,
            },
        )
    )


@websocket_command({vol.Required("type"): "get_entities"})
async def get_entities(connection: WebSocketHandler, message) -> None:
    """Get all registered entities."""
    entities = await connection.run_in_executor(connection.vis.get_entities)
    entities = {
        entity_id: entity
        for entity_id, entity in entities.items()
        if _entity_allowed(connection, entity_id)
    }

    await connection.async_send_message(
        result_message(message["command_id"], entities),
    )


FORWARD_TIMESPANS_LOCK = asyncio.Lock()


@websocket_command(
    command="subscribe_timespans",
    schema={
        vol.Required("type"): "subscribe_timespans",
        vol.Required("camera_identifiers"): [str],
        vol.Required("date"): vol.Any(str, None),
        vol.Optional("debounce", default=5): vol.Any(float, int),
    },
)
async def subscribe_timespans(connection: WebSocketHandler, message) -> None:
    """Subscribe to cameras available timespans."""
    camera_identifiers: list[str] = message["camera_identifiers"]
    for camera_identifier in camera_identifiers:
        camera = connection.get_camera(camera_identifier)
        if camera is None:
            await connection.async_send_message(
                error_message(
                    message["command_id"],
                    WS_ERROR_NOT_FOUND,
                    f"Camera with identifier {camera_identifier} not found.",
                )
            )
            return

    # Convert local start of day to UTC
    if date := message.get("date"):
        time_from, time_to = daterange_to_utc(date, connection.utc_offset)
    else:
        time_from = datetime.datetime(1970, 1, 1, 0, 0, 0)
        time_to = datetime.datetime(2999, 12, 31, 23, 59, 59, 999999)

    def get_timespans() -> list[Timespan]:
        """Get available timespans."""
        return get_available_timespans(
            connection.get_session,
            camera_identifiers,
            time_from.timestamp(),
            time_to.timestamp(),
        )

    setattr(connection, "forward_timespans_last_call", 0.0)

    async def forward_timespans(
        _event: Event[EventFileCreated] | Event[EventFileDeleted] | None = None,
    ) -> None:
        """Forward timespans to WebSocket connection."""
        async with FORWARD_TIMESPANS_LOCK:
            if (
                time.time() - getattr(connection, "forward_timespans_last_call", 0.0)
                < message["debounce"]
            ):
                return

            timespans = await connection.run_in_executor(get_timespans)
            await connection.async_send_message(
                subscription_result_message(
                    message["command_id"], {"timespans": timespans}
                )
            )
            setattr(connection, "forward_timespans_last_call", time.time())

    subs = []
    for camera_identifier in camera_identifiers:
        subs.append(
            connection.vis.listen_event(
                EVENT_FILE_CREATED.format(
                    camera_identifier=camera_identifier,
                    category=TIER_CATEGORY_RECORDER,
                    subcategory=TIER_SUBCATEGORY_SEGMENTS,
                ),
                forward_timespans,
                ioloop=connection.ioloop,
            )
        )
        subs.append(
            connection.vis.listen_event(
                EVENT_FILE_DELETED.format(
                    camera_identifier=camera_identifier,
                    category=TIER_CATEGORY_RECORDER,
                    subcategory=TIER_SUBCATEGORY_SEGMENTS,
                ),
                forward_timespans,
                ioloop=connection.ioloop,
            )
        )

    def unsubscribe() -> None:
        """Unsubscribe."""
        for unsub in subs:
            unsub()

    connection.subscriptions[message["command_id"]] = unsubscribe
    await connection.async_send_message(result_message(message["command_id"]))
    await forward_timespans()


@websocket_command(
    {
        vol.Required("type"): "unsubscribe_timespans",
        vol.Required("subscription"): int,
    }
)
async def unsubscribe_timespans(connection: WebSocketHandler, message) -> None:
    """Unsubscribe to a cameras available timespans."""
    message["type"] = "unsubscribe_event"
    await unsubscribe_event(connection, message)


@websocket_command(
    {
        vol.Required("type"): "export_recording",
        vol.Required("camera_identifier"): str,
        vol.Required("recording_id"): int,
    }
)
async def export_recording(connection: WebSocketHandler, message) -> None:
    """Export a recording."""
    camera = connection.get_camera(message["camera_identifier"])
    if camera is None:
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                f"Camera with identifier {message['camera_identifier']} not found.",
            )
        )
        return

    def _result() -> dict[str, Any] | str:
        with connection.get_session() as session:
            try:
                recording = session.execute(
                    select(Recordings)
                    .where(Recordings.id == message["recording_id"])
                    .where(Recordings.camera_identifier == camera.identifier)
                ).scalar_one()
            except NoResultFound:
                return subscription_error_message(
                    message["command_id"],
                    WS_ERROR_NOT_FOUND,
                    f"Recording with id {message['recording_id']} not found.",
                )

        files = get_recording_fragments(
            message["recording_id"],
            camera.recorder.lookback,
            connection.get_session,
        )
        fragments = [
            Fragment(file.filename, file.path, file.duration, file.orig_ctime)
            for file in files
        ]
        if not fragments:
            return subscription_error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                "No fragments found for recording.",
            )
        recording_mp4 = camera.fragmenter.concatenate_fragments(fragments)
        if not recording_mp4:
            return subscription_error_message(
                message["command_id"],
                WS_ERROR_UNKNOWN_ERROR,
                "Failed to concatenate fragments for recording.",
            )

        create_directory(DOWNLOAD_PATH)
        time_string = (recording.start_time + get_utc_offset()).strftime(
            "%Y-%m-%d-%H-%M-%S"
        )
        video_name = f"{camera.identifier}-{time_string}.{camera.extension}"
        new_path = os.path.join(DOWNLOAD_PATH, video_name)
        shutil.move(recording_mp4, new_path)

        download_token = DownloadToken(
            filename=new_path,
            token=str(uuid.uuid4()),
            delete_after_download=True,
        )
        connection.webserver.download_tokens[download_token.token] = download_token

        return subscription_result_message(
            message["command_id"],
            {
                "filename": download_token.filename,
                "token": download_token.token,
            },
        )

    await connection.async_send_message(result_message(message["command_id"]))
    await connection.async_send_message(await connection.run_in_executor(_result))
    await connection.async_send_message(
        cancel_subscription_message(message["command_id"]),
    )


class EventTypeModelEnum(enum.Enum):
    """Enum for event type string and their corresponding DB model."""

    MOTION = Motion
    OBJECT = Objects
    FACE_RECOGNITION = PostProcessorResults
    IMAGE_CLASSIFICATION = PostProcessorResults
    LICENSE_PLATE_RECOGNITION = PostProcessorResults


@websocket_command(
    {
        vol.Required("type"): "export_snapshot",
        vol.Required("event_type"): str,
        vol.Required("camera_identifier"): str,
        vol.Required("snapshot_id"): int,
    }
)
async def export_snapshot(connection: WebSocketHandler, message) -> None:
    """Export a snapshot."""
    camera = connection.get_camera(message["camera_identifier"])
    if camera is None:
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                f"Camera with identifier {message['camera_identifier']} not found.",
            )
        )
        return

    try:
        model = EventTypeModelEnum[message["event_type"].upper()].value
    except KeyError:
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                f"Event type {message['event_type']} not found.",
            )
        )
        return

    def _result() -> dict[str, Any] | str:
        with connection.get_session() as session:
            try:
                event = session.execute(
                    select(model)
                    .where(model.id == message["snapshot_id"])
                    .where(model.camera_identifier == camera.identifier)
                ).scalar_one()
            except NoResultFound:
                return error_message(
                    message["command_id"],
                    WS_ERROR_NOT_FOUND,
                    f"Snapshot with id {message['snapshot_id']} not found.",
                )
            if event.snapshot_path is None:
                # Motion events are inserted without a frame (e.g. MQTT motion
                # events), so there is no snapshot file to export.
                return error_message(
                    message["command_id"],
                    WS_ERROR_NOT_FOUND,
                    f"Snapshot with id {message['snapshot_id']} not found.",
                )

        create_directory(DOWNLOAD_PATH)
        time_string = (event.created_at + get_utc_offset()).strftime(
            "%Y-%m-%d-%H-%M-%S"
        )
        filename = f"{camera.identifier}-{time_string}.jpg"
        new_path = os.path.join(DOWNLOAD_PATH, filename)
        shutil.copy(event.snapshot_path, new_path)

        download_token = DownloadToken(
            filename=new_path,
            token=str(uuid.uuid4()),
            delete_after_download=True,
        )
        connection.webserver.download_tokens[download_token.token] = download_token

        return subscription_result_message(
            message["command_id"],
            {
                "filename": download_token.filename,
                "token": download_token.token,
            },
        )

    await connection.async_send_message(result_message(message["command_id"]))
    await connection.async_send_message(await connection.run_in_executor(_result))
    await connection.async_send_message(
        cancel_subscription_message(message["command_id"]),
    )


@websocket_command(
    {
        vol.Required("type"): "export_timespan",
        vol.Required("camera_identifier"): str,
        vol.Required("start"): int,
        vol.Required("end"): int,
    }
)
async def export_timespan(connection: WebSocketHandler, message) -> None:
    """Export a timespan."""
    camera = connection.get_camera(message["camera_identifier"])
    if camera is None:
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                f"Camera with identifier {message['camera_identifier']} not found.",
            )
        )
        return

    def _result() -> dict[str, Any] | str:
        files = get_time_period_fragments(
            [camera.identifier],
            message["start"],
            message["end"],
            connection.get_session,
        )
        if not files:
            return subscription_error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                "No fragments found for timespan.",
            )

        fragments = [
            Fragment(file.filename, file.path, file.duration, file.orig_ctime)
            for file in files
        ]
        timespan_video = camera.fragmenter.concatenate_fragments(fragments)
        if not timespan_video:
            return subscription_error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                "Failed to concatenate fragments.",
            )

        create_directory(DOWNLOAD_PATH)
        # fromtimestamp automatically converts to server timezone
        time_string = (datetime.datetime.fromtimestamp(message["start"])).strftime(
            "%Y-%m-%d-%H-%M-%S"
        )
        video_name = (
            f"{camera.identifier}-{time_string}{os.path.splitext(timespan_video)[1]}"
        )
        new_path = os.path.join(DOWNLOAD_PATH, video_name)
        shutil.move(timespan_video, new_path)

        download_token = DownloadToken(
            filename=new_path,
            token=str(uuid.uuid4()),
            delete_after_download=True,
        )
        connection.webserver.download_tokens[download_token.token] = download_token

        return subscription_result_message(
            message["command_id"],
            {
                "filename": download_token.filename,
                "token": download_token.token,
            },
        )

    await connection.async_send_message(result_message(message["command_id"]))
    await connection.async_send_message(await connection.run_in_executor(_result))
    await connection.async_send_message(
        cancel_subscription_message(message["command_id"])
    )


_RENDER_TASKS: set[asyncio.Task] = set()


@websocket_command(
    {
        vol.Required("type"): "render_timelapse",
        vol.Required("camera_identifier"): str,
        vol.Required("start"): TIMESTAMP,
        vol.Required("end"): TIMESTAMP,
        vol.Optional("fps", default=30): vol.All(int, vol.Range(min=1, max=60)),
        vol.Optional("max_frames", default=TIMELAPSE_DEFAULT_MAX_FRAMES): vol.All(
            int, vol.Range(min=1, max=TIMELAPSE_MAX_RENDER_FRAMES)
        ),
        vol.Optional("max_width", default=None): vol.Any(
            None, vol.In(TIMELAPSE_RENDER_WIDTHS)
        ),
    }
)
async def render_timelapse(connection: WebSocketHandler, message) -> None:
    """Render timelapse frames to an MP4 and report progress as it renders.

    The render runs in the background so that other commands on the connection
    are not blocked while it runs.
    """
    command_id = message["command_id"]
    camera = connection.get_camera(message["camera_identifier"])
    if camera is None or camera.timelapse_folder is None:
        await connection.async_send_message(
            error_message(
                command_id,
                WS_ERROR_NOT_FOUND,
                f"Timelapse for camera {message['camera_identifier']} not found.",
            )
        )
        return

    if message["end"] <= message["start"]:
        await connection.async_send_message(
            error_message(
                command_id, WS_ERROR_INVALID_FORMAT, "end must be after start"
            )
        )
        return

    await connection.async_send_message(result_message(command_id))

    def on_status(status: dict[str, Any]) -> None:
        connection.send_message(subscription_result_message(command_id, status))

    try:
        job = connection.vis.data[TIMELAPSE_RENDER_MANAGER].submit(
            TimelapseRenderRequest(
                camera_identifier=camera.identifier,
                start=message["start"],
                end=message["end"],
                fps=message["fps"],
                max_frames=message["max_frames"],
                max_width=message["max_width"],
            ),
            connection.get_session,
            on_status,
        )
    except TimelapseRenderBusyError:
        await connection.async_send_message(
            subscription_error_message(
                command_id,
                WS_ERROR_UNKNOWN_ERROR,
                "Too many timelapse renders are queued, try again later.",
            )
        )
        await connection.async_send_message(cancel_subscription_message(command_id))
        return
    # unsubscribe_event and closing the connection both cancel the render
    connection.subscriptions[command_id] = job.cancel

    def _move_to_downloads(temp_path: str, token: str) -> str:
        create_directory(DOWNLOAD_PATH)
        # fromtimestamp automatically converts to server timezone
        start_string, end_string = (
            datetime.datetime.fromtimestamp(message[key]).strftime("%Y-%m-%d-%H-%M-%S")
            for key in ("start", "end")
        )
        # The token makes the path unique when the same range is rendered twice
        new_path = os.path.join(
            DOWNLOAD_PATH,
            f"{camera.identifier}-timelapse-{start_string}-{end_string}-"
            f"{token[:8]}.mp4",
        )
        try:
            shutil.move(temp_path, new_path)
        except BaseException:
            # A move across filesystems can fail halfway, leaving both files
            for path in (temp_path, new_path):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
            raise
        return new_path

    async def _complete(temp_path: str) -> dict[str, Any] | None:
        """Hand the rendered video out as a download, None if cancelled."""
        token = str(uuid.uuid4())
        try:
            path = await connection.run_in_executor(
                _move_to_downloads, temp_path, token
            )
        except Exception:  # pylint: disable=broad-except
            LOGGER.exception("Failed to move rendered timelapse to downloads")
            return subscription_error_message(
                command_id, WS_ERROR_UNKNOWN_ERROR, "Unknown error"
            )
        # Checked after the move since unsubscribe can run while it is awaited
        if command_id not in connection.subscriptions:
            await connection.run_in_executor(os.remove, path)
            return None
        download_token = DownloadToken(
            filename=path,
            token=token,
            delete_after_download=True,
        )
        connection.webserver.download_tokens[download_token.token] = download_token
        return subscription_result_message(
            command_id,
            {
                "status": "done",
                "filename": download_token.filename,
                "token": download_token.token,
            },
        )

    async def _finish() -> None:
        try:
            temp_path = await asyncio.wrap_future(job.future)
        except (asyncio.CancelledError, TimelapseRenderCancelled):
            return
        except TimelapseNoFramesError as error:
            result = subscription_error_message(
                command_id, WS_ERROR_NOT_FOUND, str(error)
            )
        except TimelapseRenderError as error:
            LOGGER.error("Timelapse render failed: %s", error)
            result = subscription_error_message(
                command_id, WS_ERROR_UNKNOWN_ERROR, str(error)
            )
        except Exception:  # pylint: disable=broad-except
            LOGGER.exception("Timelapse render failed")
            result = subscription_error_message(
                command_id, WS_ERROR_UNKNOWN_ERROR, "Unknown error"
            )
        else:
            completed = await _complete(temp_path)
            if completed is None:
                return
            result = completed

        if connection.subscriptions.pop(command_id, None) is None:
            # Unsubscribed while the render was failing
            return
        await connection.async_send_message(result)
        await connection.async_send_message(cancel_subscription_message(command_id))

    task = asyncio.create_task(_finish())
    _RENDER_TASKS.add(task)
    task.add_done_callback(_RENDER_TASKS.discard)


@require_admin
@websocket_command(
    {
        vol.Required("type"): "render_template",
        vol.Required("template"): str,
    }
)
async def handle_render_template(connection: WebSocketHandler, message) -> None:
    """Render a Jinja2 template."""
    template = message["template"]
    try:
        jinja2_template(template)
        rendered = await connection.run_in_executor(
            render_template, connection.vis, template
        )
    except Exception as exception:  # pylint: disable=broad-except
        LOGGER.debug("Failed to render template: %s", exception)
        await connection.async_send_message(
            error_message(
                message["command_id"],
                WS_ERROR_NOT_FOUND,
                f"Failed to render template: {exception}",
            )
        )
        return
    await connection.async_send_message(result_message(message["command_id"], rendered))


@websocket_command({vol.Required("type"): "get_setup_status"})
async def get_setup_status(connection: WebSocketHandler, message) -> None:
    """Get combined setup status for all components and domains."""
    status = await connection.run_in_executor(connection.vis.get_setup_status)
    await connection.async_send_message(
        result_message(message["command_id"], status),
    )
