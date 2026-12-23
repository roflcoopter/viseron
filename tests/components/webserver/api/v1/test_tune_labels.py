"""Tests for tune API label resolution."""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import viseron

VISERON_DIR = Path(viseron.__file__).parent

# get_available_labels reads the const module of every detector component.
# Those `from <component>.const import ...` statements run each component's
# __init__, which pulls in heavy or platform-specific dependencies (ultralytics,
# onvif, zeep, pwd) that get_available_labels itself never needs. Consts that
# cannot be imported normally are loaded directly from file instead.
LABEL_COMPONENTS = ("codeprojectai", "darknet", "edgetpu", "hailo", "yolo")
LABELS_MODULE = "viseron.components.webserver.api.v1.tuning.labels"


def _load_component_const(component: str) -> None:
    """Load a component's const module without running its package __init__."""
    package_name = f"viseron.components.{component}"
    const_name = f"{package_name}.const"
    const_path = VISERON_DIR / "components" / component / "const.py"

    package = types.ModuleType(package_name)
    package.__path__ = [str(const_path.parent)]
    const_spec = importlib.util.spec_from_file_location(const_name, const_path)
    const_module = importlib.util.module_from_spec(const_spec)
    sys.modules[package_name] = package
    sys.modules[const_name] = const_module
    assert const_spec.loader is not None  # noqa: S101
    const_spec.loader.exec_module(const_module)


@pytest.fixture(name="tune_labels")
def fixture_tune_labels() -> Any:
    """Return the tuning labels module, stubbing what it does not need.

    The labels module imports ultralytics at the top; that package is not
    installed on every platform the test suite runs on and only its settings
    hook is touched at import time, so a minimal stub is registered when the
    real package is missing. Any stub registered here is removed afterwards so
    tests for the real components are unaffected.
    """
    stubbed: list[str] = []
    for component in LABEL_COMPONENTS:
        const_name = f"viseron.components.{component}.const"
        if const_name in sys.modules:
            continue
        try:
            importlib.import_module(const_name)
        except Exception:  # pylint: disable=broad-except
            _load_component_const(component)
            stubbed.extend(
                [
                    f"viseron.components.{component}",
                    const_name,
                ]
            )

    ultralytics_stubbed = False
    if "ultralytics" not in sys.modules:
        try:
            importlib.import_module("ultralytics")
        except ImportError:
            stub = types.ModuleType("ultralytics")
            stub.settings = types.SimpleNamespace(update=lambda *_: None)

            class StubYOLO:
                """Minimal stand-in for ultralytics.YOLO."""

                def __init__(self, *_args: Any, **_kwargs: Any) -> None:
                    """Accept any construction arguments."""
                    self.names: dict[int, str] = {}

            stub.YOLO = StubYOLO
            sys.modules["ultralytics"] = stub
            ultralytics_stubbed = True

    labels_cached = LABELS_MODULE in sys.modules
    if labels_cached:
        labels_module: Any = sys.modules[LABELS_MODULE]
    else:
        labels_path = (
            VISERON_DIR
            / "components"
            / "webserver"
            / "api"
            / "v1"
            / "tuning"
            / "labels.py"
        )
        labels_spec = importlib.util.spec_from_file_location(
            LABELS_MODULE, labels_path
        )
        labels_module = importlib.util.module_from_spec(labels_spec)
        sys.modules[LABELS_MODULE] = labels_module
        assert labels_spec.loader is not None  # noqa: S101
        labels_spec.loader.exec_module(labels_module)

    yield labels_module

    for name in stubbed:
        sys.modules.pop(name, None)
    if ultralytics_stubbed:
        sys.modules.pop("ultralytics", None)
    if not labels_cached:
        sys.modules.pop(LABELS_MODULE, None)


def test_edgetpu_available_labels_default_to_detector_label_file(
    tune_labels: Any,
) -> None:
    """The edgetpu fallback must be the detector label file, not the classifier.

    get_available_labels is only called for the object_detector domain (see
    TuneAPIHandler._process_domain_config), so the edgetpu branch must fall
    back to the same label_path default the edgetpu component itself uses for
    that domain: DEFAULT_LABEL_PATH_MAP[CONFIG_OBJECT_DETECTOR], which is the
    detector label file. Using the classifier label file yields classifier
    classes (or nothing at all when only the detector models are downloaded).
    """
    requested: dict[str, str] = {}

    def fake_load(file_path: str) -> list[str]:
        """Record the requested label file and return detector labels."""
        requested["path"] = file_path
        return ["person", "car"]

    with patch.object(tune_labels, "_load_labels_from_file", fake_load):
        available = tune_labels.get_available_labels("edgetpu", {})

    edgetpu_const = sys.modules["viseron.components.edgetpu.const"]
    assert requested["path"] == edgetpu_const.DEFAULT_DETECTOR_LABEL_PATH
    assert requested["path"] != edgetpu_const.DEFAULT_CLASSIFIER_LABEL_PATH
    assert available == ["person", "car"]


def test_edgetpu_available_labels_respect_configured_label_path(
    tune_labels: Any, tmp_path: Path
) -> None:
    """An explicitly configured label_path must be used as-is."""
    configured = tmp_path / "custom.txt"
    requested: dict[str, str] = {}

    def fake_load(file_path: str) -> list[str]:
        """Record the requested label file and return detector labels."""
        requested["path"] = file_path
        return ["cat", "dog"]

    with patch.object(tune_labels, "_load_labels_from_file", fake_load):
        available = tune_labels.get_available_labels(
            "edgetpu", {"label_path": str(configured)}
        )

    assert requested["path"] == str(configured)
    assert available == ["cat", "dog"]
