"""추천 순위, 근거, 정렬의 회귀 시험."""

from contextlib import closing
from fractions import Fraction

import pytest
import seed

from expandra.i18n import set_lang
from expandra.recommend.rank import rank, reasons
from expandra.recommend.relevance import MissingProfile, filter_relevant
from expandra.store.db import connect
from expandra.trend.growth import Mode


@pytest.fixture(autouse=True)
def fixed_time(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", seed.TIMES[1])


@pytest.fixture
def db():
    seed.build()
    with closing(connect()) as conn:
        yield conn


def named(conn):
    return {r.candidate.match.name: r for r in rank(conn)}


def test_reference_score_limits_and_shared_filter(db):
    db.execute("PRAGMA query_only = ON")
    results = rank(db)
    assert len(results) == 7
    first = results[0]
    assert first.candidate.match.name == "ko-asr"
    assert first.interest == 1
    assert first.growth.score == Fraction(3, 4)
    assert first.score == Fraction(9, 10)
    assert rank(db, 5) == results[:5]
    assert rank(db, 100) == results
    assert rank(db, 0) == []
    with pytest.raises(ValueError):
        rank(db, -1)
    keys = [r[0] for r in db.execute("SELECT id FROM tech")]
    assert {row.tech_id for row in results} == set(filter_relevant(db, keys))
    assert not db.in_transaction
    assert "음성 인식" in reasons(first)[0]
    assert "75.0" in reasons(first)[-1]
    set_lang("en")
    assert "Speech recognition" in reasons(first)[0]
    assert "ko" in reasons(first)[1]
    assert "growth percentile" in reasons(first)[-1]


def test_profiles_do_not_change_the_comparison_population(db):
    mac = named(db)
    assert mac["edge-asr"].candidate.match.language_score == Fraction(1, 2)
    assert mac["stream-asr-en"].score == Fraction(22, 25)
    assert "미확인" in reasons(mac["stream-asr-en"])[1]
    paper = mac["Speech recognition under echo"]
    assert paper.growth.mode == Mode.NO_METRIC
    assert "지표 없음" in reasons(paper)[-1]
    db.execute("""UPDATE profile SET languages='["en"]'""")
    en = named(db)
    assert next(iter(en)) == "stream-asr-en"
    assert en["ko-asr"].growth == mac["ko-asr"].growth
    assert en["ko-asr"].score == Fraction(39, 50)
    assert db.in_transaction


def test_day_one_and_missing_metrics():
    seed.build(day=1, profile="keyword")
    with closing(connect()) as conn:
        data = named(conn)
        assert data["ko-asr"].growth.mode == Mode.POPULARITY
        assert "인기도" in reasons(data["ko-asr"])[-1]
        keyword = data["meeting-minutes-toolkit"]
        assert keyword.interest == Fraction(1, 2)
        assert "meeting minutes" in reasons(keyword)[0]
        conn.execute("DELETE FROM metric_snapshot")
        item = named(conn)["ko-asr"]
        assert item.growth.mode == Mode.OBSERVING
        assert item.score == Fraction(3, 5)
        assert "관측 중" in reasons(item)[-1]


def test_dates_use_primary_source_then_id(db):
    db.execute("DELETE FROM metric_snapshot")
    db.execute("UPDATE profile SET languages='[]'")
    db.execute("UPDATE item SET published_at=NULL")
    db.execute(
        "UPDATE item SET published_at='2026-10-01T00:00:00Z' WHERE title='ko-asr'"
    )
    db.execute(
        "UPDATE item SET published_at='2026-11-01T00:00:00Z' WHERE title='edge-asr'"
    )
    db.execute(
        "UPDATE item SET published_at='2026-12-01T00:00:00Z' WHERE source='huggingface' AND tech_id=(SELECT id FROM tech WHERE name='ko-asr')"
    )
    rows = rank(db)
    assert [r.candidate.match.name for r in rows[:2]] == ["edge-asr", "ko-asr"]
    rest = [r.tech_id for r in rows[2:]]
    assert rest == sorted(rest)


def test_missing_profile_reports_init_without_writing(db):
    db.execute("DELETE FROM profile")
    with pytest.raises(MissingProfile):
        rank(db)
    assert db.in_transaction
    db.rollback()
    assert rank(db)


def test_decreasing_downloads_explain_the_fallback(db):
    db.execute(
        """UPDATE metric_snapshot SET downloads_total=1
        WHERE captured_at=? AND item_id IN (SELECT id FROM item WHERE title='asr-c')""",
        (seed.TIMES[1],),
    )
    result = named(db)["asr-c"]
    assert result.growth.mode == Mode.POPULARITY
    assert "확인 필요" in reasons(result)[-2]
    assert "인기도" in reasons(result)[-1]


def test_noassertion_is_not_an_environment_conflict(db):
    db.execute("""UPDATE profile SET fields='[]', keywords='["patch scribe"]'""")
    assert "patch-scribe" in named(db)
