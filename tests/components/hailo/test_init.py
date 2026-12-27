"""Hailo component tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from viseron.components.hailo import setup_domains
from viseron.components.hailo.const import COMPONENT, CONFIG_OBJECT_DETECTOR
from viseron.domains import OptionalDomain
from viseron.domains.object_detector.const import CONFIG_CAMERAS

from tests.common import MockComponent

if TYPE_CHECKING:
    from tests.conftest import MockViseron


def test_object_detector_waits_for_motion_detector(vis: MockViseron) -> None:
    """scan_on_motion_only is disabled if the motion detector is not set up first."""
    MockComponent(vis, COMPONENT)

    setup_domains(
        vis, {COMPONENT: {CONFIG_OBJECT_DETECTOR: {CONFIG_CAMERAS: {"camera1": {}}}}}
    )

    entry = vis.domain_registry.get("object_detector", "camera1")
    assert entry is not None
    assert entry.optional_domains == [OptionalDomain("motion_detector", "camera1")]
