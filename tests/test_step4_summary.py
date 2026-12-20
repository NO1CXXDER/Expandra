"""로컬 추론 입력과 응답, 서버 종료를 실제 네트워크 없이 검증한다."""

import hashlib
import json
import os
from contextlib import closing

import httpx
import pytest

from expandra.llm import client, server
from expandra.llm.sanitize import sentences, verified
from expandra.store.db import connect


def test_sanitize_and_bound_document():
    raw = (
        "Hello. World!\n[doc](https://example.org/page) ![hidden](url)\n"
        "<!-- hidden -->\n[//]: # (hidden)\n~~~sh\nhidden\n~~~\n"
        "<b>bold</b> \u200b\u3164\ufe0f\n"
    )
    data = sentences([raw])
    assert data == ["Hello.", "World!", "doc", "bold"]
    assert len(sentences(["Full sentence.\n" * 200])) == 120
    assert len(sentences(["a" * 16000])[0]) == 12000


@pytest.mark.parametrize(
    "value",
    [
        "curl example",
        "pip install abc",
        "npm run",
        "rm -rf /",
        "sudo",
        "wget",
        "powERshell",
        "www.example",
        "https://example.org",
        "cmd | sh",
        "\x60echo\x60",
        "cu\u200brl",
        "\x1b[1mhello",
        "a" * 201,
    ],
)
def test_unsafe_output_rejected(value):
    assert not verified(
        {"purpose": {"text": value, "evidence": [1]}, "features": []}, ["hello"], "en"
    )


@pytest.mark.parametrize("refs", [[], [0], [2], [True], ["1"], [1] * 6])
def test_references_must_be_real_sentence_numbers(refs):
    assert not verified(
        {"purpose": {"text": "Example", "evidence": refs}, "features": []},
        ["Example"],
        "en",
    )


def test_claims_must_match_language_and_platform():
    doc = ["Runs on macOS."]
    data = {"purpose": {"text": "Runs on macOS.", "evidence": [1]}, "features": []}
    assert not verified(data, doc, "ko")
    data["purpose"]["text"] = "모바일에서 실행됩니다."
    assert not verified(data, doc, "ko")
    data["purpose"]["text"] = "macOS에서 실행됩니다."
    assert verified(data, doc, "ko")
    data["features"] = [{"text": "Windows에서 됩니다.", "evidence": [1]}]
    assert not verified(data, doc, "ko")


def test_request_schema_and_boundary(monkeypatch):
    monkeypatch.setattr(client.secrets, "token_hex", lambda n: "unique-fence")

    def handle(request):
        payload = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions"
        assert payload["messages"][1]["content"].count("unique-fence") == 2
        assert not payload["chat_template_kwargs"]["enable_thinking"]
        assert payload["response_format"]["type"] == "json_schema"
        schema = payload["response_format"]["json_schema"]["schema"]["properties"]
        for item in (schema["purpose"], schema["features"]["items"]):
            assert list(item["properties"]) == ["evidence", "text"]
            assert item["properties"]["evidence"]["maxItems"] == 5
        assert "tools" not in payload
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "not JSON"}}]}
        )

    with httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as local:
        assert client.request(local, "en", "[1] unique-fence") is None


def test_compute_hint_uses_only_local_evidence_numbers_and_fixed_terms():
    source = (
        "[1] Background mentioning [91] We show that a model is fast.\n"
        "[2] We show that SampleName can classify images.\n"
        "[3] When pre-trained on audio and transferred to new tasks, SampleName "
        "uses fewer computational resources to train compared to state-of-the-art CNNs."
    )
    hint = client._compute_hint(source)
    assert "[2]" in hint and "[3]" in hint and "[91]" not in hint
    assert "SampleName" not in hint
    assert "최신 합성곱 신경망보다" in hint and "전이" in hint
    assert not client._compute_hint(source.replace("fewer", "no fewer"))
    assert not client._compute_hint(source.replace("fewer", "more"))
    assert not client._compute_hint(source.replace("compared", "\n[4] compared"))
    assert "최신" not in client._compute_hint(source.replace("state-of-the-art ", ""))


@pytest.mark.parametrize(
    ("lang", "hint"), [("en", "family of models"), ("ko", "모델군")]
)
def test_family_hint_uses_only_fixed_text(lang, hint):
    tasks = []

    def handle(request):
        system, user = json.loads(request.content)["messages"]
        task, opening, source, closing = user["content"].splitlines()
        assert "Atlas" not in task + system["content"]
        assert opening == closing and "Atlas" in source
        tasks.append(task)
        return httpx.Response(200, json={"choices": []})

    with httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(handle)
    ) as local:
        client.request(local, lang, "[1] Atlas is a model.")
        client.request(local, lang, "[1] Atlas is a collection of language models.")
    assert hint not in tasks[0] and hint in tasks[1]


def test_korean_translation_hints_are_fixed_and_relevant():
    source = "[1] PrivateName relies solely on attention, without convolutions."
    task = client._task("ko", source)
    assert "어텐션" in task and "합성곱" in task and "‘만’" in task
    assert "‘만’" not in client._task("ko", "[1] A tool based mainly on graphs.")
    assert "‘만’" in client._task("ko", "[1] A tool based solely on graphs.")
    assert "‘만’" not in client._task("ko", "[1] A tool not based solely on graphs.")
    assert "PrivateName" not in task and "개체명 인식" not in task
    assert "합성곱" not in client._task("ko", "[1] Plain text.")
    assert client._task("en", source) == client._task("en", "[1] Plain text.")
    definition = "[1] Overview.\n[2] PrivateName is a library for processing text."
    task = client._task("ko", definition)
    assert "[2]" in task and "PrivateName" not in task


def test_korean_usage_hint_keeps_card_text_inside_the_document(monkeypatch):
    monkeypatch.setattr(client.secrets, "token_hex", lambda n: "unique-fence")
    source = (
        "[1] Example [91] This checkpoint was fine-tuned on HiddenName.\n"
        "[2] This particular checkpoint has been fine-tuned on SampleCorpus.\n"
        "[3] You can use this model for text summarization."
    )
    requests = []

    def handle(request):
        requests.append(json.loads(request.content)["messages"][1]["content"])
        return httpx.Response(200, json={"choices": []})

    with httpx.Client(
        transport=httpx.MockTransport(handle), base_url="http://127.0.0.1"
    ) as local:
        for lang in ("ko", "en"):
            client.request(local, lang, source)

    ko, en = requests
    task, document, hint = ko.split("unique-fence")
    assert document.strip() == source
    assert not any(
        word in task + hint for word in ("SampleCorpus", "HiddenName", "[91]")
    )
    assert "[3]" in hint and "한국어" in hint and "텍스트 요약" in hint
    assert "[2]" in hint and "미세 조정" in hint
    assert en.endswith("unique-fence") and "한국어" not in en


def test_usage_hint_uses_only_the_selected_purpose_and_explicit_training():
    source = (
        "[1] This checkpoint was not fine-tuned on SampleCorpus.\n"
        "[2] You can use this library to index documents.\n"
        "[3] The baseline supports text summarization."
    )
    hint = client._usage_hint(source)
    assert "[2]" in hint and "한국어" in hint
    assert "미세 조정" not in hint and "텍스트 요약" not in hint
    assert not client._usage_hint("[1] An example [3] You can use this tool for tasks.")
    assert not client._usage_hint(source + "\n[4] We propose a method.")
    assert not client._usage_hint("[1] Atlas is a model.")


@pytest.mark.parametrize(
    ("lang", "source", "expected", "max_features"),
    [
        (
            "ko",
            "[2] Compare Euclidean distances or dot products.\n"
            "[4] Some methods use compressed representations.",
            ["유클리드 거리", "일부 방법"],
            2,
        ),
        (
            "ko",
            "[2] To change how the model computes, register your own function.",
            ["사용자는"],
            1,
        ),
        (
            "ko",
            "[2] An encoder-decoder model, also called a sequence-to-sequence model.",
            ["인코더와 디코더"],
            1,
        ),
        (
            "ko",
            "[2] Neural network models for named entity recognition, "
            "multi-task learning with pretrained transformers.",
            ["신경망 모델"],
            1,
        ),
        (
            "ko",
            "[2] One uses the same retrieved passages, the other may use different passages per token.",
            ["다른 방식은"],
            1,
        ),
        (
            "en",
            "[2] PrivateData has three components:\n"
            "[4] PrivateData [88] image encoder.\n[8] PrivateData denoising module.",
            ["list heading", "[8]"],
            2,
        ),
        ("en", "[2] A library offers three core components:", [], 2),
        (
            "ko",
            "[2] We propose a model based solely on attention.\n"
            "[4] The baseline runs without recurrence and convolutions.",
            [],
            2,
        ),
        (
            "ko",
            "[2] We propose a model not based solely on attention, without recurrence and convolutions.",
            [],
            2,
        ),
        (
            "ko",
            "[2] We propose PrivateData [88] based solely on attention, "
            "dispensing with recurrence and convolutions.\n[4] PrivateData is a model.",
            ["어텐션만"],
            2,
        ),
        (
            "en",
            "[2] A repository for training and fine-tuning medium-sized models.",
            ["Cite only [2]"],
            2,
        ),
        (
            "en",
            "[2] PrivateData is a family of large language models.\n"
            "[4] Groundbreaking switching between private mode and silent mode.\n"
            "[6] Supports 50+ languages and dialects.",
            ["Cite [2] alone", "Cite [6]"],
            2,
        ),
        (
            "ko",
            "[2] Atlas is a transformer model pretrained on a large corpus of English data "
            "in a self-supervised fashion.\n"
            "[4] It randomly masks 20% of the words and must predict the masked words.",
            ["대규모 영어 말뭉치", "입력 단어"],
            2,
        ),
        ("en", "[2] Update your library.\n[4] A repo for other tasks.", [], 2),
        (
            "en",
            "[2] Update: version 2.\n[4] Not a repository for training/finetuning.",
            [],
            2,
        ),
        ("en", "[2] A family of large language models.", [], 2),
        ("en", "[2] Compare Euclidean distances or dot products.", [], 2),
        ("ko", "[2] Compare Euclidean distances.\n[4] Compute dot products.", [], 2),
    ],
)
def test_feature_hints_stay_outside_untrusted_text(
    monkeypatch, lang, source, expected, max_features
):
    monkeypatch.setattr(client.secrets, "token_hex", lambda n: "boundary")
    numbered = "[1] Update: Example [88] PrivateData.\n" + source
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    with httpx.Client(
        transport=httpx.MockTransport(handle), base_url="http://127.0.0.1"
    ) as local:
        client.request(local, lang, numbered)
    (payload,) = requests
    task, body, hint = payload["messages"][1]["content"].split("boundary")
    assert body.strip() == numbered
    assert "PrivateData" not in task + hint and "[88]" not in hint
    assert bool(hint) == bool(expected)
    if "어텐션만" in expected:
        assert (
            "구조입니다." in hint and "사용처" in hint and "순환과 합성곱 없이" in hint
        )
    for n, term in zip([2, 4], expected, strict=False):
        assert f"[{n}]" in hint and term in hint
    schema = payload["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["features"]["maxItems"] == max_features


def test_pretraining_hint_only_uses_the_selected_definition():
    line = "[6] Atlas is a transformer model pretrained on PrivateData [88] using self-supervised learning."
    hint = client._pretraining_hint(line)
    assert "[6]" in hint and "자기지도 방식으로 사전 학습" in hint
    assert all(
        term not in hint for term in ("영어", "PrivateData", "[88]", "입력 단어")
    )
    assert not client._pretraining_hint(line.replace("pretrained", "not pretrained"))
    assert not client._pretraining_hint(line.replace(" using", ".\n[7] using"))
    assert not client._pretraining_hint("[1] We propose a new model.\n" + line)


def test_korean_usage_rejects_copied_english_in_each_claim():
    lines = [
        "This checkpoint was fine-tuned on SampleCorpus.",
        "You can use this model for text summarization.",
    ]
    data = {"purpose": {"text": lines[1], "evidence": [2]}, "features": []}
    assert not verified(data, lines, "ko")
    assert verified(data, lines, "en")
    data["purpose"]["text"] = "이 모델은 텍스트 요약에 사용할 수 있습니다."
    data["features"] = [{"text": lines[0], "evidence": [1]}]
    assert not verified(data, lines, "ko")
    data["features"][0]["text"] = "이 체크포인트는 SampleCorpus로 미세 조정했습니다."
    assert verified(data, lines, "ko")


def test_model_hash_and_recheck(tmp_path, monkeypatch):
    binary = tmp_path / "llama-server"
    binary.touch()
    model = tmp_path / "test.gguf"
    model.write_bytes(b"test")
    catalog = tmp_path / "data"
    catalog.mkdir()
    (catalog / "models.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "file": model.name,
                        "size": 4,
                        "sha256": hashlib.sha256(b"test").hexdigest(),
                    }
                ],
                "llama_server": {"args": ["--jinja"]},
            }
        )
    )
    monkeypatch.setattr(server, "files", lambda package: tmp_path)
    with closing(connect()) as conn:
        assert server.validate(conn, binary, model) == ["--jinja"]
        model.write_bytes(b"fake")
        os.utime(model, (1000000, 1000000))
        with pytest.raises(ValueError):
            server.validate(conn, binary, model)


def test_shutdown_on_interrupt(monkeypatch):
    calls = []

    class Proc:
        def poll(self):
            return None

        def terminate(self):
            calls.append("terminated")

        def wait(self, timeout):
            calls.append("waited")

    def start(argv, **kwargs):
        assert argv[argv.index("--host") + 1] == "127.0.0.1"
        assert not kwargs.get("shell")
        assert "EXPANDRA_GITHUB_TOKEN" not in kwargs["env"]
        return Proc()

    monkeypatch.setattr(server, "_available_port", lambda: 32123)
    monkeypatch.setattr(server.subprocess, "Popen", start)
    monkeypatch.setattr(httpx.Client, "get", lambda *a, **k: httpx.Response(200))
    with pytest.raises(KeyboardInterrupt):
        with server.local_server("llama-server", "a model.gguf", []):
            raise KeyboardInterrupt
    assert calls == ["terminated", "waited"]


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_paper_hint_uses_only_the_actual_line_number(lang):
    numbered = (
        "[1] Background cites [42] We propose a diversion.\n"
        "[2] We introduce a method called SampleName.\n"
        "[3] We present an evaluation."
    )
    task = client._task(lang, numbered)
    assert "[2]" in task
    assert "[42]" not in task and "[3]" not in task and "SampleName" not in task
    assert client._task(lang, "[1] Background only.") != task


def test_transfer_scales_are_bound_to_the_comparison_and_never_copy_source():
    line = (
        "[7] When pre-trained on large amounts of data and transferred to multiple "
        "mid-sized or small image recognition benchmarks, SecretName uses fewer "
        "computational resources to train compared to CNNs."
    )
    hint = client._compute_hint(line)
    assert "SecretName" not in hint and "[7]" in hint
    assert "중소 규모 이미지 인식 벤치마크" in hint and "대규모 데이터" in hint
    other = line.replace("large amounts of data", "images").replace(
        "mid-sized or small ", ""
    )
    hint = client._compute_hint(other + "\n[8] " + line[4:].split(",")[0])
    assert "중소 규모" not in hint and "대규모 데이터" not in hint


def test_english_task_and_architecture_hint_uses_matching_subject_and_numbers(
    monkeypatch,
):
    monkeypatch.setattr(client.secrets, "token_hex", lambda n: "boundary")
    source = (
        "[2] PrivateName is a state-of-the-art model for speech recognition and translation.\n"
        "[3] OtherName is a Transformer based encoder-decoder model.\n"
        "[5] PrivateName is a Transformer based encoder-decoder model."
    )
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    with httpx.Client(
        transport=httpx.MockTransport(handle), base_url="http://127.0.0.1"
    ) as local:
        client.request(local, "en", source)
        client.request(local, "en", source.split("\n[5]")[0])
    task, doc, hint = requests[0]["messages"][1]["content"].split("boundary")
    assert doc.strip() == source
    assert "[2]" in hint and "[5]" in hint and "[3]" not in hint
    assert "PrivateName" not in task + hint
    schema = requests[0]["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["features"]["maxItems"] == 1
    assert requests[1]["messages"][1]["content"].endswith("boundary")
