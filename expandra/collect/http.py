"""HTTP 처리(A): 한도 · 재시도 · 안전한 검색어 · 오프라인 모드.

협업 문서 §3.1(호출 한도, 재시도, 장애), §4.8(API 저장본과 오프라인 모드),
§5.1(인증정보 · 개인정보) 규칙을 이 모듈 한 곳에서 지킨다. 수집기는 `SourceClient`로만
네트워크에 나간다.

- 요청은 출처마다 정해 둔 호스트로, https로만 보낸다. 리디렉션도 같은 검사를 거친다.
- GitHub 토큰은 환경 변수 `EXPANDRA_GITHUB_TOKEN`에서만 읽고, GitHub 요청에만 붙인다.
  오류 메시지와 로그에 요청 헤더를 넣지 않는다.
- 연결 오류와 5xx는 1초, 2초, 4초 간격으로 다시 시도한다.
- 한도에 걸리면 재개까지 60초 이하일 때만 그 자리에서 기다리고, 더 길면 `RateLimited`를
  던진다. 부르는 쪽이 재개 시각을 `source_state.resume_at`에 적고 그 출처를 멈춘다.
- 응답 하나의 크기와 걸리는 시간에 상한을 둔다. README와 모델 카드는 누구나 쓸 수 있다.
- `EXPANDRA_OFFLINE=1`이면 네트워크 대신 저장본을 읽는다.
"""

import email.utils
import getpass
import json
import logging
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import httpx

from expandra.common.limits import RETRY_DELAYS_SEC, SOURCES, WAIT_MAX_SEC
from expandra.common.timeutil import format_utc
from expandra.i18n import t

log = logging.getLogger(__name__)

# httpx는 INFO로 요청 주소 전체를 남긴다. 주소에는 사용자가 더한 키워드가 들어 있다(§5.1).
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_QUERY_LEN = 50
_ALLOWED = re.compile(r"[A-Za-z0-9 .\-]+")
_WORD = re.compile(r"[A-Za-z0-9]")

TOKEN_ENV = "EXPANDRA_GITHUB_TOKEN"
TIMEOUT_SEC = 20.0  # 연결, 읽기 한 번마다
# 응답 본문 하나를 받는 데 쓰는 최대 시간(초). 조금씩 보내는 응답에 잡혀 있지 않게 한다.
MAX_BODY_SEC = 60.0
# 응답 본문의 최대 크기(압축을 푼 바이트)
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3

# 출처마다 요청을 보낼 수 있는 호스트(§5.1: PC 밖으로 나가는 요청은 네 출처 API 조회뿐)
ALLOWED_HOSTS: dict[str, tuple[str, ...]] = {
    "github": ("api.github.com",),
    "huggingface": ("huggingface.co", "hf.co"),
    "arxiv": ("export.arxiv.org",),
    "hackernews": ("hacker-news.firebaseio.com",),
}

# 응답 헤더 가운데 남기는 것: 한도 관련 헤더만(§3.1, §4.8)
RATE_HEADERS = (
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-ratelimit-resource",
    "ratelimit",
    "ratelimit-policy",
    "retry-after",
)

# arXiv 요청 사이 최소 간격(초, §3.1). 이보다 짧게 줄 수 없다.
ARXIV_MIN_INTERVAL_SEC = 3.0

# GitHub는 검색과 일반 API의 한도를 따로 센다(응답의 x-ratelimit-resource와 같은 이름).
GITHUB_BUCKETS = ("core", "search")

# 한도 재개 시각에 더하는 여유(초). 재개 시각 정각에 다시 부르면 아직 막혀 있을 수 있다.
_LIMIT_MARGIN_SEC = 1.0
# 요청 하나가 한도 때문에 그 자리에서 기다리는 최대 횟수. 한 번 기다려도 막히면 멈춘다.
_MAX_LIMIT_WAITS = 1
# 한도에 걸렸는데 재개 시각을 알려 주지 않거나 이미 지난 시각을 알려 줄 때 쓰는 값(초).
# GitHub 안내: 알 수 없으면 적어도 1분 기다린다.
_DEFAULT_LIMIT_SEC = 60.0
# 서버가 알려 준 재개 시각의 상한(초). 엉뚱한 값으로 출처가 오래 멈추지 않게 한다.
_MAX_RESUME_SEC = 24 * 3600

# 저장본 파일 이름: 소문자만(§7.3, 대소문자를 구분하지 않는 Windows · Mac과 구분하는 CI가
# 같게 동작하도록). 끝에 마침표가 올 수 없다(Windows가 끝 마침표를 무시한다).
_FIXTURE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9._-]*[a-z0-9_-])?")
_FIXTURE_SET = re.compile(r"[a-z0-9_-]+")
_TOKEN = re.compile(r"[A-Za-z0-9_]+")
_DIGITS = re.compile(r"[0-9]{1,12}")


# --- 안전한 검색어(§5.1) ---------------------------------------------------------


def _personal_strings() -> set[str]:
    names: set[str] = set()
    try:
        names.add(getpass.getuser())
    except Exception:  # 환경에 따라 사용자 이름을 못 읽을 수 있다
        pass
    try:
        names.add(Path.home().name)
    except Exception:
        pass
    # 길이와 관계없이 모두 검사한다. 1~2자 이름도 독립된 단어로 들어가면 막는다.
    return {n.strip().lower() for n in names if n and n.strip()}


def safe_query(text: str) -> str | None:
    """외부로 보낼 검색어를 검사한다(협업 문서 §5.1). 통과하지 못하면 None.

    통과 조건: 영문 · 숫자 · 공백 · `-` · `.`만 쓰고, 영문이나 숫자가 하나는 있고, 50자 이하이고,
    사용자 이름이나 홈 폴더 이름이 독립된 단어로 들어 있지 않다(길이와 관계없이 검사하고,
    `xylophone` 속의 `xy`처럼 다른 단어의 일부이면 통과). 경로(`/`, `\\`, `~`, `C:`)와
    이메일(`@`)은 허용 문자 검사에서 걸린다.
    """
    if not isinstance(text, str):
        return None
    query = text.strip()
    if (
        len(query) > MAX_QUERY_LEN
        or not _ALLOWED.fullmatch(query)
        or not _WORD.search(query)
    ):
        log.warning("%s", t("collect.query.unsafe"))
        return None
    lowered = query.lower()
    for name in _personal_strings():
        if re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", lowered):
            log.warning("%s", t("collect.query.personal"))
            return None
    return query


# --- 오류 ---------------------------------------------------------------------


class SourceError(Exception):
    """출처 조회 실패. 메시지에 토큰 · 요청 헤더 · 검색어를 넣지 않는다(§5.1).

    메시지는 `sync_run.errors`에 그대로 적을 수 있는 짧은 문장이다.
    """


class HostNotAllowed(SourceError):
    """정해 둔 호스트가 아니거나 https가 아닌 곳으로 가려 했다."""


class ResponseTooLarge(SourceError):
    """응답이 `MAX_BODY_BYTES`보다 크다. 다시 불러도 같다."""


def _utc_text(epoch: float) -> str:
    """epoch 초를 DB 형식으로 바꾼다. 소수점 아래는 올려서, 재개 시각 전에 부르지 않게 한다."""
    try:
        return format_utc(datetime.fromtimestamp(math.ceil(epoch), UTC))
    except (OverflowError, OSError, ValueError):
        return format_utc(datetime.now(UTC))


class RateLimited(SourceError):
    """한도에 걸렸고 재개까지 60초보다 오래 남았다. 그 출처의 남은 조회를 멈춘다."""

    def __init__(self, source: str, resume_at: float) -> None:
        self.source = source
        self.resume_at = resume_at
        super().__init__(f"{source}: rate limited until {self.resume_at_utc}")

    @property
    def resume_at_utc(self) -> str:
        """`source_state.resume_at`에 적을 UTC 문자열."""
        return _utc_text(self.resume_at)


# --- 응답 ---------------------------------------------------------------------


@dataclass(frozen=True)
class Response:
    """수집기가 받는 응답. 헤더는 한도 관련 헤더만 남긴다."""

    source: str
    status: int
    text: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def missing(self) -> bool:
        """404 · 401 · 403. 상세 조회에서는 실패가 아니라 '없음'이다(§3.1)."""
        return self.status in (401, 403, 404)

    def json(self):
        try:
            return json.loads(self.text)
        except (ValueError, RecursionError):  # 너무 깊게 겹친 JSON은 RecursionError
            raise SourceError(f"{self.source}: invalid JSON response") from None


def _rate_headers(headers) -> dict[str, str]:
    kept = {}
    for name in RATE_HEADERS:
        value = headers.get(name)
        if value is not None:
            kept[name] = str(value)
    return kept


# --- 환경 ---------------------------------------------------------------------


def github_token() -> str | None:
    """GitHub 토큰. 환경 변수로만 받는다(§3.1, §5.1). 없거나 형식이 틀리면 None.

    형식이 틀린 값은 HTTP 라이브러리 오류 메시지에 그대로 찍힐 수 있으므로 보내지 않는다.
    경고에도 값을 넣지 않는다.
    """
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        return None
    if not _TOKEN.fullmatch(token):
        log.warning("%s 값의 형식이 잘못되어 토큰 없이 조회합니다.", TOKEN_ENV)
        return None
    return token


def offline_mode() -> bool:
    return os.environ.get("EXPANDRA_OFFLINE") == "1"


def fixture_root() -> Path:
    """저장본과 문서 표본이 있는 폴더(§4.8). 기본은 현재 폴더의 tests/fixtures."""
    env = os.environ.get("EXPANDRA_FIXTURE_DIR")
    return Path(env) if env else Path.cwd() / "tests" / "fixtures"


def fixture_set() -> str:
    name = os.environ.get("EXPANDRA_FIXTURE_SET") or "day1"
    if not _FIXTURE_SET.fullmatch(name):
        log.warning("저장본 세트 이름이 잘못되어 day1을 씁니다: %r", name)
        return "day1"
    return name


def fixture_name(*parts: str, ext: str) -> str:
    """저장본 파일 이름을 만든다. 소문자로 바꾸고, `/`는 `__`로, 그 밖의 쓸 수 없는 문자는
    `_`로 바꾼다.

    예: fixture_name("readme", "Owner/Repo", ext="md") -> "readme__owner__repo.md"

    서로 다른 값이 같은 이름이 될 수 있다(`topic:llm`과 `topic llm`). 질의 형식이 정해져
    있어서 실제로 겹치지 않는다.
    """
    joined = "__".join(p.replace("/", "__") for p in parts if p).lower()
    cleaned = re.sub(r"[^a-z0-9._-]", "_", joined).strip("._-") or "x"
    return f"{cleaned}.{ext.lower()}"


def _user_agent() -> str:
    try:
        return f"expandra/{version('expandra')}"
    except PackageNotFoundError:
        return "expandra"


# --- 클라이언트 -------------------------------------------------------------------


Recorder = Callable[[str, Response], None]


class SourceClient:
    """출처 하나에 쓰는 HTTP 클라이언트.

    - `min_interval`: 요청 사이 최소 간격(초). arXiv는 따로 주지 않아도 3초 이상이다(§3.1).
      한 실행에서 출처마다 클라이언트 하나를 만들어 같이 쓴다.
    - `bucket`(get의 인자): 한도를 따로 세는 묶음. GitHub는 `"search"`와 `"core"` 중 하나를
      꼭 준다. 검색 한도가 바닥나도 README 조회는 막지 않기 위해서다.
    - `recorder`: 성공(2xx) 응답을 저장본으로 남길 때 쓴다(개발용). 404 등은 남기지 않는다.
      저장본이 없으면 오프라인 모드가 404로 돌려주기 때문이다. 토큰과 함께 쓸 수 없다.
      인증한 응답에는 공개되지 않은 자료가 들어 있을 수 있기 때문이다(§5.1).
    - `transport`, `sleep`, `clock`, `monotonic`: 시험용. `clock`은 재개 시각(벽시계),
      `monotonic`은 요청 간격에 쓴다.
    """

    def __init__(
        self,
        source: str,
        *,
        token: str | None = None,
        min_interval: float = 0.0,
        offline: bool | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        recorder: Recorder | None = None,
    ) -> None:
        if source not in SOURCES:
            raise ValueError(f"unknown source: {source}")
        if token and source != "github":
            raise ValueError("token is only for github")
        if token and recorder is not None:
            raise ValueError("recorder cannot be used with a token")
        self.source = source
        if source == "arxiv":
            min_interval = max(min_interval, ARXIV_MIN_INTERVAL_SEC)
        self.min_interval = min_interval
        self.offline = offline_mode() if offline is None else offline
        self._sleep = sleep
        self._clock = clock
        self._monotonic = monotonic
        self._recorder = recorder
        self._blocked: dict[str, float] = {}
        self._last_request: float | None = None
        self._http: httpx.Client | None = None
        if not self.offline:
            headers = {"User-Agent": _user_agent()}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            self._http = httpx.Client(
                headers=headers,
                timeout=TIMEOUT_SEC,
                follow_redirects=True,
                max_redirects=MAX_REDIRECTS,
                transport=transport,
                event_hooks={"request": [self._check_request]},
            )

    # 컨텍스트 관리자
    def __enter__(self) -> "SourceClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def next_allowed_at(self) -> str | None:
        """남은 한도가 없는 묶음이 있으면 다시 부를 수 있는 가장 늦은 시각(UTC), 없으면 None.

        마지막 응답이 성공이면서 한도를 다 썼으면 결과의 `resume_at`은 비어 있다. 부르는 쪽은
        클라이언트를 닫기 전에 이 값을 읽어 `source_state.resume_at`에 적는다. 조회가 성공한
        것은 그대로이므로 실행 상태를 `partial`로 바꾸지 않는다.
        """
        until = max(self._blocked.values(), default=0.0)
        return _utc_text(until) if until > self._clock() else None

    def __repr__(self) -> str:  # 토큰이 든 헤더를 보이지 않는다
        mode = "offline" if self.offline else "online"
        return f"SourceClient({self.source!r}, {mode})"

    # --- 공개 메서드 ---

    def get(
        self,
        url: str,
        *,
        fixture: str,
        params: dict | None = None,
        headers: dict[str, str] | None = None,
        bucket: str = "default",
        doc_fixture: str | None = None,
    ) -> Response:
        """GET 요청. 2xx · 3xx · 4xx는 Response로 돌려준다(한도 초과 제외).

        - `fixture`: 오프라인 모드에서 읽을 저장본 파일 이름(`fixture_name()`으로 만든다).
        - `doc_fixture`: 오프라인 모드에서 먼저 찾아볼 문서 표본 이름(B가 만드는 README ·
          모델 카드, §4.8). 예: `gh__owner__repo.md`.
        - `bucket`: GitHub는 `"core"` 또는 `"search"`를 꼭 준다.

        5xx와 연결 오류는 다시 시도한 뒤 `SourceError`, 한도 초과로 오래 기다려야 하면
        `RateLimited`를 던진다.
        """
        fixture = fixture.lower()
        if not _FIXTURE_NAME.fullmatch(fixture):
            raise ValueError(f"bad fixture name: {fixture!r}")
        if doc_fixture is not None:
            doc_fixture = doc_fixture.lower()
            if not _FIXTURE_NAME.fullmatch(doc_fixture):
                raise ValueError(f"bad fixture name: {doc_fixture!r}")
        if self.source == "github" and bucket not in GITHUB_BUCKETS:
            raise ValueError(f"github bucket must be one of {GITHUB_BUCKETS}")
        if self.offline:
            return self._read_fixture(fixture, doc_fixture)
        response = self._fetch(url, params, headers, bucket)
        if self._recorder is not None and response.ok:
            self._recorder(fixture, response)
        return response

    # --- 오프라인 ---

    def _read_fixture(self, name: str, doc_name: str | None) -> Response:
        root = fixture_root()
        if doc_name is not None:
            doc = root / "docs" / doc_name
            if doc.is_file():
                return Response(self.source, 200, self._read_text(doc))
        folder = root / "api" / fixture_set() / self.source
        path = folder / name
        if not path.is_file():
            return Response(self.source, 404, "")
        return Response(
            self.source,
            200,
            self._read_text(path),
            self._fixture_headers(folder, name),
        )

    def _read_text(self, path: Path) -> str:
        try:
            # newline="": 줄바꿈을 바꾸지 않는다. 온라인에서 받은 원문과 같아야 한다(§4.1의 6번).
            with path.open(encoding="utf-8", newline="") as file:
                return file.read()
        except (OSError, UnicodeDecodeError):
            # 파일 이름에는 검색어가 들어 있다(§5.1).
            raise SourceError(f"{self.source}: unreadable fixture") from None

    def _fixture_headers(self, folder: Path, name: str) -> dict[str, str]:
        path = folder / "headers.json"
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("저장본 헤더 파일을 읽지 못했습니다: %s", exc)
            return {}
        entry = data.get(name) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return {}
        return _rate_headers({str(k).lower(): v for k, v in entry.items()})

    # --- 온라인 ---

    def _check_request(self, request: httpx.Request) -> None:
        """모든 요청(리디렉션 포함)이 https이고 정해 둔 호스트로 가는지 확인한다."""
        host = (request.url.host or "").lower()
        allowed = ALLOWED_HOSTS[self.source]
        host_ok = any(host == h or host.endswith("." + h) for h in allowed)
        if request.url.scheme != "https" or not host_ok:
            raise HostNotAllowed(
                f"{self.source}: request to a host that is not allowed"
            )

    def _fetch(
        self,
        url: str,
        params: dict | None,
        headers: dict[str, str] | None,
        bucket: str,
    ) -> Response:
        retries = 0
        limit_waits = 0
        while True:
            # 미리 기다린 것도 한 번으로 센다. 요청 하나가 한도 때문에 두 번 기다리지 않게 한다.
            if self._wait_for_bucket(bucket, can_wait=limit_waits < _MAX_LIMIT_WAITS):
                limit_waits += 1
            self._wait_min_interval()
            response = error = None
            retryable = False
            try:
                response = self._send(url, params, headers)
            except httpx.TransportError as exc:
                error, retryable = type(exc).__name__, True
            except (httpx.RequestError, httpx.InvalidURL) as exc:
                # 리디렉션 초과, 압축 해제 실패, 잘못된 주소 등. 다시 시도하지 않는다.
                error = type(exc).__name__
            finally:
                self._last_request = self._monotonic()
            # httpx 예외에는 요청(토큰이 든 헤더)이 달려 있다. except 블록 밖에서 던져
            # __context__에도 남지 않게 한다.
            if response is None:
                if retryable and retries < len(RETRY_DELAYS_SEC):
                    log.info("%s 연결 오류로 다시 시도합니다: %s", self.source, error)
                    self._sleep(RETRY_DELAYS_SEC[retries])
                    retries += 1
                    continue
                raise SourceError(f"{self.source}: {error}")
            self._note_remaining(response, bucket)

            resume_at = self._limit_hit(response)
            if resume_at is not None:
                wait = resume_at - self._clock()
                if wait <= WAIT_MAX_SEC and limit_waits < _MAX_LIMIT_WAITS:
                    log.info(
                        "%s 한도에 걸려 %.0f초 기다립니다.", self.source, max(wait, 0)
                    )
                    self._sleep(max(wait, 0) + _LIMIT_MARGIN_SEC)
                    self._blocked.pop(bucket, None)
                    limit_waits += 1
                    continue
                self._block(response, bucket, resume_at)
                raise RateLimited(self.source, resume_at)

            if response.status >= 500:
                if retries < len(RETRY_DELAYS_SEC):
                    log.info(
                        "%s HTTP %d, 다시 시도합니다.", self.source, response.status
                    )
                    self._sleep(RETRY_DELAYS_SEC[retries])
                    retries += 1
                    continue
                raise SourceError(f"{self.source}: HTTP {response.status}")
            return response

    def _send(
        self, url: str, params: dict | None, headers: dict[str, str] | None
    ) -> Response:
        """요청 하나를 보내고 본문을 상한까지만 읽는다."""
        assert self._http is not None
        with self._http.stream("GET", url, params=params, headers=headers) as raw:
            deadline = self._monotonic() + MAX_BODY_SEC
            body = bytearray()
            for chunk in raw.iter_bytes():
                body += chunk
                if len(body) > MAX_BODY_BYTES:
                    raise ResponseTooLarge(f"{self.source}: response too large")
                if self._monotonic() > deadline:
                    raise SourceError(f"{self.source}: response took too long")
            # 네 출처 모두 UTF-8로 준다. 응답이 알려 주는 charset은 믿지 않는다.
            return Response(
                self.source,
                raw.status_code,
                body.decode("utf-8", "replace"),
                _rate_headers(raw.headers),
            )

    def _block(self, response: Response, bucket: str, until: float) -> None:
        """재개 시각까지 묶음을 막는다. 부르는 쪽이 또 불러도 서버로 나가지 않는다(§3.1).

        GitHub의 2차 한도는 검색과 일반 API를 가리지 않으므로 둘 다 막는다. 남은 한도가 0이 아니면
        2차 한도이고, 0이어도 `retry-after`가 함께 오면 그 시각까지는 2차 한도로 본다.
        """
        self._blocked[bucket] = until
        if self.source != "github":
            return
        headers = response.headers
        if headers.get("x-ratelimit-remaining") == "0":
            retry_at = _retry_after(headers.get("retry-after"), self._clock())
            if retry_at is None:
                return
            until = min(until, retry_at)
        for name in GITHUB_BUCKETS:
            self._blocked[name] = max(until, self._blocked.get(name, 0.0))

    def _wait_min_interval(self) -> None:
        if self.min_interval <= 0 or self._last_request is None:
            return
        elapsed = self._monotonic() - self._last_request
        if 0 <= elapsed < self.min_interval:
            self._sleep(self.min_interval - elapsed)

    def _wait_for_bucket(self, bucket: str, *, can_wait: bool) -> bool:
        """묶음이 막혀 있으면 기다린다(60초 이하) 또는 멈춘다. 기다렸으면 True."""
        until = self._blocked.get(bucket)
        if until is None:
            return False
        wait = until - self._clock()
        if wait <= 0:
            self._blocked.pop(bucket, None)
            return False
        if wait > WAIT_MAX_SEC or not can_wait:
            raise RateLimited(self.source, until)
        log.info("%s 한도가 바닥나 %.0f초 기다립니다.", self.source, wait)
        self._sleep(wait + _LIMIT_MARGIN_SEC)
        self._blocked.pop(bucket, None)
        return True

    def _note_remaining(self, response: Response, bucket: str) -> None:
        """남은 한도가 0이면 재개 시각까지 그 묶음을 막는다.

        GitHub는 응답의 `x-ratelimit-resource`가 요청한 묶음과 다르면(예상 밖) 그 이름으로도 막는다.
        """
        headers = response.headers
        now = self._clock()
        until = None
        if headers.get("x-ratelimit-remaining") == "0":
            until = _epoch(headers.get("x-ratelimit-reset"))
        else:
            reset_sec = _exhausted_reset(headers.get("ratelimit"))
            if reset_sec is not None:
                until = now + reset_sec
        if until is None or until <= now:
            return
        until = min(until, now + _MAX_RESUME_SEC)
        self._blocked[bucket] = until
        resource = headers.get("x-ratelimit-resource")
        if resource and resource != bucket:
            self._blocked[resource] = until

    def _limit_hit(self, response: Response) -> float | None:
        """한도에 걸린 응답이면 재개 시각(epoch 초), 아니면 None.

        - 429
        - 403이면서 남은 한도 0 또는 `retry-after`가 있음(GitHub 1차 · 2차 한도)
        - GitHub의 403이면서 본문이 'rate limit'을 말함(헤더 없이 오는 2차 한도)
        - 503이면서 `retry-after`가 있음(점검 · 과부하)

        응답 하나에 여러 제한이 함께 오면 가장 늦은 시각을 지킨다(§3.1). 남은 횟수가 있는 한도의
        리셋 시각은 기다릴 이유가 아니므로 보지 않는다.
        """
        headers = response.headers
        status = response.status
        remaining_zero = headers.get("x-ratelimit-remaining") == "0"
        has_retry_after = "retry-after" in headers
        limited = (
            status == 429
            or (status == 403 and (remaining_zero or has_retry_after))
            or (
                status == 403
                and self.source == "github"
                and "rate limit" in response.text[:2000].lower()
            )
            or (status == 503 and has_retry_after)
        )
        if not limited:
            return None
        now = self._clock()
        limits = [_retry_after(headers.get("retry-after"), now)]
        if remaining_zero:
            limits.append(_epoch(headers.get("x-ratelimit-reset")))
        reset_sec = _exhausted_reset(headers.get("ratelimit"))
        if reset_sec is not None:
            limits.append(now + reset_sec)
        resume = max((at for at in limits if at is not None), default=None)
        if resume is None or resume < now:
            # 알려 주지 않았거나 이미 지난 시각(시계 차이)이면 적어도 1분 쉰다.
            # `retry-after: 0`은 바로 다시 불러도 된다는 뜻이므로 여기에 들지 않는다.
            resume = now + _DEFAULT_LIMIT_SEC
        return min(resume, now + _MAX_RESUME_SEC)


# --- 헤더 해석 ------------------------------------------------------------------


def _epoch(value: str | None) -> float | None:
    if value is None:
        return None
    value = value.strip()
    if not _DIGITS.fullmatch(value):
        return None
    return float(int(value))


def _retry_after(value: str | None, now: float) -> float | None:
    """`retry-after`: 초 또는 HTTP 날짜."""
    if value is None:
        return None
    value = value.strip()
    if _DIGITS.fullmatch(value):
        return now + int(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    try:
        return when.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


_RL_REMAINING = re.compile(r"(?:^|[;,\s])r=([0-9]{1,12})")
_RL_RESET = re.compile(r"(?:^|[;,\s])t=([0-9]{1,12})")


def _parse_ratelimit(value: str | None) -> tuple[int | None, int | None]:
    """Hugging Face의 `RateLimit` 헤더. 예: `"api";r=489;t=189` → (489, 189)."""
    if not value:
        return None, None
    remaining = _RL_REMAINING.search(value)
    reset = _RL_RESET.search(value)
    return (
        int(remaining.group(1)) if remaining else None,
        int(reset.group(1)) if reset else None,
    )


def _exhausted_reset(value: str | None) -> int | None:
    """`RateLimit` 헤더에서 남은 횟수가 0인 한도의 재개까지 초. 여러 개면 가장 늦은 것."""
    parsed = [_parse_ratelimit(part) for part in (value or "").split(",")]
    return max(
        (reset for left, reset in parsed if left == 0 and reset is not None),
        default=None,
    )
