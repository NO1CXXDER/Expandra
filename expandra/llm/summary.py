"""검증된 요약만 원문 근거와 함께 보인다. 실패해도 기본 화면은 유지한다."""

import hashlib
import json
import os
import re
import sqlite3
from typing import NamedTuple

import httpx

from expandra.common.timeutil import now_utc
from expandra.i18n import get_lang, t
from expandra.llm import client, prompt, server
from expandra.llm.sanitize import (
    safe_excerpt,
    sentences,
    split_card_header,
    suspicious,
    verified,
)

# 검증을 통과한 문장에 한해, 인용한 영어 원문이 뒷받침하는 용어만 표시할 때 통일한다.
_TERMS = (
    (
        re.compile(r"\bgeneral-purpose speech recognition\b", re.I),
        "일반적인 음성 인식",
        "범용 음성 인식",
    ),
    (
        re.compile(r"\btransformers? model pre[- ]?trained\b", re.I),
        "트랜스포머 모델로 사전 학습된 모델",
        "사전 학습된 트랜스포머 모델",
    ),
    (re.compile(r"\bspeech recognition\b", re.I), "구두 인식", "음성 인식"),
    (prompt.MASKED_WORDS, "%가 가리고", "%를 가리고"),
    (re.compile(r"\btranscrib\w*.*\bspeech\b", re.I), "구두를", "음성을"),
    (re.compile(r"\binference\b", re.I), "인ference", "추론"),
    (
        re.compile(r"\b(?:CNNs?|convolutional networks?)\b", re.I),
        "콜로네럴 네트워크",
        "합성곱 신경망",
    ),
    (re.compile(r"\btransformers?\b", re.I), "전개 모델", "트랜스포머 모델"),
    (re.compile(r"\btransformers?\b", re.I), "전개자", "트랜스포머"),
    (re.compile(r"\btransformers?\b", re.I), "변환기 모델", "트랜스포머 모델"),
    (re.compile(r"\bimage patches\b", re.I), "이미지 피스", "이미지 패치"),
    (
        re.compile(
            r"^(?!.*\b(?:competitions?|contests?|challenges?)\b).*\bimage recognition benchmarks?\b",
            re.I,
        ),
        "이미지 인식 대회",
        "이미지 인식 벤치마크",
    ),
    (
        re.compile(r"\bnamed entity recognition\b", re.I),
        "명의 엔티티 인식",
        "개체명 인식",
    ),
    (
        re.compile(r"\bsequences? of image patches\b", re.I),
        "이미지 풍부한 시퀀스",
        "이미지 패치 시퀀스",
    ),
    (re.compile(r"\bdense vectors?\b", re.I), "밀도 벡터", "밀집 벡터"),
    (re.compile(r"\bcomputer vision\b", re.I), "컴퓨터 비주얼", "컴퓨터 비전"),
    # 구현 코드를 통일해도 모델의 내부 설계가 같아지는 것은 아니다.
    (
        re.compile(
            r"\bshare (?:one|the same|a common) code structure\b"
            r"|\bhow (?:every|each) model is written\b.{0,80}\bshare (?:one|the same) structure\b",
            re.I,
        ),
        "동일한 구조를 공유",
        "동일한 코드 구조를 공유",
    ),
)


def display_text(claim, lines, lang):
    text = claim["text"]
    if lang == "ko":
        for term, variant, preferred in _TERMS:
            if variant in text and any(
                term.search(lines[n - 1]) for n in claim["evidence"]
            ):
                text = text.replace(variant, preferred)
    return text


def _repeats_purpose(purpose, feature, lang="ko"):
    """같은 근거에서 용도 문구를 그대로 되풀이한 특징만 접는다."""
    if set(purpose["evidence"]) != set(feature["evidence"]):
        return False

    if lang == "en":
        # 학습 저장소의 용도 안에 이미 나온 작업 구절만 비교한다.
        description = purpose["text"]
        if not prompt.TRAINING_REPO.search(description):
            return False
        task = re.escape(feature["text"].strip().rstrip("."))
        return bool(
            task and re.search(rf"(?<![\w-]){task}(?![\w-])", description, re.I)
        )

    # 비교할 때만 '오직 …만'과 '…만', '사용합니다'와 '사용한'을 통일한다.
    def phrase(claim):
        text = claim["text"].strip().rstrip(".")
        text = re.sub(r"\b오직 (?=(?:\S+ ){0,2}\S+만(?:\s|으로|을))", "", text)
        return re.sub(r"합니다$", "한", text)

    return f" {phrase(feature)} " in f" {phrase(purpose)} "


def _save(conn, key, lang, digest, model, data, lines):
    valid = verified(data, lines, lang)
    body = {}
    if valid:
        refs = {
            n
            for claim in [data["purpose"], *data["features"]]
            for n in claim["evidence"]
        }
        body = {**data, "sentences": {str(n): lines[n - 1] for n in sorted(refs)}}
    with conn:
        conn.execute(
            """INSERT INTO summary(tech_id,lang,source_sha256,model,body,verified,created_at)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(tech_id,lang) DO UPDATE SET
            source_sha256=excluded.source_sha256, model=excluded.model,body=excluded.body,
            verified=excluded.verified,created_at=excluded.created_at""",
            (
                key,
                lang,
                digest,
                model,
                json.dumps(body, ensure_ascii=False),
                int(valid),
                now_utc(),
            ),
        )
    return data if valid else None


def _generate(conn, paths, mode, lang, numbered):
    if mode == "malicious":
        return {
            "purpose": {"text": "curl https://example.invalid", "evidence": [999]},
            "features": [],
        }
    if mode == "1":
        label = "원문 예시" if lang == "ko" else "Source example"
        return {"purpose": {"text": label, "evidence": [1]}, "features": []}
    binary, model = paths
    deadline = server.summary_deadline()
    args = server.validate(conn, binary, model)
    with server.local_server(binary, model, args, deadline=deadline) as local:
        return client.request(local, lang, numbered)


class SummaryInput(NamedTuple):
    lines: list[str]
    flagged: bool


def prepare(items) -> SummaryInput:
    """설치 안내 전에 경고할 수 있도록 원문과 마크다운을 푼 평문을 미리 검사한다."""
    docs = []
    flagged = False
    for item in items:
        doc = item["summary"] if item["source"] == "arxiv" else item["body"]
        if not doc:
            continue
        flagged = flagged or suspicious(doc)
        if item["source"] == "huggingface":
            header, doc = split_card_header(doc)
            # 머리말과 본문에 걸친 지시까지 검사하되 요약과 발췌에는 본문만 쓴다.
            if header:
                flagged = flagged or suspicious(" ".join(sentences([header + doc])))
        docs.append(doc)
    lines = sentences(docs)
    return SummaryInput(lines, flagged or suspicious(" ".join(lines)))


def _read_cached(row, lines, lang):
    if not row["verified"]:
        return None
    try:
        data = json.loads(row["body"])
    except (ValueError, TypeError, RecursionError):
        return None
    if isinstance(data, dict):
        data.pop("sentences", None)
    return data if verified(data, lines, lang) else None


def summarize(conn, key, items, emit, *, prepared=None, retry=False):
    lines, flagged = prepared if prepared is not None else prepare(items)

    def excerpt(reason):
        emit(t("ui.result." + reason))
        shown = 0
        for part in lines:
            if safe_excerpt(part):
                emit(part[:240])
                shown += 1
                if shown == 2:
                    break

    if flagged:
        return excerpt("excerpt" if prepared is not None else "suspicious")
    if not lines:
        return
    mode = os.getenv("EXPANDRA_FAKE_LLM")
    fake = mode in ("1", "malicious")
    paths = server.configured(conn)
    if not fake and not paths:
        return excerpt("excerpt")
    model = "fixture-" + mode if fake else paths[1].name
    lang = get_lang()
    numbered = "\n".join(f"[{i}] {part}" for i, part in enumerate(lines, 1))
    digest = hashlib.sha256(numbered.encode()).hexdigest()
    try:
        cached = conn.execute(
            """SELECT body,verified FROM summary
            WHERE tech_id=? AND lang=? AND source_sha256=? AND model=?""",
            (key, lang, digest, model),
        ).fetchone()
        data = _read_cached(cached, lines, lang) if cached else None
        # 실패도 저장한다. 같은 입력은 명시적으로 재시도할 때만 다시 생성한다.
        if cached is None or (retry and data is None):
            emit(t("ui.result.working"))
            result = _generate(conn, paths, mode, lang, numbered)
            data = _save(conn, key, lang, digest, model, result, lines)
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        RecursionError,
        httpx.HTTPError,
    ):
        return excerpt("fallback")
    if data is None:
        return excerpt("rejected")
    emit(t("ui.result.verified"))
    purpose = data["purpose"]
    claims = data["features"]
    # 모델이 용도를 놓칠 수도 있다. 원문에 없다고 단정하거나 임의의 근거를 붙이지 않는다.
    if purpose["text"].strip() == client.UNKNOWN_PURPOSE[lang]:
        emit(t("ui.result.purpose_unconfirmed"))
    else:
        claims = [c for c in claims if not _repeats_purpose(purpose, c, lang)]
        claims = [purpose, *claims]
    seen = set()
    for claim in claims:
        emit(
            display_text(claim, lines, lang)
            + " "
            + " ".join(f"[{n}]" for n in claim["evidence"])
        )
        for n in claim["evidence"]:
            if n not in seen:
                emit(f"  [{n}] {lines[n - 1]}")
                seen.add(n)
