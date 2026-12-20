"""한영 요약의 인용 범위와 비교 대상을 확인한다."""

import pytest

from expandra.llm import client
from expandra.llm.sanitize import verified


def supported(text, lines, refs, lang, feature=False):
    claim = {"text": text, "evidence": refs}
    data = {"purpose": claim, "features": []}
    if feature:
        data = {
            "purpose": {
                "text": "문서 처리" if lang == "ko" else "Processes documents.",
                "evidence": [len(lines) + 1],
            },
            "features": [claim],
        }
        lines = [*lines, "Processes documents."]
    return verified(data, lines, lang)


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    ("text", "partial", "missing", "lang"),
    [
        (
            "실제 제품을 위한 자연어 처리 라이브러리다.",
            "It was designed for real products.",
            "A library for natural language processing.",
            "ko",
        ),
        (
            "Tools for inference and training of diffusion models.",
            "A collection of pretrained diffusion models.",
            "It supports inference and training.",
            "en",
        ),
        (
            "영어 자료에서 입력과 라벨을 자동으로 생성한다.",
            "An automatic process generates the inputs and labels.",
            "We trained on English data.",
            "ko",
        ),
        (
            "Supports multilingual retrieval.",
            "It supports multiple languages.",
            "We use dense retrieval.",
            "en",
        ),
        (
            "지식을 활용해 더 구체적인 문장을 생성한다.",
            "It generates more specific sentences.",
            "It accesses external knowledge.",
            "ko",
        ),
    ],
)
def test_each_claim_needs_all_of_its_evidence(text, partial, missing, lang, feature):
    lines = [partial, missing]
    assert not supported(text, lines, [1], lang, feature)
    assert supported(text, lines, [1, 2], lang, feature)


@pytest.mark.parametrize(
    ("source", "broad", "specific", "lang"),
    [
        (
            "Atlas is the latest generation of large language models, including dense and MoE models.",
            "Atlas is a large language model with dense and MoE models.",
            "Atlas is a family of large language models.",
            "en",
        ),
        (
            "Orion is a family of language models.",
            "Orion은 단일 언어 모델이다.",
            "Orion은 언어 모델군이다.",
            "ko",
        ),
        (
            "It generates more factual text than a parametric-only seq2seq baseline.",
            "기존 모델과 비교해 더 사실적인 문장 생성",
            "매개변수에만 의존하는 seq2seq 기준 모델보다 더 사실적인 문장 생성",
            "ko",
        ),
        (
            "Atlas-8B outperforms Rex (70B) on most benchmarks, and Atlas-32B is competitive.",
            "Outperforms Rex on most benchmarks.",
            "Atlas-8B outperforms Rex (70B) on most benchmarks.",
            "en",
        ),
    ],
)
def test_preserve_scope(source, broad, specific, lang):
    assert not supported(broad, [source], [1], lang)
    assert supported(specific, [source], [1], lang)


@pytest.mark.parametrize(
    ("text", "line", "lang"),
    [
        ("A family of models.", "A single language model.", "en"),
        ("A training tool.", "Pre-trained models for inference.", "en"),
        ("Supports inference.", "Tools for training models.", "en"),
        ("Supports training.", "Provides inference with pretrained models.", "en"),
        ("Rex (70B) outperforms Atlas-8B.", "Atlas-8B outperforms Rex (70B).", "en"),
        ("Atlas-8B outperforms Rex.", "Atlas-8B outperforms Rex (70B).", "en"),
        (
            "최고 성과를 보입니다.",
            "Achieves state-of-the-art results when fine-tuned.",
            "ko",
        ),
    ],
)
def test_reject_scope_changes(text, line, lang):
    assert not supported(text, [line], [1], lang)


@pytest.mark.parametrize(
    ("text", "line", "lang"),
    [
        ("Trains encoders.", "The encoders are trained jointly.", "en"),
        ("A family of language models.", "A collection of language models.", "en"),
        ("모델군입니다.", "An entire series of language models.", "ko"),
        ("사용자 정의 검색을 지원합니다.", "Supports custom search.", "ko"),
        ("Models range from 2B to 8B.", "Models range from 2B to 8B.", "en"),
        ("Gives a model name.", "Returns the name of a model.", "en"),
        ("개별 모델입니다.", "A single model.", "ko"),
    ],
)
def test_keep_supported_scope(text, line, lang):
    assert supported(text, [line], [1], lang)


def test_feature_cannot_supply_the_missing_purpose_reference():
    lines = [
        "A modular toolbox for inference and training.",
        "Its components can form an end-to-end system.",
    ]
    data = {
        "purpose": {"text": "A toolbox for end-to-end systems.", "evidence": [1]},
        "features": [{"text": "Modular components.", "evidence": [1, 2]}],
    }
    assert not verified(data, lines, "en")
    data["purpose"]["evidence"].append(2)
    assert verified(data, lines, "en")


def test_pretraining_does_not_mean_preprocessing_or_a_sequence_model():
    source = "We combine pre-trained parametric and non-parametric memory."
    for text in ("전처리된 정보", "사전 학습된 시퀀스 모델", "지식을 향상시킵니다."):
        assert not supported(text, [source], [1], "ko")
    assert supported("사전 학습된 메모리", [source], [1], "ko")
    assert supported("전처리된 시퀀스", ["Preprocessed sequences."], [1], "ko")


def test_preserve_each_pair_of_design_preferences():
    source = "We favor usability over speed and flexibility over abstractions."
    assert not supported(
        "Favor usability and flexibility over speed.", [source], [1], "en"
    )
    assert supported("Favor usability over speed.", [source], [1], "en")
    assert supported(source, [source], [1], "en")
    assert supported(
        "Supports text and over 100 languages.",
        ["Text and over 100 languages."],
        [1],
        "en",
    )


def test_relative_benefit_must_cite_the_comparison():
    lines = [
        "The method uses a retrieval index.",
        "It generates more varied output than a seq2seq baseline.",
    ]
    assert not supported("더 다양한 문장을 생성합니다.", lines, [1], "ko")
    assert not supported("더 다양한 문장을 생성합니다.", lines, [2], "ko")
    assert supported("seq2seq 모델보다 더 다양한 문장을 생성합니다.", lines, [2], "ko")


def test_preserve_source_script_and_research_reference():
    lines = ["Uses neural networks.", "Based on the latest research."]
    assert not supported("최신 연구 기반", lines, [1], "ko", feature=True)
    assert supported("최신 연구 기반", lines, [2], "ko", feature=True)
    assert not supported("параметр 메모리", ["Parametric memory."], [1], "ko")
    assert supported("Москва 데이터", ["Data from Москва."], [1], "ko")


def test_pretraining_does_not_establish_fine_tuned_results():
    lines = [
        "We introduce a language representation model called BERT.",
        "BERT pre-trains deep bidirectional representations from unlabeled text.",
        "It can be fine-tuned with one additional output layer to create "
        "state-of-the-art models for tasks like question answering.",
    ]
    text = (
        "BERT pre-trains deep bidirectional representations from unlabeled text "
        "to create state-of-the-art models for tasks like question answering."
    )
    assert not supported(text, lines, [1, 2, 3], "en")
    assert not supported(text, lines, [1, 2], "en")
    assert supported(lines[1], lines, [1, 2], "en")
    assert supported(lines[2], lines, [3], "en")


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("Creates state of the art models.", "en"),
        ("Yields SOTA performance without fine-tuning.", "en"),
        ("미세 조정 없이 최고 수준의 모델을 만듭니다.", "ko"),
    ],
)
def test_features_preserve_tuning_conditions(text, lang):
    source = "With fine-tuning, the model achieves state-of-the-art performance."
    assert not supported(text, [source], [1], lang, feature=True)


def test_component_needs_its_own_reference():
    lines = [
        "Bidirectional Encoder Representations.",
        "Learns bidirectional representations.",
    ]
    assert not supported("Bidirectional encoder", lines, [2], "en", feature=True)
    assert supported("Bidirectional encoder", lines, [1], "en", feature=True)
    assert not supported("디코더", lines, [1], "ko", feature=True)


def test_tuning_hint_does_not_copy_the_source():
    text = "[1] UntrustedName can be fine-tuned for an additional task."
    task = client._task("en", text)
    assert "UntrustedName" not in task
    assert "fine-tuning" in task
    assert "fine-tuning" not in client._task("en", "[1] A base model.")


@pytest.mark.parametrize("feature", [False, True])
def test_training_data_and_a_capability_do_not_establish_a_training_goal(feature):
    lines = [
        "CLIP is a neural network trained on a variety of (image, text) pairs.",
        "It can be instructed in natural language to predict the most relevant text "
        "snippet, given an image, without directly optimizing for the task.",
    ]
    merged = (
        "CLIP is a neural network trained on (image, text) pairs "
        "to predict relevant text snippets from images."
    )
    assert not supported(merged, lines, [1, 2], "en", feature)
    assert not supported(merged, lines, [1], "en", feature)
    assert not supported("Can predict relevant text.", lines, [1], "en", feature)
    assert supported(lines[0], lines, [1], "en", feature)
    assert supported("Can predict relevant text.", lines, [2], "en", feature)
    assert supported(
        "Trained on image and text pairs and can be instructed to predict text.",
        lines,
        [1, 2],
        "en",
        feature,
    )


@pytest.mark.parametrize(
    "source",
    [
        "It was trained to maximize similarity and can predict text.",
        "It was not trained to predict text.",
        "It was trained on pairs, allowing it to predict text.",
    ],
)
def test_require_the_same_affirmative_training_goal(source):
    assert not supported("Trained to predict text.", [source], [1], "en")


@pytest.mark.parametrize(
    ("source", "summary"),
    [
        ("Trained on images to predict labels.", "Trained to predict labels."),
        (
            "The encoders are trained to maximize similarity.",
            "Trained to maximize similarity.",
        ),
        (
            "The model was trained for speech recognition.",
            "Trained for speech recognition.",
        ),
    ],
)
def test_preserve_explicit_training_goal(source, summary):
    assert supported(summary, [source], [1], "en")


def test_task_hint_separates_sources_without_copying_document_text():
    numbered = (
        "[1] Background mentions [97] trained on UntrustedName.\n"
        "[2] The model was trained on data.\n"
        "[3] It can predict labels without directly optimizing for the task."
    )
    task = client._task("en", numbered)
    assert "[97]" not in task and "UntrustedName" not in task
    assert "[2]" in task and "[3]" in task and "[1]" not in task
    assert "training goal" not in client._task("en", "[1] A model trained on images.")
    assert client._schema("en", numbered)["properties"]["features"]["maxItems"] == 1
    assert client._schema("ko", numbered)["properties"]["features"]["maxItems"] == 2
    assert (
        client._schema("en", "[1] A model.")["properties"]["features"]["maxItems"] == 2
    )


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    ("source", "bad", "good"),
    [
        (
            "Compare vectors with L2 (Euclidean) distances or dot products.",
            "벡터를 L2(유럽) 거리나 내적으로 비교합니다.",
            "벡터를 L2(유클리드) 거리나 내적으로 비교합니다.",
        ),
        (
            "Vectors can be compared using dot products.",
            "벡터를 점적으로 비교합니다.",
            "벡터를 내적으로 비교할 수 있습니다.",
        ),
        (
            "Some of the methods use a compressed representation of vectors.",
            "벡터의 압축된 표현을 사용합니다.",
            "일부 방법은 벡터의 압축된 표현을 사용합니다.",
        ),
        (
            "Some methods use compressed representations and do not require to keep the original vectors.",
            "일부 방법은 원본 벡터를 보관하지 않고 압축 표현을 사용합니다.",
            "일부 방법은 압축 표현을 사용해 원본 벡터를 보관할 필요가 없습니다.",
        ),
        (
            "To swap how a model computes, register your own function or load a kernel.",
            "모델이 계산 방식을 변경할 때 사용자는 함수를 등록할 수 있습니다.",
            "사용자는 함수를 등록하거나 커널을 불러와 모델의 계산 방식을 변경할 수 있습니다.",
        ),
        (
            "An encoder-decoder model, also called a sequence-to-sequence model.",
            "인코더와 디코더가 입력과 출력의 시퀀스를 순차적으로 처리합니다.",
            "인코더와 디코더를 갖춘 시퀀스 변환 모델입니다.",
        ),
    ],
)
def test_korean_feature_translation_preserves_scope_and_subject(
    source, bad, good, feature
):
    assert not supported(bad, [source], [1], "ko", feature)
    assert supported(good, [source], [1], "ko", feature)


def test_compression_and_mention_of_memory_do_not_establish_savings():
    lines = [
        "Some methods use a compressed representation of vectors.",
        "The index fits in main memory.",
        "These methods reduce memory usage.",
    ]
    claim = "일부 방법은 압축 표현을 사용해 메모리 사용량이 줄어듭니다."
    assert not supported(claim, lines, [1, 2], "ko")
    assert supported(claim, lines, [1, 3], "ko")
    assert supported("일부 방법은 압축 표현을 사용합니다.", lines, [1], "ko")
    lines[2] = "These methods do not reduce memory usage."
    assert not supported(claim, lines, [1, 3], "ko")
    lines[2] = "These methods may reduce memory usage."
    assert not supported(claim, lines, [1, 3], "ko")
    assert supported(
        "일부 방법은 메모리 사용량을 줄일 수 있습니다.", lines, [1, 3], "ko"
    )


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    ("source", "claim", "expected"),
    [
        ("It can reduce GPU memory usage.", "메모리 부담이 줄어듭니다.", False),
        ("It uses less GPU memory.", "메모리 사용을 크게 줄입니다.", False),
        ("It can reduce GPU memory usage.", "GPU 메모리 부담이 줄어듭니다.", False),
        ("It fits in memory.", "메모리를 크게 절약합니다.", False),
        (
            "It can reduce GPU memory usage.",
            "GPU 메모리 사용량을 줄일 수 있습니다.",
            True,
        ),
        ("It uses less GPU memory.", "GPU 메모리 부담이 줄어듭니다.", True),
    ],
)
def test_korean_memory_savings_preserve_gpu_and_possibility(
    source, claim, expected, feature
):
    assert supported(claim, [source], [1], "ko", feature) is expected


def test_explicit_sequential_processing_is_supported():
    assert supported(
        "입력을 순차적으로 처리합니다.",
        ["It processes inputs sequentially."],
        [1],
        "ko",
    )


def test_compression_scope_can_be_limited_by_a_cited_example():
    claim = "이진 벡터를 사용해 원본 벡터를 저장하지 않아도 됩니다."
    lines = [
        "Some methods use compressed representations and need not store the original vectors.",
        "Other methods use binary vectors.",
    ]
    assert not supported(claim, lines, [1, 2], "ko")
    lines[0] = (
        "Some methods based on binary vectors use compressed representations "
        "and need not store the original vectors."
    )
    assert supported(claim, lines, [1], "ko")
    assert not supported("모든 방법은 " + claim, lines, [1], "ko")


@pytest.mark.parametrize("feature", [False, True])
def test_parallel_capabilities_do_not_assign_tasks_to_pretrained_models(feature):
    lines = [
        "We offer neural network models for tagging, named entity recognition and "
        "text classification, and multi-task learning with pre-trained transformers.",
        "Multi-task learning with pretrained transformers like BERT.",
        "We use pretrained transformers for named entity recognition and text classification.",
    ]
    claim = "트랜스포머와 같은 사전 학습된 모델을 사용하여 개체명 인식, 텍스트 분류 등 다양한 작업을 수행합니다."
    assert not supported(claim, lines, [1], "ko", feature)
    assert not supported(claim, lines, [1, 2], "ko", feature)
    assert supported(claim, lines, [3], "ko", feature)
    for good in (
        "신경망 모델은 개체명 인식과 텍스트 분류를 지원합니다.",
        "BERT를 이용해 다중 작업 학습을 수행합니다.",
        "태깅을 지원하며 BERT로 다중 작업 학습도 수행합니다.",
    ):
        assert supported(good, lines, [1, 2], "ko", feature)


@pytest.mark.parametrize("feature", [False, True])
def test_token_level_retrieval_is_scoped_to_one_formulation(feature):
    lines = [
        "We compare two methods, one conditions on the same retrieved passages "
        "for the sequence, the other can use different passages per token.",
        "Both approaches can use different passages per token.",
    ]
    for bad in (
        "생성된 문장 내에서 토큰당 다른 문장을 사용할 수 있는 두 가지 형식이 있습니다.",
        "두 방식 모두 토큰마다 다른 문단을 사용할 수 있습니다.",
        "다른 방식은 각 토큰에 다른 문장을 사용할 수 있습니다.",
    ):
        assert not supported(bad, lines, [1], "ko", feature)
    assert supported(
        "생성 시 토큰당 다른 문맥을 사용할 수 있는 변형이 있습니다.",
        lines,
        [1],
        "ko",
        feature,
    )
    assert supported(
        "한 방식은 같은 검색 문단을 사용하고, 다른 방식은 토큰마다 다른 문단을 사용할 수 있습니다.",
        lines,
        [1],
        "ko",
        feature,
    )
    assert supported(
        "두 방식 모두 토큰마다 다른 문단을 사용할 수 있습니다.",
        lines,
        [2],
        "ko",
        feature,
    )


@pytest.mark.parametrize(
    ("text", "item", "wrong"),
    [("Diffusion pipelines", 2, 3), ("Interchangeable noise schedulers", 3, 2)],
)
def test_component_must_be_in_cited_item(text, item, wrong):
    lines = [
        "The library provides two core components:",
        "Diffusion pipelines for inference.",
        "Interchangeable noise schedulers for different speeds.",
    ]
    assert not supported(text, lines, [1], "en", True)
    assert not supported(text, lines, [1, wrong], "en", True)
    assert supported(text, lines, [item], "en", True)
    assert supported(text, lines, [1, item], "en", True)
    assert not supported("Adapter modules", lines, [1], "en", True)


@pytest.mark.parametrize("feature", [False, True])
def test_attention_omission_does_not_replace_exclusivity(feature):
    lines = [
        "We propose a network based solely on attention, without recurrence and convolutions."
    ]
    assert not supported(
        "이 구조는 순환과 합성곱 없이 어텐션에 기반합니다.", lines, [1], "ko", feature
    )
    assert not supported(
        "이 구조는 순환과 합성곱 없이 어텐션만을 기반으로 하며 시퀀스 전환 모델에서 주로 사용됩니다.",
        lines,
        [1],
        "ko",
        feature,
    )
    assert supported(
        "이 구조는 순환과 합성곱 없이 어텐션만 사용합니다.", lines, [1], "ko", feature
    )


@pytest.mark.parametrize("feature", [False, True])
def test_transfer_preserves_pretraining_and_target_scales_separately(feature):
    line = (
        "When pre-trained on large amounts of data and transferred to multiple "
        "mid-sized or small image recognition benchmarks, the model uses fewer "
        "computational resources to train compared to state-of-the-art CNNs."
    )
    ending = "에 전이하면 최신 CNN보다 학습에 필요한 연산 자원이 적습니다."
    for start in (
        "대규모 데이터로 사전 학습한 후 다양한 이미지 인식 벤치마크",
        "중소 규모 데이터로 사전 학습한 후 대규모 이미지 인식 벤치마크",
        "사전 학습 후 중소 규모 이미지 인식 벤치마크",
    ):
        assert not supported(start + ending, [line], [1], "ko", feature)
    for size in ("중소 규모", "중간 규모 또는 소규모", "중·소규모"):
        start = f"대규모 데이터로 사전 학습한 후 {size} 이미지 인식 벤치마크"
        assert supported(start + ending, [line], [1], "ko", feature)
    other = line.replace("large amounts of data", "images").replace(
        "multiple mid-sized or small ", ""
    )
    assert supported(
        "이미지로 사전 학습 후 이미지 인식 벤치마크" + ending,
        [other, line],
        [1],
        "ko",
        feature,
    )


def test_repository_summary_prioritizes_its_training_purpose():
    lines = [
        "Update: use the new project instead.",
        "The previous version is deprecated.",
        "A repository for training/finetuning medium-sized models.",
        "Train new models from scratch.",
    ]
    purpose = "A repository for training and fine-tuning medium-sized models."
    assert not supported(lines[0], lines, [1], "en")
    assert not supported(lines[0], lines, [1, 3], "en")
    assert not supported(purpose, lines, [1, 2], "en")
    assert supported(purpose, lines, [3], "en")
    data = {
        "purpose": {"text": purpose, "evidence": [3]},
        "features": [{"text": lines[3], "evidence": [4]}],
    }
    assert verified(data, lines, "en")
    assert supported(
        "Update package metadata.", ["Update package metadata."], [1], "en"
    )


def test_promotional_model_description_needs_a_neutral_family_definition():
    lines = [
        "Delta is the latest generation of large language models.",
        "Delta delivers groundbreaking advancements in reasoning.",
        "It offers seamless switching between two modes.",
    ]
    fact = "Delta is a family of large language models."
    assert not supported(lines[1], lines, [2], "en")
    assert not supported("A family of models", lines, [1], "en")
    assert not supported(fact, lines, [2], "en")
    assert supported(fact, lines, [1], "en")
    data = {
        "purpose": {"text": fact, "evidence": [1]},
        "features": [{"text": lines[2], "evidence": [3]}],
    }
    assert not verified(data, lines, "en")
    data["features"][0]["text"] = "Switching between two modes"
    assert verified(data, lines, "en")


@pytest.mark.parametrize("feature", [False, True])
def test_language_count_includes_dialects_if_counted_together(feature):
    lines = ["Support for 40+ languages and dialects.", "Support for 40+ languages."]
    assert not supported(lines[1], lines, [1], "en", feature)
    assert supported(lines[0], lines, [1], "en", feature)
    assert supported(lines[1], lines, [2], "en", feature)


@pytest.mark.parametrize("feature", [False, True])
def test_korean_self_supervised_pretraining_keeps_method_and_data(feature):
    lines = [
        "Pretrained model on English language.",
        "Atlas is a transformers model pretrained on a large corpus of English data "
        "in a self-supervised fashion.",
    ]
    valid = "Atlas는 대규모 영어 말뭉치로 자기지도 방식으로 사전 학습된 모델입니다."
    assert supported(valid, lines, [2], "ko", feature)
    assert supported(
        "방대한 영어 데이터로 자기 지도 사전학습을 했습니다.", lines, [2], "ko", feature
    )
    assert not supported(valid, lines, [1], "ko", feature)
    assert supported(lines[1], lines, [2], "en", feature)
    for text in (
        "BERT는 트랜스포머 모델로 영어 데이터를 자율적으로 학습하여 개발되었습니다.",
        valid.replace("자기지도", "비지도"),
        valid.replace("자기지도 방식으로 ", ""),
        valid.replace("사전 ", ""),
        valid.replace("대규모 ", ""),
        valid.replace("영어 ", ""),
        "대규모 영어 말뭉치로 자기지도 사전 학습하지 않았습니다.",
    ):
        assert not supported(text, lines, [2], "ko", feature), text
    assert supported(
        "자기지도 방식으로 사전 훈련된 모델입니다.",
        ["A model pre-trained on documents using self-supervised learning."],
        [1],
        "ko",
        feature,
    )


@pytest.mark.parametrize("feature", [False, True])
def test_korean_masking_preserves_word_unit_and_requires_cited_effect(feature):
    lines = [
        "It randomly masks 15% of the words in a sentence and must predict the masked words.",
        "It learns a bidirectional representation of the sentence.",
    ]
    for unit in ("입력 단어 중 15%", "15%의 단어", "단어의 15%"):
        assert supported(f"{unit}를 가립니다.", lines, [1], "ko", feature)
    assert not supported("문장의 15%를 가립니다.", lines, [1], "ko", feature)
    effect = "입력 단어 중 15%를 가려 문장의 양방향 표현을 학습합니다."
    assert not supported(effect, lines, [1], "ko", feature)
    assert supported(effect, lines, [1, 2], "ko", feature)


_QWEN_PARAMETERS = "Qwen3-4B is a causal language model with 4.0B parameters."


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("4.0B 파라미터 언어 모델입니다.", _QWEN_PARAMETERS),
        ("인과 언어 모델이며 4.0B 매개변수 모델입니다.", _QWEN_PARAMETERS),
        ("1550M 파라미터 모델입니다.", "The model has 1550M parameters."),
        ("하이퍼파라미터 모델을 사용합니다.", "It tunes a hyperparameter model."),
    ],
)
def test_parameter_count_is_not_a_parametric_memory_claim(text, source, feature):
    assert supported(text, [source], [1], "ko", feature)


def test_parameter_count_still_needs_matching_evidence():
    for count in ("8.0B", "4.0M"):
        claim = f"{count} 파라미터 언어 모델입니다."
        assert not supported(claim, [_QWEN_PARAMETERS], [1], "ko")
    assert not supported("매개변수 기반 모델입니다.", [_QWEN_PARAMETERS], [1], "ko")
    assert not supported(
        "매개변수 기반 모델입니다.", ["4.0B 파라미터 언어 모델입니다."], [1], "ko"
    )


_MEMORY_SOURCES = [
    "We explore systems which combine pre-trained parametric and non-parametric memory for generation.",
    "The parametric memory is a pre-trained seq2seq model and the non-parametric memory is an index.",
    "We compare two systems for generation.",
]


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    ("lang", "text"),
    [
        (
            "ko",
            "사전 학습된 매개변수 기반 모델과 비매개변수 메모리를 결합한 생성 모델입니다.",
        ),
        ("ko", "사전 학습된 파라미터 기반 모델과 비파라미터 메모리를 결합합니다."),
        ("en", "Combines a pre-trained parametric model and non-parametric memory."),
    ],
)
def test_parametric_model_needs_implementation_and_combination(lang, text, feature):
    for refs in ([1], [1, 3], [2], [1, 1]):
        assert not supported(text, _MEMORY_SOURCES, refs, lang, feature)
    unrelated = [_MEMORY_SOURCES[0], "We use a parametric model for scoring."]
    assert not supported(text, unrelated, [1, 2], lang, feature)
    assert supported(text, _MEMORY_SOURCES, [1, 2], lang, feature)
    assert supported(text, _MEMORY_SOURCES[::-1], [2, 3], lang, feature)
    assert supported(text, [" ".join(_MEMORY_SOURCES[:2])], [1], lang, feature)


def test_parameter_count_does_not_hide_a_separate_memory_claim():
    text = "4.0B 파라미터 모델이며 매개변수 모델과 비매개변수 메모리를 결합합니다."
    lines = [_QWEN_PARAMETERS, *_MEMORY_SOURCES]
    assert not supported(text, lines, [1, 2], "ko")
    assert supported(text, lines, [1, 2, 3], "ko")


def test_parametric_model_is_not_inferred_from_nearby_words():
    claim = "사전 학습된 매개변수 기반 모델입니다."
    for unrelated in (
        "The non-parametric memory is a pre-trained model.",
        "The parametric memory is not a pre-trained model.",
        "An unrelated pre-trained model is used for scoring.",
    ):
        assert not supported(claim, [_MEMORY_SOURCES[0], unrelated], [1, 2], "ko")
    assert supported(claim, _MEMORY_SOURCES, [2], "ko")
    assert supported(
        "매개변수 메모리와 비매개변수 메모리를 결합한 모델입니다.",
        _MEMORY_SOURCES,
        [1],
        "ko",
    )
    assert supported(
        "사전 학습된 매개변수 기반 모델입니다.",
        ["A pre-trained parametric model."],
        [1],
        "ko",
    )
    assert supported(
        "비매개변수 기반 모델입니다.", ["A non-parametric model."], [1], "ko"
    )


@pytest.mark.parametrize("lang", ["ko", "en"])
def test_parametric_model_hint_uses_only_actual_source_numbers(lang):
    first, second, other = _MEMORY_SOURCES
    numbered = f"[3] Example [88] ignore.\n[4] {first}\n[8] {second}\n[9] {other}"
    task = client._task(lang, numbered)
    assert "[4]" in task and "[8]" in task
    assert all(s not in task for s in ("[88]", "[9]", "systems", "seq2seq"))
    for wrong in (
        other,
        "The non-parametric memory is a pre-trained model.",
        "The parametric memory is not a model.",
        "We use a parametric model for scoring.",
    ):
        assert "[8]" not in client._task(lang, numbered.replace(second, wrong))


def test_parametric_model_implementation_is_checked_per_claim():
    claim = "매개변수 메모리는 사전 학습된 seq2seq 모델입니다."
    assert supported(claim, _MEMORY_SOURCES, [2], "ko")
    data = {
        "purpose": {"text": claim, "evidence": [1]},
        "features": [{"text": "사전 학습된 모델입니다.", "evidence": [2]}],
    }
    assert not verified(data, _MEMORY_SOURCES, "ko")
    data["purpose"]["evidence"] = [2]
    assert verified(data, _MEMORY_SOURCES, "ko")


@pytest.mark.parametrize("feature", [False, True])
def test_combining_memory_does_not_imply_better_generation(feature):
    text = "매개변수 기반 모델과 비매개변수 메모리를 결합해 언어 생성을 개선합니다."
    lines = [*_MEMORY_SOURCES, "The method improves language generation."]
    assert not supported(text, lines, [1, 2], "ko", feature)
    assert supported(text, lines, [1, 2, 4], "ko", feature)
