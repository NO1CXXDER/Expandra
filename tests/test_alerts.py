"""알림(협업 문서 §3.1 "알림", §4.2 `alert`).

`filter_relevant()`는 아직 받은 목록을 그대로 돌려주는 빈 구현이라, 거르는 동작은 함수를 바꿔서
본다.
"""

import io
import json
import sqlite3

import pytest
from rich.console import Console

from expandra import i18n
from expandra.collect import Candidate, Detail, Document
from expandra.monitor import alerts
from expandra.monitor.alerts import Alert, alert_lines, load_alerts, record_alerts
from expandra.monitor.watch import RunReport, SourceReport
from expandra.refine.merge import merge_techs, save_items
from expandra.store.db import connect

NOW = "2026-12-18T03:00:00Z"
BEFORE = "2026-12-17T03:00:00Z"

# 2단계에서 i18n/ko/collect.json으로 옮긴다.
TEXTS = {
    "collect.alert.title": "알림 {count}건",
    "collect.alert.new_tech": "새 기술: {name} (ID {id})",
    "collect.alert.new_version": "새 버전: {name} {tag} (ID {id})",
}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", NOW)
    for key, text in TEXTS.items():
        monkeypatch.setitem(i18n._strings("ko"), key, text)


@pytest.fixture
def conn():
    conn = connect()
    yield conn
    conn.close()


def add_run(conn):
    with conn:
        return conn.execute(
            "INSERT INTO sync_run (started_at, status) VALUES (?, 'ok')", (NOW,)
        ).lastrowid


def add_tech(conn, name, source="github"):
    """기술 하나와 그 항목 하나."""
    with conn:
        tech_id = conn.execute(
            "INSERT INTO tech (name, canonical_url, first_seen) VALUES (?, ?, ?)",
            (name, f"https://github.com/o/{name}", NOW),
        ).lastrowid
        conn.execute(
            "INSERT INTO item (tech_id, source, external_id, url, title, first_seen, "
            "last_seen) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (tech_id, source, f"o/{name}", "https://example.com", name, NOW, NOW),
        )
    return tech_id


def found(source, *tech_ids, last=BEFORE):
    return SourceReport(
        source, "ok", len(tech_ids), last_success_at=last, new_tech_ids=list(tech_ids)
    )


def report(conn, *sources, versions=(), new=None):
    """`run_sync()`가 돌려주는 결과. `new`는 실행이 끝난 때 남아 있는 새 기술이다."""
    if new is None:
        new = [i for source in sources for i in source.new_tech_ids]
    return RunReport(add_run(conn), "ok", list(sources), new, list(versions))


def rows(conn):
    return [
        (r["run_id"], r["tech_id"], r["kind"], json.loads(r["detail"]))
        for r in conn.execute("SELECT * FROM alert ORDER BY id")
    ]


def only(monkeypatch, *allowed):
    """`filter_relevant()`를 바꾸고, 받은 목록을 돌려준다."""
    asked = []

    def fake(conn, tech_ids):
        asked.append(tech_ids)
        return [i for i in tech_ids if i in allowed]

    monkeypatch.setattr(alerts, "filter_relevant", fake)
    return asked


# --- 무엇을 알리나 ---


def test_new_tech_and_new_version_are_recorded(conn):
    old, new = add_tech(conn, "old"), add_tech(conn, "new")
    run = report(conn, found("github", new), versions=[(old, "v1.1.0")])
    shown = record_alerts(conn, run)
    assert rows(conn) == [
        (run.run_id, old, "new_version", {"tag": "v1.1.0"}),
        (run.run_id, new, "new_tech", {}),
    ]
    assert shown == [
        Alert("new_version", old, "old", "https://github.com/o/old", "v1.1.0"),
        Alert("new_tech", new, "new", "https://github.com/o/new"),
    ]
    assert load_alerts(conn, run.run_id) == shown
    assert {r[0] for r in conn.execute("SELECT created_at FROM alert")} == {NOW}


def test_only_relevant_techs_are_alerted(conn, monkeypatch):
    a, b, c, d = (add_tech(conn, name) for name in "abcd")
    asked = only(monkeypatch, b, d)
    run = report(conn, found("github", a, b), versions=[(c, "v2"), (d, "v3")])
    assert [(x.kind, x.tech_id) for x in record_alerts(conn, run)] == [
        ("new_version", d),
        ("new_tech", b),
    ]
    assert asked == [[c, d, a, b]]


def test_nothing_new_asks_nothing(conn, monkeypatch):
    asked = only(monkeypatch)
    assert record_alerts(conn, report(conn, found("github"))) == []
    assert asked == []


# --- 첫 수집(출처별) ---


def test_first_success_of_a_source_is_silent(conn):
    """처음 성공한 출처만 조용하다. 다른 출처의 새 기술은 알린다."""
    first, later = add_tech(conn, "first"), add_tech(conn, "later")
    run = report(
        conn, found("github", first, last=None), found("huggingface", later, last=NOW)
    )
    assert [x.tech_id for x in record_alerts(conn, run)] == [later]


def test_very_first_collection_has_no_alert(conn, monkeypatch):
    """§8.2 2번."""
    asked = only(monkeypatch)
    run = report(
        conn,
        found("github", add_tech(conn, "a"), last=None),
        found("arxiv", add_tech(conn, "b"), last=None),
    )
    assert record_alerts(conn, run) == []
    assert (rows(conn), asked) == ([], [])


def test_new_version_is_alerted_even_before_the_first_success(conn):
    """'첫 수집' 규칙은 새 기술에만 있다. 새 버전인지는 저장할 때 이미 정했다."""
    tech = add_tech(conn, "a")
    run = report(conn, found("github", last=None), versions=[(tech, "v2")])
    assert [x.tag for x in record_alerts(conn, run)] == ["v2"]


# --- 합쳐진 기술 ---


def save(conn, source, name, *, link):
    """실제 저장 함수로 항목 하나와 원문을 저장하고, `run_sync()`처럼 결과를 만든다."""
    with conn:
        saved = save_items(
            conn,
            source,
            [Candidate(source, name, f"https://example.com/{name}", name, NOW)],
            {name: Detail(document=Document("readme", link), checked_at=NOW)},
        )
    return saved.new_tech_ids


REPO = "Repository: https://github.com/o/app"
MODEL = "Model: https://huggingface.co/o/app-model"


def test_new_repo_of_a_known_model_is_not_new(conn):
    """새 저장소가 전부터 알던 모델의 것이면 새 기술이 아니다. `_run()`이 사라진 ID를 뺀다."""
    (known,) = save(conn, "huggingface", "o/app-model", link=REPO)
    assert save(conn, "github", "o/app", link=MODEL) == []
    assert conn.execute("SELECT id FROM tech").fetchall()[0][0] == known


def test_repo_and_model_found_together_make_one_alert(conn):
    (tech,) = save(conn, "github", "o/app", link=MODEL)
    assert save(conn, "huggingface", "o/app-model", link=REPO) == []
    run = report(conn, found("github", tech), found("huggingface"))
    assert [x.tech_id for x in record_alerts(conn, run)] == [tech]


def test_tech_gone_by_the_end_of_the_run_is_not_alerted(conn):
    """출처의 목록에는 있어도 실행이 끝난 때 합쳐져 없으면 `RunReport.new_tech_ids`에 없다."""
    run = report(conn, found("github", 99), new=[])
    assert record_alerts(conn, run) == []


# --- 같은 것을 두 번 알리지 않기 ---


def test_same_release_is_alerted_once(conn):
    tech = add_tech(conn, "a")
    first = report(conn, versions=[(tech, "v2"), (tech, "v2")])
    assert len(record_alerts(conn, first)) == 1
    assert record_alerts(conn, report(conn, versions=[(tech, "v2")])) == []
    again = record_alerts(conn, report(conn, versions=[(tech, "v3")]))
    assert [x.tag for x in again] == ["v3"]
    assert [row[3] for row in rows(conn)] == [{"tag": "v2"}, {"tag": "v3"}]


def test_same_release_is_not_alerted_again_after_a_merge(conn):
    keep, gone = add_tech(conn, "keep", "huggingface"), add_tech(conn, "gone")
    record_alerts(conn, report(conn, versions=[(gone, "v2")]))
    with conn:
        merge_techs(conn, keep, gone)
    assert record_alerts(conn, report(conn, versions=[(keep, "v2")])) == []


def test_same_tag_of_another_tech_is_alerted(conn):
    a, b = add_tech(conn, "a"), add_tech(conn, "b")
    run = report(conn, versions=[(a, "v1.1.0"), (b, "v1.1.0")])
    assert [x.tech_id for x in record_alerts(conn, run)] == [a, b]


# --- 실패 ---


@pytest.mark.parametrize("answer", [RuntimeError("x"), None, [[1]]])
def test_broken_filter_makes_no_alert_and_no_error(conn, monkeypatch, caplog, answer):
    def broken(conn, tech_ids):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(alerts, "filter_relevant", broken)
    tech = add_tech(conn, "a")
    assert record_alerts(conn, report(conn, found("github", tech))) == []
    assert "알림을 거르지 못해" in caplog.text


def test_db_error_in_the_filter_is_not_hidden(conn, monkeypatch):
    """`run_cycle()`은 DB 오류를 던지기로 했다(§4.4)."""

    def broken(conn, tech_ids):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(alerts, "filter_relevant", broken)
    with pytest.raises(sqlite3.OperationalError):
        record_alerts(conn, report(conn, found("github", add_tech(conn, "a"))))


def test_db_error_keeps_the_collected_data_and_leaves_no_partial_alerts(conn):
    a, b = add_tech(conn, "a"), add_tech(conn, "b")
    with conn:
        conn.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON alert "
            f"WHEN NEW.tech_id = {b} BEGIN SELECT RAISE(ABORT, 'disk'); END"
        )
    with pytest.raises(sqlite3.Error):
        record_alerts(conn, report(conn, found("github", a, b)))
    assert rows(conn) == []
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM tech").fetchone()[0] == 2


# --- 화면 ---


def screen(lines):
    """CLI가 출력하는 방법 그대로 찍은 글."""
    out = io.StringIO()
    console = Console(file=out, width=40, force_terminal=False)
    for line in lines:
        console.print(line, highlight=False, emoji=False, soft_wrap=True)
    return out.getvalue()


def test_lines(conn):
    old, new = add_tech(conn, "old"), add_tech(conn, "new")
    run = report(conn, found("github", new), versions=[(old, "v1.1.0")])
    assert screen(alert_lines(record_alerts(conn, run))) == (
        "알림 2건\n"
        f"  새 버전: old v1.1.0 (ID {old})\n"
        "    https://github.com/o/old\n"
        f"  새 기술: new (ID {new})\n"
        "    https://github.com/o/new\n"
    )
    assert alert_lines([]) == []


def test_outside_text_cannot_control_the_terminal():
    evil = Alert(
        "new_version",
        1,
        "a\x1b[2Jb‮[red]c[/red] :smile: {id}",
        "https://github.com/o/a\n  새 기술: 가짜 (ID 8) [b]",
        "v1\n  새 기술: 가짜 (ID 9)\r\x1b]0;x\x07 [link=http://evil]z",
    )
    lines = screen(alert_lines([evil])).splitlines()
    assert lines == [
        "알림 1건",
        "  새 버전: ab[red]c[/red] :smile: {id} "
        "v1 새 기술: 가짜 (ID 9) [link=http://evil]z (ID 1)",
        "    https://github.com/o/a 새 기술: 가짜 (ID 8) [b]",
    ]


def test_markup_split_over_two_fields_is_harmless():
    """따로 이스케이프하면 합친 줄에서 `[/x ...]`가 태그가 되어 출력이 실패한다."""
    alert = Alert("new_version", 1, "a [/x", "https://github.com/o/a", "b] c")
    assert (
        screen(alert_lines([alert])).splitlines()[1] == "  새 버전: a [/x b] c (ID 1)"
    )


def test_long_tag_is_cut_on_screen_only(conn):
    tech = add_tech(conn, "a")
    record_alerts(conn, run := report(conn, versions=[(tech, "v" * 5000)]))
    shown = load_alerts(conn, run.run_id)
    assert len(shown[0].tag) == 5000
    assert len(alert_lines(shown)[1]) < 200
