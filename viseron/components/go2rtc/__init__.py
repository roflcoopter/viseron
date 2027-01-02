"""go2rtc component."""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import requests
from pydantic import Field
from ruamel.yaml import YAML

from viseron.helpers.config_model import ComponentRoot

from .const import COMPONENT, DESC_COMPONENT, GO2RTC_CONFIG

if TYPE_CHECKING:
    from viseron import Viseron

LOGGER = logging.getLogger(__name__)


class Go2RTCRoot(ComponentRoot):
    """Config with the go2rtc component at the root."""

    go2rtc: dict[Any, Any] = Field(description=DESC_COMPONENT)


CONFIG_SCHEMA = Go2RTCRoot


def setup(vis: Viseron, config: Go2RTCRoot) -> bool:
    """Set up the go2rtc component."""
    vis.data[COMPONENT] = Go2RTC(vis, {COMPONENT: config.go2rtc})

    return True


def unload(vis: Viseron) -> None:
    """Unload the go2rtc component."""
    vis.data.pop(COMPONENT, None)


class Go2RTC:
    """Go2RTC class."""

    def __init__(self, vis: Viseron, config: dict[str, Any]) -> None:
        """Initialize go2rtc."""
        self._vis = vis
        self._config = config

        self._create_config()
        self.restart()

    def _create_config(self) -> None:
        yaml = YAML()
        with open(GO2RTC_CONFIG, "w", encoding="utf-8") as config_file:
            yaml.dump(self._config[COMPONENT], config_file)

    def configured_cameras(self) -> list[str]:
        """Return a list of configured cameras."""
        try:
            response = requests.get("http://localhost:1984/api/streams", timeout=5)
            response.raise_for_status()
            cameras = response.json()
        except requests.exceptions.RequestException:
            # ConnectionError, HTTPError (raise_for_status), ReadTimeout and the
            # JSONDecodeError of response.json() above all mean "go2rtc is not
            # answering properly right now": the callers (cameras API,
            # AbstractCamera.as_dict) must not turn that into a server error.
            LOGGER.exception("Failed to fetch cameras from go2rtc")
            return []

        return list(cameras)

    def restart(self) -> None:
        """Restart go2rtc."""
        LOGGER.debug("Restarting go2rtc")
        try:
            response = requests.post("http://localhost:1984/api/restart", timeout=5)
        except requests.exceptions.RequestException:
            LOGGER.exception("Failed to restart go2rtc")
            return

        if response.status_code == HTTPStatus.OK:
            LOGGER.debug("Go2RTC restarted successfully")
        else:
            LOGGER.error("Failed to restart go2rtc: %s", response.text)
