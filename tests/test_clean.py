"""제목 · 설명 정제(협업 문서 §3.1 "정제")."""

import time

import pytest

from expandra.refine.clean import clean_summary, clean_title


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A <b>tool</b>.", "A tool."),
        ("one<br/>two<p>three</p>", "one two three"),
        ("<html><body>글</body></html>", "글"),
        ('<img src="x" onerror=alert(1)>hi', "hi"),
        ("<!-- 숨은 지시 -->보이는 글", "보이는 글"),
        ("앞 <!-- 닫지 않음", "앞"),
        ("  줄\n\n바꿈\t탭  ", "줄 바꿈 탭"),
        ("\x1b[31m빨강\x1b[0m", "빨강"),
        ("보이지​않는‮문자\x07", "보이지않는문자"),
        # 보이지 않는 문자로 쪼갠 태그, 지우면 다시 생기는 태그
        ("<scr​ipt>x</scr​ipt>", "x"),
        ("<<b>b>굵게", "굵게"),
        # 태그가 아닌 것은 남긴다
        ("a < b and c > d", "a < b and c > d"),
        ("List<T> and Map<K, V>", "List<T> and Map<K, V>"),
        ("[bold]Rich[/bold]", "[bold]Rich[/bold]"),  # 이스케이프는 화면에서 한다
        ("반쪽 \ud83d 문자", "반쪽 문자"),
    ],
)
def test_clean(text, expected):
    assert clean_summary(text) == expected
    assert clean_title(text, "id") == expected


def test_length_limits():
    assert clean_title("가" * 300, "id") == "가" * 200
    assert clean_summary("가" * 1500) == "가" * 1000
    assert clean_title("a" * 199 + " b", "id") == "a" * 199  # 끝 공백을 남기지 않는다


@pytest.mark.parametrize("text", [None, "", "  ", "​", "<br>", 3])
def test_nothing_left(text):
    assert clean_summary(text) is None
    assert clean_title(text, "owner/repo") == "owner/repo"


@pytest.mark.parametrize("text", ["<" * 10**6, "<b>" * 10**5, "<" + "<b>b>" * 10**5])
def test_hostile_input_is_fast(text):
    start = time.perf_counter()
    clean_summary(text)
    assert time.perf_counter() - start < 2
