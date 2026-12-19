import sqlite3
import sys

import pytest
from typer.testing import CliRunner

from expandra import cli
from expandra.i18n import set_lang
from expandra.store.db import SchemaVersionError, connect
from expandra.store.lock import ReservedPathError
from expandra.store.settings import set_setting

runner = CliRunner()


def build(lang: str):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    return app


def test_lang_from_argv():
    assert cli._lang_from_argv(["--lang", "en", "trends"]) == "en"
    assert cli._lang_from_argv(["--lang=en"]) == "en"
    assert cli._lang_from_argv(["trends", "--lang", "en"]) is None
    assert cli._lang_from_argv([]) is None


def test_decide_lang_order():
    assert cli.decide_lang([]) == "ko"
    conn = connect()
    set_setting(conn, "lang", "en")
    conn.close()
    assert cli.decide_lang([]) == "en"
    assert cli.decide_lang(["--lang", "ko"]) == "ko"


def test_decide_lang_survives_broken_db(tmp_path, monkeypatch):
    bad = tmp_path / "broken.db"
    bad.write_bytes(b"not a sqlite file at all" * 10)
    monkeypatch.setenv("EXPANDRA_DB", str(bad))
    assert cli.decide_lang([]) == "ko"


@pytest.mark.parametrize(("lang", "word"), [("ko", "수집"), ("en", "Collect")])
def test_help_in_selected_language(lang, word):
    result = runner.invoke(build(lang), ["--lang", lang, "--help"])
    assert result.exit_code == 0
    assert word in result.output
    for command in ("init", "sync", "trends", "show", "watch"):
        assert command in result.output


def test_command_entry_points():
    app = build("ko")
    for args in (
        ["sync"],
        ["init"],
        ["trends", "--limit", "3"],
        ["show", "1"],
        ["watch"],
    ):
        # 조회 명령은 프로필과 수집 순서에 의존하지 않고 옵션 해석만 확인한다.
        if args[0] in {"trends", "show"}:
            args = [*args, "--help"]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output


def test_watch_rejects_bad_interval():
    result = runner.invoke(build("en"), ["watch", "--interval", "5s"])
    assert result.exit_code == 2
    ok = runner.invoke(build("en"), ["watch", "--interval", "30m"])
    assert ok.exit_code == 0


def _run_main(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["expandra", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    captured = capsys.readouterr()
    return exc.value.code, captured.out + captured.err


def test_main_uses_lang_flag(monkeypatch, capsys):
    # main()이 명령 등록 전에 --lang을 읽어야 도움말이 영어로 나온다(§3.2, §4.6).
    code, out = _run_main(monkeypatch, capsys, "--lang", "en", "--help")
    assert code == 0
    assert "Collect" in out and "수집" not in out


def test_main_uses_stored_lang(monkeypatch, capsys):
    conn = connect()
    set_setting(conn, "lang", "en")
    conn.close()
    code, out = _run_main(monkeypatch, capsys, "--help")
    assert code == 0
    assert "Collect" in out and "수집" not in out


def test_main_without_command_shows_help_and_exits_0(monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys)
    assert code == 0
    for command in ("init", "sync", "trends", "show", "watch"):
        assert command in out


def test_bad_lang_is_usage_error_and_falls_back(monkeypatch, capsys):
    assert cli.decide_lang(["--lang", "fr"]) == "ko"
    conn = connect()
    set_setting(conn, "lang", "en")
    conn.close()
    assert cli.decide_lang(["--lang", "fr"]) == "en"
    code, _ = _run_main(monkeypatch, capsys, "--lang", "fr", "sync")
    assert code == 2


@pytest.mark.parametrize(
    "error",
    [
        SchemaVersionError("old db"),
        sqlite3.OperationalError("locked"),
        ReservedPathError("sync.lock"),
        RuntimeError("x"),
    ],
)
def test_unhandled_errors_exit_2_with_one_line(monkeypatch, capsys, error):
    # §4.6: 사용자가 고칠 수 있는 문제는 1, 그 밖의 오류는 2. 추적 정보는 보이지 않는다.
    def boom(app):
        @app.command("boom")
        def _boom() -> None:
            raise error

    monkeypatch.setattr(cli, "register_commands", boom)
    code, out = _run_main(monkeypatch, capsys, "--lang", "en", "boom")
    assert code == 2
    assert "Traceback" not in out
    assert str(error) in out


def test_user_fixable_exit_1_passes_through(monkeypatch, capsys):
    import typer

    def fixable(app):
        @app.command("fixable")
        def _fixable() -> None:
            raise typer.Exit(1)

    monkeypatch.setattr(cli, "register_commands", fixable)
    code, _ = _run_main(monkeypatch, capsys, "fixable")
    assert code == 1
