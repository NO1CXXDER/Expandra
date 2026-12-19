"""API 저장본(협업 문서 §4.8)과, 그것으로 돌린 GitHub · Hugging Face 수집과 저장."""

import json
import re

import make_api_fixtures as fixtures
import pytest
import seed

from expandra.collect import github, huggingface
from expandra.collect.http import RATE_HEADERS
from expandra.data.fields import load_fields
from expandra.monitor.watch import run_cycle
from expandra.refine.merge import save_items
from expandra.store.db import connect

ASR, MODEL = "expandra-fixture/ko-asr", "expandra-fixture/ko-asr-model"
PLANTED = [f"expandra-fixture/{name}" for name in fixtures.PLANTED]
KEYS = ("github_topics", "hf_tasks", "keywords")


@pytest.fixture
def offline(monkeypatch):
    """저장본 세트를 고른다. 시각도 그날로 맞춘다."""
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(fixtures.ROOT.parent))

    def choose(set_name):
        monkeypatch.setenv("EXPANDRA_FIXTURE_SET", set_name)
        now = fixtures.DAYS[set_name].strftime("%Y-%m-%dT%H:%M:%SZ")
        monkeypatch.setenv("EXPANDRA_NOW", now)

    choose("day1")
    return choose


def scenario_terms(*chosen):
    """고른 분야 → 기본 수집 분야 → ai_keywords 순서의 검색 용어(§4.4)."""
    data = load_fields()
    fields = [data["fields"][key] for key in chosen if key in data["fields"]]
    fields += [f for k, f in data["fields"].items() if f["default"] and k not in chosen]
    terms = {key: [t for field in fields for t in field[key]] for key in KEYS}
    terms["keywords"] += data["ai_keywords"]
    return {key: list(dict.fromkeys(values)) for key, values in terms.items()}


# --- 파일 ---


def test_committed_files_match_the_script():
    expected = fixtures.build()
    actual = {
        path.relative_to(fixtures.ROOT).as_posix(): path.read_text(encoding="utf-8")
        for set_name in fixtures.DAYS
        for source in fixtures.SOURCES
        for path in (fixtures.ROOT / set_name / source).iterdir()
    }
    hint = "tests/make_api_fixtures.py를 다시 실행한다"
    assert sorted(actual) == sorted(expected), hint
    assert [name for name in expected if actual[name] != expected[name]] == [], hint


def test_every_query_of_the_scenario_has_a_file():
    # 분야 사전이 바뀌어 용어가 늘면 여기서 걸린다.
    terms = scenario_terms("speech-recognition")
    queries = github.build_queries(terms) + huggingface.build_queries(terms)
    names = {path.split("/", 1)[1].split("/")[1] for path in fixtures.build()}
    missing = [q.fixture for q in queries if q.fixture not in names]
    assert missing == [], "tests/make_api_fixtures.py의 용어 목록에 더한다"


def test_only_rate_limit_headers_and_invented_owners():
    for path, text in fixtures.build().items():
        if path.endswith("/headers.json"):
            for name, headers in json.loads(text).items():
                assert f"{path.removesuffix('headers.json')}{name}" in fixtures.build()
                assert set(headers) <= set(RATE_HEADERS)
        owners = re.findall(
            r"(?:github\.com|huggingface\.co)/([^/\"]+)"  # 주소
            r"|\"(?:id|full_name)\": \"([^/\"]+)/"  # 모델과 저장소
            r"|\"(?:by|login)\": \"([^\"]+)\"",  # HN 작성자, 저장소 소유자
            text,
        )
        assert {name for found in owners for name in found if name} <= {
            "expandra-fixture"
        }, path


# --- §4.8의 가짜 항목 ---


def load(set_name, source, name):
    path = fixtures.ROOT / set_name / source / name
    return json.loads(path.read_text(encoding="utf-8"))


def repos(set_name):
    rows = load(set_name, "github", "search__topic__speech-recognition.json")["items"]
    return {row["full_name"]: row for row in rows}


def test_planted_items_have_the_agreed_values():
    for set_name in ("day1", "day2"):
        for name in PLANTED:
            assert repos(set_name)[name]["topics"] == ["speech-recognition"]
        rows = load(set_name, "huggingface", "models__new.json")
        row = next(row for row in rows if row["id"] == MODEL)
        assert row["pipeline_tag"] == "automatic-speech-recognition"
        assert "ko" in row["tags"] and row["cardData"]["license"] == "apache-2.0"
    tags = [
        load(d, "github", "release__expandra-fixture__ko-asr.json")["tag_name"]
        for d in ("day1", "day2")
    ]
    assert tags == ["v1.0.0", "v1.1.0"]
    stars = [repos(d)[ASR]["stargazers_count"] for d in ("day1", "day2")]
    assert stars[1] > stars[0]


# --- 수집기로 읽기 ---


@pytest.mark.parametrize(
    ("chosen", "found_on"),
    [((), ("day1",)), (("speech-recognition",), ("day1", "day2"))],
)
def test_collectors_read_both_days_without_errors(offline, chosen, found_on):
    """첫 실행은 질의 5개, 다음 날은 이어지는 5개다.

    §8.2 시나리오(음성 인식 프로필)는 두 날 모두 검색에서 §4.8 항목을 찾는다. 프로필이 없으면
    둘째 날의 질의 5개에는 그 항목이 없다. 그때 지표를 잇는 것은 순환 갱신이다(§3.1).
    """
    terms = scenario_terms(*chosen)
    offsets = {"github": 0, "huggingface": 0}
    for set_name in ("day1", "day2"):
        offline(set_name)
        for collector, wanted in ((github, PLANTED), (huggingface, [MODEL])):
            with collector.open_client() as client:
                found = collector.search(client, terms, offsets[collector.SOURCE])
                names = [item.external_id for item in found.items]
                details = collector.fetch_details(client, wanted, confirmed=names)
            assert found.error is None and found.resume_at is None
            assert details.error is None
            if set_name in found_on or collector is huggingface:
                assert set(wanted) <= {item.external_id for item in found.items}
            assert all(item.published_at and item.metrics for item in found.items)
            offsets[collector.SOURCE] = found.next_offset


def test_two_days_into_the_database(offline):
    """저장까지 이어서 본다: 24시간 변화, 새 항목, 새 릴리스."""
    terms = scenario_terms("speech-recognition")
    conn = connect()
    offsets = {"github": 0, "huggingface": 0}
    results = {}
    for set_name in ("day1", "day2"):
        offline(set_name)
        for collector in (github, huggingface):
            source = collector.SOURCE
            with collector.open_client() as client:
                found = collector.search(client, terms, offsets[source])
                ids = [item.external_id for item in found.items]
                details = collector.fetch_details(client, ids, confirmed=ids).details
            offsets[source] = found.next_offset
            with conn:
                saved = save_items(conn, source, found.items, details)
            results[set_name, source] = saved

    def history(name, column):
        return [
            row[0]
            for row in conn.execute(
                f"SELECT {column} FROM metric_snapshot JOIN item ON item.id = item_id "
                "WHERE external_id = ? ORDER BY captured_at",
                (name,),
            )
        ]

    assert history(ASR, "stars") == [860, 1012]
    assert history(MODEL, "downloads_total") == [41200, 43900]
    falling = history("expandra-fixture/tiny-asr-multi", "downloads_total")
    assert falling[1] < falling[0]

    tech_id = conn.execute(
        "SELECT tech_id FROM item WHERE external_id = ?", (ASR,)
    ).fetchone()[0]
    assert results["day1", "github"].new_versions == []
    assert results["day2", "github"].new_versions == [(tech_id, "v1.1.0")]

    names = {row["id"]: row["name"] for row in conn.execute("SELECT * FROM tech")}
    new = [names[i] for i in results["day2", "huggingface"].new_tech_ids]
    assert new == ["ko-asr-model-small"]
    conn.close()


def test_four_sources_day1_then_day2(offline):
    """`run_cycle()`로 네 출처를 이틀 수집한다. 비공개 저장소는 어디에도 남지 않는다."""
    conn = connect()
    with conn:
        seed._profile(conn, "mac")
    seen = {}
    for set_name in ("day1", "day2"):
        offline(set_name)
        run_id = run_cycle(conn, interval_min=60)
        row = conn.execute("SELECT * FROM sync_run WHERE id = ?", (run_id,)).fetchone()
        assert (row["status"], row["errors"]) == ("ok", "{}")
        assert sorted(json.loads(row["counts"])) == sorted(fixtures.SOURCES)
        seen[set_name] = {
            tuple(r) for r in conn.execute("SELECT source, external_id FROM item")
        }
    listed = (fixtures.ROOT / "day1/github/search__topic__llm.json").read_text("utf-8")
    assert fixtures.PRIVATE in listed
    assert fixtures.PRIVATE not in "\n".join(conn.iterdump())
    assert {source for source, _ in seen["day2"] - seen["day1"]} >= {
        "arxiv",
        "hackernews",
    }
    history = conn.execute(
        "SELECT stars FROM metric_snapshot JOIN item ON item.id = item_id "
        "WHERE external_id = ? ORDER BY captured_at",
        (ASR,),
    ).fetchall()
    assert [r[0] for r in history] == [860, 1012]
    conn.close()


@pytest.mark.parametrize("with_profile", [True, False])
def test_real_relevance_for_alerts_and_refresh(offline, with_profile):
    """§8.2 실제 관심사 판정으로 첫날과 둘째 날의 알림 및 순환 갱신을 확인한다."""
    conn = connect()
    try:
        if with_profile:
            with conn:
                seed._profile(conn, "mac")
        for day in ("day1", "day2"):
            offline(day)
            run_id = run_cycle(conn, interval_min=60)
            status = conn.execute(
                "SELECT status FROM sync_run WHERE id = ?", (run_id,)
            ).fetchone()
            assert status is not None and status[0] == "ok"
            if day == "day1":
                assert conn.execute("SELECT 1 FROM alert").fetchone() is None

        alerts = [
            (name, kind, json.loads(detail).get("tag"))
            for name, kind, detail in conn.execute(
                "SELECT t.name, a.kind, a.detail FROM alert a JOIN tech t ON t.id=a.tech_id"
            )
        ]
        # 검색으로도 지표가 저장되므로 순환 갱신 건수는 별도로 확인한다.
        refreshed = conn.execute(
            "SELECT refresh_count FROM source_state WHERE source = 'github'"
        ).fetchone()[0]
        if with_profile:
            assert refreshed > 0
            assert ("ko-asr", "new_version", "v1.1.0") in alerts
            assert ("ko-asr-model-small", "new_tech", None) in alerts
            # 둘째 날 새로 생긴 기술 가운데 관심 밖의 것(기본 수집 분야 등)은 알리지 않는다.
            assert {name for name, _, _ in alerts} == {
                "ko-asr",
                "ko-asr-model-small",
                "Offline voice diary with speech-to-text",
            }
            assert not any(
                name in {"linux-only-asr", "cloud-asr", "studio-asr-ko"}
                for name, _, _ in alerts
            )
        else:
            assert refreshed == 0
            assert alerts == []
    finally:
        conn.close()
