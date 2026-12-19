"""한영 사용자 명령의 도움말, 잘못된 입력과 추천 화면(협업 문서 §3.2, §4.6)."""

from contextlib import closing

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
