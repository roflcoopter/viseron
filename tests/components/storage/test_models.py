"""Tests for the database models."""

from __future__ import annotations

import datetime

from sqlalchemy import Interval, func, select

from viseron.components.storage.models import Motion, Recordings

from tests.common import BaseTestWithRecordings


def test_utcdatetime_timedelta_binds_as_interval() -> None:
    """UTCDateTime +/- timedelta should bind the offset as SQL Interval."""
    offset = datetime.timedelta(hours=2)
    add_expr = Motion.start_time + offset
    sub_expr = Recordings.start_time - offset

    assert isinstance(add_expr.right.type, Interval)
    assert isinstance(sub_expr.right.type, Interval)


class TestRecordings(BaseTestWithRecordings):
    """Test the Recordings model."""

    def test_get_files(self):
        """Test get_files."""
        with self._get_db_session() as session:
            recording = session.query(Recordings).filter_by(id=3).one()
        rows = recording.get_fragments(5, self._get_db_session)
        assert len(rows) == 4
        assert rows[0].created_at == self._now + datetime.timedelta(seconds=20)
        assert rows[3].created_at == self._now + datetime.timedelta(seconds=35)

    def test_group_by_local_date_with_utc_offset(self) -> None:
        """Grouping UTCDateTime + timedelta by date should reuse one Interval bind."""
        local_date = func.date(Recordings.start_time + datetime.timedelta(hours=1))
        with self._get_db_session() as session:
            rows = session.execute(
                select(local_date, func.count()).group_by(local_date)
            ).all()
        assert sum(count for _day, count in rows) >= 1
