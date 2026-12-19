"""분야 판정과 키워드 경계의 회귀 사례를 확인한다."""

import pytest

from expandra.data.fields import load_fields
from expandra.data.matching import match_fields, matches_keyword


@pytest.mark.parametrize(
    ("text", "term", "expected"),
    [
        ("New LLMs for developers", "llm", True),
        ("awesome_llm", "llm", True),
        ("llm_inference", "llm", True),
        ("new_ai_agents", "ai agent", True),
        ("LLM을 적용", "llm", True),
        ("LLM으로도 가능", "llm", True),
        ("LLMs와 도구", "llm", True),
        ("Vector_search는", "vector search", True),
        ("LLM가이드", "llm", False),
        ("LLM모델", "llm", False),
        ("storage_engine", "rag", False),
        ("small_llm2", "llm", False),
        ("(LLM)-based", "LLM", True),
        ("Local storage engine", "rag", False),
        ("storage", "agent", False),
        ("agentic workflows", "agent", False),
        ("RAG: a benchmark", "rag", True),
        ("Build AI-agents today", "ai agent", True),
        ("AI    agents", "ai-agent", True),
        ("Search libraries", "library", True),
        ("vector searches", "vector search", True),
        ("Biases in models", "bias", True),
        ("model_biases를", "model bias", True),
        ("embedding biases", "embedding bias", True),
        ("debiases", "bias", False),
        ("biasesExtra", "bias", False),
        ("biases", "biases", True),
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
            {"llm"},
        ),
        ("huggingface", "Qwen3-8B", ["en"], "text-generation", {"llm"}),
        ("huggingface", "Tool calling", [], "text-generation", {"llm", "agents"}),
        ("huggingface", "LLMs", ["en"], "text-generation", {"llm"}),
        (
            "huggingface",
            "Model",
            ["quantization"],
            "text-generation",
            {"llm", "local-inference"},
        ),
        (
            "huggingface",
            "Assistant",
            ["coding-assistant"],
            "text-generation",
            {"llm", "coding-assistant"},
        ),
        ("huggingface", "all-MiniLM-L6-v2", [], "sentence-similarity", {"embeddings"}),
        ("huggingface", "Demo", ["sentence-similarity"], None, {"embeddings"}),
        ("huggingface", "Demo", ["TEXT-GENERATION"], " ", {"llm"}),
        ("huggingface", "Demo", ["sentence-similarity"], "text-generation", {"llm"}),
        ("github", "Demo", ["sentence-similarity"], None, set()),
        ("huggingface", "Index", [], "question-answering", {"rag"}),
        (
            "huggingface",
            "Model",
            ["ko"],
            "automatic-speech-recognition",
            {"speech-recognition"},
        ),
        ("arxiv", "Planning with heuristics in chess", ["cs.AI"], None, set()),
        ("arxiv", "AI agent route selection", ["cs.AI"], None, {"agents"}),
        ("arxiv", "Planning under uncertainty", ["cs.MA"], None, {"agents"}),
        ("arxiv", "Distributed work queues", ["cs.DC"], None, set()),
        ("arxiv", "Model quantization", ["cs.DC"], None, {"local-inference"}),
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
        ("github", "awesome_llm", [], None, {"llm"}),
        ("hackernews", "LLM을 사용한 검색", [], None, {"llm"}),
        ("hackernews", "Storage for LLMs", [], None, {"llm"}),
        ("hackernews", "New storage engine", [], None, set()),
    ],
)
def test_only_supported_fields(source, title, tags, task, expected):
    assert (
        match_fields(load_fields(), source, title=title, tags=tags, pipeline_tag=task)
        == expected
    )


@pytest.mark.parametrize("source", ["huggingface", "arxiv", "hackernews"])
def test_only_github_uses_summary(source):
    assert not match_fields(load_fields(), source, title="Index", summary="LLM")


def test_github_summary_adds_keywords_without_crossing_text_boundaries():
    assert match_fields(
        load_fields(),
        "github",
        title="LLMs",
        tags=["asr", "coding"],
        summary="assistant for storage and AI_agents",
    ) == {"llm", "speech-recognition", "agents"}


def test_ambiguous_codes_follow_the_dictionary():
    catalog = load_fields()
    fields = catalog["fields"]
    fields["rag"]["hf_tasks"].append("automatic-speech-recognition")
    assert not match_fields(
        catalog,
        "huggingface",
        title="Audio model",
        tags=["automatic-speech-recognition"],
    )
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
