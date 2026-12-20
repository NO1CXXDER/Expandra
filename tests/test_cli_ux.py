"""한영 사용자 명령의 도움말, 잘못된 입력과 추천 화면(협업 문서 §3.2, §4.6)."""

import json
from contextlib import closing
from datetime import datetime

import pytest
import seed
from rich.cells import cell_len
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import results
from expandra.i18n import set_lang
from expandra.store.db import connect


def invoke(lang, *args, code=0):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, ["--lang", lang, *args])
    assert result.exit_code == code, result.output
    return result.output


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("width", [40, 80, 120])
def test_full_help_on_narrow_terminals(lang, width, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    for cmd in ("init", "trends", "show"):
        help_text = invoke(lang, cmd, "--help")
        assert ("사용법" if lang == "ko" else "Usage") in help_text
        assert "--help" in help_text and "…" not in help_text
        assert max(map(cell_len, help_text.splitlines())) <= width
        if lang == "ko":
            assert "Show this" not in help_text and "Options" not in help_text
        if cmd == "init":
            for name in (
                "--allow-remote-api",
                "--no-allow-remote-api",
                "windows/macos/linux",
                "Qwen3-4B-Q4_K_M.gguf",
                "SHA-256",
            ):
                assert name in help_text


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_input_hints_are_localized_and_do_not_echo_input(lang):
    for args in (
        ("show",),
        ("show", "private-id"),
        ("trends", "--limit", "0"),
        ("trends", "--limit", "private-id"),
    ):
        out = invoke(lang, *args, code=2)
        assert ("정수" if lang == "ko" else "integer") in out
        assert ("ID" if args[0] == "show" else "--limit") in out
        assert "private-id" not in out and "Invalid value" not in out
    out = invoke(lang, "init", "--yes", "--interval", "2h", "--keyword", ".", code=2)
    assert ("영문자나 숫자" if lang == "ko" else "English letter or digit") in out


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_empty_results_suggest_the_right_command(lang):
    invoke(lang, "init", "--yes", "--interval", "2h", "--field", "llm")
    empty = invoke(lang, "trends")
    assert "expandra sync" in empty and "expandra init" not in empty


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_no_match_suggests_profile_changes(lang):
    seed.build()
    with closing(connect()) as conn, conn:
        conn.execute(
            """UPDATE profile SET fields='[]', keywords='["unmatchedfixture"]'"""
        )
    no_match = invoke(lang, "trends")
    assert "expandra init" in no_match and "expandra sync" not in no_match


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_score_and_sources_on_narrow_screen(lang, monkeypatch):
    seed.build()
    monkeypatch.setenv("EXPANDRA_NOW", seed.TIMES[1])
    monkeypatch.setattr(results, "output_width", lambda: 80)
    out = invoke(lang, "trends")
    assert ("추천 점수" if lang == "ko" else "Recommendation score") in out
    assert "0.90 / 1.00" in out and "75.0" in out
    assert "github" not in out and "huggingface" not in out
    assert "GitHub" in out and "Hugging Face" in out
    assert max(map(cell_len, out.splitlines())) <= 80


def _sync_record(conn, counts, errors, status="partial"):
    conn.execute(
        "INSERT INTO sync_run(started_at,status,counts,errors) VALUES (?,?,?,?)",
        (seed.TIMES[1], status, json.dumps(counts), json.dumps(errors)),
    )


@pytest.mark.parametrize(
    ("lang", "partial", "limit", "failed"),
    [
        ("ko", "GitHub 부분 수집 · 50건 저장", "호출 한도", "GitHub 수집 오류"),
        (
            "en",
            "GitHub partial collection · 50 saved",
            "rate limit",
            "GitHub collection error",
        ),
    ],
)
def test_trends_partial_collection_and_resume_time(
    lang, partial, limit, failed, monkeypatch
):
    seed.build()
    monkeypatch.setenv("EXPANDRA_NOW", seed.TIMES[1])
    monkeypatch.setattr(results, "output_width", lambda: 80)
    baseline = invoke(lang, "trends")
    resume = "2026-12-20T13:48:03Z"
    with closing(connect()) as conn, conn:
        conn.execute(
            "UPDATE source_state SET resume_at=? WHERE source='github'", (resume,)
        )
        _sync_record(
            conn, {"github": 50}, {"github": f"github: rate limited until {resume}"}
        )
    out = invoke(lang, "trends")
    rounded = datetime.fromisoformat("2026-12-20T13:49:00Z").astimezone()
    assert partial in out and limit in out and f"{rounded:%Y-%m-%d %H:%M}" in out
    assert failed not in out and resume not in out
    assert out.split("\n\n", 1)[1] == baseline.split("\n\n", 1)[1]
    assert max(map(cell_len, out.splitlines())) <= 80


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_trends_uses_last_completed_attempt_per_source(lang):
    seed.build()
    with closing(connect()) as conn, conn:
        _sync_record(
            conn,
            {"github": 0, "arxiv": 3},
            {"github": "private error", "huggingface": "hidden", "alerts": "internal"},
        )
        _sync_record(conn, {"arxiv": 10}, {}, "ok")
        _sync_record(conn, {"github": 50, "huggingface": 10}, {}, "running")
    out = invoke(lang, "trends")
    assert (
        "GitHub 부분 수집 · 0건 저장"
        if lang == "ko"
        else "GitHub partial collection · 0 saved"
    ) in out
    assert (
        "Hugging Face 수집 오류 · 마지막 성공"
        if lang == "ko"
        else "Hugging Face collection error · last success"
    ) in out
    assert all(
        token not in out
        for token in ("private error", "hidden", "internal", "rate limit", "호출 한도")
    )
    with closing(connect()) as conn, conn:
        _sync_record(conn, {"github": 1, "huggingface": 1}, {}, "ok")
        assert list(results.problems(conn)) == []


@pytest.mark.parametrize(
    ("count", "error", "ko", "en"),
    [
        (
            None,
            "github: rate limited until 2026-12-20T13:48:03Z",
            "수집 보류",
            "collection deferred",
        ),
        (
            50,
            "github refresh: HTTP 500",
            "지표 갱신 미완료",
            "metric update incomplete",
        ),
        (
            None,
            "github refresh: rate limited until 2026-12-20T13:48:03Z",
            "지표 갱신 미완료",
            "metric update incomplete",
        ),
    ],
)
def test_trends_reports_deferral_or_metric_problem_separately(count, error, ko, en):
    seed.build()
    with closing(connect()) as conn, conn:
        _sync_record(
            conn, {} if count is None else {"github": count}, {"github": error}
        )
        for lang, label in (("ko", ko), ("en", en)):
            set_lang(lang)
            (message,) = results.problems(conn)
            assert f"GitHub {label}" in message
            excluded = (
                "HTTP",
                "수집 오류",
                "collection error",
                "partial collection",
                "부분 수집",
            )
            assert not any(w in message for w in excluded)
            assert ("호출 한도" in message or "rate limit" in message) == (
                "rate limited" in error
            )


def test_trends_does_not_infer_rate_limit_from_timestamp_alone():
    seed.build()
    with closing(connect()) as conn, conn:
        # 마지막 성공 응답에서 남은 한도가 0이어도 수집이 중단된 것은 아니다.
        conn.execute(
            "UPDATE source_state SET resume_at=? WHERE source='github'",
            (seed.TIMES[1],),
        )
        _sync_record(conn, {"github": 12}, {}, "ok")
        assert list(results.problems(conn)) == []
        _sync_record(conn, {"github": 12}, {"github": "github: HTTP 502"})
        assert list(results.problems(conn)) == ["GitHub 부분 수집 · 12건 저장"]
