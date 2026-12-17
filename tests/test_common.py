import re
from datetime import UTC, datetime

import pytest

from expandra.common.text import for_terminal
from expandra.common.timeutil import format_utc, now_utc, parse_interval, parse_utc


def test_now_utc_format_and_fixed(monkeypatch):
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", now_utc())
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-18T09:00:00Z")
    assert now_utc() == "2026-12-18T09:00:00Z"
    monkeypatch.setenv("EXPANDRA_NOW", "2026-12-18T18:00:00+09:00")
    assert now_utc() == "2026-12-18T09:00:00Z"
    monkeypatch.setenv("EXPANDRA_NOW", "not a time")
    assert now_utc() != "not a time"


def test_parse_utc():
    assert parse_utc("2026-12-17T03:04:05Z") == datetime(
        2026, 12, 17, 3, 4, 5, tzinfo=UTC
    )
    assert parse_utc("2026-12-17T12:04:05+09:00") == datetime(
        2026, 12, 17, 3, 4, 5, tzinfo=UTC
    )
    assert parse_utc("2026-12-17T03:04:05") is None
    assert parse_utc("yesterday") is None
    assert parse_utc(None) is None
    assert parse_utc("9999-12-31T23:59:59-01:00") is None
    assert format_utc(datetime(2026, 1, 2, 3, 4, 5)) == "2026-01-02T03:04:05Z"


@pytest.mark.parametrize(
    ("text", "minutes"),
    [("15m", 15), ("2h", 120), (" 30m ", 30), ("1h", 60)],
)
def test_parse_interval_ok(text, minutes):
    assert parse_interval(text) == minutes


@pytest.mark.parametrize(
    "text",
    ["", "0m", "-5m", "5", "m", "1.5h", "5 m", "10s", "1d", "30M", "2H", None],
)
def test_parse_interval_bad(text):
    assert parse_interval(text) is None


def test_for_terminal_strips_hidden_and_escapes_markup():
    raw = "a\x1b[31mred\x1b[0m\u200b\u202eb\x07\r\n\t[bold]x[/bold]\x1b]8;;http://e\x07link"
    out = for_terminal(raw)
    assert "\x1b" not in out and "\u200b" not in out and "\u202e" not in out
    assert "\x07" not in out and "\r" not in out
    assert "\n" in out and "\t" in out
    assert "\\[bold]" in out
    assert out.startswith("aredb")


def test_for_terminal_non_string():
    assert for_terminal(None) == ""
    assert for_terminal(12) == "12"
