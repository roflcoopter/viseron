"""Binary sensor that represents a problem with a disk."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from viseron.components.storage.disk import DiskStatus
from viseron.helpers import slugify
from viseron.helpers.entity.binary_sensor import BinarySensorEntity

if TYPE_CHECKING:
    from viseron import Viseron
    from viseron.components.storage.disk import Disk


class StorageProblemBinarySensor(BinarySensorEntity):
    """Entity that is on when recordings are lost because a disk is full."""

    def __init__(self, vis: Viseron, disk: Disk) -> None:
        super().__init__(vis)
        self._disk = disk

        self.device_class = "problem"
        self.entity_category = "diagnostic"
        self.object_id = f"storage_{slugify(disk.name) or 'root'}_problem"
        self.name = f"Storage {disk.name} Problem"

    @property
    def _is_on(self) -> bool:
        return self._disk.status is DiskStatus.ERROR

    @property
    def extra_attributes(self) -> dict[str, Any]:
        """Return what the problem is."""
        return {
            "disk": self._disk.name,
            "status": self._disk.status.value,
            "message": self._disk.message,
            "suggestion": self._disk.suggestion,
        }
