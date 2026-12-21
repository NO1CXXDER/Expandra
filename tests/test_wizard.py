"""대화형 초기 설정. 지정 옵션과 줄 단위 입력은 tests/test_init.py에서 함께 검증한다."""

import hashlib
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import choices, setup, wizard
from expandra.i18n import get_lang, set_lang, t
from expandra.llm import registration
from expandra.store.db import connect

UP, DOWN, OK = "\x1b[A", "\x1b[B", "\r"


@pytest.fixture(autouse=True)
def machine(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(wizard.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(wizard.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(setup, "_detected_memory", lambda: "16")


def run(monkeypatch, keys, answers="", args=("init",), code=0):
    monkeypatch.setattr(setup, "_interactive", lambda: True)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setenv("LINES", "24")
    read = Mock(side_effect=list(keys))
    monkeypatch.setattr(typer, "getchar", read)
    set_lang(cli.decide_lang(list(args)))
    app = cli.create_app()
    cli.register_commands(app)
    result = CliRunner().invoke(app, args, input=answers)
    assert result.exit_code == code, (result.exception, result.output[-620:])
    assert read.call_count == len(keys)
    return result.output


def snapshot():
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM profile").fetchone()
        assert not conn.execute("SELECT * FROM sync_run").fetchall()
        return dict(row) if row else {}, dict(
            conn.execute("SELECT key,value FROM settings")
        )


def test_multi_order_english_windows_arrows_and_edit(monkeypatch):
    output = run(
        monkeypatch,
        [
            "\xe0",
            "P",
            OK,
            DOWN + " " + UP + "   " + OK,
            OK,
            " " + DOWN + " " + OK,
            OK,
            DOWN * 2 + OK,
            OK,
            DOWN * 2 + OK,
            DOWN * 2 + " " + OK,
            OK,
        ],
    )
    row, settings = snapshot()
    assert "Fields of interest" in output and "2 selected" in output
    assert "Review settings" in output and "Apple Silicon" in output
    assert json.loads(row["fields"]) == ["agents", "llm", "rag"]
    assert json.loads(row["languages"]) == ["ko", "en"]
    assert (
        row["os"],
        row["memory_gb"],
        row["accelerator"],
        row["allow_remote_api"],
    ) == ("macos", 16, "apple", 0)
    assert settings == {"lang": "en", "interval.default": "60"}


def test_keyword_validation_other_languages_and_custom_interval(monkeypatch):
    run(
        monkeypatch,
        [OK, " " + OK, DOWN + OK, UP + " ", OK, OK, UP + OK, OK, OK],
        "wrong@example.org\nVoice AI,voice ai,rag\nabcd\nfr,zh,pt,pt\n0h\n45m\n",
    )
    row, settings = snapshot()
    assert json.loads(row["keywords"]) == ["voice ai", "rag"]
    assert json.loads(row["languages"]) == ["fr", "zh", "pt"]
    assert settings["interval.default"] == "45"
    # Reopening never reorders fields or turns a custom interval into a preset.
    output = run(monkeypatch, [OK] * 8)
    assert "45m" in output and "◉ pt" in output
    fresh, saved = snapshot()
    assert fresh["languages"] == row["languages"] and saved == settings
    run(monkeypatch, [OK, " " + OK, UP + OK, OK, OK, OK, OK, OK])
    row, _ = snapshot()
    assert row["fields"] == row["keywords"] == "[]"


@pytest.mark.parametrize(("index", "minutes"), [(0, 15), (1, 30), (2, 60), (3, 120)])
def test_interval_is_confirmed_and_can_be_changed_at_review(
    monkeypatch, index, minutes
):
    run(monkeypatch, [OK] * 7 + [DOWN * 6 + OK, DOWN * index + OK, OK])
    assert snapshot()[1]["interval.default"] == str(minutes)


def test_fix_hardware_and_enable_remote(monkeypatch):
    run(
        monkeypatch,
        [OK] * 4
        + [
            DOWN + OK,
            DOWN + OK,
            DOWN * 2 + OK,
            DOWN * 3 + OK,
            DOWN + OK,
            UP + OK,
            OK,
            OK,
            OK,
            OK,
        ],
        "0\n32\n",
    )
    row, _ = snapshot()
    assert (
        row["os"],
        row["memory_gb"],
        row["accelerator"],
        row["allow_remote_api"],
    ) == ("windows", 32, "nvidia", 1)


def test_fallback_hardware(monkeypatch):
    monkeypatch.setattr(wizard.platform, "system", lambda: "Unknown")
    monkeypatch.setattr(setup, "_detected_memory", lambda: "")
    run(monkeypatch, [OK] * 4 + [UP + OK, OK, OK, OK, OK], "8\n")
    row, _ = snapshot()
    assert (row["os"], row["memory_gb"], row["accelerator"]) == ("linux", 8, "none")


@pytest.mark.parametrize("count", [0, 1])
def test_windows_gpu_is_a_hint(monkeypatch, count):
    key = closing(Mock())
    monkeypatch.setitem(
        sys.modules,
        "winreg",
        SimpleNamespace(
            OpenKey=lambda *args: key,
            HKEY_LOCAL_MACHINE=0,
            QueryValueEx=lambda *args: (count, None),
        ),
    )
    assert wizard._accelerator("windows") == ("nvidia" if count else "none")


@pytest.mark.parametrize(
    "cancel", ["q", "ㅂ", UP + OK, "\x03", KeyboardInterrupt, EOFError]
)
def test_review_cancel_preserves_every_setting_and_language(monkeypatch, cancel):
    run(monkeypatch, [], args=("init", "--yes", "--interval", "2h", "--field", "rag"))
    before = snapshot()
    run(
        monkeypatch,
        [DOWN + OK, " " + OK, OK, OK, OK, UP + OK, OK, cancel],
        code=130 if cancel is KeyboardInterrupt else 1,
    )
    assert snapshot() == before and get_lang() == "ko"


def test_options_keep_line_prompts_even_in_a_terminal(monkeypatch):
    output = run(
        monkeypatch,
        [],
        "\n" * 9,
        args=("init", "--interval", "2h", "--field", "agents"),
    )
    assert "화면 언어 (ko/en)" in output and "설정 확인" not in output
    assert json.loads(snapshot()[0]["fields"]) == ["agents"]


def test_save_failure_rolls_back_profile_and_language(monkeypatch):
    with closing(connect()) as conn:
        conn.execute("""CREATE TRIGGER fail_lang BEFORE INSERT ON settings
        WHEN NEW.key='interval.default' BEGIN SELECT RAISE(ABORT,'failed'); END""")
    output = run(monkeypatch, [DOWN + OK] + [OK] * 7, code=2)
    assert "Could not save" in output
    assert snapshot() == ({}, {}) and get_lang() == "ko"


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_narrow_screen_keeps_active_field_and_controls(lang):
    set_lang(lang)
    console = Console(width=32, height=7, color_system=None)
    options = {str(n): "item " + str(n) for n in range(14)}
    with console.capture() as capture:
        console.print(
            choices._panel(t("ui.pick.fields"), options, 13, ["13"], "hint", 32, 7)
        )
    lines = capture.get().splitlines()
    assert len(lines) <= 7 and any("❯ ◉ item 13" in line for line in lines)
    assert "Space" in lines[-1] and "Enter" in lines[-1]


@pytest.fixture
def installed(tmp_path, monkeypatch):
    spec = json.loads(
        registration.files("expandra")
        .joinpath("data/models.json")
        .read_text(encoding="utf-8")
    )
    root = tmp_path / ".expandra"

    name = "llama-server.exe" if os.name == "nt" else "llama-server"
    server = root / "runtime" / ("llama-" + spec["llama_server"]["build"]) / name
    model = root / "models" / spec["models"][0]["file"]
    for target in (server, model):
        target.parent.mkdir(parents=True)
    server.touch(mode=0o755)
    model.write_bytes(b"GGUF")
    monkeypatch.setattr(
        registration,
        "_models",
        lambda: [
            dict(file=model.name, size=4, sha256=hashlib.sha256(b"GGUF").hexdigest())
        ],
    )
    return server, model


def test_model_requires_opt_in_and_verification(monkeypatch, installed):
    server, model = installed
    verify = Mock(wraps=registration.model_settings)
    monkeypatch.setattr(wizard, "model_settings", verify)
    output = run(monkeypatch, [OK] * 8)
    assert "Qwen3" in output and not verify.called
    assert "model.path" not in snapshot()[1]
    output = run(monkeypatch, [OK] * 6 + [DOWN + OK, OK])
    assert str(server) not in output and verify.call_count == 1
    saved = snapshot()[1]
    assert saved["llama.server_path"] == str(server.resolve())
    assert saved["model.path"] == str(model.resolve())
    assert json.loads(saved["model.checked"])["size"] == 4
    run(monkeypatch, [OK] * 8)
    assert verify.call_count == 1 and snapshot()[1] == saved
    run(monkeypatch, [OK] * 6 + [UP + OK, OK])
    for key in ("llama.server_path", "model.path", "model.checked"):
        assert snapshot()[1][key] == ""


def test_bad_model_returns_to_picker_without_partial_registration(
    monkeypatch, installed
):
    server, model = installed
    model.write_bytes(b"oops")
    output = run(monkeypatch, [OK] * 6 + [DOWN + OK, OK, OK])
    assert "검증에 실패" in output and str(server) not in output
    assert snapshot()[1] == {"lang": "ko", "interval.default": "15"}


def test_manual_model_paths_do_not_leak_into_review(monkeypatch, installed):
    server, model = installed
    monkeypatch.setattr(wizard, "local_pair", lambda: None)
    output = run(monkeypatch, [OK] * 6 + [DOWN + OK, OK], f"{server}\n{model}\n")
    assert str(model) not in output.split("설정 확인")[-1]
    assert snapshot()[1]["model.path"] == str(model.resolve())


def test_discovery_does_not_search_the_current_directory(
    monkeypatch, installed, tmp_path
):
    server, model = installed
    monkeypatch.chdir(tmp_path)
    server.rename(tmp_path / server.name)
    model.rename(tmp_path / model.name)
    assert registration.local_pair() is None


def test_reopen_keeps_field_priority_and_known_choices(monkeypatch):
    run(
        monkeypatch,
        [],
        args=("init", "--yes", "--field", "rag", "--field", "llm", "--interval", "3h"),
    )
    with closing(connect()) as conn, conn:
        conn.execute(
            "UPDATE profile SET fields=?", (json.dumps(["rag", "obsolete", "llm"]),)
        )
    output = run(monkeypatch, [OK] * 8)
    row, settings = snapshot()
    assert json.loads(row["fields"]) == ["rag", "llm"]
    assert "2개 선택" in output and settings["interval.default"] == "180"


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows links can require elevated privileges"
)
def test_discovery_ignores_link_outside_installation(installed, tmp_path):
    server, _model = installed
    outside = server.rename(tmp_path / server.name)
    server.symlink_to(outside)
    assert registration.local_pair() is None
