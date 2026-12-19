"""항목 저장, 공식 링크, 기술 합치기, 버전(협업 문서 §3.1, §4.1, §4.2)."""

import json
import sqlite3
import time

import pytest

from expandra.collect import Candidate, Detail, Document, Release
from expandra.refine.merge import (
    current_tech_id,
    declared_links,
    extract_links,
    merge_techs,
    normalize_url,
    official_url,
)
from expandra.refine.merge import save_items as save_items_open
from expandra.store.db import connect, db_path

T1 = "2026-12-17T00:00:00Z"
T2 = "2026-12-18T00:00:00Z"
GH = "https://github.com/lab/ko-asr"
HF = "https://huggingface.co/lab/ko-asr-model"
AX = "https://arxiv.org/abs/2612.00001"


def save_items(conn, *args):
    """`sync`처럼 저장하고 커밋한다."""
    with conn:
        return save_items_open(conn, *args)


@pytest.fixture
def conn():
    connection = connect()
    yield connection
    connection.close()


def github(name="lab/ko-asr", at=T1, **over):
    values = {
        "source": "github",
        "external_id": name,
        "url": f"https://github.com/{name}",
        "title": name.split("/")[1],
        "captured_at": at,
        "summary": "A tool",
        "tags": ["asr"],
        "language": "Python",
        "license": "MIT",
        "extra": {"owner": "lab", "homepage": None, "fork": False, "archived": False},
        "published_at": "2026-11-01T00:00:00Z",
        "metrics": {"stars": 10, "forks": 2},
    }
    return Candidate(**{**values, **over})


def model(name="lab/ko-asr-model", at=T1, **over):
    values = {
        "source": "huggingface",
        "external_id": name,
        "url": f"https://huggingface.co/{name}",
        "title": name.split("/")[1],
        "captured_at": at,
        "metrics": {"downloads_total": 100, "likes": 3},
    }
    return Candidate(**{**values, **over})


def paper(number="2612.00001", at=T1, **over):
    values = {
        "source": "arxiv",
        "external_id": number,
        "url": f"https://arxiv.org/abs/{number}",
        "title": "Korean ASR",
        "captured_at": at,
        "summary": "We study speech.",
        "extra": {"version": "v1", "primary_category": "cs.CL"},
    }
    return Candidate(**{**values, **over})


def readme(body, at=T1, release=None):
    return Detail(checked_at=at, document=Document("readme", body), release=release)


def card(body, at=T1):
    return Detail(checked_at=at, document=Document("model_card", body))


def rows(conn, sql, *args):
    return [tuple(row) for row in conn.execute(sql, args)]


def item(conn, external_id):
    return conn.execute(
        "SELECT * FROM item WHERE external_id = ?", (external_id,)
    ).fetchone()


def save_pair(conn, readme_body, card_body):
    """저장소와 모델을 저장하고 기술 ID 둘을 돌려준다."""
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(readme_body)})
    save_items(conn, "huggingface", [model()], {"lab/ko-asr-model": card(card_body)})
    return (
        item(conn, "lab/ko-asr")["tech_id"],
        item(conn, "lab/ko-asr-model")["tech_id"],
    )


# --- 링크 찾기 ---


def test_extract_links():
    text = """
    [repo](https://github.com/Lab/Ko-ASR.git), <https://hf.co/lab/m>.
    http://www.arxiv.org/pdf/2612.00001v2.pdf 저장소(github.com/a/b)를 보세요.
    https://github.com/c/d를 참고. **https://github.com/e/f** github.com/g/my\\_repo
    git clone https://github.com/lab/ko-asr _https://github.com/h/i_
    https://github.com/j/k,https://github.com/l/m https://github.com/n/o&nbsp;끝
    """
    assert extract_links(text) == [
        GH,
        "https://huggingface.co/lab/m",
        AX,
        "https://github.com/a/b",
        "https://github.com/c/d",
        "https://github.com/e/f",
        "https://github.com/g/my_repo",
        "https://github.com/h/i",
        "https://github.com/j/k",
        "https://github.com/l/m",
        "https://github.com/n/o",
    ]


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "https://example.com/a/b",
        "https://api.github.com/repos/a/b",
        "https://web.archive.org/web/2026/https://github.com/a/b",
        "https://img.shields.io/x?url=https://github.com/a/b",
        "https://evil.com/github.com/a/b",
        "https://notgithub.com/a/b",
        "https://github.com.evil.com/a/b",
        "https://user@github.com/a/b",
        "https://huggingface.co/datasets/a/b",
        "https://github.com/lab",
    ],
)
def test_extract_links_ignores_the_rest(text):
    assert extract_links(text) == []


# --- 같은 프로젝트라고 밝힌 링크 ---


@pytest.mark.parametrize(
    "text",
    [
        f"이 프로젝트의 모델: {HF}",
        f"이 프로젝트의 공식 모델은 [ko-asr-model]({HF})입니다.",
        f"모델 가중치는 {HF} 에 공개했습니다.",
        f"- **Model:** [lab/ko-asr-model]({HF})",
        f"Our model is at {HF}.",
        f"Pretrained weights are available on\n[Hugging Face]({HF}).",
        f"[Paper]({AX}) | [Model]({HF}) | [Demo](https://example.com)",
        f"[![Hugging Face](https://img.shields.io/a.svg)]({HF})",
        f'<p align="center"><a href="{HF}">🤗 Model</a></p>',
        f'<a href="{HF}"><img src="https://x.com/a.svg" alt="Model weights"></a>',
        f"| Model | {HF} |",
        f"## Model\n\n### Comparison\n\ntext\n\n## Links\n\nModel: {HF}",
        # 다른 문장의 비교 대상은 상관없다
        f"Model: {HF}\n\nCompared with https://huggingface.co/other/m.",
        f"이 프로젝트의 모델은 {HF} 입니다. 비교 대상은 https://huggingface.co/o/m 입니다.",
        f"Model: {HF}\nWe compare with Whisper.",  # 이어 쓴 줄
        f"**Model: {HF}**",
        f"- 사전 학습된 모델: {HF}",
        f"모델 다운로드: {HF}",
        f"사전 학습된 모델은 {HF} 에서 받을 수 있습니다.",
        f"Pretrained checkpoint: {HF}",
        f"Korean ASR based on Whisper. Our model is available at {HF}.",
        f"Korean ASR based on Whisper.\nModel: {HF}",
        f"Install the requirements:\n\n```\npip install x\n```\n\n- Model: {HF}",
        f"**Note: not affiliated with OpenAI**\n\nModel: {HF}",
        f"# Benchmark suite\n\nModel: {HF}",  # 문서 제목의 낱말은 상관없다
        f"## Comparison\n\ntext\n\n## Links\n\nModel: {HF}",
        f"<table><tr><td>Model</td><td><a href='{HF}'>link</a></td></tr></table>",
    ],
)
def test_declared_model(text):
    assert HF in declared_links(text)


@pytest.mark.parametrize(
    "text",
    [
        f"이 프로젝트의 구현: {GH}",
        f"이 모델의 구현 코드는 {GH} 에 있습니다. 공식 저장소입니다.",
        f"- **Repository:** {GH}",
        f"- **Repository [optional]:** [GitHub]({GH})",
        f"Official implementation: {GH}",
        f"Code is available at {GH}.",
        f"The source code for this model is in {GH}",
        f"> 공식 저장소: {GH}",
        f"코드는 {GH} 에서 확인할 수 있습니다.",
        f"이 모델은 Whisper를 미세 조정했다. 이 프로젝트의 구현: {GH}",
        f"License: mit\nRepository: {GH}\nLanguage: ko",
    ],
)
def test_declared_repository(text):
    assert declared_links(text) == {GH}


@pytest.mark.parametrize("text", [f"Paper: {AX}v3", f"[[Paper]]({AX})", f"논문: {AX}"])
def test_declared_paper(text):
    assert declared_links(text) == {AX}


@pytest.mark.parametrize(
    "text",
    [
        None,
        HF,
        f"See {HF}",
        f"[ko-asr-model]({HF})",
        f"비교 대상 모델: {HF}",
        f"We compare our model with {HF}.",
        f"This project uses the model {HF}.",
        f"이 프로젝트는 {HF} 모델을 사용합니다.",
        f"This model is based on {HF}",
        f"Base model: {HF}",
        f"This is not the official model, see {HF}",
        f"Unofficial port of the model {HF}",
        f"## Related work\n\n- Model: {HF}",
        f"## 비교\n\n### 음성\n\n| Model | {HF} |",
        f"## Supported models\n\n[Model]({HF})",
        f"## Acknowledgements\n\nModel: {HF}",
        # 비교 표는 칸마다 이름표처럼 보여도 비교 대상이다
        f"| bob/m | 7.0 | [model]({HF}) |",
        f"bob/m | 7.0 | [model]({HF})",
        f"| 비교 대상 | [모델]({HF}) |",
        f"| Baseline | Model |\n|---|---|\n| whisper | [Model]({HF}) |",
        f"We compare with\n- Model: {HF}",
        f"Compared with bob's work. The model is available at {HF}.",
        f"<table><tr><td>bob</td><td>7.0</td><td><a href='{HF}'>model</a></td></tr></table>",
        # 비교 · 의존 표현이 같은 문단의 앞이나 목록 항목, 여러 형식의 제목에 있다
        f"Compared to Whisper, bob's model is worse! Model: {HF}",
        f"- Baseline: Whisper. [Model]({HF})",
        f"We compare against:\nModel: {HF}",
        f"We compare against:\n\n- Model: {HF}\n- Model: {HF}",
        f"Related work\n---\n\nModel: {HF}",
        f"# Title\n\n# Related work\n\nModel: {HF}",
        f"**Related projects**\n\nModel: {HF}",
        f"<details><summary>Other <b>models</b></summary>\n\nModel: {HF}\n</details>",
        f"우리 모델은 bob 모델({HF})보다 2배 빠릅니다.",
        f"Our model is faster than the official model at {HF}.",
        f"Quantized from the official model {HF}",
        f"Drop-in replacement for the official model {HF}",
        "Our models: " + f"{HF} " * 21,
        # 코드 블록, 주석, 머리말에만 있는 것은 사람이 읽을 설명이 아니다
        f"```sh\n# our model\nModel: {HF}\n```",
        f"<!-- Model: {HF} -->",
        f"---\nmodel: {HF}\n---\n# x",
        # 이름표가 가리키는 종류가 다르다
        f"Paper: {HF}",
        f"Repository: {HF}",
        # 저장소 이름이나 주소 속 낱말은 근거가 아니다
        "See [our-model](https://huggingface.co/a/our-model)",
        f"see https://example.com/official/model and {HF}",
    ],
)
def test_not_declared(text):
    assert declared_links(text) == set()


def test_labels_belong_to_the_right_link():
    other = "https://huggingface.co/other/m"
    text = f"Model: {HF} {other} [Docs](https://example.com) <a href='{GH}'>Code</a>"
    assert declared_links(text) == {HF, GH}


@pytest.mark.parametrize(
    "unit",
    [
        "<!--", "<a ", "<a href='", "[", "[](", "![", "# ", "- ", "| ", "model ", "<h1",
        "**", "**a**\n", "a\n---\n", "<summary>", "<td></td>", f"<a href='{HF}'>x</a> ", "a: ",
        "```\n", "\n", " ", "https://github.com/", f"[model]({HF}) ", "a. ", "\\_", "\x00",
    ],
)  # fmt: skip
def test_hostile_documents_are_fast(unit):
    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    declared_links(text)
    extract_links(text)
    assert time.perf_counter() - start < 10


# --- 저장 ---


def test_new_item_is_saved(conn):
    result = save_items(conn, "github", [github(title="<b>ko-asr</b>")])
    row = item(conn, "lab/ko-asr")
    assert row["title"] == "ko-asr" and row["summary"] == "A tool"
    assert json.loads(row["tags"]) == ["asr"]
    assert json.loads(row["extra"])["owner"] == "lab"
    assert json.loads(row["links"]) == []
    assert row["first_seen"] == row["last_seen"] == T1
    assert row["detail_checked_at"] is None
    assert rows(conn, "SELECT name, canonical_url, first_seen FROM tech") == [
        ("ko-asr", GH, T1)
    ]
    assert rows(
        conn, "SELECT captured_at, stars, forks, likes FROM metric_snapshot"
    ) == [(T1, 10, 2, None)]
    assert (result.saved, result.new_tech_ids) == (1, [row["tech_id"]])


def test_known_item_is_updated(conn):
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(f"see {HF}")})
    later = github(
        at=T2, summary=None, tags=[], published_at=None, metrics={"stars": 15}
    )
    result = save_items(conn, "github", [later])
    row = item(conn, "lab/ko-asr")
    assert result.new_tech_ids == []
    assert (row["first_seen"], row["last_seen"]) == (T1, T2)
    assert row["summary"] is None and row["tags"] == "[]"
    assert row["published_at"] == "2026-11-01T00:00:00Z"  # 못 읽은 값으로 지우지 않는다
    assert json.loads(row["links"]) == [HF]  # 목록 조회는 원문의 링크를 지우지 않는다
    assert row["detail_checked_at"] == T1
    assert rows(conn, "SELECT captured_at, stars FROM metric_snapshot ORDER BY 1") == [
        (T1, 10),
        (T2, 15),
    ]


def test_same_time_observation_is_overwritten(conn):
    save_items(conn, "github", [github()])
    save_items(conn, "github", [github(metrics={"stars": 11})])
    # 나중 값으로 덮어쓰되, 이번에 못 본 값(forks)은 지우지 않는다
    assert rows(conn, "SELECT stars, forks FROM metric_snapshot") == [(11, 2)]


def test_same_item_twice_is_counted_once(conn):
    assert save_items(conn, "github", [github(), github()]).saved == 1


def test_no_metrics_writes_no_snapshot(conn):
    save_items(conn, "arxiv", [paper()])
    save_items(conn, "github", [github(metrics={"stars": None})])
    assert rows(conn, "SELECT * FROM metric_snapshot") == []


def test_github_name_differing_only_in_case_is_the_same_item(conn):
    save_items(conn, "github", [github("Lab/Ko-ASR")])
    save_items(conn, "github", [github("lab/ko-asr", at=T2)])
    assert rows(conn, "SELECT external_id FROM item") == [("lab/ko-asr",)]
    assert rows(conn, "SELECT canonical_url FROM tech") == [(GH,)]


def test_document_is_kept_as_is(conn):
    body = "# <b>T</b>\r\n​```sh\r\npip install x\r\n```\n"
    detail = readme(body)
    save_items(conn, "github", [github()], {"lab/ko-asr": detail})
    saved = conn.execute("SELECT * FROM document").fetchone()
    assert saved["body"] == body and saved["kind"] == "readme"
    assert saved["sha256"] == detail.document.sha256 and saved["fetched_at"] == T1


def test_detail_of_item_found_in_an_earlier_run(conn):
    save_items(conn, "github", [github()])
    save_items(conn, "github", [], {"lab/ko-asr": readme("# later", at=T2)})
    assert item(conn, "lab/ko-asr")["detail_checked_at"] == T2


def test_absent_document_is_recorded_and_keeps_the_old_one(conn):
    save_items(conn, "github", [github()], {"lab/ko-asr": readme("# old")})
    save_items(conn, "github", [], {"lab/ko-asr": Detail(checked_at=T2)})
    assert item(conn, "lab/ko-asr")["detail_checked_at"] == T2
    assert rows(conn, "SELECT body FROM document") == [("# old",)]


def test_interrupted_detail_keeps_an_earlier_check(conn):
    """이미 조회한 항목을 일부만 다시 받아도, 다음 새 릴리스를 처음 본 것으로 치지 않는다."""
    first = readme("# old", release=Release("v1.0.0", T1, None))
    save_items(conn, "github", [github()], {"lab/ko-asr": first})
    part = Detail(None, document=Document("readme", "# new"))
    save_items(conn, "github", [github(at=T2)], {"lab/ko-asr": part})
    assert item(conn, "lab/ko-asr")["detail_checked_at"] == T1
    assert rows(conn, "SELECT body FROM document") == [("# new",)]
    later = readme("# new", at=T2, release=Release("v1.1.0", T2, None))
    saved = save_items(conn, "github", [github(at=T2)], {"lab/ko-asr": later})
    assert saved.new_versions == [(item(conn, "lab/ko-asr")["tech_id"], "v1.1.0")]


def test_interrupted_detail_keeps_the_document_and_is_looked_up_again(conn):
    # README는 받고 릴리스는 한도에 걸렸다.
    partial = Detail(checked_at=None, document=Document("readme", f"see {HF}"))
    save_items(conn, "github", [github()], {"lab/ko-asr": partial})
    row = item(conn, "lab/ko-asr")
    assert row["detail_checked_at"] is None
    assert json.loads(row["links"]) == [HF]
    assert rows(conn, "SELECT body FROM document") == [(f"see {HF}",)]
    # 다음에 받은 릴리스는 처음 보는 것이므로 '새 버전'이 아니다
    full = readme("# done", at=T2, release=release("v1.0.0", 1))
    assert save_items(conn, "github", [], {"lab/ko-asr": full}).new_versions == []
    assert item(conn, "lab/ko-asr")["detail_checked_at"] == T2


def test_detail_of_unknown_item_is_ignored(conn):
    save_items(conn, "github", [], {"no/where": readme("x")})
    assert rows(conn, "SELECT * FROM document") == []


def test_own_links_are_left_out(conn):
    body = f"{GH}/issues {HF} https://github.com/Lab/ko-asr"
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(body)})
    assert json.loads(item(conn, "lab/ko-asr")["links"]) == [HF]


def test_abstract_and_story_links(conn):
    long = "a " * 600 + f"Code: {GH}"
    links = [f"{GH}를", "https://example.com/x"]  # 수집기는 찾은 주소를 그대로 준다
    save_items(conn, "arxiv", [paper(summary=long, links=links)])
    row = item(conn, "2612.00001")
    assert len(row["summary"]) <= 1000
    assert json.loads(row["links"]) == [GH]  # 잘리기 전 원문에서 찾는다
    page = f"{GH}#readme"
    story = Candidate("hackernews", "7", page, "Show HN: ko-asr", T1, links=[page])
    save_items(conn, "hackernews", [story])
    assert json.loads(item(conn, "7")["links"]) == [GH]
    assert item(conn, "7")["url"] == page  # 글이 가리키는 주소 그대로


def test_links_come_from_the_collector_not_from_other_fields(conn):
    save_items(conn, "arxiv", [paper(summary=f"Code: {GH}", links=[HF])])
    assert json.loads(item(conn, "2612.00001")["links"]) == [HF]
    story = Candidate("hackernews", "7", GH, "Show HN: ko-asr", T1, links=[HF])
    save_items(conn, "hackernews", [story])
    assert json.loads(item(conn, "7")["links"]) == [HF]


@pytest.mark.parametrize(
    ("source", "external_id"),
    [
        ("github", "Lab/Ko-ASR"),
        ("huggingface", "Lab/Model-7B"),
        ("arxiv", "2612.00001"),
        ("arxiv", "cs/0112017"),
    ],
)
def test_official_url_matches_normalize_url(source, external_id):
    url = official_url(source, external_id)
    assert normalize_url(url) == url


# --- 같은 기술 ---


def test_both_sides_declaring_each_other_are_merged(conn):
    repo_tech, model_tech = save_pair(
        conn,
        f"이 프로젝트의 모델: {HF}",
        f"이 프로젝트의 구현: {GH}\n\n비교 대상: https://github.com/lab/linux-only-asr",
    )
    assert repo_tech == model_tech == 1
    assert rows(conn, "SELECT id, name, canonical_url FROM tech") == [(1, "ko-asr", GH)]
    assert rows(conn, "SELECT old_id, new_id FROM tech_alias") == [(2, 1)]


@pytest.mark.parametrize(
    ("readme_body", "card_body"),
    [
        (f"이 프로젝트의 모델: {HF}", "# 카드"),  # 한쪽만 링크
        ("# README", f"이 프로젝트의 구현: {GH}"),
        (f"Model: {HF}", f"See {GH}"),  # 서로 링크하지만 한쪽은 밝히지 않음
        (f"비교한 모델: {HF}", f"이 프로젝트의 구현: {GH}"),  # 비교 대상
        (f"We use the model {HF}", f"Repository: {GH}"),  # 의존성
        (f"Model: {HF}-v2", f"Repository: {GH}"),  # 다른 모델
    ],
)
def test_everything_else_stays_separate(conn, readme_body, card_body):
    repo_tech, model_tech = save_pair(conn, readme_body, card_body)
    assert repo_tech != model_tech
    assert rows(conn, "SELECT * FROM tech_alias") == []


def test_comparison_target_stays_separate(conn):
    # §8.2의 4번: 비교 대상으로 링크한 저장소의 기술 ID는 분리된다.
    other = "https://github.com/lab/linux-only-asr"
    save_items(
        conn,
        "github",
        [github(), github("lab/linux-only-asr")],
        {
            "lab/ko-asr": readme(f"이 프로젝트의 모델: {HF}"),
            "lab/linux-only-asr": readme(f"Linux only. Model: {HF}"),
        },
    )
    body = f"이 프로젝트의 구현: {GH}\n\n비교 대상: {other}"
    save_items(conn, "huggingface", [model()], {"lab/ko-asr-model": card(body)})
    row = item(conn, "lab/ko-asr-model")
    assert row["tech_id"] == item(conn, "lab/ko-asr")["tech_id"]
    assert row["tech_id"] != item(conn, "lab/linux-only-asr")["tech_id"]
    assert json.loads(row["links"]) == [GH, other]  # 관련 자료로는 남는다


def test_rivals_listing_each_other_in_tables_stay_separate(conn):
    table = (
        "## Results\n\n| Name | CER | Link |\n|---|---|---|\n| {} | 7.0 | [{}]({}) |"
    )
    repo_tech, model_tech = save_pair(
        conn,
        table.format("bob", "model", HF),
        table.format("ko-asr", "code", GH),
    )
    assert repo_tech != model_tech


def test_arxiv_tag_alone_does_not_merge(conn):
    save_items(conn, "arxiv", [paper(summary=f"Our model: {HF}")])
    tagged = model(tags=["arxiv:2612.00001"])
    save_items(conn, "huggingface", [tagged], {"lab/ko-asr-model": card("# x")})
    assert len(rows(conn, "SELECT id FROM tech")) == 2


def test_hacker_news_is_never_merged(conn):
    save_items(conn, "github", [github()], {"lab/ko-asr": readme("# x")})
    save_items(conn, "hackernews", [Candidate("hackernews", "7", GH, "Our code", T1)])
    assert rows(conn, "SELECT canonical_url FROM tech ORDER BY id") == [
        (GH,),
        ("https://news.ycombinator.com/item?id=7",),
    ]


def test_paper_merges_from_the_full_abstract(conn):
    body = f"[Paper]({AX}) [Model]({HF})"
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(body)})
    long = "a " * 600 + f"Code is available at {GH}"
    result = save_items(conn, "arxiv", [paper(summary=long)])
    assert result.new_tech_ids == []  # 기존 기술에 합쳐졌으므로 새 기술이 아니다
    assert len(rows(conn, "SELECT id FROM tech")) == 1


def test_paper_saved_first_merges_only_if_the_kept_abstract_says_so(conn):
    # 초록은 1,000자까지만 남는다. 그 뒤에 있던 문장은 나중에 확인할 수 없어 묶지 않는다.
    save_items(conn, "arxiv", [paper(summary="a " * 600 + f"Code: {GH}")])
    save_items(conn, "arxiv", [paper("2612.00002", summary=f"Code: {GH}")])
    body = f"Paper: {AX}\n\nPaper: https://arxiv.org/abs/2612.00002"
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(body)})
    tech_id = item(conn, "lab/ko-asr")["tech_id"]
    assert item(conn, "2612.00001")["tech_id"] != tech_id
    assert item(conn, "2612.00002")["tech_id"] == tech_id


def test_representative_changes_to_the_higher_priority_item(conn):
    # 논문 → 모델 → 저장소 순서로 들어와도 ID는 처음 것, 이름과 링크는 저장소 것이다.
    save_items(conn, "arxiv", [paper(summary=f"Code: {GH}")])
    assert rows(conn, "SELECT name, canonical_url FROM tech") == [("Korean ASR", AX)]
    save_items(
        conn, "huggingface", [model()], {"lab/ko-asr-model": card(f"Code: {GH}")}
    )
    result = save_items(
        conn,
        "github",
        [github()],
        {"lab/ko-asr": readme(f"Paper: {AX}\n\nModel: {HF}")},
    )
    assert rows(conn, "SELECT id, name, canonical_url FROM tech") == [(1, "ko-asr", GH)]
    assert rows(conn, "SELECT * FROM tech_alias ORDER BY 1") == [(2, 1), (3, 1)]
    assert result.new_tech_ids == []


def test_name_follows_the_representative_title(conn):
    save_items(conn, "arxiv", [paper()])
    save_items(conn, "arxiv", [paper(title="New title", at=T2)])
    assert rows(conn, "SELECT name FROM tech") == [("New title",)]


def test_deleted_id_is_not_reused(conn):
    save_pair(conn, f"Model: {HF}", f"Code: {GH}")
    save_items(conn, "github", [github("lab/new")])
    assert item(conn, "lab/new")["tech_id"] == 3


# --- 기술 합치기 순서와 되돌리기 ---


@pytest.fixture
def two_techs(conn):
    """기술 1(저장소)과 3(논문). 3은 예전에 2를 흡수했고 알림과 요약이 있다."""
    save_items(conn, "github", [github()])
    save_items(conn, "huggingface", [model()])
    save_items(conn, "arxiv", [paper()])
    with conn:
        conn.execute("UPDATE item SET tech_id = 3 WHERE tech_id = 2")
        conn.execute("DELETE FROM tech WHERE id = 2")
        conn.execute("INSERT INTO tech_alias VALUES (2, 3)")
        conn.execute(
            "INSERT INTO sync_run (started_at, status) VALUES (?, 'ok')", (T1,)
        )
        for tech_id in (1, 3):
            conn.execute(
                "INSERT INTO summary VALUES (?, 'ko', '{}', 1, 'x', 'm', ?)",
                (tech_id, T1),
            )
        conn.execute(
            "INSERT INTO alert (run_id, tech_id, kind, created_at) "
            "VALUES (1, 3, 'new_tech', ?)",
            (T1,),
        )
    return conn


def test_merge_moves_everything_to_the_smaller_id(two_techs):
    assert merge_techs(two_techs, 3, 1) == 1
    assert rows(two_techs, "SELECT DISTINCT tech_id FROM item") == [(1,)]
    assert rows(two_techs, "SELECT tech_id FROM alert") == [(1,)]
    assert rows(two_techs, "SELECT * FROM tech_alias ORDER BY 1") == [(2, 1), (3, 1)]
    assert rows(two_techs, "SELECT * FROM summary") == []
    assert rows(two_techs, "SELECT id, name, canonical_url FROM tech") == [
        (1, "ko-asr", GH)
    ]
    assert rows(two_techs, "PRAGMA foreign_key_check") == []


def test_merging_a_tech_with_itself_changes_nothing(two_techs):
    before = list(two_techs.iterdump())
    assert merge_techs(two_techs, 1, 1) == 1
    assert list(two_techs.iterdump()) == before


class Flaky(sqlite3.Connection):
    """`fail_at`번째 문장에서 한 번 실패하는 연결."""

    fail_at = None
    error: type[BaseException] = sqlite3.OperationalError
    count = 0

    def execute(self, sql, *args):
        self.count += 1
        if self.count == self.fail_at:
            raise self.error("중간 실패")
        return super().execute(sql, *args)


def flaky_connection(fail_at, error):
    conn = sqlite3.connect(db_path(), factory=Flaky)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.count, conn.fail_at, conn.error = 0, fail_at, error
    return conn


def fail_everywhere(conn, action, error):
    """모든 문장에서 한 번씩 실패시켜 보고, 그때마다 DB가 그대로인지 확인한다."""
    before = list(conn.iterdump())
    for fail_at in range(1, 500):
        flaky = flaky_connection(fail_at, error)
        try:
            action(flaky)
        except error:
            assert not flaky.in_transaction
            assert list(conn.iterdump()) == before, f"{fail_at}번째 문장"
        else:
            return fail_at - 1
        finally:
            flaky.close()
    raise AssertionError("끝나지 않음")


@pytest.mark.parametrize("error", [sqlite3.OperationalError, KeyboardInterrupt])
def test_failure_at_any_step_of_a_merge_undoes_all_of_it(two_techs, error):
    def merge(target):
        merge_techs(target, 1, 3)
        target.commit()

    assert fail_everywhere(two_techs, merge, error) >= 8
    assert rows(two_techs, "SELECT id FROM tech") == [(1,)]  # 마지막에는 성공했다


@pytest.mark.parametrize("state_first", [False, True])
def test_failure_at_any_step_of_a_source_undoes_all_of_it(conn, state_first):
    """항목과 출처 상태는 한 트랜잭션이다(§4.1의 4번). 어느 쪽을 먼저 써도 같다."""
    save_items(conn, "github", [github()], {"lab/ko-asr": readme(f"Model: {HF}")})

    def write_state(target):
        target.execute("INSERT INTO source_state (source) VALUES ('huggingface')")

    def save_source(target):
        with target:
            if state_first:
                write_state(target)
            save_items_open(
                target,
                "huggingface",
                [model(), model("lab/second")],
                {"lab/ko-asr-model": card(f"Code: {GH}")},
            )
            if not state_first:
                write_state(target)

    assert fail_everywhere(conn, save_source, sqlite3.OperationalError) > 20
    assert item(conn, "lab/ko-asr-model")["tech_id"] == 1
    assert len(rows(conn, "SELECT * FROM source_state")) == 1


def test_save_waits_for_another_writer_instead_of_failing(conn):
    # 쓰기 잠금을 먼저 잡으므로, 읽은 뒤에 다른 연결이 끼어들어 쓰는 일이 없다.
    other = connect()
    other.execute("PRAGMA busy_timeout = 0")
    save_items_open(conn, "github", [])
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        other.execute("INSERT INTO source_state (source) VALUES ('arxiv')")
    conn.commit()
    other.execute("INSERT INTO source_state (source) VALUES ('arxiv')")
    other.close()


def test_items_of_another_source_are_refused(conn):
    with pytest.raises(ValueError):
        save_items(conn, "github", [github(), model()])
    assert rows(conn, "SELECT * FROM item") == []


def test_failed_save_leaves_the_callers_other_writes_alone(conn):
    # 부르는 쪽이 예외를 잡고 계속하더라도 반쯤 저장된 출처가 커밋되지 않는다.
    bad = model(metrics={"likes": object()})
    with conn:
        conn.execute("INSERT INTO source_state (source) VALUES ('github')")
        with pytest.raises(sqlite3.Error):
            save_items_open(conn, "huggingface", [model("lab/first"), bad])
    assert rows(conn, "SELECT source FROM source_state") == [("github",)]
    assert rows(conn, "SELECT * FROM item") == [] == rows(conn, "SELECT * FROM tech")


def test_transaction_already_rolled_back_by_sqlite(two_techs):
    # 디스크 부족 등에서는 SQLite가 트랜잭션 전체를 스스로 되돌린다. 원래 오류가 보여야 한다.
    two_techs.execute(
        "CREATE TEMP TRIGGER boom BEFORE DELETE ON main.tech "
        "BEGIN SELECT RAISE(ROLLBACK, 'boom'); END"
    )
    before = list(two_techs.iterdump())
    with pytest.raises(sqlite3.Error, match="boom"):
        merge_techs(two_techs, 1, 3)
    assert list(two_techs.iterdump()) == before


# --- 버전 ---


def release(tag, day):
    at = f"2026-12-{day:02d}T00:00:00Z"
    return Release(tag, at, f"{GH}/releases/tag/{tag}")


def check(conn, at, found):
    detail = Detail(checked_at=at, release=found)
    return save_items(conn, "github", [github(at=at)], {"lab/ko-asr": detail})


def test_first_release_is_recorded_but_not_new(conn):
    assert check(conn, T1, release("v1.0.0", 1)).new_versions == []
    assert rows(
        conn, "SELECT tag, published_at, url, first_seen FROM item_version"
    ) == [("v1.0.0", "2026-12-01T00:00:00Z", f"{GH}/releases/tag/v1.0.0", T1)]


def test_next_release_is_new_once(conn):
    check(conn, T1, release("v1.0.0", 1))
    tech_id = item(conn, "lab/ko-asr")["tech_id"]
    assert check(conn, T2, release("v1.1.0", 17)).new_versions == [(tech_id, "v1.1.0")]
    assert check(conn, T2, release("v1.1.0", 17)).new_versions == []
    assert len(rows(conn, "SELECT tag FROM item_version")) == 2


def test_first_release_of_a_repository_checked_before_is_new(conn):
    check(conn, T1, None)
    assert [tag for _, tag in check(conn, T2, release("v0.1", 17)).new_versions] == [
        "v0.1"
    ]


def test_older_release_coming_back_is_not_new(conn):
    # v1.1.0이 지워져, 처음 보는 옛 릴리스가 '최신'으로 왔다.
    check(conn, T1, release("v1.1.0", 10))
    assert check(conn, T2, release("v1.0.0", 1)).new_versions == []
    assert len(rows(conn, "SELECT tag FROM item_version")) == 2


def test_new_version_points_to_the_merged_tech(conn):
    save_items(
        conn, "huggingface", [model()], {"lab/ko-asr-model": card(f"Code: {GH}")}
    )
    check(conn, T1, release("v1.0.0", 1))
    body = readme(f"Model: {HF}", at=T2, release=release("v1.1.0", 17))
    result = save_items(conn, "github", [github(at=T2)], {"lab/ko-asr": body})
    assert result.new_versions == [(1, "v1.1.0")]


def test_arxiv_version_is_recorded_without_notice(conn):
    for at in (T1, T2):
        found = paper(at=at, version=Release("v2", T1, f"{AX}v2"))
        assert save_items(conn, "arxiv", [found]).new_versions == []
    assert rows(conn, "SELECT tag, url, first_seen FROM item_version") == [
        ("v2", f"{AX}v2", T1)
    ]


def test_current_tech_id_follows_merges(conn):
    save_items(conn, "github", [github(f"lab/{n}") for n in "abc"])
    a, b, c = (item(conn, f"lab/{n}")["tech_id"] for n in "abc")
    with conn:
        merge_techs(conn, b, c)
    assert [current_tech_id(conn, i) for i in (a, b, c)] == [a, b, b]
    with conn:
        merge_techs(conn, a, b)
    assert [current_tech_id(conn, i) for i in (a, b, c)] == [a, a, a]
    assert current_tech_id(conn, 999) is None
