"""성장 비교와 기술 단위 집계(협업 문서 §3.2, §8.2)."""

import json
from contextlib import closing
from fractions import Fraction

import pytest
import seed

from expandra.store.db import connect
from expandra.trend.change import Status
from expandra.trend.growth import Mode, analyze_growth

FIRST = "2026-12-17T03:00:00Z"
SECOND = "2026-12-18T03:00:00Z"


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", SECOND)
    with closing(connect()) as conn:
        yield conn


def add(db, name, stars, tags=(), *, before=0, start=FIRST):
    url = "https://example.org/" + name
    tech = db.execute(
        "INSERT INTO tech(name, canonical_url, first_seen) VALUES (?, ?, ?)",
        (name, url, FIRST),
    ).lastrowid
    item = db.execute(
        """INSERT INTO item(tech_id,source,external_id,url,title,tags,first_seen,last_seen)
           VALUES (?, 'github', ?, ?, ?, ?, ?, ?)""",
        (tech, name, url, name, json.dumps(tags), FIRST, SECOND),
    ).lastrowid
    db.executemany(
        "INSERT INTO metric_snapshot(item_id,captured_at,stars) VALUES (?,?,?)",
        [(item, start, before), (item, SECOND, stars)],
    )
    return tech


def test_empty_single_and_all_tied(db):
    assert analyze_growth(db) == {}
    one = add(db, "a", 0)
    growth = analyze_growth(db)[one]
    assert growth.score == Fraction(1, 2)
    assert growth.comparisons[0].size == 1
    add(db, "b", 0)
    assert all(g.score == Fraction(1, 2) for g in analyze_growth(db).values())


def test_exact_equal_rates_get_average_rank(db):
    add(db, "a", 0)
    b = add(db, "b", 105, start="2026-12-17T06:00:00Z")
    c = add(db, "c", 120)
    add(db, "d", 121)
    add(db, "e", 200)
    results = analyze_growth(db)
    assert results[b].score == results[c].score == Fraction(3, 8)


def test_five_valid_items_required_per_measure(db):
    first = add(db, "a", 10, ["rag"])
    for name, stars in zip("bcd", [1, 2, 3]):
        add(db, name, stars, ["rag"])
    waiting = add(db, "e", 20, ["rag"], before=None)
    add(db, "f", 30)
    results = analyze_growth(db)
    # 같은 분야의 실측 4개는 출처 전체로 확대한다. 현재값은 5개라 확대하지 않는다.
    assert results[first].comparisons[0].fields == ()
    assert results[first].score == Fraction(3, 4)
    assert results[waiting].mode == Mode.POPULARITY
    assert results[waiting].comparisons[0].fields == ("rag",)
    assert results[waiting].score == 1


def test_github_summary_completes_field_comparison_group(db):
    tech = add(db, "demo", 5)
    db.execute("UPDATE item SET summary = 'Speech-to-text' WHERE tech_id = ?", (tech,))
    for stars in range(1, 5):
        add(db, f"model-{stars}", stars, ["asr"])
    add(db, "unrelated", 10)
    result = analyze_growth(db)[tech]
    assert result.comparisons[0].fields == ("speech-recognition",)
    assert result.comparisons[0].size == 5
    assert result.score == 1


def test_distinct_groups_count_once(db):
    shared = ["llm", "rag"]
    first = add(db, "a", 40, [*shared, "asr", "tts"])
    for name, stars in zip("bcde", [10, 20, 30, 50]):
        add(db, name, stars, shared)
    # llm과 rag는 동일한 집단. asr와 tts 모두 전체로 확대된다.
    assert len(analyze_growth(db)[first].comparisons) == 1
    add(db, "f", 60)
    result = analyze_growth(db)[first]
    assert {c.fields: c.percentile for c in result.comparisons} == {
        ("llm", "rag"): Fraction(3, 4),
        (): Fraction(3, 5),
    }
    assert result.score == Fraction(27, 40)


def test_missing_primary_has_no_popularity(db):
    item = add(db, "sample", None)
    result = analyze_growth(db)[item]
    assert result.score == 0 and result.status == Status.OBSERVING
    assert result.selected is None and not result.comparisons


def by_name(db):
    results = analyze_growth(db)
    return {
        name: results[tech] for name, tech in db.execute("SELECT name,id FROM tech")
    }


@pytest.mark.parametrize("day", [1, 2])
def test_seeded_technology_across_sources(day, monkeypatch):
    seed.build(day)
    monkeypatch.setenv("EXPANDRA_NOW", FIRST if day == 1 else SECOND)
    with closing(connect()) as conn:
        conn.execute("PRAGMA query_only = ON")
        results = by_name(conn)
    assert len(results) == 30
    assert sum(len(r.items) for r in results.values()) == 31
    papers = [g for g in results.values() if g.mode == Mode.NO_METRIC]
    assert len(papers) == 4
    assert all(g.score == 0 and g.status == Status.NO_METRIC for g in papers)
    asr = results["ko-asr"]
    assert len(asr.items) == 2
    assert asr.comparisons[0].size == 5
    assert asr.comparisons[0].fields == ("speech-recognition",)
    if day == 1:
        assert asr.mode == Mode.POPULARITY and asr.status == Status.OBSERVING
        assert asr.selected.source == "huggingface"
        assert asr.score == Fraction(1, 2)
    else:
        assert asr.mode == Mode.GROWTH and asr.status == Status.MEASURED
        assert asr.selected.source == "github"
        assert asr.score == Fraction(3, 4)
        model = next(i for i in asr.items if i.source == "huggingface")
        assert model.downloads_30d == 1400 and model.primary.daily == 800
        paint = results["aurora-paint"]
        assert paint.mode == Mode.POPULARITY and paint.status == Status.CHECK
        assert results["river-embed"].comparisons[0].size == 9
        assert results["lumen-llm"].selected.primary.delta == -5
        top = results["AI agent for build failures"]
        assert top.score == 1 and top.comparisons[0].size == 5


def test_measured_zero_beats_popularity(monkeypatch):
    seed.build()
    monkeypatch.setenv("EXPANDRA_NOW", SECOND)
    with closing(connect()) as conn:
        conn.execute(
            """UPDATE metric_snapshot SET stars=1 WHERE captured_at=?
                        AND item_id=(SELECT id FROM item WHERE title='ko-asr')""",
            (SECOND,),
        )
        conn.execute(
            """UPDATE metric_snapshot SET downloads_total=NULL WHERE captured_at=?
                        AND item_id=(SELECT id FROM item WHERE title='ko-asr-model')""",
            (FIRST,),
        )
        result = by_name(conn)["ko-asr"]
    assert result.mode == Mode.GROWTH and result.score == 0
    assert result.selected.source == "github"
