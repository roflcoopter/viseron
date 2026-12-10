"""Test the Tune API config-to-tune transformation."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock


def _stub_module(name: str) -> None:
    """Install a placeholder module only when the real one is missing.

    The placeholder resolves any attribute to a MagicMock, so ``from x import y``
    chains keep working.
    """
    try:
        __import__(name)
    except ModuleNotFoundError:
        module = types.ModuleType(name)
        module.__path__ = []
        module.__getattr__ = lambda _attr: MagicMock()
        sys.modules[name] = module


# Heavy optional dependencies are imported by the tune module chain. Stub
# them so the pure transformation logic can be tested without hardware SDKs
# and optional packages installed. Environments where a package is available
# keep using the real module.
for _module in (
    "onvif",
    "zeep",
    "zeep.helpers",
    "ultralytics",
    "telegram",
    "telegram.constants",
    "telegram.error",
    "telegram.ext",
    "telegram.request",
    "hailo_platform",
    "hailo_platform.pyhailort",
    "hailo_platform.pyhailort.pyhailort",
    "pwd",
):
    _stub_module(_module)

from viseron.components.webserver.api.v1.tune import TuneAPIHandler  # noqa: E402


def _handler() -> TuneAPIHandler:
    """Return a handler instance without running Tornado's __init__."""
    return TuneAPIHandler.__new__(TuneAPIHandler)


def test_camera_like_dict_values_are_transformed():
    """Domain sections whose values are all dicts are camera configs."""
    config = {
        "component_x": {
            "some_domain": {
                "camera_1": {"option": 1},
            }
        },
    }

    result = _handler()._transform_to_tune_structure(config)

    assert result["camera_1"]["some_domain"]["component_x"] == {"option": 1}


def test_list_option_is_not_treated_as_camera():
    """A domain-level list option must not become a phantom camera.

    A section like {option: [a, b]} has no camera configs at all, but the
    camera-like check accepted non-empty lists of strings, so the option name
    was turned into a camera identifier and its list value stored as camera
    config. The code comment explicitly says list values must be skipped.
    """
    config = {
        "mog2": {
            "motion_detector": {
                "labels_option": ["person", "car"],
            }
        },
    }

    result = _handler()._transform_to_tune_structure(config)

    assert result == {}
