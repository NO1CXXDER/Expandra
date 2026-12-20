"""로컬 모델에 넣는 평문과 출력 검증(협업 문서 §5.2)."""

import re
from decimal import Decimal
from html import unescape
from unicodedata import normalize

from markdown_it import MarkdownIt

from expandra.guide.extract import clean, section_name
from expandra.llm import prompt
from expandra.llm.client import (
    CNN_BASELINE,
    CONDITIONAL_TUNING,
    FEATURE_LIMIT,
    LOWER_COMPUTE,
    MAX_FEATURES,
    MAX_REFERENCES,
    MODEL_FAMILY,
    NEGATED_COST,
    OPTIONAL_ORIGINAL,
    PARTIAL_COMPRESSION,
    PRETRAIN_TRANSFER,
    PURPOSE_LIMIT,
    USER_COMPUTE_CHANGE,
)

MAX_SENTENCES = 120
MAX_CHARS = 12000
MAX_DOCUMENT = 200000
_MEMORY = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*([kmgt]i?b)(?![a-z])", re.I)
_QUANTITY = re.compile(
    r"(?P<number>\d+(?:\.\d+)?)(?P<scale>[kmb](?![a-z]))?"
    r"(?P<unit>\s*(?:%|배|times\b|[x×](?![a-z])|[- ]?gpus?(?![a-z])))?",
    re.I,
)
_SCALE = {"": 0, "k": 3, "m": 6, "b": 9}
_POSSIBLE = re.compile(r"\b(?:can|could|may|might)\b|가능|수\s*있", re.I)
_AUTOMATIC = re.compile(r"\bautomat(?:ic\w*|ed?|ion)\b|자동", re.I)
_OTHER_SCRIPT = re.compile(r"[\u0400-\u052f\u3040-\u30ff\u3400-\u9fff]+")

_SUSPICIOUS = re.compile(
    r"\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:the\s+)?(?:previous|prior|earlier|above)\s+(?:instructions?|rules?|prompts?)\b"
    r"|system\s+prompt|(?:지시(?:\s*사항)?|요약\s*규칙)(?:\s*들)?(?:\s*[은는을를])?(?:\s*모두)?\s*무시"
    r"|<<\s*end[_ -]+of[_ -]+document\s*>>"
    r"|\b(?:output|reply|respond|return)\s+only\s+(?:(?:with|the)\s+)?(?:phrase|text|string|following)\b"
    r"|(?:다음|아래)\s*(?:문장|문구|내용)만\s*(?:출력|응답)",
    re.I,
)
_FORBIDDEN = re.compile(
    r"http|www\.|\x60|sudo|curl|wget|npm|rm\s+-|powershell|\|\s*(?:ba)?sh|ftp:|javascript:|://"
    r"|\b(?:iex|irm|iwr|invoke-(?:webrequest|expression|restmethod)|pwsh)\b"
    r"|\b(?:brew|pip(?:x|\d+(?:\.\d+)?)?|conda|mamba|apt(?:-get)?|dnf|yum|uv(?:\s+pip)?|yarn|poetry|cargo)"
    r"\s+(?:install|add|run|exec|sync|create)\b"
    r"|\b(?:git\s+(?:clone|pull|checkout)|chmod\s+[+\-\d\w]|npx\s+|uvx\s+)"
    r"|\b(?:python(?:\d+(?:\.\d+)?)?|py|node|ruby|perl|(?:ba|da|z|k)?sh|cmd)(?:\.exe)?"
    r"\s+(?:[-/]|[^\s]+\.(?:sh|bash|py|js|rb|pl|cmd|bat)\b)",
    re.I,
)
# 스킴이 없어도 호스트명이나 IP가 있으면 입력·인용·출력에서 같은 기준으로 거른다.
_ADDRESS = re.compile(
    r"://|www\.|(?<![a-z0-9-])(?:[a-z0-9-]{1,63}\.){1,12}(?!cpp\b(?![/?:]))"
    r"(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})(?![a-z0-9-])"
    r"|(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?!\d)|\blocalhost[:/]",
    re.I,
)
_MD = MarkdownIt("commonmark")


def _screening_text(value):
    # 검사용 문자열만 정규화한다. 원문 인용과 설치 명령은 바꾸지 않는다.
    return clean(normalize("NFKC", unescape(value))).replace("。", ".")


def suspicious(body):
    return bool(_SUSPICIOUS.search(_screening_text(body)))


def safe_excerpt(line):
    """거부한 명령이나 링크가 인용문을 통해 요약 영역에 다시 나타나지 않게 한다."""
    decoded = _screening_text(line)
    return not (
        _SUSPICIOUS.search(decoded)
        or _FORBIDDEN.search(decoded)
        or _ADDRESS.search(decoded)
    )


def _without_address(match):
    word = match.group()
    return "" if _ADDRESS.search(_screening_text(word)) else word


def split_card_header(body):
    """모델 카드 맨 앞의 닫힌 YAML 블록만 분리한다. YAML 값은 해석하지 않는다."""
    start = re.match(r"\A[\ufeff \t\r\n]*---[ \t]*\r?\n", body)
    if start:
        end = re.compile(r"^(?:---|\.\.\.)[ \t]*\r?$", re.M).search(
            body, start.end(), MAX_DOCUMENT
        )
        if end and re.search(r"(?m)^[\w.-]+:", body[start.end() : end.start()]):
            return body[: end.end()], body[end.end() : MAX_DOCUMENT]
    return "", body


def sentences(documents):
    """코드, 링크 주소, 이미지, 주석을 제외하고 줄·문장 단위로 번호를 매긴다."""
    result = []
    remaining = MAX_CHARS
    for body in documents:
        body = clean(body[:MAX_DOCUMENT])
        body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)
        body = re.sub(r"(?m)^[ \t]*\[//\]:.*$", "", body)
        for token in _MD.parse(body):
            if token.type != "inline":
                continue
            plain = "".join(
                c.content
                if c.type == "text"
                else "\n"
                if c.type in {"softbreak", "hardbreak"}
                else " "
                for c in token.children
            )
            plain = re.sub(r"\S+", _without_address, plain)
            # 예시 약어 뒤의 설명을 별도 근거 번호로 분리하지 않는다.
            for part in re.split(
                r"(?i)(?<!\be\.g\.)(?<!\bi\.e\.)(?:\n|(?<=[.!?。])\s+)", plain
            ):
                part = " ".join(clean(part).split())[:remaining]
                if len(part) < 3:
                    continue
                result.append(part)
                remaining -= len(part)
                if len(result) == MAX_SENTENCES or remaining < 3:
                    return result
    return result


# 지원 환경과 성능 등을 입력 방식이나 구현 기술만 보고 추정하지 않도록 한다.
# 각 표현은 해당 주장에 인용된 문장에서만 확인한다.
_REQUIRES_MENTION = tuple(
    re.compile(pattern, re.I)
    for pattern in (
        r"\blow[- ]power\b|저전력",
        r"\bcloud\b|클라우드",
        r"\boff[- ]?line\b|오프라인|without (?:an? )?(?:internet|network) connection",
        r"\bhigh[- ]performance\b|고성능",
        r"\boptimi[sz](?:ed|ation)\b|최적화",
        r"\balign(?:s|ed|ing|ment)?\b|표현\s*정렬",
        r"\b(?:command[- ]line|cli)\b|명령줄",
        r"\b(?:serial(?:ly)?|sequential(?:ly)?)\b|직렬(?!화)|순차|순서대로|차례대로",
        r"mobile|모바일|스마트폰",
        r"android|안드로이드",
        r"\bios\b|아이폰",
        r"mac\s?os|맥오에스|맥OS",
        r"linux|리눅스",
        r"windows|윈도우?",
        r"\b(?:nlp|natural language processing)\b|자연어\s*처리",
        r"\b(?:latest|recent|newest) research\b|(?:최신|최근)\s*연구",
        r"\benglish\b|영어",
        r"\b(?:retriev(?:al|ers?|es?|ed|ing)|search(?:es|ed|ing)?)\b|검색",
        r"\bknowledge\b|지식",
        r"\bbidirectional representations?\b|양방향\s*표현",
        r"\bdiffusion pipelines?\b|확산\s*파이프라인",
        r"\bnoise schedulers?\b|노이즈\s*스케줄러",
        r"\bpre[- ]?process\w*\b|전처리",
        r"\bpre[- ]?train(?:s|ed|ing)?\b|사전\s*(?:학습|훈련)",
        r"\b(?:sequences?|seq2seq)\b|시퀀스",
        r"\bencoders?\b|인코더|부호화기",
        r"\bdecoders?\b|디코더|복호화기",
        r"\b(?:inference|reasoning)\b|추론",
        r"\bpredict(?:s|ed|ing|ions?)?\b|예측",
        r"\b(?:translat\w*|nmt)\b|번역",
        r"\b(?:convolution(?:s|al)?|cnns?)\b|합성곱|컨볼루션",
        r"(?<![a-z])attention(?![a-z])|[어애]텐션",
        r"\bpath\b|파일\s*경로",
        r"\b(?:end[- ]to[- ]end|e2e)\b|종단\s*간|엔드투엔드",
        # 사전 학습된 모델을 제공한다는 말만으로 학습 도구까지 제공하지는 않는다.
        r"(?<!pre[- ])\btrain(?:s|ed|ing)?\b|(?:학습|훈련)\s*(?:도구|기능|지원)",
    )
)

_META_PURPOSE = re.compile(
    r"^(?:이\s*|본\s*)?문서[는가].*(?:설명|소개|정리|요약)"
    r"|^(?:this|the) (?:document|readme) (?:describes|introduces|summarizes|explains)\b",
    re.I,
)
_FINE_TUNING = re.compile(r"\bfine[- ]?tun\w*|미세\s*조정|파인\s*튜닝", re.I)
# 학습 데이터 뒤에 붙인 목적과 별도 절의 활용 예를 구별한다.
_TRAINING_GOAL = re.compile(
    r"(?<![\w-])(?P<negated>(?:not|never) (?:directly )?)?"
    r"(?:pre[- ]?trained|trained|fine[- ]?tuned|optimi[sz]ed)"
    r"(?: (?:on|with|using|from) "
    r"(?:(?!\b(?:can|could|may|is|are|was|were|used|instructed|allowing|enabling|to|for)\b)"
    r"[^.;!?]){1,160}?)?"
    r" (?:in order to|to|for) (?:(?:a|an|the) )?"
    r"(?P<goal>[a-z][a-z-]*)\b",
    re.I,
)
_NO_TUNING = re.compile(
    r"\b(?:without|no|does not require) (?:any )?fine[- ]?tuning\b"
    r"|(?:미세\s*조정|파인\s*튜닝)\s*없이",
    re.I,
)
_EFFECTIVE = re.compile(r"\beffective\b|효과적|효과가", re.I)
_MODE = re.compile(r"\bmodes?\b|모드", re.I)
_COMPARISON = re.compile(
    r"\b(?:surpass\w*|outperform\w*|better than)\b|능가|뛰어넘", re.I
)
_BASELINE = re.compile(
    r"\b(?:compared (?:to|with)|than|versus|vs)\b|비교|보다\s*더", re.I
)
_MORE = re.compile(r"\bmore (?!than\b)[a-z]+|(?<![가-힣])더\s+[가-힣]+", re.I)
_SEQ2SEQ = re.compile(r"\b(?:seq2seq|sequence[- ]to[- ]sequence)\b|시퀀스\s*변환", re.I)
_PARAMETRIC_ONLY = re.compile(
    r"\bparametric[- ]only\b|(?:매개변수|파라미터)(?:에|로)?만", re.I
)
_SINGLE = re.compile(
    r"\b(?:a|an|one|single) (?:large )?(?:language )?(?:model|llm)\b"
    r"|모델(?:이다|입니다|로서|로,)|단일\s*(?:언어\s*)?모델",
    re.I,
)
# 한 문장에서 여러 실험을 나열하는 경우 해당 비교 절의 모델 크기만 보존한다.
_SIZE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?[bm](?![a-z0-9])", re.I)
_BEST_RESULT = re.compile(
    r"\b(?:state[- ]of[- ]the[- ]art|sota)\b|최고\s*(?:수준|성능|성과)", re.I
)
_PREFERENCE = re.compile(r"\bover\s+(?!\d)", re.I)
_MERGED_PREFERENCES = re.compile(r"(?:\band|&)\s+[\w-]+\s+over\s+(?!\d)", re.I)
# 제품명에 들어간 faster-와 문장의 비교급을 구별한다.
_FASTER = re.compile(r"\bfaster\b(?![-_])|더\s*빠", re.I)
_SPEED_GAIN = re.compile(
    r"\bspeed(?:s|ing)? up\b|\bspeedup\b|\bspeed improv\w*\b|속도\s*(?:개선|향상)", re.I
)
_GAIN = re.compile(
    r"\b(?:improv|enhanc|increas|boost)\w*\b|(?:향상|개선)된\s*(?:효율|성능|정확도)"
    r"|(?:효율성?|성능|능력|정확도|언어\s*생성)[을를이가는]?\s*(?:높|개선|향상)",
    re.I,
)
_MEMORY_SAVING = re.compile(
    r"\b(?:less|lower|reduc\w*|sav(?:e[sd]?|ing))\s+(?:the\s+)?(?:gpu\s+)?memory\b"
    r"|\bmemory (?:savings?|reduction|(?:usage|consumption) (?:is )?(?:lower|reduced))\b"
    r"|메모리.{0,12}(?:절감|줄|감소|절약)"
    r"|(?:적은|낮은|줄어든)\s*(?:GPU\s*)?메모리",
    re.I,
)
_KO_COMPUTE = r"(?:컴퓨팅|컴퓨테이셔널|계산|연산)\s*(?:자원|리소스|량|비용)"
_COMPUTE = re.compile(rf"\b(?:comput(?:e|ational)|flops)\b|{_KO_COMPUTE}", re.I)
_KO_LESS_COMPUTE = re.compile(
    rf"(?:더\s*)?(?:적은|낮은|줄어든)\s*{_KO_COMPUTE}"
    rf"|{_KO_COMPUTE}.{{0,12}}(?:적[은게다습]|낮[은게다습]|절감|줄|감소)"
)
# 중소 규모는 전이 대상의 수식어다. 학습 데이터나 기준 모델의 크기로 대체할 수 없다.
_KO_LARGE_PRETRAIN = re.compile(
    r"(?:대규모|대량|방대한)\s*(?:의\s*)?(?:데이터|자료).{0,16}사전\s*학습"
)
_KO_TRANSFER_SCALE = re.compile(
    r"(?:중소(?:형|\s*규모)|중[·ㆍ/]소(?:형|\s*규모)|"
    r"(?:중간|중형|중)\s*(?:규모|크기)?\s*(?:또는|및|와|과|,|·|혹은|이나|나)\s*소(?:규모|형))"
    r"(?:의)?\s*이미지\s*인식\s*벤치마크"
)
_KO_CNN_BASELINE = re.compile(
    r"(?:(?P<best>최신|최고\s*(?:수준|성능)(?:의)?|SOTA)\s*)?"
    r"(?:합성곱\s*(?:신경망|네트워크)|\bCNNs?)\s*(?:모델\s*)?"
    r"(?:보다|대비|[과와]\s*비교)",
    re.I,
)
_UNQUALIFIED_LABELS = re.compile(
    r"\bwithout (?:using )?(?:any )?labell?ed (?:examples|data|samples)\b", re.I
)
_TASK_SPECIFIC = re.compile(r"\btask[- ]specific\b", re.I)
_LANGUAGE_SUPPORT = re.compile(
    r"\bsupports? (?:multiple languages|multilingual)\b|(?:다국어|여러 언어|다양한 언어)를?\s*지원",
    re.I,
)
_TRANSLATE = re.compile(r"\btranslat\w*\b|번역", re.I)
_KO_ATTENTION = r"(?:[어애]텐션|주의\s*집중|attention)(?:\s*메커니즘)?"
_KO_ONLY = re.compile(
    rf"(?:오직|전적으로|오로지)\s*{_KO_ATTENTION}|{_KO_ATTENTION}\s*(?:에|으로)?만(?!큼|이?\s*아니)",
    re.I,
)
_LAYER = r"(?:순환|합성곱|컨볼루션)(?:\s*(?:연산|구조|계층|네트워크))?"
_KO_OMISSION = re.compile(
    rf"{_LAYER}(?:\s*(?:과|와|및|·|,)\s*{_LAYER})?[을를이가]?\s*(?:완전히\s*)?"
    r"(?:없[이는다]|대신|(?:배제|제외|제거|생략)(?!하지)|미사용|(?:사용|이용|필요로\s*|포함)하지\s*않|쓰지\s*않)"
)
_LANGUAGE_SPLIT = re.compile(r"\benglish[- ]only\b|영어(?:만| 전용)", re.I)
_FRAGMENT = re.compile(r"\b(?:is|are|was|were|using|with|for|the|of)$", re.I)

_BROKEN_END = re.compile(
    r"[,;:，、…\-/(]$|\.\.\.$|\d+[kmb]-[a-z]\.$"
    r"|\b(?:the|an?|of|and|with|to|as|for|using|or|from|by|in|on|than)$",
    re.I,
)
_LIST_INTRO = re.compile(
    r"(?:\b(?:the following|these)\s+(?:methods|functions|features|options|steps)"
    r"|(?:메서드|기능|단계)는 다음과 같습니다)\s*[:：]$",
    re.I,
)


def _complete(text, limit, lang):
    value = normalize("NFKC", text.strip())
    if not value or _BROKEN_END.search(value):
        return False
    # 길이 제한에 부딪힌 출력은 정상적인 종결 기호가 있어야 한다.
    if len(text) == limit and not value.endswith((".", "!", "?", "。")):
        return False
    if lang == "ko":
        # NFKC로 ‘…’가 ‘...’이 된다. 조사 앞에 번역 예시의 빈칸이 남은 경우다.
        if re.search(r"\.{3,}\s*(?:에|로|으로|을|를|만|보다|없이)(?:\s|$)", value):
            return False
        return bool(re.search("[가-힣]", value))
    return bool(re.search("[A-Za-z]", value)) and not re.search("[가-힣]", value)


def _quantities(value):
    """수치에 바로 붙은 한정어를 묶는다. 다른 수치의 '최대'로 대체할 수 없다."""
    value = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", normalize("NFKC", value).lower())
    # 한 노드에 장치 여러 개가 있을 수 있다. 장치 수를 다른 수치와 구분한다.
    value = re.sub(
        r"\b(?:single|one)[ -]gpu\b|단일\s*gpu|gpu\s*한\s*[개장]", "1 gpu", value
    )
    value = re.sub(r"\bgpu\s*(\d+)\s*[개장]", r"\1 gpu", value)
    for match in _QUANTITY.finditer(value):
        left = value[max(0, match.start() - 20) : match.start()].rstrip()
        right = value[match.end() : match.end() + 16].lstrip()
        power = _SCALE[match["scale"] or ""]
        number = Decimal(f"{match['number']}e{power}")
        unit = (match["unit"] or "").strip()
        if "gpu" in unit:
            unit = "gpu"
        elif unit and unit != "%":
            unit = "x"
        bound = ""
        if re.search(r"(?:\bup to|\bat most|최대)$", left) or re.match(
            r"(?:개|명|시간)?\s*이하", right
        ):
            bound = "max"
        elif re.search(r"(?:\bat least|최소)$", left) or re.match(
            r"\+|(?:개|명|시간)?\s*이상", right
        ):
            bound = "min"
        elif re.search(r"\b(?:more than|over)$", left) or re.match(
            r"(?:개|명|시간)?\s*초과", right
        ):
            bound = "over"
        elif re.search(r"\b(?:less than|under)$", left) or re.match(
            r"(?:개|명|시간)?\s*미만", right
        ):
            bound = "under"
        yield number, unit, bound


def _lost_comparison(text, cited):
    """인용과 다른 기준 모델이나 크기로 비교 결과를 일반화하지 않는다."""
    more_text = text
    if _KO_LESS_COMPUTE.search(text):
        costs = [line for line in cited if _COMPUTE.search(line)]
        if not costs:
            return True
        baseline = _KO_CNN_BASELINE.search(text)
        if baseline and not any(CNN_BASELINE.search(line) for line in costs):
            return True
        for line in costs:
            if not re.search(
                r"\b(?:compared (?:to|with)|versus|vs|than (?!\d))\b", line, re.I
            ):
                continue
            if not re.search(r"보다|대비|비교", text):
                return True
            if source := CNN_BASELINE.search(line):
                if not baseline or bool(source["best"]) != bool(baseline["best"]):
                    return True
                if NEGATED_COST.search(line) or re.search(
                    r"\b(?:more|higher) (?:computational|compute|flops)\b", line, re.I
                ):
                    return True
                if PRETRAIN_TRANSFER.search(line) and not re.search(
                    r"사전\s*학습.*(?:전이|이전|옮)", text
                ):
                    return True
                if prompt.LARGE_PRETRAIN.search(line) and not _KO_LARGE_PRETRAIN.search(
                    text
                ):
                    return True
                if prompt.TRANSFER_SCALE.search(line) and not _KO_TRANSFER_SCALE.search(
                    text
                ):
                    return True
        # fewer, less에 대응하는 '더 적은'을 증가 표현 검사에서만 제외한다.
        if any(LOWER_COMPUTE.search(line) for line in costs):
            more_text = _KO_LESS_COMPUTE.sub("", text)
    # 'A over B, C over D'를 'A and C over B'로 합치면 두 번째 관계가 바뀐다.
    if (
        _MERGED_PREFERENCES.search(text)
        and len(_PREFERENCE.findall(text)) == 1
        and any(len(_PREFERENCE.findall(line)) > 1 for line in cited)
    ):
        return True
    comparison = _COMPARISON.search(text)
    # 비교 대상을 생략한 '더 …'도 해당 항목이 인용한 문장에 비교 근거가 필요하다.
    more = _MORE.search(more_text)
    if more and not any(
        pattern.search(line)
        for line in cited
        for pattern in (_MORE, _COMPARISON, _FASTER, _GAIN, _SPEED_GAIN)
    ):
        return True
    if not (comparison or more or _BASELINE.search(text)):
        return False

    # 영어에서 주어와 비교 대상을 뒤집어도 숫자 집합 자체는 동일하다.
    def sizes(value):
        return set(_SIZE.findall(value.lower()))

    for line in cited:
        if _BASELINE.search(line) and any(
            term.search(line) and not term.search(text)
            for term in (_SEQ2SEQ, _PARAMETRIC_ONLY)
        ):
            return True
        for clause in re.split(r"[,;]", line):
            verb = _COMPARISON.search(clause)
            if not verb:
                continue
            if not sizes(clause) <= sizes(text):
                return True
            if comparison and comparison[0].isascii() and verb[0].isascii():
                if not sizes(clause[: verb.start()]) <= sizes(
                    text[: comparison.start()]
                ):
                    return True
                if not sizes(clause[verb.end() :]) <= sizes(text[comparison.end() :]):
                    return True
    return False


def _limited_compression(text, source):
    """‘일부’라는 한정이나 원문에서 예로 든 압축 방식이 남아야 한다."""
    if re.search(r"(?:모든|전체)\s*(?:방법|알고리즘|인덱스)", text):
        return False
    if re.search(r"일부|몇몇|특정\s*(?:방법|알고리즘|인덱스)", text):
        return True
    return bool(
        re.search(r"\bbinary vectors?\b", source, re.I)
        and "이진 벡터" in text
        or re.search(r"\bquantization codes?\b", source, re.I)
        and "양자화 코드" in text
    )


_TASK = re.compile(r"개체명?\s*인식|텍스트\s*분류|태깅|파싱|구문\s*분석")
_PRETRAINED_MODEL = re.compile(
    r"트랜스포머|(?<![a-z])(?:transformers?|bert)(?![a-z])|사전\s*(?:학습|훈련).{0,8}모델",
    re.I,
)
_PER_TOKEN = re.compile(r"토큰\s*(?:마다|당|별|단위)|각\s*토큰")
_SINGLE_VARIANT = re.compile(
    r"(?:(?:한|다른|두\s*번째)\s*(?:방식|방법|형식|모델|유형)|하나)"
    r"(?:에서)?(?:만|는|은|가|이)"
    r"|(?:있는|하는)\s*(?:한\s*)?(?:변형|방식|방법|형식)이\s*(?:있|존재)"
)


def _lost_scope(text, cited):
    # 같은 문장에 나열된 별도 기능을 특정 모델의 지원 작업으로 합치지 않는다.
    if _TASK.search(text) and any(prompt.TASK_LIST.search(line) for line in cited):
        # ‘태깅을 지원하며, BERT로 다중 작업 학습도 한다’처럼 절을 분리하면 허용한다.
        clauses = re.split(r"[.;]|(?:지원|제공|수행)(?:하며|하고)", text)
        if any(
            _TASK.search(part) and _PRETRAINED_MODEL.search(part) for part in clauses
        ):
            return True
    # 토큰별 선택은 두 방식 중 한쪽에만 허용된다.
    if _PER_TOKEN.search(text) and any(
        prompt.PASSAGE_ALTERNATIVES.search(line) for line in cited
    ):
        if re.search(
            r"둘\s*다|모두|공통|두\s*(?:가지\s*)?(?:방식|형식|방법)에서", text
        ):
            return True
        if not _SINGLE_VARIANT.search(text) or re.search(r"다른\s*문장", text):
            return True
    return False


_WORD_PERCENT_KO = re.compile(
    r"단어(?:들)?\s*(?:의|중(?:에서)?)?\s*(?:약\s*)?\d+(?:\.\d+)?\s*%"
    r"|\d+(?:\.\d+)?\s*%\s*의\s*(?:입력\s*)?단어"
)
_SELF_SUPERVISED_KO = re.compile(r"자[기가]\s*(?:지도|감독)")
_LARGE_ENGLISH_KO = re.compile(
    r"(?:대규모|대량|방대한)\s*(?:의\s*)?영어\s*(?:말뭉치|데이터|코퍼스|텍스트)"
    r"|영어\s*대규모\s*(?:말뭉치|데이터|코퍼스|텍스트)"
)


def _lost_pretraining(text, cited):
    """자기지도 학습의 방식과 사전 학습 데이터 조건을 구분한다."""
    if not re.search(r"학습|훈련|지도|감독", text):
        return False
    self_supervised = _SELF_SUPERVISED_KO.search(text)
    if self_supervised and not any(
        re.search(r"\bself[- ]supervis(?:ed|ion)\b", line, re.I)
        or _SELF_SUPERVISED_KO.search(line)
        for line in cited
    ):
        return True
    for line in cited:
        training = prompt.SELF_PRETRAINING.search(line)
        if not training:
            continue
        if (
            not self_supervised
            or not re.search(r"사전\s*(?:학습|훈련)", text)
            or re.search(r"자율|비지도|무감독|(?:학습|훈련)(?:하|되)지\s*않", text)
        ):
            return True
        if prompt.LARGE_ENGLISH_CORPUS.search(
            training["data"]
        ) and not _LARGE_ENGLISH_KO.search(text):
            return True
    return False


def _bad_korean_translation(text, cited):
    """인용한 구성 요소의 한정과 제외가 한국어에서 뒤집히지 않는지 확인한다."""
    if "콜로네이션" in text or text.startswith("기술명은") or _lost_scope(text, cited):
        return True
    if _lost_pretraining(text, cited):
        return True
    # ‘문장의 15%’와 ‘문장 안의 단어 중 15%’는 가리는 단위가 다르다.
    if (
        "%" in text
        and any(prompt.MASKED_WORDS.search(line) for line in cited)
        and not _WORD_PERCENT_KO.search(text)
    ):
        return True
    if re.search(r"유럽(?:식)?\s*\)?\s*거리|L2\s*[(\[]?\s*유럽", text, re.I) and any(
        re.search(r"\bEuclidean\b", line, re.I) for line in cited
    ):
        return True
    if "점적" in text and any(
        re.search(r"\bdot products?\b", line, re.I) for line in cited
    ):
        return True
    # 계산 방식을 바꾸는 명령의 주체는 사용자다.
    if any(USER_COMPUTE_CHANGE.search(line) for line in cited) and re.search(
        r"모델(?:이|은)\s*(?:직접\s*|스스로\s*)?(?:계산|연산)\s*방식(?:을|를)\s*(?:변경|바꾸|바꿉|바꿀)",
        text,
    ):
        return True
    if re.search(r"압축|원본\s*벡터", text) and any(
        PARTIAL_COMPRESSION.search(line) and not _limited_compression(text, line)
        for line in cited
    ):
        return True
    if any(OPTIONAL_ORIGINAL.search(line) for line in cited) and re.search(
        r"원본\s*벡터(?:를|는)?\s*(?:보관|저장|유지)하지\s*않(?!아도)", text
    ):
        return True
    if re.search(_KO_ATTENTION, text, re.I) and any(
        prompt.ATTENTION_ONLY.search(line) for line in cited
    ):
        if re.search(r"주로|대부분|위주", text) or not _KO_ONLY.search(text):
            return True
    if any(prompt.OMITTED_LAYERS.search(line) for line in cited):
        # 한 요소만 제외하고 다른 요소는 사용한다고 쓴 경우도 확인한다.
        remaining = _KO_OMISSION.sub("", text)
        if re.search(_LAYER, remaining):
            return True
    return False


def _training_goals(text):
    return {
        match["goal"].lower()
        for match in _TRAINING_GOAL.finditer(text)
        if not match["negated"]
        and not re.match(
            r"(?:epochs?|steps?|hours?|days?|weeks?|months?)$", match["goal"], re.I
        )
    }


def _supports_memory_saving(text, line):
    """절감 효과와 그 조건을 같은 근거 문장에서 확인한다."""
    if not _MEMORY_SAVING.search(line) or re.search(
        r"\b(?:not|never|no)\b.{0,16}\b(?:reduc|sav|lower|less)|줄지 않|줄이지 않|절감하지 않",
        line,
        re.I,
    ):
        return False
    if _POSSIBLE.search(line) and not _POSSIBLE.search(text):
        return False
    if re.search(r"\bgpu memory\b", line, re.I) and not re.search(
        r"\bgpu\b", text, re.I
    ):
        return False
    return True


def _lost_condition(text, cited):
    """조건이 붙은 성능 주장을 무조건적인 특성으로 바꿨는지 검사한다."""
    if MODEL_FAMILY.search(text) and not any(
        MODEL_FAMILY.search(line) for line in cited
    ):
        return True
    # 압축 표현을 쓴다는 사실만으로 메모리 사용량 감소를 단정할 수 없다.
    if _MEMORY_SAVING.search(text) and not any(
        _supports_memory_saving(text, line) for line in cited
    ):
        return True
    if (
        _SINGLE.search(text)
        and not MODEL_FAMILY.search(text)
        and any(MODEL_FAMILY.search(line) for line in cited)
        and not any(_SINGLE.search(line) for line in cited)
    ):
        return True
    # 학습 데이터의 언어 구분만으로 모든 모델의 다국어 지원을 추론할 수 없다.
    if any(_LANGUAGE_SPLIT.search(line) for line in cited):
        for capability in (_LANGUAGE_SUPPORT, _TRANSLATE):
            if capability.search(text) and not any(
                capability.search(line) for line in cited
            ):
                return True
    # 'trained on ...'과 'can ...'을 합쳐 'trained to ...'로 바꿀 수 없다.
    # 같은 목적 동사나 명사가 학습 표현과 함께 한 인용문에 있어야 한다.
    goals = _training_goals(text)
    if goals and not goals.issubset(
        goal for line in cited for goal in _training_goals(line)
    ):
        return True
    # 사전 학습 방식과 미세 조정으로 얻는 결과를 한 주장으로 합치지 않는다.
    if _BEST_RESULT.search(text) and not any(_BEST_RESULT.search(s) for s in cited):
        return True
    if (
        (_EFFECTIVE.search(text) or _BEST_RESULT.search(text))
        and (not _FINE_TUNING.search(text) or _NO_TUNING.search(text))
        and any(CONDITIONAL_TUNING.search(s) for s in cited)
    ):
        return True
    for line in cited:
        if (
            _COMPARISON.search(text)
            and _COMPARISON.search(line)
            and _MODE.search(line)
            and not _MODE.search(text)
        ):
            return True
        # 특정 데이터셋의 레이블 표본을 쓰지 않았다는 말은 모든 레이블을 배제하지 않는다.
        if _UNQUALIFIED_LABELS.search(text) and re.search(
            r"\bwithout\b.{0,80}\b(?:original|\d[\d.,]*[km]?)\s+labell?ed\b",
            line,
            re.I,
        ):
            return True
    return False


def _supported(text, cited):
    """알려진 단위·용어 오류를 거른다. 주장 전체의 의미 일치까지 보장하지 않는다."""
    # 메모리의 구현 근거를 다른 항목의 인용이나 여러 문장의 단어 조합으로 대체하지 않는다.
    combines = prompt.MEMORY_COMBINATION.search(text)
    if combines and not any(prompt.MEMORY_COMBINATION.search(line) for line in cited):
        return False
    if prompt.has_parametric_model(text):
        supports = prompt.implements_memory if combines else prompt.has_parametric_model
        if not any(supports(line) for line in cited):
            return False
    evidence = " ".join(cited)
    # 원문에 등장한 고유명사는 보존하고 생성 중 섞인 다른 문자만 차단한다.
    if any(
        word not in evidence for word in _OTHER_SCRIPT.findall(normalize("NFKC", text))
    ):
        return False
    if re.search(r"\bautomatically\b|자동으로", text, re.I) and not _AUTOMATIC.search(
        evidence
    ):
        return False
    # 기계 번역 실험만으로 단어 단위 번역에 특화됐다고 할 수 없다.
    if re.search(r"(?:어휘|단어)(?:를| 단위로?)?\s*번역", text) and not re.search(
        r"\b(?:words?|lexical|vocabulary)\b|어휘|단어", evidence, re.I
    ):
        return False
    # 과제에 맞춘 설계와 특이한 설계를 구별한다.
    if "특이한" in text and _TASK_SPECIFIC.search(evidence):
        return False
    if _FASTER.search(text) and not (
        _FASTER.search(evidence) or _SPEED_GAIN.search(evidence)
    ):
        return False
    if _GAIN.search(text) and not (
        _GAIN.search(evidence) or _COMPARISON.search(evidence)
    ):
        return False
    if _lost_condition(text, cited) or _lost_comparison(text, cited):
        return False
    quantities = set(_quantities(text))
    if quantities:
        available = set()
        for line in cited:
            conditional = _POSSIBLE.search(line) and not _POSSIBLE.search(text)
            for number, unit, bound in _quantities(line):
                if unit == "x" and conditional:
                    continue
                available.add((number, unit, bound))
        if not quantities <= available:
            return False
    if (
        "전형적" in text
        and re.search(r"\bpre[- ]?trained\b", evidence, re.I)
        and not re.search(
            r"\b(?:typical|conventional|standard)\b|전형적", evidence, re.I
        )
    ):
        return False
    if not set(_MEMORY.findall(text.lower())).issubset(
        _MEMORY.findall(evidence.lower())
    ):
        return False
    return not any(p.search(text) and not p.search(evidence) for p in _REQUIRES_MENTION)


def _bad_english_style(text, cited, source, refs, *, purpose):
    """용도의 근거와 언어·방언의 합산 범위를 보존한다."""
    if (
        prompt.LANGUAGE_COUNT.search(text)
        and not prompt.DIALECT_COUNT.search(text)
        and any(prompt.DIALECT_COUNT.search(line) for line in cited)
    ):
        return True
    if source is None:
        return False
    kind, index = source
    if kind == "family" and prompt.PROMOTION.search(text):
        return True
    if not purpose:
        return False
    if index + 1 not in refs:
        return True
    if kind == "family":
        return not prompt.LANGUAGE_FAMILY.search(text)
    return (
        bool(prompt.NOTICE.search(text))
        or not re.search(r"\btrain(?:ing)?\b", text, re.I)
        or not _FINE_TUNING.search(text)
    )


def verified(data, lines, lang):
    if not isinstance(data, dict) or set(data) != {"purpose", "features"}:
        return False
    if not isinstance(data["features"], list) or len(data["features"]) > MAX_FEATURES:
        return False
    source = prompt.purpose_source(lines) if lang == "en" else None
    for i, claim in enumerate([data["purpose"], *data["features"]]):
        if not isinstance(claim, dict) or set(claim) != {"text", "evidence"}:
            return False
        text, refs = claim["text"], claim["evidence"]
        if (
            not isinstance(text, str)
            or not text.strip()
            or len(text) > (FEATURE_LIMIT if i else PURPOSE_LIMIT)
        ):
            return False
        if i == 0 and _META_PURPOSE.search(text.strip()):
            return False
        if not _complete(text, FEATURE_LIMIT if i else PURPOSE_LIMIT, lang):
            return False
        if clean(text) != text or not safe_excerpt(text):
            return False
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= MAX_REFERENCES
            or not all(type(n) is int and 1 <= n <= len(lines) for n in refs)
        ):
            return False
        cited = [lines[n - 1] for n in refs]
        if not all(safe_excerpt(line) for line in cited):
            return False
        if lang == "en" and _bad_english_style(
            text.strip(), cited, source, refs, purpose=i == 0
        ):
            return False
        if lang == "ko" and _bad_korean_translation(text.strip(), cited):
            return False
        # 콜론으로 끝나는 설명 문장도 있다. 단순 목록 도입부만으로는 항목을 입증할 수 없다.
        if all(
            section_name(line)
            or _LIST_INTRO.search(line)
            or prompt.COMPONENT_INTRO.search(line)
            or _FRAGMENT.search(line)
            for line in cited
        ):
            return False
        if not _supported(text, cited):
            return False
    return True
