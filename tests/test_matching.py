"""PR #3 리뷰의 분야 중복과 단어 경계 사례를 고정한다."""

import pytest

from expandra.data.fields import load_fields
from expandra.data.matching import match_fields, matches_keyword


@pytest.mark.parametrize(
    ("text", "term", "expected"),
    [
        ("New LLMs for developers", "llm", True),
        ("(LLM)-based", "LLM", True),
        ("Local storage engine", "rag", False),
        ("storage", "agent", False),
        ("agentic workflows", "agent", False),
        ("RAG: a benchmark", "rag", True),
        ("Build AI-agents today", "ai agent", True),
        ("AI    agents", "ai-agent", True),
        ("Search libraries", "library", True),
        ("vector searches", "vector search", True),
        ("a llamaXcpp port", "llama.cpp", False),
        ("LLAMA.CPP on CPU", "llama.cpp", True),
        ("llm2", "llm", False),
        ("hello", "   ", False),
    ],
)
def test_keyword_boundary_and_regular_plurals(text, term, expected):
    assert matches_keyword(text, term) is expected


@pytest.mark.parametrize(
    ("source", "title", "tags", "task", "expected"),
    [
        (
            "huggingface",
            "General model",
            ["ko", "text-generation"],
            "text-generation",
            set(),
        ),
        ("huggingface", "LLMs", ["en"], "text-generation", {"llm"}),
        (
            "huggingface",
            "Model",
            ["quantization"],
            "text-generation",
            {"local-inference"},
        ),
        (
            "huggingface",
            "Assistant",
            ["coding-assistant"],
            "text-generation",
            {"coding-assistant"},
        ),
        ("huggingface", "Index", [], "sentence-similarity", set()),
        (
            "huggingface",
            "Model",
            ["ko"],
            "automatic-speech-recognition",
            {"speech-recognition"},
        ),
        ("arxiv", "A benchmark", ["cs.CL"], None, set()),
        (
            "arxiv",
            "Speech recognition under echo",
            ["cs.CL"],
            None,
            {"speech-recognition"},
        ),
        ("arxiv", "Benchmark", ["cs.CL", "cs.SE"], None, {"coding-assistant"}),
        ("arxiv", "Evaluating LLMs and AI agents", ["cs.CL"], None, {"llm", "agents"}),
        ("github", "Projects", ["ASR"], None, {"speech-recognition"}),
        ("hackernews", "Storage for LLMs", [], None, {"llm"}),
        ("hackernews", "New storage engine", [], None, set()),
    ],
)
def test_only_supported_fields(source, title, tags, task, expected):
    assert (
        match_fields(load_fields(), source, title=title, tags=tags, pipeline_tag=task)
        == expected
    )


def test_ambiguous_codes_follow_the_dictionary():
    catalog = load_fields()
    fields = catalog["fields"]
    fields["rag"]["hf_tasks"].append("automatic-speech-recognition")
    assert (
        match_fields(
            catalog,
            "huggingface",
            title="Audio model",
            pipeline_tag="automatic-speech-recognition",
        )
        == set()
    )
    assert match_fields(
        catalog,
        "huggingface",
        title="Speech recognition",
        pipeline_tag="automatic-speech-recognition",
    ) == {"speech-recognition"}
