"""초기 설정 및 일괄 저장(협업 문서 §3.2, §4.4, §5.1, §8.2)."""

import hashlib
import json
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from expandra import cli
from expandra.cli import setup
from expandra.i18n import set_lang
from expandra.llm import registration
from expandra.recommend import profile
from expandra.store.db import connect


def invoke(*args, answers=None, lang=None):
    argv = ["--lang", lang] if lang else []
    set_lang(cli.decide_lang(argv))
    app = cli.create_app()
    cli.register_commands(app)
    return CliRunner().invoke(app, [*argv, "init", *args], input=answers)


def snapshot():
    with closing(connect()) as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM profile")]
        assert len(rows) <= 1
        return (rows[0] if rows else {}), dict(
            conn.execute("SELECT key, value FROM settings")
        )


def test_acceptance(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-19T01:30:00Z")
    result = invoke(
        "--yes",
        "--os",
        "macos",
        "--memory",
        "16",
        "--accelerator",
        "apple",
        "--field",
        "speech-recognition",
        "--language",
        "ko",
        "--ui-lang",
        "ko",
        "--interval",
        "2h",
    )
    assert result.exit_code == 0, result.output
    assert "120분" in result.output
    row, settings = snapshot()
    assert row == dict(
        id=1,
        fields='["speech-recognition"]',
        keywords="[]",
        languages='["ko"]',
        os="macos",
        memory_gb=16,
        accelerator="apple",
        allow_remote_api=0,
        updated_at="2026-12-19T01:30:00Z",
    )
    assert settings == {"lang": "ko", "interval.default": "120"}
    with closing(connect()) as conn:
        assert "speech-recognition" in profile.search_terms(conn)["github_topics"]


def test_repeat_and_update():
    result = invoke(
        "--yes",
        "--field",
        "LLM",
        "--field",
        "rag",
        "--field",
        "llm",
        "--keyword",
        "Voice AI",
        "--keyword",
        "voice ai",
        "--keyword",
        "whisper",
        "--language",
        "KO",
        "--language",
        "en",
        "--allow-remote-api",
        "--ui-lang",
        "en",
        "--interval",
        "15m",
    )
    assert result.exit_code == 0, result.output
    assert "Settings saved" in result.output
    row, _ = snapshot()
    assert json.loads(row["fields"]) == ["llm", "rag"]
    assert json.loads(row["keywords"]) == ["voice ai", "whisper"]
    assert json.loads(row["languages"]) == ["ko", "en"]
    assert row["allow_remote_api"] == 1
    result = invoke("--yes", "--interval", "1h", "--no-allow-remote-api", lang="ko")
    assert result.exit_code == 0 and "60분" in result.output
    changed, settings = snapshot()
    assert changed["fields"] == row["fields"] and changed["allow_remote_api"] == 0
    assert settings == {"lang": "en", "interval.default": "60"}
    assert "Display language" in invoke("--help").output


@pytest.mark.parametrize(
    ("detected", "expected"),
    [("Darwin", "macos"), ("Windows", "windows"), ("Linux", "linux")],
)
def test_interactive_retry_and_detection(monkeypatch, detected, expected):
    monkeypatch.setattr(setup.platform, "system", lambda: detected)
    monkeypatch.setattr(
        setup.psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * 2**30)
    )
    result = invoke(
        answers="en\nbad\nllm, agents\nvoice ai, whisper\nKO,en\n\n\n\n\n\n0h\n2h\n\n\n"
    )
    assert result.exit_code == 0, result.output
    assert "speech-recognition" in result.output and "Choose a listed" in result.output
    assert result.output.count("Enter --interval") == 2
    row, settings = snapshot()
    assert (row["os"], row["memory_gb"], row["accelerator"]) == (expected, 16, "none")
    assert row["allow_remote_api"] == 0
    assert json.loads(row["fields"]) == ["llm", "agents"]
    assert json.loads(row["keywords"]) == ["voice ai", "whisper"]
    assert json.loads(row["languages"]) == ["ko", "en"]
    assert settings == {"lang": "en", "interval.default": "120"}


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("field", "unknown"),
        ("keyword", "user@example.org"),
        ("keyword", "/private/example"),
        ("keyword", "q" * 51),
        ("language", "korean"),
        ("memory", "0"),
        ("memory", "1.5"),
        ("os", "ios"),
        ("ui-lang", "ja"),
        ("accelerator", "gpu"),
        ("server-path", "/private/no-file"),
        ("model-path", "/private/none.gguf"),
    ],
)
def test_invalid_option_does_not_save(key, bad, caplog):
    result = invoke("--yes", "--interval", "10m", "--" + key, bad)
    assert result.exit_code == 2, result.output
    if key in {"keyword", "server-path", "model-path"}:
        assert bad not in result.output + caplog.text
    assert snapshot() == ({}, {})


@pytest.mark.parametrize("keyword", ["-", ".", "- ."])
def test_rejected_keyword_option_keeps_existing_settings(monkeypatch, keyword):
    assert invoke("--yes", "--keyword", "speech", "--interval", "2h").exit_code == 0
    before = snapshot()
    # 문장 부호 판정은 수집 쪽에서 시험한다. 옵션의 '-'도 삭제로 해석하지 않고
    # 공통 검사기에 전달하며, 거부되면 프로필과 주기를 모두 유지해야 한다.
    reject = Mock(return_value=None)
    monkeypatch.setattr(setup, "safe_query", reject)
    result = invoke("--yes", "--keyword", keyword, "--interval", "30m")
    reject.assert_called_once_with(keyword)
    assert result.exit_code == 2, result.output
    assert snapshot() == before


def test_interactive_dash_clears_only_keywords():
    result = invoke(
        "--yes",
        "--field",
        "llm",
        "--keyword",
        "speech-to-text",
        "--keyword",
        ".net",
        "--language",
        "ko",
        "--interval",
        "2h",
    )
    assert result.exit_code == 0, result.output
    before, settings = snapshot()
    assert json.loads(before["keywords"]) == ["speech-to-text", ".net"]
    # 관심 분야와 언어는 Enter로 유지하고 키워드만 비운다.
    result = invoke("--ui-lang", "ko", "--interval", "2h", answers="\n-\n" + "\n" * 7)
    assert result.exit_code == 0, result.output
    after, saved = snapshot()
    assert json.loads(after["keywords"]) == []
    assert after["fields"] == before["fields"]
    assert after["languages"] == before["languages"]
    assert saved == settings


@pytest.mark.parametrize("interval", [None, "", "0m", "12", "2H", "-1h", "1000000m"])
def test_interval_required_even_if_previously_set(interval):
    assert invoke("--yes", "--interval", "2h").exit_code == 0
    before = snapshot()
    args = [] if interval is None else ["--interval", interval]
    result = invoke("--yes", "--field", "rag", *args)
    assert result.exit_code == (1 if interval is None else 2), result.output
    assert "--interval" in result.output and snapshot() == before


def test_cancel_before_save():
    assert invoke("--yes", "--interval", "2h").exit_code == 0
    before = snapshot()
    assert invoke(answers="en\nllm\n").exit_code == 1
    assert snapshot() == before


def test_second_setting_failure_stops_and_rolls_back(monkeypatch):
    assert invoke("--yes", "--interval", "2h", "--field", "llm").exit_code == 0
    before = snapshot()
    with closing(connect()) as conn:
        conn.execute("""CREATE TRIGGER fail_interval BEFORE UPDATE ON settings
                        WHEN NEW.key='interval.default' BEGIN SELECT RAISE(ABORT, 'fail'); END""")
    calls = []
    write = profile.set_setting

    def observe(conn, key, value):
        assert conn.in_transaction
        calls.append(key)
        return write(conn, key, value)

    monkeypatch.setattr(profile, "set_setting", observe)
    result = invoke(
        "--yes",
        "--interval",
        "1m",
        "--field",
        "rag",
        "--ui-lang",
        "en",
        "--server-path",
        "-",
    )
    assert result.exit_code == 2 and "Could not save" in result.output
    assert calls == ["lang", "interval.default"]
    assert snapshot() == before


def test_model_registration_and_recheck(tmp_path, monkeypatch):
    server = tmp_path / "llama-server.exe"
    server.touch(mode=0o755)
    model = tmp_path / "tiny.gguf"
    model.write_bytes(b"GGUF")
    digest = hashlib.sha256(b"GGUF").hexdigest()
    monkeypatch.setattr(
        registration,
        "_models",
        lambda: [{"file": model.name, "size": 4, "sha256": digest}],
    )
    args = ["--yes", "--server-path", str(server), "--model-path", str(model)]
    result = invoke(*args, "--interval", "2h")
    assert result.exit_code == 0, result.output
    before = snapshot()
    settings = before[1]
    assert settings["llama.server_path"] == str(server.resolve())
    assert settings["model.path"] == str(model.resolve())
    assert json.loads(settings["model.checked"]) == {
        "size": 4,
        "mtime": model.stat().st_mtime,
        "sha256": digest,
    }
    for bad in (b"abcd", b"GGU"):
        model.write_bytes(bad)
        result = invoke(*args, "--interval", "15m")
        assert result.exit_code == 2 and "SHA-256" in result.output
        assert snapshot() == before
    assert invoke("--yes", "--interval", "15m", "--model-path", "-").exit_code == 0
    settings = snapshot()[1]
    assert settings["model.path"] == settings["model.checked"] == ""
    assert settings["llama.server_path"] == str(server.resolve())
