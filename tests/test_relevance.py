"""프로필, 수집기와 추천의 공통 후보 조건을 실제 SQLite에서 검증한다."""

from contextlib import closing
from fractions import Fraction

import pytest
import seed

from expandra.recommend.rank import rank
from expandra.recommend.relevance import candidates, filter_relevant
from expandra.store.db import connect


@pytest.fixture
def db():
    seed.build(profile="keyword")
    with closing(connect()) as conn:
        yield conn


def ids(conn):
    return {name: key for key, name in conn.execute("SELECT id, name FROM tech")}


@pytest.mark.parametrize(
    "body",
    [
        "This tool requires CUDA and does not run on CPU.",
        "Requires 32 GB RAM (64 GB recommended).",
        "Requires 32 GB RAM without swap.",
    ],
)
def test_mandatory_conflict_excludes_from_rank_and_alerts(db, body):
    key = ids(db)["ko-asr"]
    assert key in {row.tech_id for row in rank(db)}
    assert filter_relevant(db, [key]) == [key]
    db.execute(
        "UPDATE document SET body=? WHERE kind='readme' AND item_id IN "
        "(SELECT id FROM item WHERE tech_id=?)",
        (body, key),
    )
    assert key not in {row.tech_id for row in rank(db)}
    assert filter_relevant(db, [key]) == []


def test_filter_order_dedup_conflicts_and_unknowns(db):
    keys = ids(db)
    keep = [keys[n] for n in ("meeting-minutes-toolkit", "ko-asr", "asr-c")]
    reject = [
        keys[n] for n in ("linux-only-asr", "cloud-asr", "studio-asr-ko", "lumen-llm")
    ]
    requested = [*range(10000, 10501), *reject, *keep, *reversed(keep)]
    db.execute("PRAGMA query_only = ON")
    assert filter_relevant(db, requested) == keep
    assert filter_relevant(db, []) == []
    assert not db.in_transaction
    result = candidates(db, keep)
    assert result[keep[0]].match.field_score == Fraction(1, 2)
    assert result[keep[0]].match.keywords == ("meeting minutes",)
    assert result[keep[2]].requirements.estimated_bytes


@pytest.mark.parametrize(
    ("profile", "name"),
    [
        ("mac", "ko-asr"),
        ("linux", "linux-only-asr"),
        ("windows", "studio-asr-ko"),
        ("remote", "cloud-asr"),
        ("keyword", "meeting-minutes-toolkit"),
        ("english", "stream-asr-en"),
    ],
)
def test_profile_changes_visibility(profile, name):
    seed.build(profile=profile)
    with closing(connect()) as conn:
        keys = ids(conn)
        found = filter_relevant(conn, list(keys.values()))
        assert keys[name] in found
        assert (keys["linux-only-asr"] in found) == (profile == "linux")
        assert (keys["meeting-minutes-toolkit"] in found) == (profile == "keyword")
        assert (keys["cloud-asr"] in found) == (profile == "remote")
        assert (keys["studio-asr-ko"] in found) == (profile == "windows")


def test_description_can_match_but_not_partial_words(db):
    key = ids(db)["meeting-minutes-toolkit"]
    db.execute(
        "UPDATE item SET title='storage', summary='Meeting_minutes with speech-to-text' WHERE tech_id=?",
        (key,),
    )
    match = candidates(db, [key])[key].match
    assert match.fields == ("speech-recognition",)
    assert match.keywords == ("meeting minutes",)
    assert match.field_score == 1
    db.execute("""UPDATE profile SET fields='[]', keywords='["rag"]'""")
    assert filter_relevant(db, [key]) == []
    db.execute("UPDATE profile SET keywords='[]'")
    assert filter_relevant(db, list(ids(db).values())) == []
    assert db.in_transaction


def test_hf_language_tags_across_linked_items(db):
    key = ids(db)["ko-asr"]

    def match():
        return candidates(db, [key])[key].match

    assert match().languages == ("ko",)
    db.execute(
        """UPDATE item SET tags='["ko-KR", "EN"]' WHERE source='huggingface' AND tech_id=?""",
        (key,),
    )
    db.execute(
        "UPDATE item SET language='ko' WHERE source='github' AND tech_id=?", (key,)
    )
    assert match().language_score == 0
    db.execute("""UPDATE profile SET languages='["ko","en"]'""")
    assert match().languages == ("en",)
    db.execute("UPDATE profile SET languages='[]'")
    assert match().language_score == 1
    edge = ids(db)["edge-asr"]
    assert candidates(db, [edge])[edge].match.language_score == 1


@pytest.mark.parametrize("bad", ["invalid", '["private-value",3]', "null"])
def test_profile_error_never_falls_back_to_everything(db, caplog, bad):
    keys = list(ids(db).values())
    db.execute("UPDATE profile SET keywords=?", (bad,))
    assert filter_relevant(db, keys) == []
    assert caplog.records and "private-value" not in caplog.text
    caplog.clear()
    db.execute("DELETE FROM profile")
    assert filter_relevant(db, keys) == []
    assert caplog.records
    db.close()
    assert filter_relevant(db, keys) == []
