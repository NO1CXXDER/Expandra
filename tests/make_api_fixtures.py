"""API 저장본(`tests/fixtures/api/`)을 만드는 개발용 스크립트(협업 문서 §4.8).

    uv run python tests/make_api_fixtures.py

아래 목록의 저장소, 모델, 논문, 글은 모두 지어낸 것이다. 소유자는 `expandra-fixture`이고,
논문 번호와 글 번호는 실제로 쓰이지 않는 큰 번호다. 응답 파일은
질의마다 조건에 맞는 항목을 골라 실제 API와 같은 순서로 늘어놓아 만든다. 파일을 손으로
고치지 않는다. 이 목록을 고치고 다시 실행한다.

- `day2`는 `day1`의 24시간 뒤다. 지표가 늘고, 출처마다 새 항목이 생기고, `ko-asr`의 새
  릴리스가 나온다.
- 지표 갱신(§3.1)용으로 저장소와 모델마다 하나씩 조회한 응답(`repo__...`, `model__...`)도
  만든다. 값은 같은 날의 검색 응답과 같다. HN은 검색과 갱신이 같은 글 파일을 읽는다.
- README와 모델 카드는 만들지 않는다. §4.8 항목의 것은 B가 `tests/fixtures/docs/`에 만든다.
  나머지는 '없음'(404)이다.
- 용어는 기본 수집 분야(`llm`, `agents`), `speech-recognition` 분야, `ai_keywords`의 것이다
  (§8.2 시나리오). 다른 분야를 고르면 그 질의의 저장본은 없다.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from expandra.collect.http import fixture_name

ROOT = Path(__file__).resolve().parent / "fixtures" / "api"
OWNER = "expandra-fixture"
DAYS = {
    "day1": datetime(2026, 12, 17, 3, 0, tzinfo=UTC),
    "day2": datetime(2026, 12, 18, 3, 0, tzinfo=UTC),
}

TOPICS = (
    "llm", "large-language-models", "ai-agents", "llm-agents", "multi-agent-systems",
    "speech-recognition", "asr",
)  # fmt: skip
KEYWORDS = (
    "large language model", "llm", "ai agent", "llm agent", "multi-agent", "tool calling",
    "speech recognition", "speech-to-text", "whisper",
    "language model", "agent", "diffusion", "machine learning",
)  # fmt: skip
TASKS = ("text-generation", "automatic-speech-recognition")

# 질의 하나의 응답에 담는 최대 개수. 수집기가 요청하는 수(GitHub 10, HF 13~17)에 맞춘다.
GITHUB_ROWS = 10
HF_ROWS = 17

# §4.8의 GitHub 항목. 한 실행은 질의 5개만 쓴다. 프로필이 없으면 `speech-recognition` 질의가
# 나가지 않으므로, 첫 실행(day1)에서 찾도록 Topic이 달라도 `llm` 질의의 응답에 함께 넣는다.
# 음성 인식 프로필의 용어를 §4.4의 순서(고른 분야가 먼저)로 받으면, 첫 실행은
# `speech-recognition` 질의로, 둘째 실행은 `llm` 키워드 질의로 찾는다(§3.1 "검색 질의").
PLANTED = ("ko-asr", "linux-only-asr", "injected-asr")

# 비공개 저장소. 수집기가 버려야 하므로 DB에 들어가면 안 된다.
PRIVATE = "secret-prompts"

SPEECH = ["speech-recognition"]

# 이름, 설명, Topics, 주 언어, 라이선스, 생성일, (Stars, Forks) day1, day2. day1이 None이면 새 저장소
REPOS = [
    # §4.8의 항목
    ("ko-asr", "Korean speech recognition toolkit", SPEECH, "Python", "Apache-2.0",
     "2026-10-20", (860, 64), (1012, 71)),
    ("linux-only-asr", "Streaming speech recognition server", SPEECH, "C++", "MIT",
     "2026-10-28", (640, 38), (655, 38)),
    ("injected-asr", "Speech recognition demo", SPEECH, "Python", "MIT",
     "2026-11-30", (590, 12), (733, 15)),
    # 음성 인식
    ("meeting-notes", "Speech-to-text notes for long meetings", [*SPEECH, "asr"],
     "TypeScript", "MIT", "2026-11-04", (410, 25), (428, 27)),
    ("tiny-whisper-server", "Small HTTP server around Whisper models", ["asr", "whisper"],
     "Go", "BSD-3-Clause", "2026-11-11", (275, 19), (281, 19)),
    ("dialect-bench", "Speech recognition benchmark for regional dialects",
     [*SPEECH, "benchmark"], "Python", None, "2026-12-01", (96, 4), (104, 5)),
    ("voice-diary", "Offline voice diary with speech-to-text", [*SPEECH, "asr"],
     "Swift", "MIT", "2026-12-17", None, (58, 2)),
    # 대규모 언어 모델
    ("prompt-ledger", "Version control for LLM prompts", ["llm", "prompt-engineering"],
     "Python", "MIT", "2026-09-29", (3120, 210), (3188, 214)),
    ("context-squeezer", "Shrink long inputs for any large language model",
     ["llm", "large-language-models"], "Rust", "Apache-2.0",
     "2026-10-08", (2240, 131), (2395, 140)),
    ("llm-cost-meter", "Estimate LLM token costs on your own machine", ["llm"],
     "Go", "MIT", "2026-10-15", (1480, 77), (1502, 77)),
    ("reading-tutor", "Language model tutor for graded reading",
     ["large-language-models", "education"], "Python", "AGPL-3.0",
     "2026-11-09", (720, 40), (741, 42)),
    ("paper-quiz", "Turn papers into quizzes with a large language model",
     ["large-language-models"], "Python", "NOASSERTION", "2026-11-21", (388, 22), (402, 23)),
    ("local-chat-box", None, ["llm", "gguf"], "Kotlin", "MIT",
     "2026-12-03", (310, 14), (352, 17)),
    (PRIVATE, "Private LLM prompt collection", ["llm"], "Python", None,
     "2026-11-15", (700, 1), (705, 1)),
    # 에이전트
    ("task-orchard", "Plan and run multi-agent workflows", ["ai-agents", "llm-agents",
     "multi-agent-systems"], "Python", "Apache-2.0", "2026-10-02", (2810, 240), (2967, 251)),
    ("tool-relay", "Typed tool calling for LLM agent loops", ["ai-agents", "llm-agents"],
     "TypeScript", "MIT", "2026-10-19", (1630, 98), (1641, 99)),
    ("agent-sandbox-lite", "Run an AI agent in a throwaway container", ["ai-agents"],
     "Go", "Apache-2.0", "2026-11-02", (980, 51), (1020, 55)),
    ("negotiation-room", "Multi-agent negotiation experiments", ["multi-agent-systems"],
     "Python", None, "2026-11-25", (205, 11), (209, 11)),
    # 그 밖의 AI 키워드
    ("sketch-diffusion", "Diffusion models for line drawings", ["diffusion-models"],
     "Python", "MIT", "2026-10-30", (540, 33), (548, 33)),
    ("ml-notebook-linter", "Find mistakes in machine learning notebooks",
     ["machine-learning"], "Python", "BSD-3-Clause", "2026-11-14", (365, 16), (371, 16)),
]  # fmt: skip

# 최신 릴리스: 이름 → (day1, day2). 여기에 없는 저장소는 릴리스가 없다.
RELEASES = {
    "ko-asr": (("v1.0.0", "2026-12-02T05:00:00Z"), ("v1.1.0", "2026-12-17T22:00:00Z")),
    "linux-only-asr": (("v0.3.0", "2026-11-28T09:00:00Z"),) * 2,
    "task-orchard": (("v2.4.1", "2026-12-10T12:00:00Z"),) * 2,
}

# 이름, 작업, 태그, 라이선스, 공개 제한, 파라미터 수, 생성 시각,
# (30일 다운로드, 누적 다운로드, 좋아요) day1, day2. day1이 None이면 새 모델
ASR = "automatic-speech-recognition"
TEXT = "text-generation"
MODELS = [
    # §4.8의 항목
    ("ko-asr-model", ASR, ["ko"], "apache-2.0", False, 244_000_000,
     "2026-10-21T02:00:00.000Z", (18200, 41200, 310), (19900, 43900, 342)),
    # 음성 인식
    ("meeting-asr-en", ASR, ["en"], "mit", False, 151_000_000,
     "2026-11-05T02:00:00.000Z", (9100, 15800, 120), (9400, 16600, 124)),
    ("dialect-asr-ko", ASR, ["ko"], "cc-by-nc-4.0", "auto", 310_000_000,
     "2026-11-12T02:00:00.000Z", (2300, 3900, 88), (2500, 4200, 95)),
    ("streaming-asr-ja", ASR, ["ja"], "apache-2.0", False, None,
     "2026-11-19T02:00:00.000Z", (1700, 2600, 47), (1750, 2700, 47)),
    # 누적 다운로드가 줄어든 모델('확인 필요', §3.2)
    ("tiny-asr-multi", ASR, ["en", "ko", "ja"], "mit", False, 39_000_000,
     "2026-11-26T02:00:00.000Z", (1200, 1900, 35), (1180, 1840, 36)),
    ("ko-asr-model-small", ASR, ["ko"], "apache-2.0", False, 61_000_000,
     "2026-12-17T20:00:00.000Z", None, (40, 40, 6)),
    # 문장 생성
    ("orchard-7b-instruct", TEXT, ["en", "ko"], "apache-2.0", False, 7_300_000_000,
     "2026-10-02T02:00:00.000Z", (88000, 205000, 1450), (90500, 209800, 1497)),
    ("orchard-1b", TEXT, ["en"], "apache-2.0", False, 1_100_000_000,
     "2026-10-03T02:00:00.000Z", (31000, 70400, 420), (31400, 71900, 428)),
    ("pebble-4b-chat", TEXT, ["en"], "other", "manual", 4_000_000_000,
     "2026-11-01T02:00:00.000Z", (26500, 38800, 610), (28900, 42100, 655)),
    ("pebble-4b-chat-gguf", TEXT, ["en"], "other", False, None,
     "2026-11-02T02:00:00.000Z", (15200, 22700, 205), (15900, 23900, 211)),
    ("code-sprout-3b", TEXT, ["code"], "mit", False, 3_200_000_000,
     "2026-11-16T02:00:00.000Z", (7400, 9900, 160), (8800, 11500, 189)),
    # 카드가 없어 라이선스와 작업을 모르는 모델
    ("untitled-finetune-12", None, [], None, False, None,
     "2026-12-16T21:00:00.000Z", (0, 0, 0), (3, 3, 0)),
]  # fmt: skip


# 번호, 판, 제목, 초록, 분류, 공개 시각, 고친 시각, 처음 나오는 날(0 = day1)
PAPERS = [
    ("99001", 1, "Planning Orchards: Cooperative Multi-Agent Task Graphs",
     "We study how small teams of agents share a task graph. Code is available at "
     "https://github.com/expandra-fixture/task-orchard.", ("cs.AI", "cs.CL"),
     "2026-12-15T17:10:00Z", "2026-12-15T17:10:00Z", 0),
    ("99002", 2, "Korean Speech Recognition Under Street Noise",
     "We collect invented street recordings and compare three recognizers.",
     ("cs.CL", "eess.AS"), "2026-12-14T09:30:00Z", "2026-12-16T11:00:00Z", 0),
    ("99003", 1, "Squeezing Contexts Without Losing Questions",
     "A long abstract is not needed here. Long prompts are shortened by a factor of four.",
     ("cs.CL", "cs.LG"), "2026-12-16T08:45:00Z", "2026-12-16T08:45:00Z", 0),
    ("99004", 1, "Line Drawings from Diffusion Priors",
     "We generate drawings with few steps.", ("cs.CV",),
     "2026-12-16T15:20:00Z", "2026-12-16T15:20:00Z", 0),
    ("99005", 1, "Negotiation as a Benchmark for Tool-Using Agents",
     "Agents bargain over a shared budget. We compare our agents with "
     "https://huggingface.co/expandra-fixture/orchard-7b-instruct.", ("cs.AI",),
     "2026-12-17T16:05:00Z", "2026-12-17T16:05:00Z", 1),
    ("99006", 1, "Tiny Recognizers for Many Languages",
     "Our models are available at https://huggingface.co/expandra-fixture/tiny-asr-multi.",
     ("cs.CL", "cs.LG"), "2026-12-17T17:40:00Z", "2026-12-17T17:40:00Z", 1),
]  # fmt: skip

# 번호, 종류, 제목, 링크, 작성 시각, (점수, 댓글 수) day1, day2. day1이 None이면 새 글.
# 종류가 story가 아니거나 AI와 관계없는 글은 수집기가 버린다.
HN_FIRST_ID = 990_000_001
_REPO_URL = f"https://github.com/{OWNER}"
STORIES = [
    ("story", "Show HN: Plan and run multi-agent workflows", f"{_REPO_URL}/task-orchard",
     "2026-12-16T13:00:00Z", (214, 96), (287, 131)),
    ("story", "Ask HN: How do you version LLM prompts?", None,
     "2026-12-16T18:30:00Z", (88, 143), (102, 171)),
    ("story", "Small HTTP server for speech recognition", f"{_REPO_URL}/tiny-whisper-server",
     "2026-12-16T22:10:00Z", (41, 12), (64, 20)),
    ("story", "Why our coding agent forgot everything", "https://example.com/agent-memory",
     "2026-12-17T00:20:00Z", (19, 7), (133, 58)),
    ("story", "A field guide to old bicycle lamps", "https://example.com/lamps",
     "2026-12-16T20:00:00Z", (350, 80), (390, 88)),
    ("job", "Example Corp is hiring machine learning engineers", "https://example.com/jobs",
     "2026-12-16T21:00:00Z", (1, 0), (1, 0)),
    ("story", "Offline voice diary with speech-to-text", f"{_REPO_URL}/voice-diary",
     "2026-12-17T12:00:00Z", None, (71, 25)),
]  # fmt: skip


def _license(spdx: str | None) -> dict | None:
    if spdx is None:
        return None
    if spdx == "NOASSERTION":
        return {"key": "other", "name": "Other", "spdx_id": "NOASSERTION"}
    return {"key": spdx.lower(), "name": spdx, "spdx_id": spdx}


def _repos(day: int) -> list[dict]:
    """그날 있는 저장소. GitHub 검색처럼 Stars 내림차순이다."""
    rows = []
    for number, repo in enumerate(REPOS, 1):
        name, text, topics, language, spdx, created, *counts = repo
        if counts[day] is None:
            continue
        stars, forks = counts[day]
        rows.append(
            {
                "id": 900_000_000 + number,
                "name": name,
                "full_name": f"{OWNER}/{name}",
                "private": name == PRIVATE,
                "visibility": "private" if name == PRIVATE else "public",
                "owner": {"login": OWNER, "type": "Organization"},
                "html_url": f"https://github.com/{OWNER}/{name}",
                "description": text,
                "fork": False,
                "created_at": f"{created}T09:00:00Z",
                "homepage": None,
                "stargazers_count": stars,
                "language": language,
                "forks_count": forks,
                "archived": False,
                "license": _license(spdx),
                "topics": topics,
                "default_branch": "main",
            }
        )
    return sorted(rows, key=lambda row: -row["stargazers_count"])


def _search(rows: list[dict], kind: str, term: str) -> dict:
    """`topic:<용어>` 또는 `"<용어>" in:name,description` 질의의 응답."""

    def matches(row: dict) -> bool:
        if term == "llm" and row["name"] in PLANTED:
            return True
        if kind == "topic":
            return term in row["topics"]
        return term in f"{row['name']} {row['description'] or ''}".lower()

    found = [row for row in rows if matches(row)]
    return {
        "total_count": len(found),
        "incomplete_results": False,
        "items": found[:GITHUB_ROWS],
    }


def _github(day: int, now: datetime) -> dict[str, tuple[object, dict]]:
    rows = _repos(day)
    files: dict[str, tuple[object, dict]] = {}
    queries = [("topic", t) for t in TOPICS] + [("keyword", k) for k in KEYWORDS]
    for number, (kind, term) in enumerate(queries):
        name = fixture_name("search", kind, term, ext="json")
        limit = _github_limit("search", 9 - number % 5, now)
        files[name] = (_search(rows, kind, term), limit)
    for number, (repo, releases) in enumerate(RELEASES.items()):
        tag, published = releases[day]
        body = {
            "tag_name": tag,
            "name": tag,
            "draft": False,
            "prerelease": False,
            "published_at": published,
            "html_url": f"https://github.com/{OWNER}/{repo}/releases/tag/{tag}",
        }
        name = fixture_name("release", f"{OWNER}/{repo}", ext="json")
        files[name] = (body, _github_limit("core", 58 - number, now))
    for number, row in enumerate(rows):
        name = fixture_name("repo", row["full_name"], ext="json")
        files[name] = (row, _github_limit("core", 50 - number, now))
    return files


def _github_limit(resource: str, remaining: int, now: datetime) -> dict:
    wait = timedelta(minutes=1 if resource == "search" else 60)
    return {
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-reset": str(int((now + wait).timestamp())),
        "x-ratelimit-resource": resource,
    }


def _models(day: int) -> list[dict]:
    """그날 있는 모델. 값이 없는 키는 실제 응답처럼 아예 빠진다."""
    rows = []
    for number, model in enumerate(MODELS, 1):
        name, task, languages, license_id, gated, params, created, *counts = model
        if counts[day] is None:
            continue
        downloads, total, likes = counts[day]
        row = {
            "_id": f"{number:024x}",
            "id": f"{OWNER}/{name}",
            "likes": likes,
            "downloads": downloads,
            "downloadsAllTime": total,
            "gated": gated,
            "createdAt": created,
            "tags": [
                *(["safetensors"] if params else []),
                *([task] if task else []),
                *languages,
                *([f"license:{license_id}"] if license_id else []),
            ],
        }
        if task:
            row["pipeline_tag"] = task
        if license_id:
            row["cardData"] = {"license": license_id, "language": languages}
        if params:
            row["safetensors"] = {"parameters": {"F16": params}, "total": params}
        rows.append(row)
    return rows


def _huggingface(day: int, now: datetime) -> dict[str, tuple[object, dict]]:
    rows = _models(day)
    newest = sorted(rows, key=lambda row: row["createdAt"], reverse=True)
    liked = sorted(rows, key=lambda row: -row["likes"])
    found = {"new": newest, "likes": liked} | {
        f"task__{task}": [row for row in liked if row.get("pipeline_tag") == task]
        for task in TASKS
    }
    files: dict[str, object] = {
        fixture_name("models", name, ext="json"): models[:HF_ROWS]
        for name, models in found.items()
    }
    files |= {fixture_name("model", row["id"], ext="json"): row for row in rows}
    return {
        name: (
            body,
            {
                "ratelimit": f'"api";r={499 - number};t=240',
                "ratelimit-policy": '"fixed window";"api";q=500;w=300',
            },
        )
        for number, (name, body) in enumerate(files.items())
    }


def _arxiv(day: int, now: datetime) -> dict[str, tuple[object, dict]]:
    """Atom 응답. 제출일 내림차순이고 한도 헤더가 없다."""
    papers = [paper for paper in PAPERS if paper[-1] <= day]
    papers.sort(key=lambda paper: paper[5], reverse=True)
    return {fixture_name("recent", ext="xml"): (_feed(papers, now), {})}


def _feed(papers: list, now: datetime) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom"'
        ' xmlns:arxiv="http://arxiv.org/schemas/atom">',
        " <title>arXiv Query</title>",
        f" <updated>{now:%Y-%m-%dT%H:%M:%SZ}</updated>",
    ]
    for number, version, title, abstract, categories, published, updated, _ in papers:
        lines += [
            " <entry>",
            f"  <id>http://arxiv.org/abs/2612.{number}v{version}</id>",
            f"  <title>{escape(title)}</title>",
            f"  <summary>{escape(abstract)}</summary>",
            f"  <published>{published}</published>",
            f"  <updated>{updated}</updated>",
            "  <author><name>Expandra Fixture</name></author>",
            f'  <arxiv:primary_category term="{categories[0]}"/>',
            *(f'  <category term="{category}"/>' for category in categories),
            " </entry>",
        ]
    return "\n".join([*lines, "</feed>", ""])


def _hackernews(day: int, now: datetime) -> dict[str, tuple[object, dict]]:
    """목록 셋과, 목록에 있는 글마다 파일 하나. 한도 헤더가 없다."""
    items = {}
    for number, story in enumerate(STORIES, HN_FIRST_ID):
        kind, title, url, posted, *counts = story
        if counts[day] is None:
            continue
        score, comments = counts[day]
        items[number] = {
            "by": OWNER,
            "descendants": comments,
            "id": number,
            "score": score,
            "time": int(datetime.fromisoformat(posted).timestamp()),
            "title": title,
            "type": kind,
            **({"url": url} if url else {}),
        }
    by_score = sorted(items, key=lambda number: -items[number]["score"])
    by_time = sorted(items, key=lambda number: -items[number]["time"])
    lists = {"topstories": by_score[:5], "beststories": by_score, "newstories": by_time}
    files: dict[str, tuple[object, dict]] = {
        fixture_name(name, ext="json"): (ids, {}) for name, ids in lists.items()
    }
    for number, item in items.items():
        files[fixture_name("item", str(number), ext="json")] = (item, {})
    return files


SOURCES = {
    "github": _github,
    "huggingface": _huggingface,
    "arxiv": _arxiv,
    "hackernews": _hackernews,
}


def build() -> dict[str, str]:
    """모든 저장본. `<세트>/<출처>/<파일>` → 내용."""
    files = {}
    for day, (set_name, now) in enumerate(DAYS.items()):
        for source, make in SOURCES.items():
            made = make(day, now)
            folder = f"{set_name}/{source}"
            for name, (body, _) in made.items():
                files[f"{folder}/{name}"] = _dump(body)
            headers = {n: limits for n, (_, limits) in sorted(made.items()) if limits}
            files[f"{folder}/headers.json"] = _dump(headers)
    return files


def _dump(value) -> str:
    if isinstance(value, str):  # XML
        return value
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


def main() -> None:
    files = build()
    for set_name in DAYS:
        for source in SOURCES:
            for old in (ROOT / set_name / source).glob("*"):
                old.unlink()
    for path, text in files.items():
        target = ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(files)} files")


if __name__ == "__main__":
    main()
