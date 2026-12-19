"""협업 문서 §3.1, §4.4, §5.1의 검색어 구성과 프로필 보호."""

import json
import sqlite3
from contextlib import closing

import pytest

from expandra.recommend.profile import search_terms
from expandra.store.db import connect

DEFAULTS = {
    "github_topics": [
        "llm",
        "large-language-models",
        "ai-agents",
        "llm-agents",
        "multi-agent-systems",
    ],
    "hf_tasks": ["text-generation"],
    "keywords": [
        "large language model",
        "llm",
        "ai agent",
        "llm agent",
        "multi-agent",
        "tool calling",
        "language model",
        "agent",
        "diffusion",
        "machine learning",
    ],
}


@pytest.fixture
def db(monkeypatch):
    # 개발 PC 계정명이 실제 검색어와 같은 경우도 있어 시험 환경을 고정한다.
    monkeypatch.setattr(
        "expandra.collect.http._personal_strings", lambda: {"xy", "privatehome"}
    )
    with closing(connect()) as conn:
        yield conn


def _insert(conn, fields, keywords):
    conn.execute(
        """INSERT INTO profile
        (id, fields, keywords, languages, os, memory_gb, accelerator, updated_at)
        VALUES (1, ?, ?, '["ko"]', 'macos', 16, 'apple', '2026-12-17T03:00:00Z')""",
        (json.dumps(fields), json.dumps(keywords)),
    )
    conn.commit()


def test_defaults_and_profile_order(db):
    assert search_terms(db) == DEFAULTS
    _insert(
        db,
        ["Speech-Recognition", "agents", "RAG", "rag", "unknown"],
        [" Meeting Minutes ", "RAG", "MEETING MINUTES", "Diffusion"],
    )
    db.execute("PRAGMA query_only = ON")
    terms = search_terms(db)
    assert terms["github_topics"] == [
        "speech-recognition",
        "asr",
        "ai-agents",
        "llm-agents",
        "multi-agent-systems",
        "rag",
        "retrieval-augmented-generation",
        "llm",
        "large-language-models",
    ]
    assert terms["hf_tasks"] == [
        "automatic-speech-recognition",
        "question-answering",
        "text-generation",
    ]
    assert terms["keywords"] == [
        "speech recognition",
        "speech-to-text",
        "whisper",
        "ai agent",
        "llm agent",
        "multi-agent",
        "tool calling",
        "retrieval augmented generation",
        "retrieval-augmented generation",
        "rag",
        "meeting minutes",
        "diffusion",
        "large language model",
        "llm",
        "language model",
        "agent",
        "machine learning",
    ]
    assert not db.in_transaction


def test_only_public_search_inputs_are_read(db, caplog):
    _insert(
        db,
        ["unknown-topic"],
        [
            "Valid Keyword",
            "XY llm",
            "PrivateHome-agent",
            "example@example.org",
            "C:\\private",
            "사용자",
            "bad\nterm",
            "a" * 51,
            "a" * 50,
        ],
    )
    reads = set()

    def record(action, table, column, *_):
        if action == sqlite3.SQLITE_READ and table == "profile":
            reads.add(column)
        return sqlite3.SQLITE_OK

    db.set_authorizer(record)
    terms = search_terms(db)
    assert reads == {"id", "fields", "keywords"}
    assert terms == {
        **DEFAULTS,
        "keywords": ["valid keyword", "a" * 50] + DEFAULTS["keywords"],
    }
    assert "private" not in caplog.text.lower()
    assert "example.org" not in caplog.text


@pytest.mark.parametrize(
    ("fields", "keywords"),
    [
        ('["rag"]', "not-json"),
        ("null", '["secret"]'),
        ('["rag"]', '["secret",42]'),
        ('{"rag":1}', "[]"),
        ("[true]", "[]"),
    ],
)
def test_broken_profile_does_not_return_partial_terms(db, fields, keywords, caplog):
    _insert(db, [], [])
    db.execute("UPDATE profile SET fields=?, keywords=?", (fields, keywords))
    assert search_terms(db) == DEFAULTS
    assert caplog.records and "secret" not in caplog.text
    assert db.in_transaction


def test_closed_connection_returns_defaults(db, caplog):
    db.close()
    assert search_terms(db) == DEFAULTS
    assert caplog.records


def test_two_profiles_do_not_share_results(db):
    _insert(db, ["embeddings"], ["Demo"])
    terms = search_terms(db)
    assert terms["hf_tasks"] == [
        "feature-extraction",
        "sentence-similarity",
        "text-generation",
    ]
    assert "demo" in terms["keywords"]
    db.execute("UPDATE profile SET fields='[]', keywords='[]'")
    assert search_terms(db) == DEFAULTS
    assert db.in_transaction
