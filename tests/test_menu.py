"""협업 문서 §4.6. 메뉴와 기존 명령이 같은 설정과 오프라인 DB를 쓴다."""

import sys
from contextlib import closing
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import collect_cmds, menu, wizard
from expandra.i18n import get_lang, set_lang, t
from expandra.store.db import connect, db_path

UP, DOWN = "\x1b[A", "\x1b[B"
# 화면 언어, 음성 인식, 키워드 건너뛰기, 한국어, 환경 확인, 2시간, 모델 생략, 저장
PROFILE = ["\r", DOWN * 5 + " \r", "\r", " \r", "\r", DOWN * 3 + "\r", "\r", "\r"]


def run(monkeypatch, keys, answers="", *, args=(), stdin=True, stdout=True):
    set_lang(cli.decide_lang(list(args)))
    app = cli.create_app()
    cli.register_commands(app)
    monkeypatch.setattr(
        cli,
        "sys",
        SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: stdin),
            stdout=SimpleNamespace(isatty=lambda: stdout),
        ),
    )
    monkeypatch.setattr(wizard, "local_pair", lambda: None)
    read = Mock(side_effect=keys)
    monkeypatch.setattr(typer, "getchar", read)
    monkeypatch.setenv("EXPANDRA_FAKE_LLM", "1")
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    result = CliRunner().invoke(app, list(args), input=answers)
    assert read.call_count == len(keys), result.output
    return result


@pytest.mark.parametrize(
    ("stdin", "stdout"), [(False, True), (True, False), (False, False)]
)
def test_redirected_help(monkeypatch, stdin, stdout):
    result = run(monkeypatch, [], stdin=stdin, stdout=stdout)
    assert result.exit_code == 0 and "--help" in result.output
    assert "Enter" not in result.output and not db_path().exists()


@pytest.mark.parametrize("target", ["stdin", "stdout", "both"])
@pytest.mark.parametrize("state", ["missing", "closed"])
def test_main_without_console(monkeypatch, capsys, target, state):
    # CliRunner는 표준 스트림을 교체하므로 실제 진입점에서 확인한다.
    stdin, stdout = StringIO(), StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", ["expandra"])
        if target == "stdout":
            patch.setattr(stdin, "isatty", lambda: True)
        for name, stream in (("stdin", stdin), ("stdout", stdout)):
            if target in (name, "both"):
                if state == "closed":
                    stream.close()
                else:
                    stream = None
            patch.setattr(sys, name, stream)
        with pytest.raises(SystemExit) as exc:
            cli.main()
    assert exc.value.code == 0
    assert not capsys.readouterr().err and not db_path().exists()
    if target == "stdin":
        assert "--help" in stdout.getvalue()


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_terminal_probe_error_falls_back_to_help(monkeypatch, capsys, error):
    monkeypatch.setattr(sys, "argv", ["expandra"])
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(side_effect=error)))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    captured = capsys.readouterr()
    assert exc.value.code == 0 and "--help" in captured.out
    assert not captured.err and not db_path().exists()


def test_direct_commands_and_help_never_read_menu_keys(monkeypatch):
    assert "--lang" in run(monkeypatch, [], args=["--help"]).output
    result = run(monkeypatch, [], args=["trends"])
    assert result.exit_code == 1 and "expandra init" in result.output


@pytest.mark.parametrize(
    "quit_key", ["q", "Q", "ㅂ", "\x03", KeyboardInterrupt, EOFError, ""]
)
def test_open_and_quit_without_writes(monkeypatch, quit_key):
    result = run(monkeypatch, [quit_key], args=["--lang", "en"])
    assert result.exit_code == 0
    assert "Preferences" in result.output and "Quit" in result.output
    assert not db_path().exists()


@pytest.mark.parametrize(
    "keys",
    [
        [DOWN + "\r"],
        ["\x1b", "O", "B", "\n"],
        ["\xe0P", "\r"],
        ["\x00", "P", "\r"],
        [UP, DOWN, DOWN, "\r"],
        ["\x1b", "q"],
    ],
)
def test_quit_row_and_key_boundaries(monkeypatch, keys):
    result = run(monkeypatch, keys)
    assert result.exit_code == 0 and not db_path().exists()


def test_first_session_then_open_details_by_actual_id(monkeypatch):
    # 설정 저장 → 수집 → 추천 → 빈 ID로 복귀. 각 명령이 셸로 빠져나가면 실패한다.
    result = run(monkeypatch, ["\r", *PROFILE, "\r", "\r", "q"], "\n\n\n")
    assert result.exit_code == 0, result.output
    assert "설정을 저장했습니다" in result.output
    assert "추천 기술" in result.output and "ko-asr" in result.output
    with closing(connect()) as conn:
        key = conn.execute("SELECT id FROM tech WHERE name='ko-asr'").fetchone()[0]
    # 추천에서 곧바로 상세 보기, 메뉴에서 상세 보기, 잘못된 ID와 빈 입력.
    result = run(
        monkeypatch,
        ["\r", DOWN, "\r", "\r", "q"],
        f"{key}\n\n--help\n0\n{2**63}\n{key}\n\n\n",
    )
    assert result.exit_code == 0, result.output
    assert result.output.count("실행 조건과 근거") == 2
    assert result.output.count("정수로 입력") == 3


def test_watch_uses_saved_interval_and_returns(monkeypatch):
    watch = Mock()
    monkeypatch.setattr(collect_cmds, "watch_loop", watch)
    result = run(monkeypatch, ["\r", *PROFILE, "\xe0P", "\r", "q"], "\n\n")
    assert result.exit_code == 0
    watch.assert_called_once()
    assert watch.call_args.args[1] == 120


def test_sync_interrupt_returns_to_menu_but_direct_command_returns_130(monkeypatch):
    monkeypatch.setattr(collect_cmds, "run_sync", Mock(side_effect=KeyboardInterrupt))
    result = run(monkeypatch, [UP, UP, "\r", "q"])
    assert result.exit_code == 0 and "수집을 멈췄습니다" in result.output
    assert run(monkeypatch, [], args=["sync"]).exit_code == 130


def test_failed_sync_returns_to_menu_but_direct_command_returns_2(
    monkeypatch, tmp_path
):
    # 빈 저장본 폴더에서 네 출처가 모두 실패한다.
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    result = run(monkeypatch, [UP, UP, "\r", "q"])
    assert result.exit_code == 0 and "수집하지 못했습니다" in result.output
    assert run(monkeypatch, [], args=["sync"]).exit_code == 2


def test_cancel_init_restores_language(monkeypatch):
    result = run(monkeypatch, ["\r", DOWN, "\r", "q", "q"])
    assert result.exit_code == 0 and get_lang() == "ko"
    assert result.output.count("사용자 설정") >= 2


def test_language_override_lasts_for_session_only(monkeypatch):
    result = run(monkeypatch, ["\r", *PROFILE, "q"], "\n", args=["--lang", "en"])
    assert result.exit_code == 0 and "Saved technologies" in result.output
    assert get_lang() == "en" and cli.decide_lang([]) == "ko"


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_small_terminal_keeps_selection_and_controls_visible(lang):
    set_lang(lang)
    console = Console(width=32, height=7, color_system=None)
    for name in menu._ACTIONS:
        with console.capture() as capture:
            console.print(menu._panel(name, True, 0, *console.size))
        visible = "\n".join(capture.get().splitlines()[: console.height])
        assert "❯ " + t("ui.menu." + name) in visible
        assert "Enter" in visible
