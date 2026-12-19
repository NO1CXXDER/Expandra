"""공통 도움말과 사용법 오류가 고른 언어로 나온다(협업 문서 §3.2, §4.6).

`init` · `trends` · `show`의 도움말은 `test_cli_ux.py`(B)가 본다. 여기서는 맨 위 도움말, `sync` ·
`watch`의 도움말, 잘못 친 명령과 옵션, 검색어 검사의 경고를 본다.
"""

import logging
import sys

import pytest
import typer
from rich.cells import cell_len
from typer.testing import CliRunner

from expandra import cli
from expandra.cli.usage import LocalizedGroup, usage_message
from expandra.collect.http import safe_query
from expandra.i18n import set_lang, t

# Typer와 Click이 영어로만 내는 말. 한국어 화면에 나오면 안 된다.
ENGLISH = (
    "Usage",
    "Options",
    "Commands",
    "Arguments",
    "Show this message",
    "Try ",
    "Error",
    "No such",
    "Missing",
    "Got unexpected",
    "requires an argument",
    "Aborted",
    "Did you mean",
)
COMMANDS = ("sync", "watch", "init", "trends", "show")


def invoke(lang, *args, code=0, input=None):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, ["--lang", lang, *args], input=input)
    assert result.exit_code == code, result.output
    return result.output


def no_english(text):
    return [word for word in ENGLISH if word in text]


# --- 도움말 ---


@pytest.mark.parametrize("width", [40, 80, 120])
@pytest.mark.parametrize("lang", ["ko", "en"])
def test_root_help(lang, width, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    text = invoke(lang, "--help")
    assert ("사용법" if lang == "ko" else "Usage") in text
    assert ("명령" if lang == "ko" else "Commands") in text
    for name in (*COMMANDS, "--lang", "--help"):
        assert name in text
    assert "…" not in text
    assert max(map(cell_len, text.splitlines())) <= width
    if lang == "ko":
        assert no_english(text) == []
        assert "수집" in text and "도움말" in text
    else:
        assert "Collect" in text and "수집" not in text


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_root_help_lists_each_command_with_its_description(lang):
    text = invoke(lang, "--help")
    lines = text.splitlines()
    for name in COMMANDS:
        row = next(i for i, line in enumerate(lines) if line.split()[:1] == [name])
        assert lines[row].split()[1:], name  # 이름 옆에 설명이 있다


def test_no_command_shows_the_same_help():
    assert invoke("ko") == invoke("ko", "--help")


@pytest.mark.parametrize("width", [40, 80, 120])
@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize("command", ["sync", "watch"])
def test_collect_command_help(command, lang, width, monkeypatch):
    monkeypatch.setenv("COLUMNS", str(width))
    text = invoke(lang, command, "--help")
    assert ("사용법" if lang == "ko" else "Usage") in text
    assert "--help" in text and "…" not in text
    assert ("--interval" in text) == (command == "watch")
    assert max(map(cell_len, text.splitlines())) <= width
    if lang == "ko":
        assert no_english(text) == []


# --- 사용법 오류 ---

WRONG = [
    (["trend"], "명령", "command", "trend"),
    (["show", "--foo"], "옵션", "option", "--foo"),
    (["sync", "--foo"], "옵션", "option", "--foo"),
    (["watch", "--interval"], "값", "value", "--interval"),
    (["sync", "extra"], "인자", "argument", "extra"),
    (["trends", "extra"], "인자", "argument", "extra"),
]


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize(("args", "ko", "en", "what"), WRONG)
def test_usage_errors(lang, args, ko, en, what):
    text = invoke(lang, *args, code=2)
    assert what.casefold() in text.casefold()
    assert (ko if lang == "ko" else en) in text
    assert "--help" in text  # 어디서 도움말을 보는지 알린다
    assert "Traceback" not in text
    if lang == "ko":
        assert no_english(text) == []
    else:
        assert not any("가" <= ch <= "힣" for ch in text)


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_unknown_root_option(lang):
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, ["--foo"])
    assert result.exit_code == 2
    assert "--foo" in result.output
    if lang == "ko":
        assert no_english(result.output) == []


def test_help_hint_names_the_command_that_failed():
    assert "show --help" in invoke("ko", "show", "--foo", code=2)
    assert "sync --help" in invoke("en", "sync", "--foo", code=2)
    assert "watch --help" in invoke("ko", "watch", "--interval", code=2)
    assert "root --help" in invoke("ko", "trend", code=2)


def small_app():
    """필수 인자와 필수 옵션이 있는 명령. 우리 명령에는 없는 경우를 본다."""
    app = typer.Typer(cls=LocalizedGroup)

    @app.command("need")
    def need(name: str, level: int = typer.Option(...)) -> None:
        pass

    @app.command("flag")
    def flag(on: bool = typer.Option(False, "--on")) -> None:
        pass

    return app


@pytest.mark.parametrize(
    ("lang", "args", "expected"),
    [
        ("ko", ["need", "--level", "1"], "필요한 인자가 없습니다: name"),
        ("en", ["need", "--level", "1"], "Missing argument: name"),
        ("ko", ["need", "x"], "필요한 옵션이 없습니다: --level"),
        ("en", ["need", "x"], "Missing option: --level"),
        ("ko", ["flag", "--on=1"], "--on 옵션에는 값을 줄 수 없습니다."),
        ("en", ["flag", "--on=1"], "Option --on does not take a value."),
        ("ko", ["need", "x", "--level", "many"], "--level: "),
        ("en", ["need", "x", "--level", "many"], "--level: "),
    ],
)
def test_other_usage_errors(lang, args, expected):
    set_lang(lang)
    result = CliRunner().invoke(small_app(), args)
    assert result.exit_code == 2, result.output
    assert expected in result.output
    assert f"{args[0]} --help" in result.output
    if lang == "ko":
        assert not any(word in result.output for word in ("Usage", "Try ", "Error"))


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_mistyped_command_gets_a_suggestion(lang):
    text = invoke(lang, "trend", code=2)
    assert "trends" in text
    other = invoke(lang, "zzzz", code=2)
    assert "zzzz" in other and "비슷한" not in other and "Did you mean" not in other


def run_app(lang, args):
    """`--lang`을 따로 붙이지 않고 준 인자 그대로 실행한다."""
    set_lang(lang)
    app = cli.create_app()
    cli.register_commands(app)
    return CliRunner().invoke(app, args)


@pytest.mark.parametrize(
    ("lang", "start", "units", "example"),
    [
        (
            "ko",
            "--interval: 탐색 주기 형식이 잘못되었습니다: 5s.",
            "m(분) 또는 h(시간)",
            "예: 15m, 2h",
        ),
        (
            "en",
            "--interval: Invalid scan interval: 5s.",
            "m (minutes) or h (hours)",
            "e.g. 15m, 2h",
        ),
    ],
)
def test_rejected_interval_shows_the_whole_guidance(lang, start, units, example):
    first, hint = invoke(lang, "watch", "--interval", "5s", code=2).splitlines()
    assert first == "--interval: " + t("collect.watch.bad_interval", value="5s")
    assert first.startswith(start) and units in first and first.endswith(example)
    assert "watch --help" in hint


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_only_the_typed_value_is_shortened_in_our_own_messages(lang):
    first = invoke(lang, "watch", "--interval", "9" * 10_000 + "s", code=2)
    first = first.splitlines()[0]
    assert "9" * 80 + "…" in first and "9" * 81 not in first
    assert first.endswith("15m, 2h")
    first = invoke(lang, "watch", "--interval", "5\x1b[31ms\x07\n7", code=2)
    assert "\x1b" not in first and "\x07" not in first
    assert first.splitlines()[0].endswith("15m, 2h") and len(first.splitlines()) == 2


@pytest.mark.parametrize(
    ("lang", "start"),
    [
        ("ko", "--lang: 화면 언어는 ko 또는 en입니다: "),
        ("en", "--lang: Display language must be ko or en: "),
    ],
)
def test_rejected_language_keeps_its_message(lang, start):
    result = run_app(lang, ["--lang", "xx", "sync"])
    assert result.exit_code == 2
    assert result.output.splitlines()[0] == start + "xx"
    result = run_app(lang, ["--lang", "x" * 10_000, "sync"])
    assert result.exit_code == 2
    assert result.output.splitlines()[0] == start + "x" * 80 + "…"
    result = run_app(lang, ["--lang", "x\x1b[31mx\x07", "sync"])
    assert result.exit_code == 2
    assert result.output.splitlines()[0] == start + "xx"


def test_typed_control_characters_are_not_echoed():
    text = invoke("ko", "tre\x1b[31mnd\x07", code=2)
    assert "\x1b" not in text and "\x07" not in text
    text = invoke("ko", "sync", "--fo\x1b]8;;http://x\x07o", code=2)
    assert "\x1b" not in text and "\x07" not in text


def test_long_input_is_shortened():
    text = invoke("ko", "x" * 10_000, code=2)
    assert "x" * 80 + "…" in text and "x" * 81 not in text
    text = invoke("ko", "sync", "--" + "y" * 10_000, code=2)
    assert "y" * 81 not in text
    # Click이 만든 문장은 친 값이 어디에 들었는지 알 수 없다. 문장째로 줄인다.
    text = usage_message(typer.BadParameter("'" + "z" * 10_000 + "' is not valid."))
    assert text == "'" + "z" * 79 + "…"


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_empty_command_name(lang):
    text = invoke(lang, "", code=2)
    assert ("없는 명령" if lang == "ko" else "No such command") in text
    if lang == "ko":
        assert no_english(text) == []


@pytest.mark.parametrize("lang", ["ko", "en"])
@pytest.mark.parametrize(("args", "name"), [(["-"], "-"), (["--", "--"], "--")])
def test_command_names_made_of_hyphens(lang, args, name):
    result = run_app(lang, args)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        t("collect.cli.no_command", name=name),
        t("collect.cli.help_hint", command="root --help"),
    ]
    assert "No such command '" not in result.stderr
    if lang == "ko":
        assert no_english(result.stderr) == []


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_options_and_the_separator_still_work(lang):
    # `--` 뒤의 명령은 그대로 실행되고, 옵션처럼 생긴 이름은 없는 옵션으로 알린다.
    assert run_app(lang, ["--", "sync", "--help"]).exit_code == 0
    assert run_app(lang, ["--lang", lang, "--", "watch", "--help"]).exit_code == 0
    result = run_app(lang, ["--", "--foo"])
    assert result.exit_code == 2
    assert result.stderr.splitlines()[0] == t("collect.cli.no_option", name="--foo")
    result = run_app(lang, ["--", "-x"])
    assert result.exit_code == 2
    assert result.stderr.splitlines()[0] == t("collect.cli.no_option", name="-x")


def test_usage_errors_go_to_stderr():
    set_lang("ko")
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, ["trend"])
    assert result.exit_code == 2
    assert result.stdout == "" and "trend" in result.stderr


# --- 중단 ---


@pytest.mark.parametrize(("lang", "word"), [("ko", "중단"), ("en", "Stopped")])
def test_end_of_input_at_a_prompt(lang, word):
    text = invoke(lang, "init", code=1, input="")
    assert word in text
    if lang == "ko":
        assert "Aborted" not in text


# --- main() ---


def run_main(monkeypatch, capsys, *args):
    monkeypatch.setattr(sys, "argv", ["expandra", *args])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    captured = capsys.readouterr()
    return exc.value.code, captured.out, captured.err


def test_main_reports_a_wrong_command_in_korean(monkeypatch, capsys):
    code, out, err = run_main(monkeypatch, capsys, "--lang", "ko", "trend")
    assert code == 2 and out == ""
    assert "trend" in err and "expandra --help" in err
    assert no_english(err) == []


def test_main_exit_codes_are_unchanged(monkeypatch, capsys):
    assert run_main(monkeypatch, capsys, "--help")[0] == 0
    assert run_main(monkeypatch, capsys)[0] == 0
    assert run_main(monkeypatch, capsys, "sync", "--help")[0] == 0
    assert run_main(monkeypatch, capsys, "show", "999999")[0] == 1


# --- 검색어 검사의 경고 ---


@pytest.mark.parametrize(
    ("lang", "word", "other"),
    [("ko", "검색어", "search term"), ("en", "search term", "검색어")],
)
def test_rejected_query_warning_follows_the_language(lang, word, other, caplog):
    set_lang(lang)
    with caplog.at_level(logging.WARNING):
        assert safe_query(".") is None
        assert safe_query("secret/path") is None
    assert word in caplog.text and other not in caplog.text
    assert "secret" not in caplog.text  # 검색어 자체는 남기지 않는다(§5.1)


@pytest.mark.parametrize(
    ("lang", "word", "other"),
    [("ko", "사용자 정보", "personal"), ("en", "personal", "사용자 정보")],
)
def test_personal_query_warning_follows_the_language(
    lang, word, other, caplog, monkeypatch
):
    monkeypatch.setattr("expandra.collect.http._personal_strings", lambda: {"jdoe"})
    set_lang(lang)
    with caplog.at_level(logging.WARNING):
        assert safe_query("jdoe llm") is None
    assert word in caplog.text and other not in caplog.text
    assert "jdoe" not in caplog.text


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_init_shows_no_text_in_the_other_language(lang, caplog):
    args = ["init", "--yes", "--interval", "1h", "--keyword", "."]
    with caplog.at_level(logging.WARNING):
        text = invoke(lang, *args, code=2) + caplog.text
    if lang == "en":
        assert not any("가" <= ch <= "힣" for ch in text)
    else:
        assert "search term" not in text
