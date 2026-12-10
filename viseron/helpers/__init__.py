"""General helper functions."""

from __future__ import annotations

import datetime
import functools
import inspect
import linecache
import logging
import math
import os
import re
import resource
import socket
import sys
import time
import tracemalloc
import urllib.parse
from functools import lru_cache
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, Any, Literal, overload
from zoneinfo import ZoneInfoNotFoundError

import cv2
import numpy as np
import psutil
import slugify as unicode_slug
import supervision as sv
import tornado.queues as tq
import tzlocal

from viseron.const import (
    FONT,
    FONT_SIZE,
    FONT_THICKNESS,
    MIN_LABEL_Y_POSITION,
    ULIMIT_WARNING_THRESHOLD,
)

if TYPE_CHECKING:
    import multiprocessing as mp

    from viseron.domains.object_detector.detected_object import DetectedObject
    from viseron.viseron_types import Domain

LOGGER = logging.getLogger(__name__)


def utcnow() -> datetime.datetime:
    """Return current UTC time."""
    return datetime.datetime.now(tz=datetime.timezone.utc)


def get_utc_offset() -> datetime.timedelta:
    """Return the current UTC offset."""
    return datetime.timedelta(seconds=time.localtime().tm_gmtoff)


@functools.lru_cache(maxsize=1)
def get_local_timezone() -> str:
    """Return the server's IANA timezone name, detected via tzlocal."""
    try:
        name = getattr(tzlocal.get_localzone(), "key", None)
    except ZoneInfoNotFoundError:
        name = None

    if not name or name == "local":
        LOGGER.warning(
            "Could not determine the server's timezone, defaulting to UTC. "
            "Set recorder.schedule.timezone explicitly to override."
        )
        return "UTC"
    return name


def daterange_to_utc(
    date: str, utc_offset: datetime.timedelta
) -> tuple[datetime.datetime, datetime.datetime]:
    """Convert date range to UTC.

    The result is independent of the timezone of the server.
    It is adjusted to the clients timezone by subtracting the utc_offset.
    """
    time_from = (
        datetime.datetime.strptime(date, "%Y-%m-%d").replace(
            hour=0, minute=0, second=0, microsecond=0, tzinfo=datetime.timezone.utc
        )
        - utc_offset
    )
    time_to = time_from + datetime.timedelta(
        hours=23, minutes=59, seconds=59, microseconds=999999
    )
    return time_from, time_to


def client_current_datetime(utc_offset: datetime.timedelta) -> datetime.datetime:
    """Return the current datetime adjusted to the clients timezone."""
    return utcnow() + utc_offset


def calculate_relative_contours(
    contours, resolution: tuple[int, int]
) -> list[np.ndarray]:
    """Convert contours with absolute coords to relative."""
    relative_contours = []
    for contour in contours:
        relative_contours.append(np.divide(contour, resolution))

    return relative_contours


@lru_cache(maxsize=1)
def _get_motion_mask(scaled_contours: tuple[bytes, ...]) -> np.ndarray:
    """Return a cached motion mask for scaled contours."""
    grid_size = 1000
    motion_mask = np.zeros((grid_size, grid_size), dtype=np.uint8)
    contours = [
        np.frombuffer(contour, dtype=np.int32).reshape(-1, 2)
        for contour in scaled_contours
    ]
    cv2.fillPoly(motion_mask, contours, (1,))
    return motion_mask


def object_motion_overlap(
    rel_bbox: tuple[float, float, float, float], rel_contours: list[np.ndarray]
) -> float:
    """Return the fraction of the object's relative bbox covered by motion contours.

    rel_bbox: (rel_x1, rel_y1, rel_x2, rel_y2) in 0..1 relative coords.
    rel_contours: list of numpy contour arrays in 0..1 relative coords.
    Returns a float 0.0..1.0. Returns 0.0 if the bbox has zero area or there
    are no contours.
    """
    if len(rel_contours) == 0:
        return 0.0

    coordinate_pair_length = 2
    min_contour_ndim = 2
    min_polygon_points = 3
    grid_size = 1000
    rel_x1, rel_y1, rel_x2, rel_y2 = rel_bbox
    x1 = max(0.0, min(1.0, rel_x1))
    y1 = max(0.0, min(1.0, rel_y1))
    x2 = max(0.0, min(1.0, rel_x2))
    y2 = max(0.0, min(1.0, rel_y2))

    if x2 <= x1 or y2 <= y1:
        return 0.0

    x1_px = math.floor(x1 * grid_size)
    y1_px = math.floor(y1 * grid_size)
    x2_px = math.ceil(x2 * grid_size)
    y2_px = math.ceil(y2 * grid_size)
    bbox_area = (x2_px - x1_px) * (y2_px - y1_px)
    if bbox_area <= 0:
        return 0.0

    scaled_contours = []
    for rel_contour in rel_contours:
        contour = np.asarray(rel_contour, dtype=np.float32)
        if (
            contour.size == 0
            or contour.ndim < min_contour_ndim
            or contour.shape[-1] != coordinate_pair_length
        ):
            continue

        scaled = np.rint(contour.reshape(-1, 2) * grid_size).astype(np.int32)
        np.clip(scaled, 0, grid_size - 1, out=scaled)
        if len(scaled) >= min_polygon_points:
            scaled_contours.append(scaled.tobytes())

    if not scaled_contours:
        return 0.0

    motion_mask = _get_motion_mask(tuple(scaled_contours))
    motion_area = np.count_nonzero(motion_mask[y1_px:y2_px, x1_px:x2_px])
    overlap = motion_area / bbox_area
    return float(max(0.0, min(1.0, overlap)))


def calculate_relative_coords(
    bounding_box: tuple[int, int, int, int], resolution: tuple[int, int]
) -> tuple[float, float, float, float]:
    """Convert absolute coords to relative."""
    x1_relative = round(bounding_box[0] / resolution[0], 3)
    y1_relative = round(bounding_box[1] / resolution[1], 3)
    x2_relative = round(bounding_box[2] / resolution[0], 3)
    y2_relative = round(bounding_box[3] / resolution[1], 3)
    return x1_relative, y1_relative, x2_relative, y2_relative


def calculate_absolute_coords(
    bounding_box: tuple[float, float, float, float], frame_res: tuple[int, int]
) -> tuple[int, int, int, int]:
    """Convert relative coords to absolute."""
    return (
        math.floor(bounding_box[0] * frame_res[0]),
        math.floor(bounding_box[1] * frame_res[1]),
        math.floor(bounding_box[2] * frame_res[0]),
        math.floor(bounding_box[3] * frame_res[1]),
    )


def scale_bounding_box(
    image_size: tuple[int, int, int, int],
    bounding_box: tuple[int, int, int, int],
    target_size,
) -> tuple[float, float, float, float]:
    """Scale a bounding box to target image size."""
    x1p = bounding_box[0] / image_size[0]
    y1p = bounding_box[1] / image_size[1]
    x2p = bounding_box[2] / image_size[0]
    y2p = bounding_box[3] / image_size[1]
    return (
        x1p * target_size[0],
        y1p * target_size[1],
        x2p * target_size[0],
        y2p * target_size[1],
    )


def draw_bounding_box_relative(
    frame, bounding_box, frame_res, color=(255, 0, 0), thickness=1
) -> Any:
    """Draw a bounding box using relative coordinates."""
    topleft = (
        math.floor(bounding_box[0] * frame_res[0]),
        math.floor(bounding_box[1] * frame_res[1]),
    )
    bottomright = (
        math.floor(bounding_box[2] * frame_res[0]),
        math.floor(bounding_box[3] * frame_res[1]),
    )
    return cv2.rectangle(frame, topleft, bottomright, color, thickness)


def put_object_label_relative(
    frame: np.ndarray,
    obj: DetectedObject,
    frame_res: tuple[int, int],
    color: tuple[int, int, int] = (255, 0, 0),
) -> None:
    """Draw a label using relative coordinates."""
    coordinates = (
        math.floor(obj.rel_x1 * frame_res[0]),
        (math.floor(obj.rel_y1 * frame_res[1])) - 5,
    )

    # If label is outside the top of the frame, put it below the bounding box
    if coordinates[1] < MIN_LABEL_Y_POSITION:
        coordinates = (
            math.floor(obj.rel_x1 * frame_res[0]),
            (math.floor(obj.rel_y2 * frame_res[1])) + 5,
        )

    text = f"{obj.label} {int(obj.confidence * 100)}%"
    (text_width, text_height) = cv2.getTextSize(
        text=text,
        fontFace=FONT,
        fontScale=FONT_SIZE,
        thickness=FONT_THICKNESS,
    )[0]

    filter_text = ""
    if obj.filter_hit:
        filter_text = f"Filter: {obj.filter_hit.value}"
        (filter_text_width, filter_text_height) = cv2.getTextSize(
            text=filter_text,
            fontFace=FONT,
            fontScale=FONT_SIZE,
            thickness=FONT_THICKNESS,
        )[0]
        text_width = max(text_width, filter_text_width)
        text_height += filter_text_height + 6

    box_coords = (
        (coordinates[0], coordinates[1] + 5),
        (coordinates[0] + text_width + 2, coordinates[1] - text_height - 3),
    )

    cv2.rectangle(frame, box_coords[0], box_coords[1], color, cv2.FILLED)
    if obj.filter_hit:
        cv2.putText(
            img=frame,
            text=text,
            org=(coordinates[0], coordinates[1] - filter_text_height - 6),
            fontFace=FONT,
            fontScale=FONT_SIZE,
            color=(255, 255, 255),
            thickness=FONT_THICKNESS,
        )
        cv2.putText(
            img=frame,
            text=filter_text,
            org=coordinates,
            fontFace=FONT,
            fontScale=FONT_SIZE,
            color=(255, 255, 255),
            thickness=FONT_THICKNESS,
        )
    else:
        cv2.putText(
            img=frame,
            text=text,
            org=coordinates,
            fontFace=FONT,
            fontScale=FONT_SIZE,
            color=(255, 255, 255),
            thickness=FONT_THICKNESS,
        )


def draw_object(
    frame, obj, camera_resolution: tuple[int, int], color=(150, 0, 0), thickness=1
) -> None:
    """Draw a single object on supplied frame."""
    if obj.relevant:
        color = (0, 150, 0)
    frame = draw_bounding_box_relative(
        frame,
        (
            obj.rel_x1,
            obj.rel_y1,
            obj.rel_x2,
            obj.rel_y2,
        ),
        camera_resolution,
        color=color,
        thickness=thickness,
    )
    put_object_label_relative(frame, obj, camera_resolution, color=color)


def _annotate_frame(
    frame: np.ndarray,
    bounding_boxes: np.ndarray,
    class_ids: np.ndarray,
    labels: list[str] | None,
) -> np.ndarray:
    """Annotate a frame with bounding boxes and labels."""
    detections = sv.Detections(xyxy=bounding_boxes, class_id=class_ids)
    box_corner_annotator = sv.BoxCornerAnnotator(corner_length=20, thickness=4)
    label_annotator = sv.LabelAnnotator(
        text_scale=1.0, border_radius=5, text_thickness=2
    )

    annotated_image = box_corner_annotator.annotate(scene=frame, detections=detections)
    annotated_image = label_annotator.annotate(
        scene=annotated_image, detections=detections, labels=labels
    )
    return annotated_image


def annotate_frame(
    frame: np.ndarray,
    bounding_box: tuple[int, int, int, int],
    label: str | None = None,
) -> np.ndarray:
    """Annotate a frame with a single bounding box and label."""
    _bounding_box = np.array(
        [
            [
                bounding_box[0],
                bounding_box[1],
                bounding_box[2],
                bounding_box[3],
            ]
        ]
    )
    return _annotate_frame(
        frame, _bounding_box, np.array([0]), [label] if label else None
    )


def _get_object_text(detected_object: DetectedObject) -> str:
    """Return text to be displayed for an object."""
    text = f"{detected_object.label.title()} {int(detected_object.confidence * 100)}%"
    if detected_object.filter_hit:
        text += f"\nFilter: {detected_object.filter_hit.value}"
    return text


def draw_objects(
    frame: np.ndarray,
    detected_objects: list[DetectedObject],
    resolution: tuple[int, int] | None = None,
) -> None:
    """Draw objects on supplied frame."""
    if resolution:
        bounding_boxes = np.array(
            [
                list(
                    calculate_absolute_coords(
                        (
                            detected_object.rel_x1,
                            detected_object.rel_y1,
                            detected_object.rel_x2,
                            detected_object.rel_y2,
                        ),
                        resolution,
                    )
                )
                for detected_object in detected_objects
            ]
        )
    else:
        bounding_boxes = np.array(
            [
                [
                    detected_object.abs_x1,
                    detected_object.abs_y1,
                    detected_object.abs_x2,
                    detected_object.abs_y2,
                ]
                for detected_object in detected_objects
            ]
        )
    class_id = np.array([index for index, _ in enumerate(detected_objects)])
    labels = [_get_object_text(detected_object) for detected_object in detected_objects]
    _annotate_frame(frame, bounding_boxes, class_id, labels)


def draw_zones(frame, zones) -> None:
    """Draw zones on supplied frame."""
    for zone in zones:
        if zone.objects_in_zone:
            color = (0, 255, 0)
        else:
            color = (0, 0, 255)
        cv2.polylines(frame, [zone.coordinates], True, color, 2)

        cv2.putText(
            frame,
            zone.name,
            (zone.coordinates[0][0] + 5, zone.coordinates[0][1] + 15),
            FONT,
            FONT_SIZE,
            color,
            FONT_THICKNESS,
        )


def draw_contours(frame, contours, resolution, threshold) -> None:
    """Draw contours on supplied frame."""
    filtered_contours = []
    relevant_contours = []
    for relative_contour, area in zip(contours.rel_contours, contours.contour_areas):
        abs_contour = np.multiply(relative_contour, resolution).astype("int32")
        if area > threshold:
            relevant_contours.append(abs_contour)
            continue
        filtered_contours.append(abs_contour)

    cv2.drawContours(frame, relevant_contours, -1, (255, 0, 255), thickness=2)
    cv2.drawContours(frame, filtered_contours, -1, (130, 0, 75), thickness=1)


def draw_mask(
    text: str,
    frame: np.ndarray,
    mask_points: list[np.ndarray],
    color: tuple[int, int, int] = (255, 255, 255),
) -> None:
    """Draw mask on supplied frame."""
    mask_overlay: np.ndarray = frame.copy()
    # Draw polygon filled with black color
    cv2.fillPoly(
        mask_overlay,
        pts=mask_points,
        color=(0, 0, 0),  # Specify the color as a tuple of three integers
    )
    # Apply overlay on frame with 70% opacity
    cv2.addWeighted(
        mask_overlay,
        0.7,
        frame,
        1 - 0.7,
        0,
        frame,
    )
    # Draw polygon outline
    cv2.polylines(frame, mask_points, True, color, 2)
    try:
        for mask in mask_points:
            image_moment = cv2.moments(mask)
            center_x = int(image_moment["m10"] / image_moment["m00"])
            center_y = int(image_moment["m01"] / image_moment["m00"])
            text_size = cv2.getTextSize(
                text=text,
                fontFace=FONT,
                fontScale=FONT_SIZE,
                thickness=FONT_THICKNESS,
            )[0]
            cv2.putText(
                frame,
                text,
                (center_x - (int(text_size[0] / 2)), center_y + 5),
                FONT,
                FONT_SIZE,
                (255, 255, 255),
                FONT_THICKNESS,
            )
    except ZeroDivisionError:
        LOGGER.warning("Center of mask could not be calculated. No text will be drawn.")


def draw_motion_mask(frame, mask_points) -> None:
    """Draw motion mask."""
    draw_mask("Motion mask", frame, mask_points, color=(0, 140, 255))


def draw_object_mask(frame, mask_points) -> None:
    """Draw object mask."""
    draw_mask("Object mask", frame, mask_points, color=(255, 255, 255))


def draw_post_processor_mask(frame, domain: Domain, mask_points) -> None:
    """Draw post processor mask."""
    draw_mask(
        f"{domain.value.capitalize().replace('_', ' ')} mask",
        frame,
        mask_points,
        color=(255, 125, 0),
    )


def apply_mask(frame: np.ndarray, mask_image) -> None:
    """Apply mask to frame."""
    frame[mask_image] = [0]


def pop_if_full(
    queue: Queue | mp.Queue | tq.Queue,
    item: Any,
    *,
    logger: logging.Logger = LOGGER,
    name: str = "unknown",
    warn: bool = False,
    max_attempts: int = 10,
) -> None:
    """If queue is full, pop item and put the new item, up to max_attempts times."""
    for attempt in range(max(1, max_attempts)):  # Ensure at least one iteration
        try:
            queue.put_nowait(item)
            return
        except (Full, tq.QueueFull):
            if warn:
                logger.warning(f"{name} queue is full. Removing oldest entry")

        try:
            queue.get_nowait()
        except (Empty, tq.QueueEmpty):
            # Another consumer emptied the queue first, so the slot we freed is
            # already gone. Back off before racing for it again.
            time.sleep(0.001 * (attempt + 1))

    raise Full(f"{name} queue is full after {max_attempts} attempts. Giving up.")


def slugify(text: str) -> str:
    """Slugify a given text."""
    return unicode_slug.slugify(text, separator="_")


def create_directory(path: str) -> None:
    """Create a directory."""
    try:
        if not os.path.isdir(path):
            LOGGER.debug(f"Creating folder {path}")
            os.makedirs(path)
    except FileExistsError:
        pass


def generate_numpy_from_coordinates(points):
    """Return a numpy array for a list of x+y coordinates."""
    point_list = []
    for point in points:
        point_list.append([point["x"], point["y"]])
    return np.array(point_list)


def generate_mask(coordinates):
    """Return a mask used to limit motion or object detection to specific areas."""
    mask = []
    for mask_coordinates in coordinates:
        mask.append(generate_numpy_from_coordinates(mask_coordinates["coordinates"]))
    return mask


def generate_mask_image(mask, resolution):
    """Return an image with the mask drawn on it."""
    mask_image = np.zeros(
        (
            resolution[1],
            resolution[0],
            3,
        ),
        np.uint8,
    )
    mask_image[:] = 255

    cv2.fillPoly(mask_image, pts=mask, color=(0, 0, 0))
    return np.where(mask_image[:, :, 0] == [0])


def object_in_polygon(resolution, obj: DetectedObject, coordinates):
    """Check if a DetectedObject is within a boundary."""
    x1, _, x2, y2 = calculate_absolute_coords(
        (
            obj.rel_x1,
            obj.rel_y1,
            obj.rel_x2,
            obj.rel_y2,
        ),
        resolution,
    )
    middle = ((x2 - x1) / 2) + x1
    return cv2.pointPolygonTest(coordinates, (middle, y2), False) >= 0


def letterbox_resize(image: np.ndarray, width, height):
    """Resize image to expected size, keeping aspect ratio and pad with black pixels."""
    image_height, image_width, _ = image.shape
    scale = min(height / image_height, width / image_width)
    output_height = int(image_height * scale)
    output_width = int(image_width * scale)

    image = cv2.resize(
        image, (output_width, output_height), interpolation=cv2.INTER_AREA
    )
    output_image = np.full((height, width, 3), 0, dtype="uint8")
    output_image[
        (height - output_height) // 2 : (height - output_height) // 2 + output_height,
        (width - output_width) // 2 : (width - output_width) // 2 + output_width,
        :,
    ] = image.copy()
    return output_image


@overload
def convert_letterboxed_bbox(
    frame_width: int,
    frame_height: int,
    model_width: int,
    model_height: int,
    bbox: tuple[int, int, int, int],
    *,
    return_absolute: Literal[False] = ...,
) -> tuple[float, float, float, float]: ...


@overload
def convert_letterboxed_bbox(
    frame_width: int,
    frame_height: int,
    model_width: int,
    model_height: int,
    bbox: tuple[int, int, int, int],
    *,
    return_absolute: Literal[True],
) -> tuple[int, int, int, int]: ...


def convert_letterboxed_bbox(
    frame_width: int,
    frame_height: int,
    model_width: int,
    model_height: int,
    bbox: tuple[int, int, int, int],
    *,
    return_absolute: bool = False,
) -> tuple[float, float, float, float] | tuple[int, int, int, int]:
    """Convert boundingbox from a letterboxed image to the original image.

    To improve accuracy, images are resized with letterboxing before running
    object detection. This avoids distorting the image.
    When an image is letterboxed, the bbox does not correspond 1-to-1 with the original
    image, so we need to convert the coordinates
    Args:
        frame_width:
            Width of original input image.
        frame_height:
            Height of original input image.
        model_width:
            Width of object detection model.
        model_height:
            Height of object detection model.
        bbox:
            The ABSOLUTE bounding box coordinates predicted from the model.
        return_absolute:
            If True, return absolute coordinates. If False, return relative coordinates.

    Returns:
        The converted relative or absolute bounding box coordinates.
    """
    if model_width != model_height:
        raise ValueError(
            "Can only convert bbox from a letterboxed image for models of equal "
            f"width and height, got {model_width}x{model_height}",
        )
    x1, y1, x2, y2 = bbox

    scale = min(model_height / frame_height, model_width / frame_width)
    output_height = int(frame_height * scale)
    output_width = int(frame_width * scale)

    if output_width > output_height:  # Horizontal padding
        new_x1 = (
            x1 / model_width
        ) * frame_width  # Scale width from model to frame width
        new_x2 = (
            x2 / model_width
        ) * frame_width  # Scale width from model to frame width
        new_y1 = (
            (y1 - 1 / 2 * (model_height - frame_height / frame_width * model_height))
            * frame_width
            / model_width
        )
        new_y2 = (
            (y2 - 1 / 2 * (model_height - frame_height / frame_width * model_height))
            * frame_width
            / model_width
        )
    else:  # Vertical padding
        new_x1 = (
            (x1 - 1 / 2 * (model_height - frame_width / frame_height * model_height))
            * frame_height
            / model_width
        )
        new_x2 = (
            (x2 - 1 / 2 * (model_height - frame_width / frame_height * model_height))
            * frame_height
            / model_width
        )
        new_y1 = (
            y1 / model_height * frame_height
        )  # Scale height from model to frame height
        new_y2 = (
            y2 / model_height * frame_height
        )  # Scale height from model to frame height
    if return_absolute:
        return (
            round(new_x1),
            round(new_y1),
            round(new_x2),
            round(new_y2),
        )

    return calculate_relative_coords(
        (
            round(new_x1),
            round(new_y1),
            round(new_x2),
            round(new_y2),
        ),
        (frame_width, frame_height),
    )


def zoom_boundingbox(
    frame: np.ndarray,
    bounding_box: tuple[int, int, int, int],
    min_size=300,
    crop_correction_factor=1,
) -> np.ndarray:
    """Zoom in on a bounding box in an image."""
    x1, y1, x2, y2 = bounding_box
    size = max(int(max(x2 - x1, y2 - y1) * crop_correction_factor), min_size)

    x_offset = max(
        0, min(int((x2 - x1) / 2.0 + x1 - size / 2.0), frame.shape[1] - size)
    )
    y_offset = max(
        0, min(int((y2 - y1) / 2.0 + y1 - size / 2.0), frame.shape[0] - size)
    )

    return frame.copy()[y_offset : y_offset + size, x_offset : x_offset + size]


def get_free_port(port=1024, max_port=65535) -> int:
    """Find a free port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        while port <= max_port:
            try:
                sock.bind(("", port))
                return port
            except OSError:
                port += 1
        raise OSError("no free ports")
    finally:
        sock.close()


def escape_string(string: str) -> str:
    """Escape special characters in a string."""
    return urllib.parse.quote(string, safe="")


def normalize_subpath(subpath: str | None) -> str:
    """Normalize subpath to ensure it starts with / and doesn't end with /.

    Collapses multiple leading slashes to a single / to prevent protocol-relative
    URL injection (e.g. //evil.com). A bare / is treated as an empty subpath.
    """
    if not subpath:
        return ""
    subpath = subpath.strip()
    if not subpath.startswith("/"):
        subpath = "/" + subpath
    if subpath.endswith("/"):
        subpath = subpath.rstrip("/")
    # Collapse multiple leading slashes to prevent protocol-relative URLs
    # e.g. //evil.com -> /evil.com
    subpath = "/" + subpath.lstrip("/")
    if subpath == "/":
        return ""
    return subpath


def parse_size_to_bytes(size_str: str) -> int:
    """Convert human-readable size strings to bytes (e.g. '10mb' -> 10485760)."""

    units = {
        "tb": 1024**4,
        "gb": 1024**3,
        "mb": 1024**2,
        "kb": 1024,
        "b": 1,
    }

    size_str = str(size_str).strip().lower()

    # If it's just a number, assume bytes
    if size_str.isdigit():
        return int(size_str)

    # Extract number and unit
    for unit in units:
        if size_str.endswith(unit):
            try:
                number = float(size_str[: -len(unit)])
                return int(number * units[unit])
            except ValueError as err:
                raise ValueError(f"Invalid size format: {size_str}") from err

    raise ValueError(
        f"Invalid size unit in {size_str}. Must be one of: {', '.join(units.keys())}"
    )


def get_image_files_in_folder(folder) -> list[str]:
    """Return all files with JPG, JPEG or PNG extension."""
    return [
        os.path.join(folder, f)
        for f in os.listdir(folder)
        if re.match(r".*\.(jpg|jpeg|png)$", f, flags=re.I)
    ]


def memory_usage_profiler(logger, key_type="lineno", limit=5) -> None:
    """Print a table with the lines that are using the most memory."""
    snapshot = tracemalloc.take_snapshot()
    snapshot = snapshot.filter_traces(
        (
            tracemalloc.Filter(False, "<frozen importlib._bootstrap>"),
            tracemalloc.Filter(False, "<unknown>"),
        )
    )
    top_stats = snapshot.statistics(key_type)

    log_message = "Memory profiler:"
    log_message += "\nTop %s lines" % limit
    for index, stat in enumerate(top_stats[:limit], 1):
        frame = stat.traceback[0]
        # replace "/path/to/module/file.py" with "module/file.py"
        filename = os.sep.join(frame.filename.split(os.sep)[-2:])
        log_message += "\n#{}: {}:{}: {:.1f} KiB".format(
            index,
            filename,
            frame.lineno,
            stat.size / 1024,
        )
        line = linecache.getline(frame.filename, frame.lineno).strip()
        if line:
            log_message += "\n    %s" % line

    other = top_stats[limit:]
    if other:
        size = sum(stat.size for stat in other)
        log_message += f"\n{len(other)} other: {size / 1024:.1f} KiB"
    total = sum(stat.size for stat in top_stats)
    log_message += "\nTotal allocated size: %.1f KiB" % (total / 1024)
    log_message += "\n----------------------------------------------------------------"
    logger.debug(log_message)


def check_fd_usage(logger: logging.Logger) -> None:
    """Warn if file descriptor usage approaches the limit."""
    try:
        num_fds = len(os.listdir("/proc/self/fd"))
    except FileNotFoundError:
        return

    soft_limit, _hard_limit = resource.getrlimit(resource.RLIMIT_NOFILE)
    pct = (num_fds / soft_limit) * 100

    if pct > ULIMIT_WARNING_THRESHOLD:
        logger.warning(
            "File descriptor usage critical: %d/%d (%.0f%%). "
            "Configure ulimit or restart to prevent EMFILE errors.",
            num_fds,
            soft_limit,
            pct,
        )
        return
    logger.debug(
        "File descriptor usage: %d/%d (%.0f%%)",
        num_fds,
        soft_limit,
        pct,
    )


def caller_name(skip=2) -> str:
    """Get a name of a caller in the format module.class.method.

    'skip' specifies how many levels of stack to skip while getting caller
    name. skip=1 means "who calls me", skip=2 "who calls my caller" etc.

    An empty string is returned if skipped levels exceed stack height

    Taken from: https://gist.github.com/techtonik/2151727
    """

    def stack_(frame):
        framelist = []
        while frame:
            framelist.append(frame)
            frame = frame.f_back
        return framelist

    stack = stack_(sys._getframe(1))  # pylint: disable=protected-access
    start = 0 + skip
    if len(stack) < start + 1:
        return ""
    parentframe = stack[start]

    name = []
    module = inspect.getmodule(parentframe)
    if module:
        name.append(module.__name__)
    if "self" in parentframe.f_locals:
        name.append(parentframe.f_locals["self"].__class__.__name__)
    codename = parentframe.f_code.co_name
    if codename != "<module>":  # top level usually
        name.append(codename)  # function or a method
    del parentframe
    return ".".join(name)


def kill_zombie_processes():
    """Kill any leftover processes.

    If Viseron crashes or is forcefully stopped, child processes
    (e.g., ffmpeg, gstreamer) might be left running. This function
    scans for such processes and kills them.
    """
    current_pid = os.getpid()

    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            # Skip current process
            if proc.info["pid"] == current_pid:
                continue

            name = proc.info["name"] or ""
            cmdline = " ".join(proc.info["cmdline"] or [])

            should_kill = False
            # Check name-based patterns
            if (
                cmdline.startswith("ffmpeg_")
                or cmdline.startswith("gstreamer_")
                or cmdline.startswith("viseron_")
                or cmdline.startswith("viseron.")
            ):
                should_kill = True

            # Check cmdline python processes spawned by Viseron
            if "python" in name and cmdline.startswith("viseron"):
                should_kill = True

            if should_kill:
                LOGGER.warning(
                    f"Killing leftover process {proc.info['pid']}: {cmdline}"
                )
                proc.kill()

        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            # Process might have already died or we don't have permission
            pass


def find_file(name: str, paths: list[str]):
    """Find file in directory."""
    for path in paths:
        for root, _dirs, files in os.walk(path):
            if name in files:
                return os.path.join(root, name)
    return None
