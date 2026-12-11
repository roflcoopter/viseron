"""Test storage component."""

from __future__ import annotations

import datetime
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple
from unittest.mock import ANY, Mock, call, patch

import pytest
from sqlalchemy import insert

from viseron.components.storage import CONFIG_SCHEMA, Storage, _get_tier_config
from viseron.components.storage.config import StorageConfig, Tier, TimelapseTier
from viseron.components.storage.const import (
    COMPONENT,
    CONFIG_CHECK_INTERVAL,
    CONFIG_CONTINUOUS,
    CONFIG_DAYS,
    CONFIG_EVENTS,
    CONFIG_FACE_RECOGNITION,
    CONFIG_IMAGE_CLASSIFICATION,
    CONFIG_INTERVAL,
    CONFIG_MAX_AGE,
    CONFIG_MAX_SIZE,
    CONFIG_MB,
    CONFIG_MINUTES,
    CONFIG_OBJECT_DETECTOR,
    CONFIG_PATH,
    CONFIG_RECORDER,
    CONFIG_SECONDS,
    CONFIG_SNAPSHOTS,
    CONFIG_TIERS,
    CONFIG_TIMELAPSE,
    DEFAULT_SNAPSHOTS_TIERS,
    TIER_CATEGORY_RECORDER,
    TIER_CATEGORY_SNAPSHOTS,
    TIER_SUBCATEGORY_EVENT_CLIPS,
    TIER_SUBCATEGORY_FACE_RECOGNITION,
    TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
    TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
    TIER_SUBCATEGORY_MOTION_DETECTOR,
    TIER_SUBCATEGORY_OBJECT_DETECTOR,
    TIER_SUBCATEGORY_SEGMENTS,
    TIER_SUBCATEGORY_THUMBNAILS,
)
from viseron.components.storage.models import Files
from viseron.domains.camera.const import CONFIG_STORAGE
from viseron.helpers.config_validation import validate_config
from viseron.helpers.validators import UNDEFINED
from viseron.viseron_types import SnapshotDomain

from tests.common import MockCamera
from tests.components.ffmpeg.common import camera_config

if TYPE_CHECKING:
    from collections.abc import Generator

    from sqlalchemy.orm import Session, sessionmaker

    from tests.conftest import MockViseron


def _storage_config(config: dict[str, Any]) -> StorageConfig:
    """Validate a storage config without checking that the tier paths exist."""
    with patch("viseron.components.storage.config._check_path_exists"):
        return StorageConfig.model_validate(config)


DEFAULT_CONFIG = _storage_config({})


@pytest.mark.parametrize(
    "camera_config, expected",
    [
        (  # Test default config
            {
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {},
                    CONFIG_EVENTS: {},
                },
                CONFIG_STORAGE: None,
            },
            {},
        ),
        (  # Test overriding using continuous
            {
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 123}},
                    CONFIG_EVENTS: {CONFIG_MAX_SIZE: {CONFIG_MB: 1024}},
                },
                CONFIG_STORAGE: None,
            },
            {
                CONFIG_RECORDER: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/",
                            CONFIG_CONTINUOUS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 123}},
                            CONFIG_EVENTS: {CONFIG_MAX_SIZE: {CONFIG_MB: 1024}},
                        }
                    ]
                },
            },
        ),
        (  # Test overriding using tiers
            {
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {},
                    CONFIG_EVENTS: {},
                },
                CONFIG_STORAGE: {
                    CONFIG_RECORDER: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/test",
                                CONFIG_CONTINUOUS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 123}},
                                CONFIG_EVENTS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 456}},
                                CONFIG_CHECK_INTERVAL: {
                                    CONFIG_SECONDS: 5,
                                },
                            },
                        ]
                    },
                    CONFIG_SNAPSHOTS: UNDEFINED(),
                },
            },
            {
                CONFIG_RECORDER: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/test/",
                            CONFIG_CONTINUOUS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 123}},
                            CONFIG_EVENTS: {CONFIG_MAX_AGE: {CONFIG_DAYS: 456}},
                            CONFIG_CHECK_INTERVAL: {CONFIG_SECONDS: 5},
                        }
                    ]
                },
            },
        ),
        (  # Test overriding snapshots
            {
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {},
                    CONFIG_EVENTS: {},
                },
                CONFIG_STORAGE: {
                    CONFIG_SNAPSHOTS: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/test",
                                CONFIG_MAX_AGE: {CONFIG_DAYS: 123},
                                CONFIG_CHECK_INTERVAL: {
                                    CONFIG_SECONDS: 5,
                                },
                            },
                        ]
                    },
                    CONFIG_RECORDER: UNDEFINED(),
                },
            },
            {
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/test/",
                            CONFIG_MAX_AGE: {CONFIG_DAYS: 123},
                            CONFIG_CHECK_INTERVAL: {CONFIG_SECONDS: 5},
                        }
                    ]
                },
            },
        ),
        (  # Test overriding snapshots domain
            {
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {},
                    CONFIG_EVENTS: {},
                },
                CONFIG_STORAGE: {
                    CONFIG_SNAPSHOTS: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/test",
                                CONFIG_MAX_AGE: {CONFIG_DAYS: 123},
                                CONFIG_CHECK_INTERVAL: {
                                    CONFIG_SECONDS: 5,
                                },
                            },
                        ],
                        CONFIG_FACE_RECOGNITION: {
                            CONFIG_TIERS: [
                                {
                                    CONFIG_PATH: "/face",
                                    CONFIG_MAX_AGE: {CONFIG_DAYS: 456},
                                },
                            ]
                        },
                        CONFIG_OBJECT_DETECTOR: UNDEFINED(),
                    },
                    CONFIG_RECORDER: UNDEFINED(),
                },
            },
            {
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/test/",
                            CONFIG_MAX_AGE: {CONFIG_DAYS: 123},
                            CONFIG_CHECK_INTERVAL: {CONFIG_SECONDS: 5},
                        }
                    ],
                    CONFIG_FACE_RECOGNITION: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/face/",
                                CONFIG_MAX_AGE: {CONFIG_DAYS: 456},
                            }
                        ]
                    },
                },
            },
        ),
    ],
)
def test_get_tier_config(
    camera_config: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Test get_tier_config."""
    mocked_camera = MockCamera(config=camera_config)
    assert _get_tier_config(DEFAULT_CONFIG, mocked_camera) == _storage_config(expected)


@pytest.mark.parametrize(
    ("camera_keys", "expected"),
    [
        pytest.param({}, {}, id="nothing_set"),
        pytest.param(
            {
                "recorder": {
                    "continuous": {"max_age": {"days": 1}},
                    "events": {"max_size": {"mb": 1024}},
                }
            },
            {
                "recorder": {
                    "tiers": [
                        {
                            "path": "/",
                            "continuous": {"max_age": {"days": 1}},
                            "events": {"max_size": {"mb": 1024}},
                        }
                    ]
                }
            },
            id="recorder_retention",
        ),
        pytest.param(
            {"storage": {"recorder": {"tiers": [{"path": "/camera"}]}}},
            {"recorder": {"tiers": [{"path": "/camera"}]}},
            id="recorder_tiers",
        ),
        pytest.param(
            {
                "storage": {
                    "snapshots": {
                        "tiers": [{"path": "/camera"}],
                        "face_recognition": {"tiers": [{"path": "/face"}]},
                    }
                }
            },
            {
                "snapshots": {
                    "tiers": [{"path": "/camera"}],
                    "face_recognition": {"tiers": [{"path": "/face"}]},
                }
            },
            id="snapshot_tiers",
        ),
    ],
)
def test_get_tier_config_from_a_camera_model(
    camera_keys: dict[str, Any], expected: dict[str, Any]
) -> None:
    """Tiers that a ported camera component sets override the storage config."""
    mocked_camera = MockCamera(config=camera_config(**camera_keys))
    assert _get_tier_config(DEFAULT_CONFIG, mocked_camera) == _storage_config(expected)


def test_get_tier_config_timelapse_from_a_camera_model() -> None:
    """A ported camera component can override the timelapse tiers."""
    config = _storage_config({CONFIG_TIMELAPSE: {CONFIG_TIERS: [TIMELAPSE_TIER]}})
    mocked_camera = MockCamera(
        config=camera_config(storage={"timelapse": {"tiers": [CAMERA_TIMELAPSE_TIER]}})
    )
    tier_config = _get_tier_config(config, mocked_camera)
    assert tier_config.timelapse is not None
    assert tier_config.timelapse.tiers == [
        TimelapseTier.model_validate(CAMERA_TIMELAPSE_TIER)
    ]


def test_get_tier_config_snapshots_replace_domains() -> None:
    """Snapshot tiers set by a camera replace the tiers of every domain."""
    config = _storage_config(
        {
            CONFIG_SNAPSHOTS: {
                CONFIG_OBJECT_DETECTOR: {CONFIG_TIERS: [{CONFIG_PATH: "/"}]}
            }
        }
    )
    mocked_camera = MockCamera(
        config={
            CONFIG_RECORDER: {CONFIG_CONTINUOUS: UNDEFINED(), CONFIG_EVENTS: None},
            CONFIG_STORAGE: {
                CONFIG_RECORDER: UNDEFINED(),
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [{CONFIG_PATH: "/camera"}],
                    CONFIG_OBJECT_DETECTOR: UNDEFINED(),
                },
            },
        }
    )
    tier_config = _get_tier_config(config, mocked_camera)
    assert tier_config.snapshots.object_detector is None
    assert tier_config.snapshots.domain_tiers(CONFIG_OBJECT_DETECTOR)[0].path == (
        "/camera/"
    )
    assert tier_config.recorder == config.recorder


TIMELAPSE_TIER = {CONFIG_PATH: "/timelapse/", CONFIG_INTERVAL: {CONFIG_MINUTES: 1}}
CAMERA_TIMELAPSE_TIER = {CONFIG_PATH: "/camera/", CONFIG_INTERVAL: {CONFIG_MINUTES: 5}}


@pytest.mark.parametrize(
    ("camera_storage", "expected_tier"),
    [
        pytest.param(None, TIMELAPSE_TIER, id="no_camera_storage"),
        pytest.param(
            {CONFIG_RECORDER: UNDEFINED(), CONFIG_SNAPSHOTS: UNDEFINED()},
            TIMELAPSE_TIER,
            id="camera_storage_without_timelapse_key",
        ),
        pytest.param(
            {
                CONFIG_RECORDER: UNDEFINED(),
                CONFIG_SNAPSHOTS: UNDEFINED(),
                CONFIG_TIMELAPSE: UNDEFINED(),
            },
            TIMELAPSE_TIER,
            id="camera_storage_timelapse_undefined",
        ),
        pytest.param(
            {
                CONFIG_RECORDER: UNDEFINED(),
                CONFIG_SNAPSHOTS: UNDEFINED(),
                CONFIG_TIMELAPSE: {CONFIG_TIERS: [CAMERA_TIMELAPSE_TIER]},
            },
            CAMERA_TIMELAPSE_TIER,
            id="camera_timelapse_override",
        ),
    ],
)
def test_get_tier_config_timelapse(
    camera_storage: dict[str, Any] | None, expected_tier: dict[str, Any]
) -> None:
    """Test that cameras can override the timelapse tiers."""
    config = _storage_config({CONFIG_TIMELAPSE: {CONFIG_TIERS: [TIMELAPSE_TIER]}})
    mocked_camera = MockCamera(
        config={
            CONFIG_RECORDER: {CONFIG_CONTINUOUS: {}, CONFIG_EVENTS: {}},
            CONFIG_STORAGE: camera_storage,
        }
    )
    tier_config = _get_tier_config(config, mocked_camera)
    assert tier_config.timelapse is not None
    assert tier_config.timelapse.tiers == [TimelapseTier.model_validate(expected_tier)]


def test_get_tier_config_timelapse_not_configured() -> None:
    """A camera cannot enable timelapse when the storage config does not."""
    mocked_camera = MockCamera(
        config={
            CONFIG_RECORDER: {CONFIG_CONTINUOUS: {}, CONFIG_EVENTS: {}},
            CONFIG_STORAGE: {CONFIG_TIMELAPSE: {CONFIG_TIERS: [CAMERA_TIMELAPSE_TIER]}},
        }
    )
    assert _get_tier_config(DEFAULT_CONFIG, mocked_camera).timelapse is None


@pytest.fixture(name="storage", scope="function")
def fixture_storage(vis: MockViseron) -> Generator[Storage, Any, None]:
    """Create a Storage instance."""
    _config = {
        CONFIG_SNAPSHOTS: {
            CONFIG_TIERS: [
                *DEFAULT_SNAPSHOTS_TIERS,
                {
                    CONFIG_PATH: "/test",
                    CONFIG_MAX_AGE: {CONFIG_DAYS: 123},
                },
            ]
        }
    }

    # Create mock classes for tier handlers
    mock_face_recognition_handler = Mock(name="SnapshotTierHandler")
    mock_image_classification_handler = Mock(name="SnapshotTierHandler")
    mock_object_detector_handler = Mock(name="SnapshotTierHandler")
    mock_license_plate_recognition_handler = Mock(name="SnapshotTierHandler")
    mock_motion_detector_handler = Mock(name="SnapshotTierHandler")
    mock_segments_handler = Mock(name="SegmentsTierHandler")
    mock_thumbnail_handler = Mock(name="ThumbnailTierHandler")
    mock_event_clip_handler = Mock(name="EventClipTierHandler")

    # Create patchers for the tier handlers in the TIER_CATEGORIES dictionary
    patched_categories = {
        TIER_CATEGORY_RECORDER: [
            {
                "subcategory": TIER_SUBCATEGORY_SEGMENTS,
                "tier_handler": mock_segments_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_EVENT_CLIPS,
                "tier_handler": mock_event_clip_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_THUMBNAILS,
                "tier_handler": mock_thumbnail_handler,
            },
        ],
        TIER_CATEGORY_SNAPSHOTS: [
            {
                "subcategory": TIER_SUBCATEGORY_FACE_RECOGNITION,
                "tier_handler": mock_face_recognition_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
                "tier_handler": mock_image_classification_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_OBJECT_DETECTOR,
                "tier_handler": mock_object_detector_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION,
                "tier_handler": mock_license_plate_recognition_handler,
            },
            {
                "subcategory": TIER_SUBCATEGORY_MOTION_DETECTOR,
                "tier_handler": mock_motion_detector_handler,
            },
        ],
    }

    storage_mocks = {
        TIER_CATEGORY_RECORDER: {
            TIER_SUBCATEGORY_SEGMENTS: mock_segments_handler,
            TIER_SUBCATEGORY_EVENT_CLIPS: mock_event_clip_handler,
            TIER_SUBCATEGORY_THUMBNAILS: mock_thumbnail_handler,
        },
        TIER_CATEGORY_SNAPSHOTS: {
            TIER_SUBCATEGORY_FACE_RECOGNITION: mock_face_recognition_handler,
            TIER_SUBCATEGORY_IMAGE_CLASSIFICATION: mock_image_classification_handler,
            TIER_SUBCATEGORY_OBJECT_DETECTOR: mock_object_detector_handler,
            TIER_SUBCATEGORY_LICENSE_PLATE_RECOGNITION: (
                mock_license_plate_recognition_handler
            ),
            TIER_SUBCATEGORY_MOTION_DETECTOR: mock_motion_detector_handler,
        },
    }

    with (
        patch("viseron.components.storage.CleanupManager"),
        patch("viseron.components.storage.config._check_path_exists"),
        patch("viseron.components.storage.TIER_CATEGORIES", patched_categories),
    ):
        config = validate_config(CONFIG_SCHEMA, {COMPONENT: _config})
        _storage = Storage(vis, config.storage)
        _storage._storage_mocks = storage_mocks  # type: ignore[attr-defined]
        yield _storage


class StoredFile(NamedTuple):
    """A file row for the search_file tests, relative to tmp_path."""

    tier: str
    relative_path: str
    on_disk: bool


def _store_files(
    get_session: sessionmaker[Session], root: Path, files: list[StoredFile]
) -> None:
    with get_session() as session:
        for file in files:
            tier_path = os.path.join(root, file.tier)
            path = os.path.join(tier_path, file.relative_path)
            if file.on_disk:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).touch()
            session.execute(
                insert(Files).values(
                    tier_id=int(file.tier[-1]),
                    tier_path=tier_path,
                    camera_identifier="test_camera",
                    category=TIER_CATEGORY_RECORDER,
                    subcategory=TIER_SUBCATEGORY_EVENT_CLIPS,
                    path=path,
                    directory=os.path.dirname(path),
                    filename=os.path.basename(path),
                    size=10,
                    orig_ctime=datetime.datetime.now(datetime.timezone.utc),
                )
            )
        session.commit()


CLIP = "event_clips/test_camera/2026-01-01/clip.mp4"


class TestStorage:
    """Test the Storage class."""

    def test_search_file_database(
        self,
        storage: Storage,
        get_db_session: sessionmaker[Session],
        tmp_path: Path,
    ) -> None:
        """Test that search_file resolves a moved file through the database."""
        other_day = CLIP.replace("2026-01-01", "2026-01-02")
        # The same filename in another subfolder sorts first but must be skipped
        _store_files(
            get_db_session,
            tmp_path,
            [StoredFile("tier0", other_day, True), StoredFile("tier1", CLIP, True)],
        )
        # No configured tiers, so only the database lookup can find the file
        storage._camera_tier_handlers["test_camera"] = {TIER_CATEGORY_RECORDER: []}

        with patch.object(storage, "get_session", get_db_session):
            result = storage.search_file(
                "test_camera",
                TIER_CATEGORY_RECORDER,
                TIER_SUBCATEGORY_EVENT_CLIPS,
                os.path.join(tmp_path, "tier0", CLIP),
            )

        assert result == os.path.join(tmp_path, "tier1", CLIP)

    def test_search_file_database_row_without_file(
        self,
        storage: Storage,
        get_db_session: sessionmaker[Session],
        tmp_path: Path,
    ) -> None:
        """Test that a row whose file is not on disk is not returned."""
        _store_files(get_db_session, tmp_path, [StoredFile("tier1", CLIP, False)])
        storage._camera_tier_handlers["test_camera"] = {TIER_CATEGORY_RECORDER: []}

        with patch.object(storage, "get_session", get_db_session):
            result = storage.search_file(
                "test_camera",
                TIER_CATEGORY_RECORDER,
                TIER_SUBCATEGORY_EVENT_CLIPS,
                os.path.join(tmp_path, "tier0", CLIP),
            )

        assert result is None

    def test_search_file_prefix_fallback(
        self, storage: Storage, get_db_session: sessionmaker[Session]
    ) -> None:
        """Test that search_file probes the tiers when no row has been inserted yet."""
        with (
            patch.object(storage, "get_session", get_db_session),
            tempfile.TemporaryDirectory() as tier1,
            tempfile.TemporaryDirectory() as tier2,
        ):
            tier_handler1 = Mock(tier=Tier(path=tier1))
            tier_handler2 = Mock(tier=Tier(path=tier2))
            storage._camera_tier_handlers["test_camera"] = {}
            storage._camera_tier_handlers["test_camera"]["test_category"] = []
            storage._camera_tier_handlers["test_camera"]["test_category"].append(
                {"test_subcategory": tier_handler1}
            )
            storage._camera_tier_handlers["test_camera"]["test_category"].append(
                {"test_subcategory": tier_handler2}
            )

            Path(os.path.join(tier1, "test_path")).touch()
            Path(os.path.join(tier2, "test_path")).touch()

            assert storage.search_file(
                "test_camera",
                "test_category",
                "test_subcategory",
                os.path.join(tier1, "test_path"),
            ) == os.path.join(tier2, "test_path")

    def test_create_tier_handlers(self, storage: Storage) -> None:
        """Test create_tier_handlers method."""
        camera = MockCamera(
            config={
                CONFIG_RECORDER: {
                    CONFIG_CONTINUOUS: {},
                    CONFIG_EVENTS: {},
                },
                CONFIG_STORAGE: None,
            }
        )

        storage.create_tier_handlers(camera)
        handlers = storage._camera_tier_handlers[camera.identifier]

        # Verify recorder handlers were created
        assert len(handlers[TIER_CATEGORY_RECORDER]) == 1
        for handler_dict in handlers[TIER_CATEGORY_RECORDER]:
            assert TIER_SUBCATEGORY_SEGMENTS in handler_dict
            assert TIER_SUBCATEGORY_EVENT_CLIPS in handler_dict
            assert TIER_SUBCATEGORY_THUMBNAILS in handler_dict

        subcategories = [
            TIER_SUBCATEGORY_SEGMENTS,
            TIER_SUBCATEGORY_EVENT_CLIPS,
            TIER_SUBCATEGORY_THUMBNAILS,
        ]
        for handler_dict in handlers[TIER_CATEGORY_RECORDER]:
            for subcategory in subcategories:
                assert subcategory in handler_dict

        for subcategory in handlers[TIER_CATEGORY_RECORDER][-1].keys():
            storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_RECORDER
            ][subcategory].assert_called_once_with(
                storage._vis,
                camera,
                0,
                TIER_CATEGORY_RECORDER,
                subcategory,
                ANY,
                None,
            )

        #
        # Verify snapshots handlers were created
        assert len(handlers[TIER_CATEGORY_SNAPSHOTS]) == 2
        for handler_dict in handlers[TIER_CATEGORY_SNAPSHOTS]:
            assert all(
                subcategory in handler_dict
                for subcategory in storage._storage_mocks[  # type: ignore[attr-defined]
                    TIER_CATEGORY_SNAPSHOTS
                ].keys()
            )

        for subcategory in handlers[TIER_CATEGORY_SNAPSHOTS][-1].keys():
            assert (
                storage._storage_mocks[  # type: ignore[attr-defined]
                    TIER_CATEGORY_SNAPSHOTS
                ][subcategory].call_count
                == 2
            )
            storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_SNAPSHOTS
            ][subcategory].assert_has_calls(
                [
                    call(
                        storage._vis,
                        camera,
                        0,
                        TIER_CATEGORY_SNAPSHOTS,
                        subcategory,
                        ANY,
                        ANY,
                    ),
                    call(
                        storage._vis,
                        camera,
                        1,
                        TIER_CATEGORY_SNAPSHOTS,
                        subcategory,
                        ANY,
                        None,
                    ),
                ]
            )

        # Test creating handlers for existing camera (should not create new ones)
        original_handlers = storage._camera_tier_handlers[camera.identifier]
        storage.create_tier_handlers(camera)
        assert storage._camera_tier_handlers[camera.identifier] is original_handlers

    def test_create_tier_handlers_custom_config(self, storage: Storage) -> None:
        """Test create_tier_handlers with custom tier config."""
        camera = MockCamera()

        custom_config = _storage_config(
            {
                CONFIG_RECORDER: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/test1/",
                        },
                        {
                            CONFIG_PATH: "/test2/",
                        },
                    ]
                },
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/snap1/",
                        },
                        {
                            CONFIG_PATH: "/snap2/",
                        },
                    ]
                },
            }
        )

        with patch(
            "viseron.components.storage._get_tier_config",
            return_value=custom_config,
        ):
            storage.create_tier_handlers(camera)

            # Verify custom paths are used
            assert (
                len(
                    storage._camera_tier_handlers[camera.identifier][
                        TIER_CATEGORY_RECORDER
                    ]
                )
                == 2
            )

            subcategories = [
                TIER_SUBCATEGORY_SEGMENTS,
                TIER_SUBCATEGORY_EVENT_CLIPS,
                TIER_SUBCATEGORY_THUMBNAILS,
            ]
            for subcategory in subcategories:
                storage._storage_mocks[  # type: ignore[attr-defined]
                    TIER_CATEGORY_RECORDER
                ][subcategory].assert_has_calls(
                    [
                        call(
                            storage._vis,
                            camera,
                            0,
                            TIER_CATEGORY_RECORDER,
                            subcategory,
                            custom_config.recorder.tiers[0],
                            custom_config.recorder.tiers[1],
                        ),
                        call(
                            storage._vis,
                            camera,
                            1,
                            TIER_CATEGORY_RECORDER,
                            subcategory,
                            custom_config.recorder.tiers[1],
                            None,
                        ),
                    ]
                )

            for subcategory in storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_SNAPSHOTS
            ].keys():
                storage._storage_mocks[  # type: ignore[attr-defined]
                    TIER_CATEGORY_SNAPSHOTS
                ][subcategory].assert_has_calls(
                    [
                        call(
                            storage._vis,
                            camera,
                            0,
                            TIER_CATEGORY_SNAPSHOTS,
                            subcategory,
                            custom_config.snapshots.tiers[0],
                            custom_config.snapshots.tiers[1],
                        ),
                        call(
                            storage._vis,
                            camera,
                            1,
                            TIER_CATEGORY_SNAPSHOTS,
                            subcategory,
                            custom_config.snapshots.tiers[1],
                            None,
                        ),
                    ]
                )

    def test_create_tier_handlers_domain_override(self, storage: Storage) -> None:
        """Test create_tier_handlers with domain override."""
        camera = MockCamera()

        custom_config = _storage_config(
            {
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [
                        {
                            CONFIG_PATH: "/snap1/",
                        },
                        {
                            CONFIG_PATH: "/snap2/",
                        },
                    ],
                    CONFIG_FACE_RECOGNITION: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/face1/",
                            },
                            {
                                CONFIG_PATH: "/face2/",
                            },
                        ]
                    },
                    CONFIG_IMAGE_CLASSIFICATION: {
                        CONFIG_TIERS: [
                            {
                                CONFIG_PATH: "/classification1/",
                            },
                            {
                                CONFIG_PATH: "/classification2/",
                            },
                        ]
                    },
                },
            }
        )

        with patch(
            "viseron.components.storage._get_tier_config",
            return_value=custom_config,
        ):
            storage.create_tier_handlers(camera)

            storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_SNAPSHOTS
            ][TIER_SUBCATEGORY_OBJECT_DETECTOR].assert_has_calls(
                [
                    call(
                        storage._vis,
                        camera,
                        0,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_OBJECT_DETECTOR,
                        custom_config.snapshots.tiers[0],
                        custom_config.snapshots.tiers[1],
                    ),
                    call(
                        storage._vis,
                        camera,
                        1,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_OBJECT_DETECTOR,
                        custom_config.snapshots.tiers[1],
                        None,
                    ),
                ]
            )

            storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_SNAPSHOTS
            ][TIER_SUBCATEGORY_FACE_RECOGNITION].assert_has_calls(
                [
                    call(
                        storage._vis,
                        camera,
                        0,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_FACE_RECOGNITION,
                        custom_config.snapshots.domain_tiers(CONFIG_FACE_RECOGNITION)[
                            0
                        ],
                        custom_config.snapshots.domain_tiers(CONFIG_FACE_RECOGNITION)[
                            1
                        ],
                    ),
                    call(
                        storage._vis,
                        camera,
                        1,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_FACE_RECOGNITION,
                        custom_config.snapshots.domain_tiers(CONFIG_FACE_RECOGNITION)[
                            1
                        ],
                        None,
                    ),
                ]
            )

            storage._storage_mocks[  # type: ignore[attr-defined]
                TIER_CATEGORY_SNAPSHOTS
            ][TIER_SUBCATEGORY_IMAGE_CLASSIFICATION].assert_has_calls(
                [
                    call(
                        storage._vis,
                        camera,
                        0,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
                        custom_config.snapshots.domain_tiers(
                            CONFIG_IMAGE_CLASSIFICATION
                        )[0],
                        custom_config.snapshots.domain_tiers(
                            CONFIG_IMAGE_CLASSIFICATION
                        )[1],
                    ),
                    call(
                        storage._vis,
                        camera,
                        1,
                        TIER_CATEGORY_SNAPSHOTS,
                        TIER_SUBCATEGORY_IMAGE_CLASSIFICATION,
                        custom_config.snapshots.domain_tiers(
                            CONFIG_IMAGE_CLASSIFICATION
                        )[1],
                        None,
                    ),
                ]
            )

    @staticmethod
    def _no_file_rows(get_session: Mock) -> None:
        """Make the database lookup of search_file return no row."""
        session = get_session.return_value.__enter__.return_value
        session.execute.return_value.all.return_value = []

    def _create_handlers_with_extra_face_tier(
        self, storage: Storage, camera: MockCamera
    ) -> None:
        """Give face_recognition three tiers while the other domains keep two."""

        def tier_handler_factory(*args: Any) -> Mock:
            """Give each tier handler instance the tier it was created for."""
            return Mock(tier=args[5])

        for handler in storage._storage_mocks[  # type: ignore[attr-defined]
            TIER_CATEGORY_SNAPSHOTS
        ].values():
            handler.side_effect = tier_handler_factory
        tier_config = _storage_config(
            {
                CONFIG_SNAPSHOTS: {
                    CONFIG_TIERS: [
                        {CONFIG_PATH: "/snap1/"},
                        {CONFIG_PATH: "/snap2/"},
                    ],
                    CONFIG_FACE_RECOGNITION: {
                        CONFIG_TIERS: [
                            {CONFIG_PATH: "/face1/"},
                            {CONFIG_PATH: "/face2/"},
                            {CONFIG_PATH: "/face3/"},
                        ]
                    },
                },
            }
        )
        with patch(
            "viseron.components.storage._get_tier_config", return_value=tier_config
        ):
            storage.create_tier_handlers(camera)

    def test_get_snapshots_path_domain_with_more_tiers(self, storage: Storage) -> None:
        """A domain is allowed more tiers than the others, see SnapshotsConfig."""
        camera = MockCamera()
        self._create_handlers_with_extra_face_tier(storage, camera)

        assert storage.get_snapshots_path(
            camera, SnapshotDomain.FACE_RECOGNITION, all_tiers=True
        ) == [
            os.path.join(
                path, TIER_CATEGORY_SNAPSHOTS, "face_recognition", camera.identifier
            )
            for path in ("/face1/", "/face2/", "/face3/")
        ]
        assert (
            len(
                storage.get_snapshots_path(
                    camera, SnapshotDomain.OBJECT_DETECTOR, all_tiers=True
                )
            )
            == 2
        )

    def test_search_file_domain_with_more_tiers(self, storage: Storage) -> None:
        """Searching must skip the tier a domain does not have instead of raising."""
        camera = MockCamera()
        self._create_handlers_with_extra_face_tier(storage, camera)
        # An object snapshot in the first tier, which is not in the second one either
        path = os.path.join(
            "/snap1",
            TIER_CATEGORY_SNAPSHOTS,
            "object_detector",
            camera.identifier,
            "a.jpg",
        )
        # A face snapshot in its last tier, which has no tier left to look in
        face_path = os.path.join(
            "/face3",
            TIER_CATEGORY_SNAPSHOTS,
            "face_recognition",
            camera.identifier,
            "a.jpg",
        )

        with (
            patch.object(storage, "get_session") as get_session,
            patch("os.path.exists", return_value=False),
        ):
            self._no_file_rows(get_session)
            assert (
                storage.search_file(
                    camera.identifier,
                    TIER_CATEGORY_SNAPSHOTS,
                    TIER_SUBCATEGORY_OBJECT_DETECTOR,
                    path,
                )
                is None
            )
            assert (
                storage.search_file(
                    camera.identifier,
                    TIER_CATEGORY_SNAPSHOTS,
                    TIER_SUBCATEGORY_FACE_RECOGNITION,
                    face_path,
                )
                is None
            )
