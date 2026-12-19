"""요약 평가에서 확인한 의미 손실과 문장 손상을 회귀 시험한다."""

import pytest

from expandra.llm.sanitize import sentences, verified
from expandra.llm.summary import display_text


def check(text, source, lang="en", *, feature=False):
    claim = {"text": text, "evidence": [2]}
    purpose = {
        "text": "검색합니다." if lang == "ko" else "Indexes text.",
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
        ("Searches dense vectors.", "밀도 벡터", "밀집 벡터"),
        ("Computer vision tasks.", "컴퓨터 비주얼", "컴퓨터 비전"),
    ],
)
def test_display_terms_only_from_cited_text(source, variant, preferred):
    claim = {"text": variant, "evidence": [2]}
    assert display_text(claim, [source, "Other."], "ko") == variant
    assert display_text(claim, ["Other.", source], "ko") == preferred
    assert display_text(claim, ["Other.", source], "en") == variant
    assert claim["text"] == variant
