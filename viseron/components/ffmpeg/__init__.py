"""FFmpeg component."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from viseron.domains import setup_domain
from viseron.domains.camera.const import DOMAIN as CAMERA_DOMAIN

from .config import FFmpegRoot
from .const import COMPONENT

if TYPE_CHECKING:
    from viseron import Viseron

CONFIG_SCHEMA = FFmpegRoot

LOGGER = logging.getLogger(__name__)


def setup_domains(vis: Viseron, config: FFmpegRoot) -> None:
    """Set up ffmpeg domains."""
    for camera_identifier, camera_config in config.ffmpeg.camera.items():
        pruned_config = {}
        pruned_config[camera_identifier] = camera_config
        setup_domain(
            vis, COMPONENT, CAMERA_DOMAIN, pruned_config, identifier=camera_identifier
        )
