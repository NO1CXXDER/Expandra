"""실제 SQLite 스키마로 항목별 관측 구간과 결측 처리를 검증한다."""

from contextlib import closing
from datetime import UTC, datetime, timedelta
from fractions import Fraction

import pytest

from expandra.common.timeutil import format_utc
from expandra.store.db import connect
from expandra.trend.change import DAY, Status, load_changes

T = datetime(2026, 12, 18, 3, tzinfo=UTC)


def at(seconds_ago):
    return format_utc(T - timedelta(seconds=seconds_ago))


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", at(0))
    with closing(connect()) as conn:
        tech = conn.execute(
            "INSERT INTO tech(name, canonical_url, first_seen) VALUES ('demo','https://example.org',?)",
            (at(3 * DAY),),
        ).lastrowid
        conn.execute(
            """INSERT INTO item(tech_id, source, external_id, title, url, first_seen, last_seen)
            VALUES (?, 'github', 'sample/demo', 'demo', 'https://example.org', ?, ?)""",
            (tech, at(3 * DAY), at(0)),
        )
        yield conn


def snapshot(db, seconds, a, b=None, recent=None):
    db.execute(
        """INSERT INTO metric_snapshot(item_id,captured_at,stars,forks,downloads_total,
        likes,downloads_30d,points,comments) SELECT id,?,?,?,?,?,?,?,? FROM item""",
        (at(seconds), a, b, a, b, recent, a, b),
    )


@pytest.mark.parametrize(
    "seconds,valid",
    [
        (18 * 3600 - 1, False),
        (18 * 3600, True),
        (DAY, True),
        (30 * 3600, True),
        (30 * 3600 + 1, False),
    ],
)
def test_window(db, seconds, valid):
    snapshot(db, seconds, 0)
    snapshot(db, 0, 7)
    change = load_changes(db)[0].primary
    if valid:
        assert change.status == Status.MEASURED
        assert change.previous == 0
        assert change.delta == 7
        assert change.daily == Fraction(7 * DAY, seconds)
    else:
        assert change.status == Status.OBSERVING
        assert change.delta is change.daily is None


def test_independent_baselines_and_actual_interval(db):
    snapshot(db, 27 * 3600, 30, 4)
    snapshot(db, DAY, None, 5)
    snapshot(db, 21 * 3600, 100)
    snapshot(db, 0, 205, 3)
    snapshot(db, -1, 999, 999)
    (item,) = load_changes(db)
    assert item.captured_at == at(0)
    stars = item.primary
    assert stars.previous_at == at(21 * 3600)
    assert (stars.delta, stars.seconds, stars.daily) == (105, 75600, 120)
    assert item.metrics["forks"].daily == -2


def test_stale_item_uses_own_latest_time_and_preserves_transaction(db):
    snapshot(db, 3 * DAY, 100, 1)
    snapshot(db, 2 * DAY, 95, None)
    before = db.total_changes
    (item,) = load_changes(db)
    assert db.total_changes == before and db.in_transaction
    assert item.primary.daily == -5
    assert item.metrics["forks"].status == Status.OBSERVING
    assert item.metrics["forks"].current is None


def test_no_history_or_only_future(db):
    assert load_changes(db)[0].primary.status == Status.OBSERVING
    snapshot(db, -1, 100)
    (item,) = load_changes(db)
    assert item.captured_at is None and item.primary.current is None


def test_downloads_decrease_keeps_warning_and_raw_difference(db):
    db.execute("UPDATE item SET source='huggingface'")
    snapshot(db, DAY, 100, 9, 60)
    snapshot(db, 0, 80, 7, 65)
    (item,) = load_changes(db)
    assert item.downloads_30d == 65
    assert set(item.metrics) == {"downloads_total", "likes"}
    assert item.primary.status == Status.CHECK
    assert item.primary.delta == -20 and item.primary.daily is None
    assert item.metrics["likes"].daily == -2


def test_comments_do_not_replace_missing_points(db):
    db.execute("UPDATE item SET source='hackernews'")
    snapshot(db, DAY, 4, 0)
    snapshot(db, 0, None, 5)
    (item,) = load_changes(db)
    assert item.primary.status == Status.OBSERVING
    assert item.metrics["comments"].daily == 5
