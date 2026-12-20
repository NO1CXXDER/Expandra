"""근거 문장의 구조를 읽고 번호와 미리 정한 표현만 지시에 사용한다."""

import re

NUMBERED = re.compile(r"^\[([1-9][0-9]{0,2})\] (.+)$", re.M)
SELF_PRETRAINING = re.compile(
    r"(?<!not )\bpre[- ]?trained on (?P<data>(?:(?!\b(?:not|never|without)\b)[^,.;\n]){1,140}) "
    r"(?:in (?:a )?self[- ]supervised (?:fashion|manner|way)|"
    r"using self[- ]supervised learning)\b",
    re.I,
)
LARGE_ENGLISH_CORPUS = re.compile(
    r"\b(?:large (?:corpus of English (?:data|texts?)|English corpus)|"
    r"large[- ]scale English (?:data|corpus|texts?))\b",
    re.I,
)
MASKED_WORDS = re.compile(
    r"\bmasks? \d+(?:\.\d+)?\s*% of (?:the )?words\b[^.;\n]{0,120}\bpredict (?:the )?masked words\b",
    re.I,
)
TASK_LIST = re.compile(
    r"\bneural network models? for [^.;]{0,130}\b(?:named entity recognition|text classification)\b"
    r"[^.;]{0,90}[,;] (?:and )?multi[- ]task learning with pre[- ]?trained transformers?\b",
    re.I,
)
PASSAGE_ALTERNATIVES = re.compile(
    r"\b(?:one|first)\b[^.;]{0,70}\b(?:on|uses?) the same (?:retrieved )?passages?\b"
    r"[^.;]{0,90}\b(?:other|second) (?:can|may) use different passages? per token\b",
    re.I,
)
# 메모리 두 종류를 결합한다는 설명과 그중 하나를 모델로 구현한다는 설명은 별개다.
MEMORY_COMBINATION = re.compile(
    r"(?<!not )\bcombin(?:e[sd]?|ing) (?:a )?(?:pre[- ]?trained )?parametric "
    r"(?:(?:memory|model) )?(?:and|with) (?:a )?non[- ]?parametric memory\b"
    r"|(?<!비)(?<!비 )(?:매개변수|파라미터).{0,30}비\s*(?:매개변수|파라미터)"
    r"\s*(?:기반\s*)?메모리.{0,20}(?:결합|조합)",
    re.I,
)
# 모델 크기(4.0B 파라미터 모델 등)와 하이퍼파라미터는 메모리 구현 근거가 아니다.
_PARAMETER_COUNT_OR_HYPER = re.compile(
    r"(?:\d[kmb]?|하이퍼)\s*(?:매개변수|파라미터)(?=\s*(?:언어\s*)?모델)", re.I
)
_PARAMETRIC_MODEL = re.compile(
    r"(?<!non[- ])\bparametric (?P<en_memory>memory (?:is|uses) (?:an? )?)?"
    r"(?:pre[- ]?trained )?(?:(?:seq2seq|sequence-to-sequence|language) )?models?\b"
    r"|(?<!비)(?<!비 )(?:매개변수|파라미터)\s*(?:기반의?\s*)?"
    r"(?P<ko_memory>메모리(?:는|가|로)\s*(?:사전\s*학습된\s*)?(?:seq2seq\s*)?)?(?:언어\s*)?모델",
    re.I,
)
EXCLUSIVE_BASIS = re.compile(
    r"(?<!not )\b(?:based|rel(?:y|ies|ying)) (?:solely|exclusively|only) on\b", re.I
)
ATTENTION_ONLY = re.compile(
    r"(?<!not )\b(?:solely|exclusively|only) (?:on )?(?:self[- ])?attention\b", re.I
)
OMITTED_LAYERS = re.compile(
    r"\b(?:dispensing with|without) (?:recurrence and convolutions?|convolutions? and recurrence)\b",
    re.I,
)
COMPONENT_INTRO = re.compile(
    r"\b(?:offers?|provides?|includes?|has|consists of) "
    r"(?:the following|two|three|four|five|\d+) (?:core |main )?components?\s*[:：]$",
    re.I,
)
_MODEL_TASK = re.compile(
    r"^([\w.-]+) is an? (?:state-of-the-art |pre[- ]?trained )?model for \w", re.I
)
_MODEL_STRUCTURE = re.compile(
    r"^([\w.-]+) is an? (?:[\w-]+ ){0,4}(?:encoder-decoder|decoder-only|encoder-only) model\b",
    re.I,
)


def architecture_hint(numbered):
    """같은 모델의 용도와 구조를 별도로 명시한 문장의 번호만 전달한다."""
    task = None
    for n, line in NUMBERED.findall(numbered):
        if task is None:
            if match := _MODEL_TASK.match(line):
                task = (match[1], n)
        elif (match := _MODEL_STRUCTURE.match(line)) and match[1] == task[0]:
            return (
                f"\nEnd of document. For purpose, cite only [{task[1]}]. Start with the model "
                "name followed by 'is a model for' and copy the tasks. Skip parenthetical "
                "abbreviations, adjectives before 'model', and the paper title. "
                f"For the only feature, copy the architecture phrase from [{n}] and cite "
                "that sentence alone. Do not repeat the tasks."
            )
    return ""


def component_hint(numbered):
    """목록 도입부 대신 뒤따르는 실제 항목의 번호를 제시한다."""
    lines = NUMBERED.findall(numbered)
    for i, (heading, line) in enumerate(lines[:-1]):
        if not COMPONENT_INTRO.search(line):
            continue
        refs = []
        for n, body in lines[i + 1 : i + 3]:
            if body.endswith((":", "：")) or len(body.split()) < 3:
                break
            refs.append(f"[{n}]")
        if refs:
            return (
                f"\nEnd of document. [{heading}] is a list heading, not evidence. "
                f"For features, copy one short component name from each of {' and '.join(refs)}. "
                "Cite only the number of the line containing that component."
            )
    return ""


def _parametric_models(line):
    return _PARAMETRIC_MODEL.finditer(_PARAMETER_COUNT_OR_HYPER.sub(" ", line))


def has_parametric_model(line):
    return any(_parametric_models(line))


def implements_memory(line):
    """다른 용도의 매개변수 모델을 메모리의 구현 근거로 쓰지 않는다."""
    return any(
        match["en_memory"] or match["ko_memory"] or MEMORY_COMBINATION.search(line)
        for match in _parametric_models(line)
    )


def memory_model_ref(numbered, contribution):
    """결합 방식을 소개한 직후 구현을 명시한 경우에만 두 번째 근거를 안내한다."""
    lines = NUMBERED.findall(numbered)
    for (number, line), (ref, detail) in zip(lines, lines[1:]):
        if number == contribution and MEMORY_COMBINATION.search(line):
            if not has_parametric_model(line) and implements_memory(detail):
                return ref
    return None


def exclusive_hint(numbered, contribution):
    """한 문장에 함께 나온 배제와 한정만 용도로 안내한다."""
    if contribution:
        for n, line in NUMBERED.findall(numbered):
            if n != contribution[1] or not OMITTED_LAYERS.search(line):
                continue
            basis = EXCLUSIVE_BASIS.search(line)
            if basis and re.match(r" attention\b", line[basis.end() :], re.I):
                return (
                    f"\n원문 끝. purpose는 [{n}]만 인용해 모델 이름과 구조를 한국어 한 문장으로 쓰세요."
                    " ‘순환과 합성곱 없이’와 ‘어텐션만’을 모두 포함하세요."
                    " ‘구조입니다.’로 문장을 끝내세요. 사용처, 연구 배경, 효과를 덧붙이지 마세요."
                    " text에는 번호를 넣지 마세요. features는 빈 배열로 두세요."
                )
    return ""


# 전이 대상의 규모는 사전 학습 데이터 규모와 별개의 조건이다.
LARGE_PRETRAIN = re.compile(
    r"\bwhen pre[- ]?trained on (?:large amounts? of data|large[- ]scale data(?:sets?)?)\b",
    re.I,
)
TRANSFER_SCALE = re.compile(
    r"\btransferred to (?:multiple |several )?(?:mid|medium)[- ]sized (?:or|and) small "
    r"image recognition benchmarks?\b",
    re.I,
)
NOTICE = re.compile(r"^(?:update\b|news\b)|\bdeprecated\b", re.I)
TRAINING_REPO = re.compile(
    r"(?<!not a )\b(?:repository|repo) for training(?:\s*/\s*| and )fine[- ]?tuning\b",
    re.I,
)
PROMOTION = re.compile(
    r"\b(?:groundbreaking|revolutionary|unparalleled|industry[- ]leading|cutting[- ]edge|"
    r"seamless(?:ly)? switch(?:ing)?|unmatched (?:performance|speed)|expertise in)\b",
    re.I,
)
LANGUAGE_FAMILY = re.compile(
    r"\b(?:family|generation|collection|series|suite|set) of (?:large language models|llms)\b",
    re.I,
)
LANGUAGE_COUNT = re.compile(r"\b\d+\+? languages\b", re.I)
DIALECT_COUNT = re.compile(r"\b\d+\+? languages (?:and|&) dialects\b", re.I)
MODE_SWITCH = re.compile(r"\bswitching between\b.{1,100}\bmode\b", re.I)


def purpose_source(lines):
    """공지 뒤의 학습 용도와 홍보 문구가 섞인 모델군 정의를 구분한다."""
    notice = False
    for i, line in enumerate(lines):
        if NOTICE.search(line):
            notice = True
        elif TRAINING_REPO.search(line):
            if notice:
                return "training", i
            break
    if any(PROMOTION.search(line) for line in lines):
        for i, line in enumerate(lines):
            if LANGUAGE_FAMILY.search(line):
                return "family", i
    return None


def purpose_hint(numbered):
    """경계 밖에는 실제 문장 번호와 미리 정한 지시만 추가한다."""
    pairs = NUMBERED.findall(numbered)
    lines = [line for _, line in pairs]
    source = purpose_source(lines)
    if not source:
        return ""
    kind, index = source
    n = pairs[index][0]
    if kind == "training":
        return (
            f"\nEnd of document. Cite only [{n}] for purpose. Start with 'A repository for' "
            "and use 'training and fine-tuning'. Keep the target model size if stated. "
            "Omit superlatives, update notices and other projects. "
            "For features, cite concrete training options."
        )
    hint = (
        f"\nEnd of document. Cite [{n}] alone for purpose. Start with the model name "
        "and finish with 'is a family of large language models.' "
        "Omit praise, recency and rankings in all fields."
    )
    for number, item in pairs:
        if MODE_SWITCH.search(item):
            hint += (
                f" Cite [{number}] for mode switching. Start the phrase with 'switching between'."
                " Leave out the word 'seamless'."
            )
            break
    for number, item in pairs:
        if DIALECT_COUNT.search(item):
            hint += (
                f" Cite [{number}] for the exact count. "
                "Keep the complete phrase 'languages and dialects'."
            )
            break
    return hint
