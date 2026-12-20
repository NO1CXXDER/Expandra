"""요약 평가에서 확인한 의미 손실과 문장 손상을 회귀 시험한다."""

import pytest

from expandra.llm.sanitize import sentences, verified
from expandra.llm.summary import display_text


def check(text, source, lang="en", *, feature=False):
    claim = {"text": text, "evidence": [2]}
    purpose = {
        "text": "텍스트를 색인합니다." if lang == "ko" else "Indexes text.",
        "evidence": [1],
    }
    data = {
        "purpose": purpose if feature else claim,
        "features": [claim] if feature else [],
    }
    return verified(data, ["Indexes text.", source], lang)


@pytest.mark.parametrize("feature", [True, False])
@pytest.mark.parametrize(
    ("text", "source", "lang"),
    [
        ("It is 4 times faster.", "It is up to 4 times faster.", "en"),
        ("4배 빠릅니다.", "It is up to 4 times faster.", "ko"),
        ("Runs in 9 ms.", "Runs in 12 ms.", "en"),
        ("Supports 30 languages.", "Supports 30+ languages.", "en"),
        ("Trains with 12% less data.", "Trains with 12 examples.", "en"),
        ("3배 줄입니다.", "It can reduce usage by 3 times.", "ko"),
        ("It is 2x faster.", "It is at least 2x faster.", "en"),
        ("It is 2x faster.", "It is over 2x faster.", "en"),
        ("It takes 20 ms.", "It takes less than 20 ms.", "en"),
        ("Up to 2x faster with 4 cores.", "2x faster with up to 4 cores.", "en"),
        ("It has 8 layers.", "It has 18 layers.", "en"),
        ("Runs on a single GPU.", "Uses a single 8xA100 node.", "en"),
        ("GPU 한 장을 씁니다.", "Uses one node with 8 GPUs.", "ko"),
        ("GPU 2개가 필요합니다.", "Uses 2 nodes with 4 GPUs each.", "ko"),
        ("새 모델을 자동으로 추가합니다.", "It adds new models.", "ko"),
        ("어휘를 번역합니다.", "Used for machine translation.", "ko"),
        ("단어 단위 번역에 특화됐습니다.", "Used for translation.", "ko"),
        ("다른下游 작업을 지원합니다.", "Supports downstream tasks.", "ko"),
        (
            "이 모델은 …에 사용할 수 있습니다.",
            "You can use it for summarization.",
            "ko",
        ),
        ("...로 미세 조정했습니다.", "Fine-tuned on example data.", "ko"),
        ("Returns a model.", "The module has the following methods:", "en"),
        ("Performs retrieval using dense,", "Dense retrieval.", "en"),
        ("Uses the encoder as a", "Uses the encoder as a base.", "en"),
        ("Uses a text encoder.哪可以", "Uses a text encoder.", "en"),
        ("Compared to G靖", "Compared to an older model.", "en"),
        ("Uses 1.28M-l.", "Uses 1.28M labeled examples.", "en"),
        ("전형적인 모델을 사용합니다.", "Uses a pre-trained model.", "ko"),
    ],
)
def test_reject_damaged_or_unsupported_claim(text, source, lang, feature):
    assert not check(text, source, lang, feature=feature)


@pytest.mark.parametrize(
    ("text", "source", "lang"),
    [
        ("최대 4배 빠릅니다.", "It is up to 4 times faster.", "ko"),
        ("Up to 4x faster.", "Speed improves up to 4 times.", "en"),
        ("3배 줄일 수 있습니다.", "It can reduce usage by 3 times.", "ko"),
        ("30개 이상의 언어를 지원합니다.", "Supports 30+ languages.", "ko"),
        ("Supports 30+ languages.", "Supports 30+ languages.", "en"),
        ("사전 학습된 모델입니다.", "A pre-trained model.", "ko"),
        ("Trained on 680,000 hours.", "Training used 680k hours.", "en"),
        ("Uses 8-bit weights.", "Uses 8-bit weights at up to 4x speed.", "en"),
        ("Accuracy rose by 8%.", "An 8% rise.", "en"),
        ("Uses GPT-2.", "GPT-2 uses 12 layers.", "en"),
        ("20개 초과 언어를 지원합니다.", "Supports more than 20 languages.", "ko"),
        ("It handles audio.", "It handles audio with these settings:", "en"),
        ("It uses up to 2 cores.", "Uses up to 2 cores.", "en"),
        ("GPU 한 장이면 됩니다.", "Uses a single GPU.", "ko"),
        ("Uses 2 GPUs.", "GPU 2개를 사용합니다.", "en"),
        ("It updates automatically.", "Automated updates.", "en"),
        ("단어를 번역합니다.", "Translates individual words.", "ko"),
        ("東京 데이터를 사용합니다.", "Data from 東京.", "ko"),
    ],
)
def test_keep_supported_claim(text, source, lang):
    assert check(text, source, lang)


def test_keep_examples_with_the_claim():
    assert sentences(["Examples (e.g.\ntext, audio). Other uses, i.e. training."]) == [
        "Examples (e.g. text, audio).",
        "Other uses, i.e. training.",
    ]
    assert sentences(["One.", "Two."]) == ["One.", "Two."]


def test_feature_at_exact_length_limit_requires_a_complete_ending():
    prefix = "A" * 110
    text = prefix + " is ready."
    assert len(text) == 120
    assert check(text, text, feature=True)
    assert not check(prefix + " is cut of", text, feature=True)


def test_list_item_can_be_cited_along_with_its_introduction():
    data = {
        "purpose": {"text": "Lists models.", "evidence": [1, 2]},
        "features": [],
    }
    assert verified(data, ["It provides the following methods:", "Lists models."], "en")


@pytest.mark.parametrize(
    ("source", "variant", "preferred"),
    [
        ("Speech recognition model.", "구두 인식", "음성 인식"),
        (
            "It masks 20% of the words and must predict the masked words.",
            "입력 단어 중 20%가 가리고 가린 단어를 예측합니다.",
            "입력 단어 중 20%를 가리고 가린 단어를 예측합니다.",
        ),
        (
            "General-purpose speech recognition.",
            "일반적인 음성 인식 모델",
            "범용 음성 인식 모델",
        ),
        (
            "A transformers model pretrained on text.",
            "트랜스포머 모델로 사전 학습된 모델입니다.",
            "사전 학습된 트랜스포머 모델입니다.",
        ),
        ("Sequences of image patches.", "이미지 풍부한 시퀀스", "이미지 패치 시퀀스"),
        ("Searches dense vectors.", "밀도 벡터", "밀집 벡터"),
        ("Transcribes Korean speech.", "한국어 구두를", "한국어 음성을"),
        (
            "Transferred to small image recognition benchmarks.",
            "이미지 인식 대회에 전이합니다.",
            "이미지 인식 벤치마크에 전이합니다.",
        ),
        ("Pretrained transformers.", "전개 모델", "트랜스포머 모델"),
        ("Pretrained transformers.", "사전 학습된 전개자", "사전 학습된 트랜스포머"),
        ("CPU inference.", "CPU 인ference", "CPU 추론"),
        ("Uses CNNs.", "콜로네럴 네트워크(CNN)", "합성곱 신경망(CNN)"),
        ("Computer vision tasks.", "컴퓨터 비주얼", "컴퓨터 비전"),
        (
            "Models share a common code structure.",
            "동일한 구조를 공유합니다.",
            "동일한 코드 구조를 공유합니다.",
        ),
        ("A transformer model.", "변환기 모델", "트랜스포머 모델"),
        ("Takes image patches.", "이미지 피스", "이미지 패치"),
        ("Named entity recognition.", "명의 엔티티 인식", "개체명 인식"),
    ],
)
def test_display_terms_only_from_cited_text(source, variant, preferred):
    claim = {"text": variant, "evidence": [2]}
    assert display_text(claim, [source, "Other."], "ko") == variant
    assert display_text(claim, ["Other.", source], "ko") == preferred
    assert display_text(claim, ["Other.", source], "en") == variant
    assert claim["text"] == variant


def test_distinguish_network_design_from_code_structure():
    claim = {"text": "동일한 구조를 공유합니다.", "evidence": [1]}
    assert (
        display_text(claim, ["The neural networks share one structure."], "ko")
        == claim["text"]
    )


_ARCHITECTURE = (
    "We propose a network based solely on attention mechanisms, "
    "dispensing with recurrence and convolutions entirely."
)


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    "text",
    [
        "주로 어텐션을 이용하며 순환과 합성곱을 배제합니다.",
        "어텐션만 사용하며 순환과 콜로네이션을 제외합니다.",
        "순환과 합성곱을 어텐션과 함께 사용합니다.",
        "어텐션만 사용하며 순환과 합성곱을 포함합니다.",
        "어텐션만 사용하며 순환과 합성곱을 배제하지 않습니다.",
        "순환은 사용하고 합성곱은 사용하지 않습니다.",
        "순환 없이 합성곱을 사용합니다.",
        "기술명은 어텐션만 사용하는 구조/방법입니다.",
        "어텐션 메커니즘으로 번역 모델을 개선합니다.",
        "어텐션만 사용해 번역 모델을 개선합니다.",
    ],
)
def test_korean_exclusions_and_unsupported_results(text, feature):
    assert not check(text, _ARCHITECTURE, "ko", feature=feature)


@pytest.mark.parametrize(
    "text",
    [
        "순환과 합성곱을 사용하지 않고 어텐션만으로 구성한 구조입니다.",
        "어텐션 메커니즘에만 의존하고 순환과 합성곱을 제외합니다.",
        "합성곱과 순환 없이 오직 어텐션으로 작동합니다.",
        "트랜스포머는 어텐션만 사용하는 신경망입니다.",
    ],
)
def test_korean_exclusive_scope(text):
    assert check(text, _ARCHITECTURE, "ko")


def test_keep_actual_competitions_in_benchmark_descriptions():
    claim = {"text": "이미지 인식 대회입니다.", "evidence": [1]}
    lines = ["An image recognition competition using image recognition benchmarks."]
    assert display_text(claim, lines, "ko") == claim["text"]


def test_lower_compute_without_the_original_comparison_is_misleading():
    line = "It uses fewer computational resources compared to convolutional networks."
    assert not check("적은 컴퓨팅 자원이 필요합니다.", line, "ko")
    assert not check("기존 모델보다 연산량이 적습니다.", line, "ko")
    assert check("합성곱 신경망보다 적은 컴퓨팅 자원이 필요합니다.", line, "ko")
    assert check("연산량이 적습니다.", "The computational cost is low.", "ko")


_TRANSFER_COST = (
    "When pre-trained on large amounts of data and transferred to small image "
    "classification tasks, the model performs well compared to state-of-the-art "
    "convolutional networks while requiring substantially fewer computational "
    "resources to train."
)


@pytest.mark.parametrize("feature", [False, True])
@pytest.mark.parametrize(
    "claim",
    [
        "대규모 데이터에 사전 학습된 후, 중간 규모 또는 소규모 이미지 인식 벤치마크로 이전하여 "
        "훨씬 적은 컴퓨테이셔널 리소스로 훈련 가능",
        "최신 합성곱 신경망보다 연산 자원이 적게 듭니다.",
        "사전 학습 후 전이하면 기존 모델보다 계산량이 적습니다.",
        "사전 학습 후 전이하면 CNN보다 적은 컴퓨팅 리소스가 필요합니다.",
        "사전 학습 후 전이하면 최신 CNN이 트랜스포머보다 적은 연산 자원을 사용합니다.",
    ],
)
def test_compute_comparison_needs_its_baseline_and_conditions(claim, feature):
    assert not check(claim, _TRANSFER_COST, "ko", feature=feature)


@pytest.mark.parametrize(
    "comparison",
    [
        "최신 합성곱 신경망보다 훨씬 적은 컴퓨테이셔널 리소스로 학습합니다.",
        "최신 CNN보다 더 적은 연산 자원이 필요합니다.",
        "최신 합성곱 신경망과 비교해 계산 자원이 적게 듭니다.",
    ],
)
def test_supported_transfer_comparison(comparison):
    text = "대규모 데이터로 사전 학습 후 소규모 이미지 분류에 전이하면 " + comparison
    assert check(text, _TRANSFER_COST, "ko", feature=True)


def test_reduced_compute_must_come_from_the_cited_sentence():
    claim = "합성곱 신경망보다 적은 연산 자원이 필요합니다."
    assert not check(claim, "A model for image classification.", "ko")
    for relation in ("more", "no fewer"):
        source = f"It uses {relation} computational resources compared to CNNs."
        assert not check(claim, source, "ko")
    assert not check("사전 학습된 트랜스포머입니다.", "It is a Transformer.", "ko")


def test_qualifier_applies_only_to_cited_component():
    assert check(
        "어텐션과 합성곱을 결합합니다.",
        "It uses not only attention but also convolutions.",
        "ko",
    )
    assert check("주로 어텐션을 씁니다.", "It relies mainly on attention.", "ko")
    assert check(
        "어텐션과 합성곱을 함께 씁니다.", "It uses attention and convolutions.", "ko"
    )
    assert check(
        "주로 어텐션을 씁니다.",
        "Trained solely on text, it mainly uses attention.",
        "ko",
    )
    assert not check("합성곱을 사용합니다.", "It uses attention.", "ko")
    assert not check("어텐션을 사용합니다.", "It uses convolutions.", "ko")
    assert check("번역 모델입니다.", "A translation model.", "ko")


@pytest.mark.parametrize(
    ("claim", "insufficient", "support", "lang"),
    [
        (
            "패치를 직렬로 처리합니다.",
            "Takes a sequence of patches.",
            "Processes patches serially.",
            "ko",
        ),
        (
            "고성능 검색을 지원합니다.",
            "Searches on GPU.",
            "High-performance search.",
            "ko",
        ),
        (
            "대용량 처리에 최적화된 구조입니다.",
            "Processes large sets.",
            "Optimized for large sets.",
            "ko",
        ),
        (
            "Aligns image and text representations.",
            "Trained on image and text pairs.",
            "Learns image-text alignment.",
            "en",
        ),
        (
            "Runs on low-power devices.",
            "Runs on CPU.",
            "Runs on low-power devices.",
            "en",
        ),
        ("No cloud transfer.", "Processes audio locally.", "No cloud transfer.", "en"),
        (
            "번역에 효과적입니다.",
            "Effective when fine-tuned for translation.",
            "Effective for translation.",
            "ko",
        ),
        (
            "특이한 구조입니다.",
            "A task-specific architecture.",
            "An unusual architecture.",
            "ko",
        ),
    ],
)
def test_only_cited_lines_can_support_claim(claim, insufficient, support, lang):
    data = {"purpose": {"text": claim, "evidence": [1]}, "features": []}
    assert not verified(data, [insufficient, support], lang)
    data["purpose"]["evidence"] = [2]
    assert verified(data, [insufficient, support], lang)


@pytest.mark.parametrize(
    ("text", "source", "lang"),
    [
        ("패치 시퀀스를 입력합니다.", "Takes a sequence of patches.", "ko"),
        ("직렬화 형식입니다.", "A serialization format.", "ko"),
        ("특정 과제에 맞춘 구조입니다.", "A task-specific architecture.", "ko"),
        (
            "미세 조정하면 번역에 효과적입니다.",
            "Effective when fine-tuned for translation.",
            "ko",
        ),
        ("이 모델은 문서를 요약합니다.", "Summarizes documents.", "ko"),
        ("The model summarizes documents.", "Summarizes documents.", "en"),
    ],
)
def test_supported_tasks_and_conditions(text, source, lang):
    assert check(text, source, lang)


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("문서는 모델의 기능을 설명합니다.", "ko"),
        ("This README describes a model.", "en"),
    ],
)
def test_document_description_is_not_a_purpose(text, lang):
    assert not check(text, "The model summarizes articles.", lang)


def test_heading_and_truncated_sentence_are_not_evidence():
    data = {
        "purpose": {"text": "An official model CLI.", "evidence": [1, 2]},
        "features": [],
    }
    lines = ["Our official model is", "Verify", "An official model CLI."]
    assert not verified(data, lines, "en")
    data["purpose"]["evidence"].append(3)
    assert verified(data, lines, "en")


@pytest.mark.parametrize(
    ("source", "overstatement", "qualified", "lang"),
    [
        (
            "It surpasses earlier models in fast mode.",
            "It surpasses earlier models.",
            "It surpasses earlier models in fast mode.",
            "en",
        ),
        (
            "It can reduce GPU memory requirements.",
            "It achieves lower memory usage.",
            "It can reduce GPU memory usage.",
            "en",
        ),
        (
            "It can reduce GPU memory requirements.",
            "It reduces GPU memory usage.",
            "It may reduce GPU memory usage.",
            "en",
        ),
        (
            "Tested without using the original 32 labeled examples.",
            "Tested without using any labeled examples.",
            "Tested without the original 32 labeled examples.",
            "en",
        ),
        (
            "Models trained on either English-only or multilingual data.",
            "영어만 또는 다국어 데이터로 훈련되어 다양한 언어를 지원합니다.",
            "영어 전용 또는 다국어 데이터로 훈련했습니다.",
            "ko",
        ),
    ],
)
def test_preserve_scope_of_performance_and_training(
    source, overstatement, qualified, lang
):
    assert not check(overstatement, source, lang, feature=True)
    assert check(qualified, source, lang, feature=True)


def test_training_languages_do_not_imply_translation_support():
    data = {
        "purpose": {
            "text": "다국어 모델은 음성 인식과 번역을 수행합니다.",
            "evidence": [1],
        },
        "features": [],
    }
    lines = [
        "The models were trained on either English-only or multilingual data.",
        "Multilingual models were trained for speech recognition and translation.",
    ]
    assert not verified(data, lines, "ko")
    data["purpose"]["evidence"].append(2)
    assert verified(data, lines, "ko")


@pytest.mark.parametrize(
    ("claim", "unrelated", "support", "lang"),
    [
        ("오프라인 처리", "Processes audio locally.", "Works offline.", "ko"),
        ("검색 효율을 높입니다.", "Uses a GPU.", "Improves search efficiency.", "ko"),
        ("향상된 정확도를 제공합니다.", "Uses a GPU.", "Improved accuracy.", "ko"),
        (
            "Boosts accuracy.",
            "Predicts adjacent sentences.",
            "Improves accuracy.",
            "en",
        ),
        (
            "A faster engine.",
            "Faster-example uses a fast engine.",
            "A faster engine.",
            "en",
        ),
    ],
)
def test_implementation_does_not_prove_benefits(claim, unrelated, support, lang):
    assert not check(claim, unrelated, lang)
    assert check(claim, support, lang)
