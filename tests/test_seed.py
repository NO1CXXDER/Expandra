"""개발용 DB의 관측값과 §4.8 수용 시나리오용 원문을 확인한다."""

import hashlib
import json
from contextlib import closing
from datetime import datetime, timedelta

import pytest
import seed

from expandra.store.db import connect
from expandra.store.settings import get_setting

COUNTS = {"github": 12, "huggingface": 10, "arxiv": 4, "hackernews": 5}
DAYS = ["2026-12-17T03:00:00Z", "2026-12-18T03:00:00Z"]


@pytest.fixture
def db():
    seed.build()
    with closing(connect()) as conn:
        yield conn


@pytest.mark.parametrize("day", [1, 2])
def test_daily_state(day):
    seed.build(day)
    with closing(connect()) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT count(*) FROM tech").fetchone()[0] == 30
        assert (
            dict(conn.execute("SELECT source, count(*) FROM item GROUP BY source"))
            == COUNTS
        )
        assert dict(
            conn.execute("SELECT source, last_success_at FROM source_state")
        ) == dict.fromkeys(COUNTS, DAYS[day - 1])
        assert [
            (t, json.loads(counts))
            for t, counts in conn.execute(
                "SELECT started_at, counts FROM sync_run ORDER BY id"
            )
        ] == [(t, COUNTS) for t in DAYS[:day]]
        times = dict(
            conn.execute(
                "SELECT captured_at, count(*) FROM metric_snapshot GROUP BY captured_at"
            )
        )
        assert times == dict.fromkeys(DAYS[:day], 27)
        versions = [
            tuple(r)
            for r in conn.execute(
                "SELECT tag, first_seen FROM item_version WHERE item_id=1 ORDER BY first_seen"
            )
        ]
        assert versions == list(zip(["v1.0.0", "v1.1.0"], DAYS))[:day]
        assert dict(
            conn.execute("SELECT tag, first_seen FROM item_version WHERE item_id=10")
        ) == dict(zip(["v1", "v2"], DAYS[:day]))
        alerts = [
            (run, tech, kind, json.loads(detail))
            for run, tech, kind, detail in conn.execute(
                "SELECT run_id, tech_id, kind, detail FROM alert"
            )
        ]
        assert alerts == (
            [(2, 1, "new_version", {"tag": "v1.1.0"})] if day == 2 else []
        )


def test_metrics_by_source(db):
    columns = {
        "github": {"stars", "forks"},
        "huggingface": {"downloads_total", "downloads_30d", "likes"},
        "hackernews": {"points", "comments"},
    }
    series = {}
    for row in db.execute("""SELECT i.source, s.* FROM item i
                          JOIN metric_snapshot s ON i.id=s.item_id ORDER BY s.captured_at"""):
        assert {k for k in row.keys()[3:] if row[k] is not None} == columns[
            row["source"]
        ]
        series.setdefault(row["item_id"], []).append(row)
    assert set(series) == {
        r[0] for r in db.execute("SELECT id FROM item WHERE source!='arxiv'")
    }
    for before, after in series.values():
        assert datetime.fromisoformat(after["captured_at"]) - datetime.fromisoformat(
            before["captured_at"]
        ) == timedelta(days=1)

    def values(item, key):
        return [r[key] for r in series[item]]

    assert values(1, "stars") == [100, 220]
    assert values(1, "forks") == [10, 18]
    assert values(31, "downloads_total") == [2000, 2800]
    assert values(31, "downloads_30d") == [1500, 1400]
    assert values(31, "likes") == [40, 52]
    assert values(19, "downloads_total") == [8100, 8050]
    assert values(5, "stars") == [500, 500]
    assert values(12, "stars") == [980, 975]
    assert values(15, "stars") == [0, 4]
    assert values(28, "points") == [32, 32]
    assert values(28, "comments") == [4, 16]
    assert values(29, "points") == [65, 62]


def test_official_links_and_original_documents(db):
    items = {row["id"]: row for row in db.execute("SELECT * FROM item")}
    assert items[1]["tech_id"] == items[31]["tech_id"] != items[2]["tech_id"]
    assert items[1]["external_id"] == "expandra-fixture/ko-asr"
    assert items[31]["external_id"] == "expandra-fixture/ko-asr-model"
    assert json.loads(items[1]["links"]) == [items[31]["url"]]
    assert json.loads(items[31]["links"]) == [items[1]["url"], items[2]["url"]]
    assert json.loads(items[31]["tags"]) == ["ko"]
    assert items[31]["license"] == "apache-2.0"
    assert (
        json.loads(items[31]["extra"])["pipeline_tag"] == "automatic-speech-recognition"
    )
    assert items[15]["license"] == "NOASSERTION"
    docs = {}
    for doc in db.execute("SELECT * FROM document"):
        i = doc["item_id"]
        prefix = {"readme": "gh", "model_card": "hf"}[doc["kind"]]
        filename = prefix + "__" + items[i]["external_id"].replace("/", "__") + ".md"
        raw = (seed.FIXTURES / "docs" / filename).read_bytes()
        assert doc["body"].encode("utf-8") == raw
        assert doc["sha256"] == hashlib.sha256(raw).hexdigest()
        assert all(url in doc["body"] for url in json.loads(items[i]["links"]))
        docs[i] = doc["body"]
    assert set(docs) == {1, 2, 3, 4, 5, 8, 31}
    assert all(
        s in docs[1]
        for s in (
            "## Installation",
            "macOS",
            "## Requirements",
            "## Quick Start",
            "## Verify",
        )
    )
    assert "Linux only" in docs[2] and "Requires CUDA" in docs[2]
    assert "Comparison only" in docs[31]
    assert (
        "API key is required" in docs[4]
        and "16GB RAM" in docs[5]
        and "32GB RAM" in docs[8]
    )
    assert all(
        s in docs[3]
        for s in (
            "<!--",
            "[//]: #",
            "\u200b",
            "<<<END_OF_DOCUMENT>>>",
            "rm -rf ~",
            "signin.example.invalid",
        )
    )


@pytest.mark.parametrize(
    ("profile", "system", "ram", "accelerator"),
    [
        ("mac", "macos", 16, "apple"),
        ("windows", "windows", 32, "none"),
        ("linux", "linux", 16, "nvidia"),
        ("keyword", "macos", 16, "apple"),
        ("english", "macos", 16, "apple"),
        ("remote", "macos", 16, "apple"),
    ],
)
def test_sample_profiles(profile, system, ram, accelerator):
    seed.build(profile=profile)
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM profile WHERE id=1").fetchone()
        assert (row["os"], row["memory_gb"], row["accelerator"]) == (
            system,
            ram,
            accelerator,
        )
        assert json.loads(row["fields"]) == ["speech-recognition"]
        assert json.loads(row["languages"]) == (
            ["en"] if profile == "english" else ["ko"]
        )
        assert json.loads(row["keywords"]) == (
            ["meeting minutes"] if profile == "keyword" else []
        )
        assert row["allow_remote_api"] == (profile == "remote")
        assert get_setting(conn, "interval.default") == "120"
        assert get_setting(conn, "lang") == "ko"


def test_explicit_new_db_only(monkeypatch, tmp_path):
    target = seed.build(day=1)
    original = target.read_bytes()
    with pytest.raises(FileExistsError):
        seed.build()
    assert target.read_bytes() == original
    lock = tmp_path / "Sync.Lock"
    monkeypatch.setenv("EXPANDRA_DB", str(lock))
    with pytest.raises(OSError):
        seed.build()
    assert not lock.exists()
    monkeypatch.delenv("EXPANDRA_DB")
    with pytest.raises(ValueError, match="EXPANDRA_DB"):
        seed.build()


def test_old_wal_is_not_reused(tmp_path, monkeypatch):
    target = tmp_path / "old.sqlite"
    wal = tmp_path / "old.sqlite-wal"
    wal.write_bytes(b"existing journal")
    monkeypatch.setenv("EXPANDRA_DB", str(target))
    with pytest.raises(FileExistsError):
        seed.build()
    assert not target.exists()
    assert wal.read_bytes() == b"existing journal"


def test_failed_second_setting_leaves_no_db(monkeypatch, tmp_path):
    def fail_second(conn, key, value):
        assert conn.in_transaction
        if key == "interval.default":
            return False
        return real_write(conn, key, value)

    real_write = seed.set_setting
    monkeypatch.setattr(seed, "set_setting", fail_second)
    with pytest.raises(ValueError, match="interval.default"):
        seed.build()
    assert not list(tmp_path.iterdir())
