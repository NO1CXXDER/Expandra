"""공식 문서와 저장된 환경을 이용한 필수 조건 판정(협업 문서 §3.2, §8.2)."""

import json
from contextlib import closing

import pytest
import seed

from expandra.recommend.requirements import Status, check_requirements
from expandra.store.db import connect

MATCH, CHECK, CONFLICT = Status.MATCH, Status.CHECK, Status.CONFLICT


@pytest.fixture
def db():
    seed.build()
    with closing(connect()) as conn:
        yield conn


def tech(conn, name):
    return conn.execute("SELECT id FROM tech WHERE name=?", (name,)).fetchone()[0]


def document(db, text, name="ko-asr"):
    db.execute(
        "UPDATE document SET body=? WHERE item_id=(SELECT id FROM item WHERE title=?)",
        (text, name),
    )


def evaluate(db, text):
    document(db, text)
    key = tech(db, "ko-asr")
    return check_requirements(db, [key])[key]


def states(result):
    return tuple(
        c.status
        for c in (result.os, result.memory, result.accelerator, result.remote_api)
    )


@pytest.mark.parametrize(
    "profile,excluded",
    [
        ("mac", {"linux-only-asr", "cloud-asr", "studio-asr-ko"}),
        ("remote", {"linux-only-asr", "studio-asr-ko"}),
        ("linux", {"cloud-asr", "studio-asr-ko"}),
        ("windows", {"linux-only-asr", "cloud-asr"}),
    ],
)
def test_all_seeded_technologies(profile, excluded):
    seed.build(profile=profile)
    with closing(connect()) as conn:
        names = dict(conn.execute("SELECT id,name FROM tech"))
        conn.execute("PRAGMA query_only=ON")
        result = check_requirements(conn, names)
        assert len(result) == len(names) == 30
        assert {names[t] for t, r in result.items() if r.excluded} == excluded
        assert states(result[tech(conn, "injected-asr")]) == (CHECK,) * 4
        assert result[tech(conn, "edge-asr")].memory.status == MATCH
        if profile == "mac":
            assert states(result[tech(conn, "ko-asr")]) == (MATCH, MATCH, MATCH, CHECK)
        if profile == "linux":
            assert states(result[tech(conn, "linux-only-asr")]) == (
                MATCH,
                CHECK,
                MATCH,
                CHECK,
            )


@pytest.mark.parametrize(
    "text,status",
    [
        ("Linux only.", CONFLICT),
        ("Only supports Windows.", CONFLICT),
        ("ONLY WORKS ON Linux.", CONFLICT),
        ("Not supported on Mac OS.", CONFLICT),
        ("macOS only.", MATCH),
        ("## Setup\n### Apple Silicon\nFollow the instructions.", MATCH),
        ("Getting Started\n===============\nInstall on macOS.", MATCH),
        ("## Install\nWindows\n## History\nmacOS", CHECK),
        ("macOS is used for benchmarking.", CHECK),
        ("Not supported on Linux.", CHECK),
    ],
)
def test_os(db, text, status):
    assert evaluate(db, text).os.status == status


@pytest.mark.parametrize(
    "text,status",
    [
        ("Requires at least 17 GB of memory.", CONFLICT),
        ("Minimum 16GB RAM.", MATCH),
        ("Requires **8 GB** of RAM.", MATCH),
        ("Requires 16.5 GB RAM.", CONFLICT),
        ("Requires 32 GB RAM (64 GB recommended).", CONFLICT),
        ("Requires 32 GB RAM without swap.", CONFLICT),
        ("Minimum 16 GB of memory (32 GB RAM recommended).", MATCH),
        ("Does not require 32 GB RAM without swap.", CHECK),
        ("Requires 32 GB RAM without swap for training.", CHECK),
        ("32 GB RAM recommended without swap.", CHECK),
        ("32 GB RAM recommended.", CHECK),
        ("Minimum 32 GB VRAM and 64 GB disk space.", CHECK),
        ("Does not require 32GB RAM.", CHECK),
        ("## Training\nRequires 32GB RAM.\n## Inference\nRequires 8GB RAM.", MATCH),
    ],
)
def test_explicit_minimum_ram(db, text, status):
    assert evaluate(db, text).memory.status == status


@pytest.mark.parametrize(
    "device,text,status",
    [
        ("apple", "Requires an NVIDIA GPU.", CONFLICT),
        ("apple", "This tool requires CUDA and does not run on CPU.", CONFLICT),
        ("apple", "Requires CUDA and doesn't run on CPU.", CONFLICT),
        ("nvidia", "Requires CUDA and does not run on CPU.", MATCH),
        ("apple", "Does not require CUDA.", CHECK),
        ("apple", "Requires a GPU.", CONFLICT),
        ("none", "CUDA required.", CONFLICT),
        ("nvidia", "CUDA is required.", MATCH),
        ("nvidia", "Supports CUDA.", MATCH),
        ("none", "CUDA is not required. CPU inference is supported.", MATCH),
        ("none", "Requires no GPU.", CHECK),
        ("apple", "Requires CUDA for training.", CHECK),
        ("apple", "Supports MPS.", MATCH),
        ("apple", "Metal is supported.", MATCH),
        ("none", "Metal is supported.", CHECK),
        ("none", "CPU not supported.", CHECK),
    ],
)
def test_accelerator(db, device, text, status):
    db.execute("UPDATE profile SET accelerator=?", (device,))
    assert evaluate(db, text).accelerator.status == status


@pytest.mark.parametrize(
    "text",
    [
        "API key required.",
        "Use `OPENAI_API_KEY`.",
        "export OPENAI_API_KEY=fixture-private-value",
        "Requires 8GB RAM and OPENAI_API_KEY=fixture-private-value",
        "```sh\nexport OPENAI_API_KEY=fixture-private-value\n```",
    ],
)
def test_api_permission_without_copying_key_value(db, text, caplog):
    result = evaluate(db, text)
    assert result.remote_api.status == CONFLICT
    assert result.excluded
    assert "fixture-private-value" not in repr(result) + caplog.text
    db.execute("UPDATE profile SET allow_remote_api=1")
    assert evaluate(db, text).remote_api.status == MATCH


@pytest.mark.parametrize(
    "text",
    [
        "No API key is required.",
        "OPENAI_API_KEY is optional.",
        "## Optional cloud example\nOPENAI_API_KEY=example\n## Local\nRun offline.",
        "<!-- Linux only. Requires CUDA. -->\n\n[//]: # (Requires 32GB RAM.)",
        "![Requires CUDA](https://example.org/) [link](https://example.org/OPENAI_API_KEY)",
        "```sh\necho 'Requires 32 GB RAM.'\n```",
    ],
)
def test_no_requirement_in_optional_or_hidden_content(db, text):
    assert states(evaluate(db, text)) == (CHECK,) * 4


def test_conflicting_sources_keep_both_quotes_and_other_conditions(db):
    document(db, "Requires 32GB RAM.", "ko-asr-model")
    result = evaluate(db, "## Requirements\nMinimum 8GB RAM. Requires CUDA.")
    assert result.memory.status == CHECK
    assert result.accelerator.status == CONFLICT
    assert result.excluded
    readme, card = result.memory.evidence
    assert (readme.source, readme.kind, readme.line, readme.quote, readme.status) == (
        "github",
        "readme",
        2,
        "Minimum 8GB RAM.",
        MATCH,
    )
    assert (card.source, card.kind, card.line, card.quote, card.status) == (
        "huggingface",
        "model_card",
        1,
        "Requires 32GB RAM.",
        CONFLICT,
    )
    assert readme.rule == card.rule == "minimum_ram"
    assert card.item_id != readme.item_id


def test_estimate_is_not_a_requirement(db):
    key = tech(db, "asr-c")
    result = check_requirements(db, [key])[key]
    assert list(result.estimated_bytes.values()) == [24_000_000_000]
    assert result.memory.status == CHECK and result.memory.evidence == ()
    assert not result.excluded


@pytest.mark.parametrize(
    "extra", ["{", "[]", json.dumps({"params": True}), '{"params": -1}']
)
def test_invalid_parameter_count(db, extra):
    key = tech(db, "asr-c")
    db.execute("UPDATE item SET extra=? WHERE tech_id=?", (extra, key))
    result = check_requirements(db, [key])[key]
    assert not result.estimated_bytes and not result.excluded


def test_requested_candidates_only_and_no_profile(db):
    key = tech(db, "ko-asr")
    other = tech(db, "linux-only-asr")
    assert check_requirements(db, []) == {}
    # 비교 링크로만 연결된 Linux 전용 저장소를 섞지 않는다.
    result = check_requirements(db, [other, -1, key, other])
    assert list(result) == [other, key]
    assert not result[key].excluded and result[other].excluded
    db.execute("DELETE FROM profile")
    assert check_requirements(db, [key]) == {}
    assert db.in_transaction


@pytest.mark.parametrize(
    "text",
    [
        "macOS or Linux only.",
        "Only supports Linux, Windows, and Mac OS.",
        "Only works on Windows/Apple Silicon.",
    ],
)
def test_multiple_platforms_are_alternatives(db, text):
    assert evaluate(db, text).os.status == MATCH


@pytest.mark.parametrize(
    "text",
    [
        "Requires 32 GB RAM, no API key required.",
        "Requires 32 GB RAM and no API key.",
        "Requires 32 GB RAM, API key optional.",
        "Requires 32 GB RAM, but CUDA is not required.",
    ],
)
def test_negation_only_applies_to_its_own_condition(db, text):
    result = evaluate(db, text)
    assert states(result) == (CHECK, CONFLICT, CHECK, CHECK)
    assert result.excluded


def test_alternatives_and_recommended_memory(db):
    result = evaluate(
        db, "Minimum 8 GB RAM, 32 GB RAM recommended. Requires CUDA or CPU."
    )
    assert states(result) == (CHECK, MATCH, MATCH, CHECK)


def test_batched_lookup_keeps_requested_order(db):
    key = tech(db, "ko-asr")
    other = tech(db, "linux-only-asr")
    keys = [other, *range(-600, 0), key, other]
    assert list(check_requirements(db, keys)) == [other, key]


def test_device_support_after_negative_clause(db):
    result = evaluate(db, "CUDA isn’t required, CPU inference is supported.")
    assert result.accelerator.status == MATCH
    assert result.accelerator.evidence[0].quote == "CPU inference is supported."
