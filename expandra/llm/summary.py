"""검증된 요약만 원문 근거와 함께 보인다. 실패해도 기본 화면은 유지한다."""

import hashlib
import json
import os
import sqlite3

import httpx

from expandra.common.timeutil import now_utc
from expandra.i18n import get_lang, t
from expandra.llm import client, server
from expandra.llm.sanitize import sentences, suspicious, verified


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


def _generate(conn, paths, mode, lang, numbered, lines):
    if mode == "malicious":
        return {
            "purpose": {"text": "curl https://example.invalid", "evidence": [999]},
            "features": [],
        }
    if mode == "1":
        label = "원문 예시" if lang == "ko" else "Source example"
        return {"purpose": {"text": label, "evidence": [1]}, "features": []}
    binary, model = paths
    args = server.validate(conn, binary, model)
    with server.local_server(binary, model, args) as local:
        return client.request(local, lang, numbered)


def summarize(conn, key, items, emit):
    docs = [
        item["summary"] if item["source"] == "arxiv" else item["body"] for item in items
    ]
    docs = [doc for doc in docs if doc]
    lines = sentences(docs)
    if not lines:
        return

    def excerpt(reason):
        emit(t("ui.result." + reason))
        for part in lines[:2]:
            if not suspicious(part):
                emit(part[:240])

    if any(suspicious(doc) for doc in docs):
        return excerpt("suspicious")
    mode = os.getenv("EXPANDRA_FAKE_LLM")
    fake = mode in ("1", "malicious")
    paths = server.configured(conn)
    if not fake and not paths:
        return excerpt("excerpt")
    model = "fixture-" + mode if fake else paths[1].name
    lang = get_lang()
    numbered = "\n".join(f"[{i}] {part}" for i, part in enumerate(lines, 1))
    digest = hashlib.sha256(numbered.encode()).hexdigest()
    cached = conn.execute(
        """SELECT body,verified FROM summary
        WHERE tech_id=? AND lang=? AND source_sha256=? AND model=?""",
        (key, lang, digest, model),
    ).fetchone()
    try:
        if cached:
            data = json.loads(cached["body"]) if cached["verified"] else None
            if isinstance(data, dict):
                data.pop("sentences", None)
        else:
            emit(t("ui.result.working"))
            result = _generate(conn, paths, mode, lang, numbered, lines)
            data = _save(conn, key, lang, digest, model, result, lines)
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        httpx.HTTPError,
    ):
        return excerpt("fallback")
    if not verified(data, lines, lang):
        return excerpt("rejected")
    emit(t("ui.result.verified"))
    seen = set()
    for claim in [data["purpose"], *data["features"]]:
        emit(claim["text"] + " " + " ".join(f"[{n}]" for n in claim["evidence"]))
        for n in claim["evidence"]:
            if n not in seen:
                emit(f"  [{n}] {lines[n - 1]}")
                seen.add(n)
