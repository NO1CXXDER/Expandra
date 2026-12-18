"""협업 규칙 §4.5의 분야 사전과 §5.1의 공개 검색어 제약을 확인한다."""

import json
import re
from pathlib import Path

import pytest

CATALOG = Path(__file__).resolve().parents[1] / "expandra" / "data" / "fields.json"
FIELD_IDS = (
    "llm",
    "agents",
    "rag",
    "coding-assistant",
    "local-inference",
    "speech-recognition",
    "text-to-speech",
    "image-generation",
    "computer-vision",
    "multimodal",
    "embeddings",
)


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        assert key not in result, f"Duplicate JSON key: {key}"
        result[key] = value
    return result


@pytest.fixture(scope="module")
def catalog():
    return json.loads(
        CATALOG.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys
    )


def _check_terms(terms, pattern):
    assert isinstance(terms, list) and terms
    for term in terms:
        assert isinstance(term, str) and term == term.strip()
        assert 1 <= len(term) <= 50 and re.fullmatch(pattern, term), term
    assert len(terms) == len(set(terms))


def test_fields_and_collection_defaults(catalog):
    fields = catalog["fields"]
    assert set(fields) == set(FIELD_IDS)
    assert [key for key, field in fields.items() if field["default"]] == [
        "llm",
        "agents",
    ]
    _check_terms(catalog["ai_keywords"], r"[a-z0-9 .-]+")


@pytest.mark.parametrize("field_id", FIELD_IDS)
def test_field_metadata(catalog, field_id):
    field = catalog["fields"][field_id]
    assert isinstance(field["default"], bool)
    assert re.search(r"[가-힣]", field["name"]["ko"])
    assert re.search(r"[A-Za-z]", field["name"]["en"])
    slug = r"[a-z0-9]+(?:-[a-z0-9]+)*"
    _check_terms(field["github_topics"], slug)
    # 전용 HF 작업이 없으면 제목·태그로 판정한다. text-generation은 llm에서 수집한다.
    if field_id in {"agents", "coding-assistant", "local-inference"}:
        assert field["hf_tasks"] == []
    else:
        _check_terms(field["hf_tasks"], slug)
    _check_terms(field["keywords"], r"[a-z0-9 .-]+")
    _check_terms(field["arxiv_categories"], r"[a-z]+\.[A-Z]{2}")


def test_speech_recognition_example(catalog):
    speech = catalog["fields"]["speech-recognition"]
    assert {"speech-recognition", "asr"} <= set(speech["github_topics"])
    assert "automatic-speech-recognition" in speech["hf_tasks"]
    assert {"speech recognition", "speech-to-text", "whisper"} <= set(
        speech["keywords"]
    )
    assert {"eess.AS", "cs.SD", "cs.CL"} <= set(speech["arxiv_categories"])
