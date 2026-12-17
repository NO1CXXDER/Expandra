"""arXiv 수집기(협업 문서 §3.1, §4.2, §5.1). 실제 네트워크를 쓰지 않는다."""

import httpx
import pytest

from expandra.collect import arxiv, find_urls
from expandra.collect.http import SourceClient, SourceError

NOW = "2026-12-17T03:00:00Z"


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setenv("EXPANDRA_NOW", NOW)
    monkeypatch.delenv("EXPANDRA_OFFLINE", raising=False)


def entry(
    ident="http://arxiv.org/abs/2612.01234v2",
    title="A Study of\n  Invented Agents",
    summary="  We release code at https://github.com/Example/Agents.\n ",
    categories=("cs.AI", "cs.CL"),
    primary="cs.AI",
):
    cats = "".join(f'<category term="{c}"/>' for c in categories)
    return f"""<entry>
  <id>{ident}</id>
  <updated>2026-12-16T10:00:00Z</updated>
  <published>2026-12-10T18:59:59Z</published>
  <title>{title}</title>
  <summary>{summary}</summary>
  <author><name>Invented Author</name></author>
  <arxiv:primary_category xmlns:arxiv="http://arxiv.org/schemas/atom" term="{primary}"/>
  {cats}
</entry>"""


def feed(*entries, prolog='<?xml version="1.0" encoding="UTF-8"?>'):
    return (
        f'{prolog}<feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>query</title>{''.join(entries)}</feed>"
    )


def make_client(handler, **kwargs):
    calls: list[httpx.Request] = []
    slept: list[float] = []

    def wrapped(request):
        calls.append(request)
        return handler(request)

    client = SourceClient(
        "arxiv",
        offline=False,
        transport=httpx.MockTransport(wrapped),
        sleep=slept.append,
        clock=lambda: 1_800_000_000.0,
        monotonic=lambda: 0.0,
        **kwargs,
    )
    return client, calls, slept


def search_text(text, status=200):
    client, _, _ = make_client(lambda r: httpx.Response(status, text=text))
    return arxiv.search(client, None)


# --- 요청 ---


def test_query_follows_the_spec():
    client, calls, _ = make_client(lambda r: httpx.Response(200, text=feed(entry())))
    result = arxiv.search(client, None)
    assert len(calls) == 1
    url = calls[0].url
    assert (url.scheme, url.host, url.path) == (
        "https",
        "export.arxiv.org",
        "/api/query",
    )
    assert dict(url.params) == {
        "search_query": "cat:cs.AI OR cat:cs.CL OR cat:cs.LG OR cat:cs.CV",
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "start": "0",
        "max_results": "100",
    }
    assert result.succeeded == 1 and result.error is None and result.next_offset == 0


def test_requests_are_three_seconds_apart():
    client, _, slept = make_client(lambda r: httpx.Response(200, text=feed(entry())))
    arxiv.search(client, None)
    arxiv.search(client, None)
    assert slept == [3.0]
    assert arxiv.open_client().min_interval >= 3.0


@pytest.mark.parametrize("last", ["2026-12-17T00:00:00Z", "2026-12-17T02:59:59Z"])
def test_not_called_again_on_the_same_utc_day(last):
    client, calls, _ = make_client(lambda r: httpx.Response(200, text=feed(entry())))
    assert arxiv.search(client, last) is None
    assert calls == []


@pytest.mark.parametrize(
    "last", [None, "", "2026-12-16T23:59:59Z", "not a time", "2026-12-18T00:00:00Z"]
)
def test_called_when_last_success_is_not_today(last):
    client, calls, _ = make_client(lambda r: httpx.Response(200, text=feed(entry())))
    assert len(arxiv.search(client, last).items) == 1
    assert len(calls) == 1


# --- 저장하는 값(§4.2) ---


def test_candidate_fields():
    (item,) = search_text(feed(entry())).items
    assert item.source == "arxiv"
    assert item.external_id == "2612.01234"
    assert item.url == "https://arxiv.org/abs/2612.01234"
    assert item.title == "A Study of\n  Invented Agents"  # 공백은 저장할 때 정리한다
    assert item.summary == "We release code at https://github.com/Example/Agents."
    assert item.tags == ["cs.AI", "cs.CL"]
    assert item.extra == {"version": "v2", "primary_category": "cs.AI"}
    assert item.published_at == "2026-12-10T18:59:59Z"
    assert item.captured_at == NOW
    assert item.metrics == {} and item.language is None and item.license is None
    assert item.links == ["https://github.com/Example/Agents"]
    assert item.version.tag == "v2"
    assert item.version.published_at == "2026-12-16T10:00:00Z"
    assert item.version.url == "https://arxiv.org/abs/2612.01234v2"


def test_old_style_number_and_missing_version():
    items = search_text(
        feed(
            entry(ident="http://arxiv.org/abs/cs/0112017v1"),
            entry(ident="https://arxiv.org/abs/2612.00001"),
        )
    ).items
    assert [(i.external_id, i.extra["version"]) for i in items] == [
        ("cs/0112017", "v1"),
        ("2612.00001", "v1"),
    ]


def test_unreadable_entries_are_skipped_and_duplicates_dropped():
    items = search_text(
        feed(
            entry(ident="http://arxiv.org/api/errors#bad_query", title="Error"),
            entry(ident="http://arxiv.org.evil.test/abs/2612.00009v1"),
            entry(title="   "),
            entry(ident="http://arxiv.org/abs/2612.00002v3"),
            entry(ident="http://arxiv.org/abs/2612.00002v1"),
        )
    ).items
    assert [(i.external_id, i.extra["version"]) for i in items] == [
        ("2612.00002", "v3")
    ]


def test_at_most_100_items():
    many = [entry(ident=f"http://arxiv.org/abs/2612.{i:05d}v1") for i in range(120)]
    items = search_text(feed(*many)).items
    assert len(items) == 100
    assert (items[0].external_id, items[-1].external_id) == ("2612.00000", "2612.00099")


def test_oversized_dates_are_not_logged(caplog):
    text = feed(entry()).replace("2026-12-10T18:59:59Z", "x" * 5000)
    (item,) = search_text(text).items
    assert item.published_at is None
    assert all(len(r.getMessage()) < 500 for r in caplog.records)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            r"Code: \url{https://github.com/a/b\_c}.",
            ["https://github.com/a/b_c"],
        ),
        (
            r"(see \href{https://huggingface.co/a/b}{model})",
            ["https://huggingface.co/a/b"],
        ),
        ("at github.com/a/b, and www.github.com/c/d)", None),
        ("(https://a.test/x) https://a.test/x;", ["https://a.test/x"]),
        ("notgithub.com/a/b me@github.com/a ftp://a.test/b http://", []),
        ("", []),
        (None, []),
    ],
)
def test_find_urls(text, expected):
    if expected is None:
        expected = ["https://github.com/a/b", "https://www.github.com/c/d"]
    assert find_urls(text) == expected


# --- 실패 ---


def test_empty_feed_is_a_failure():
    # 성공으로 적으면 그날은 다시 부르지 않아 논문을 하나도 받지 못한다.
    with pytest.raises(SourceError, match="no papers"):
        search_text(feed())


@pytest.mark.parametrize(
    "text", ["", "Rate exceeded.", "<html></html>", feed(entry())[:-20], "<feed/>"]
)
def test_broken_response_is_a_source_error(text):
    with pytest.raises(SourceError, match="invalid XML"):
        search_text(text)


@pytest.mark.parametrize(
    "doctype",
    [
        '<!DOCTYPE feed [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>',
        '<!DOCTYPE feed [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
        "<!DOCTYPE feed>",
    ],
)
def test_dtd_and_entities_are_refused(doctype):
    with pytest.raises(SourceError, match="invalid XML"):
        search_text(feed(entry(), prolog=doctype))


def test_http_error_is_a_source_error():
    with pytest.raises(SourceError, match="HTTP 400"):
        search_text("bad", status=400)


def test_rate_limit_is_reported_not_raised():
    client, calls, _ = make_client(
        lambda r: httpx.Response(429, headers={"retry-after": "600"})
    )
    result = arxiv.search(client, None)
    assert result.items == [] and result.succeeded == 0
    assert result.resume_at == "2027-01-15T08:10:00Z"
    assert len(calls) == 1


def test_offline_mode_reads_the_fixture(tmp_path, monkeypatch):
    folder = tmp_path / "api" / "day1" / "arxiv"
    folder.mkdir(parents=True)
    (folder / "recent.xml").write_text(feed(entry()), encoding="utf-8")
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv("EXPANDRA_FIXTURE_DIR", str(tmp_path))
    with arxiv.open_client() as client:
        assert len(arxiv.search(client, None).items) == 1
