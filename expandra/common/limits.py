"""고정값(협업 문서 §4.3). 사용자가 바꾸는 값이 아니다.

기본 탐색 주기는 `init`이 설정 `interval.default`에 저장하고,
`watch --interval`은 이번 실행에만 적용한다(§3.1).
"""

SOURCES = ("github", "huggingface", "arxiv", "hackernews")

# 출처별 1회 최대 후보 수
MAX_ITEMS = {
    "github": 50,
    "huggingface": 50,
    "arxiv": 100,
    "hackernews": 50,
}

# 한 실행에서 출처별 검색 질의 수
QUERIES_PER_RUN = 5

# GitHub 검색의 생성일 범위(일)
GITHUB_CREATED_DAYS = 90

# HN에서 실행당 열어 볼 글 수
HN_SCAN_MAX = 200

# 출처별 시간당 지표 갱신 수
REFRESH_PER_HOUR = 10

# 한도 초과 때 그 자리에서 기다리는 최대 시간(초)
WAIT_MAX_SEC = 60

# 재시도 간격(초)
RETRY_DELAYS_SEC = (1, 2, 4)
