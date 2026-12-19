"""공유 약속(협업 문서 §4.4)의 이름 · 입출력 · 빈 구현을 확인한다."""

import json
import sqlite3
from importlib.resources import files

import pytest

from expandra import i18n
from expandra.data.fields import load_fields
from expandra.i18n import set_lang, t
from expandra.monitor.watch import run_cycle
from expandra.recommend.profile import search_terms
from expandra.recommend.relevance import filter_relevant
from expandra.store import lock
from expandra.store.db import connect


def test_load_fields_shape():
    data = load_fields()
    assert isinstance(data["ai_keywords"], list)
    assert isinstance(data["fields"], dict)
    for field in data["fields"].values():
        assert set(field) >= {
            "name", "default", "github_topics", "hf_tasks", "arxiv_categories", "keywords",
        }  # fmt: skip
        assert set(field["name"]) == {"ko", "en"}


def test_search_terms_contract():
    conn = connect()
    try:
        terms = search_terms(conn)
    finally:
        conn.close()
    assert set(terms) == {"github_topics", "hf_tasks", "keywords"}
    fields = load_fields()
    for term in fields["ai_keywords"]:
        assert term.lower() in terms["keywords"]
    # §4.1의 3번: 빈 구현도 기본 분야의 용어를 돌려준다. 순서는 사전 순서를 따른다.
    defaults = [f for f in fields["fields"].values() if f.get("default") is True]
    assert defaults, "fields.json에 default: true인 분야가 하나는 있어야 한다"
    expected_topics = []
    for field in defaults:
        for topic in field["github_topics"]:
            if topic.lower() not in expected_topics:
                expected_topics.append(topic.lower())
    assert terms["github_topics"] == expected_topics
    for field in defaults:
        for task in field["hf_tasks"]:
            assert task.lower() in terms["hf_tasks"]
        for keyword in field["keywords"]:
            assert keyword.lower() in terms["keywords"]
    for values in terms.values():
        assert values == [v.lower() for v in values]
        assert len(values) == len(set(values))


def test_filter_relevant_fails_closed(caplog):
    assert filter_relevant(None, [3, 1, 2]) == []
    assert caplog.records
    assert filter_relevant(None, None) == []  # §4.1의 2번: 밖으로 던지지 않는다


def test_t_bad_placeholder_warns_and_does_not_raise(monkeypatch, caplog):
    monkeypatch.setitem(i18n._cache, "ko", {"x.attr": "{a.b}", "x.idx": "{a[0]}"})
    set_lang("ko")
    with caplog.at_level("WARNING"):
        assert t("x.attr", a=1) == "{a.b}"
        assert t("x.idx", a=1) == "{a[0]}"
    assert caplog.records


def test_run_cycle_records_run_and_respects_lock(tmp_path):
    conn = connect()
    try:
        run_id = run_cycle(conn)
        assert isinstance(run_id, int)
        row = conn.execute(
            "SELECT status FROM sync_run WHERE id = ?", (run_id,)
        ).fetchone()
        assert row["status"] == "ok"
        held = lock.acquire(tmp_path / "expandra.db")
        try:
            assert run_cycle(conn, interval_min=30) is None
        finally:
            held.release()
    finally:
        conn.close()


def test_run_cycle_db_error_raises_and_releases_lock(tmp_path, caplog):
    # PR #2 리뷰 3번: DB 오류는 잠금 경합(None)과 구분된다. 경고를 남기고 sqlite3.Error를
    # 던지며, 잡은 잠금은 푼다. CLI는 이 오류를 종료 코드 2로 끝낸다(test_cli).
    conn = connect()
    try:
        conn.execute("PRAGMA query_only = ON")  # 읽기 전용 DB와 같은 쓰기 실패
        with caplog.at_level("WARNING"), pytest.raises(sqlite3.OperationalError):
            run_cycle(conn)
        assert any("실행하지 못했습니다" in r.getMessage() for r in caplog.records)
    finally:
        conn.close()
    assert not lock.lock_path(tmp_path / "expandra.db").exists()
    held = lock.acquire(tmp_path / "expandra.db")
    assert held is not None
    held.release()


def test_run_cycle_lock_failure_raises_and_warns(monkeypatch, caplog):
    # 잠금 파일을 만들 수 없는 것은 '다른 수집 실행 중'(None)이 아니라 오류다.
    def deny(db_file):
        raise PermissionError("read-only folder")

    monkeypatch.setattr(lock, "acquire", deny)
    conn = connect()
    try:
        with caplog.at_level("WARNING"), pytest.raises(PermissionError):
            run_cycle(conn)
        assert any("실행하지 못했습니다" in r.getMessage() for r in caplog.records)
    finally:
        conn.close()


def test_models_json_shape():
    path = files("expandra").joinpath("data").joinpath("models.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    model = data["models"][0]
    assert set(model) == {"id", "file", "url", "license", "size", "sha256"}
    assert set(data["llama_server"]) == {"build", "url", "args"}


def test_i18n_files_are_flat_and_prefixed():
    for lang in i18n.LANGS:
        for name in ("collect", "ui"):
            path = (
                files("expandra")
                .joinpath("i18n")
                .joinpath(lang)
                .joinpath(f"{name}.json")
            )
            data = json.loads(path.read_text(encoding="utf-8"))
            assert all(isinstance(v, str) for v in data.values())
            assert all(k.startswith(f"{name}.") for k in data)
    for name in ("collect", "ui"):
        ko = json.loads(
            files("expandra").joinpath(f"i18n/ko/{name}.json").read_text("utf-8")
        )
        en = json.loads(
            files("expandra").joinpath(f"i18n/en/{name}.json").read_text("utf-8")
        )
        assert set(ko) == set(en), name


def test_t_language_fallback_and_format(monkeypatch):
    set_lang("en")
    assert t("collect.cli.not_ready", command="sync").endswith("sync")
    set_lang("xx")
    assert i18n.get_lang() == "ko"
    assert t("no.such.key") == "no.such.key"
    assert "{command}" in t("collect.cli.not_ready")
    monkeypatch.setitem(i18n._cache, "ko", {"only.ko": "한국어 {n}"})
    monkeypatch.setitem(i18n._cache, "en", {"only.en": "english"})
    set_lang("ko")
    assert t("only.en") == "english"
    assert t("only.ko", n=3) == "한국어 3"
