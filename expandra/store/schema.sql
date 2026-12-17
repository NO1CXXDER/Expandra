-- 시간은 모두 UTC ISO 8601 문자열. JSON은 TEXT 열에 JSON 문자열로 저장한다.
PRAGMA user_version = 1;

CREATE TABLE tech (                        -- 기술 하나. id가 사용자에게 보이는 기술 ID
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL,
  canonical_url TEXT NOT NULL UNIQUE,      -- 대표 공식 링크(§3.1)
  first_seen    TEXT NOT NULL
);

CREATE TABLE tech_alias (                  -- 합쳐져 사라진 기술 ID
  old_id INTEGER PRIMARY KEY,
  new_id INTEGER NOT NULL REFERENCES tech(id)
);

CREATE TABLE item (                        -- 출처별 자료 하나
  id                INTEGER PRIMARY KEY,
  tech_id           INTEGER NOT NULL REFERENCES tech(id),
  source            TEXT NOT NULL CHECK (source IN ('github','huggingface','arxiv','hackernews')),
  external_id       TEXT NOT NULL,         -- owner/repo, 모델 id, arXiv 번호(버전 제외), HN id
  url               TEXT NOT NULL,         -- http · https만
  title             TEXT NOT NULL,         -- 정제한 값
  summary           TEXT,                  -- 저장소 설명, 초록. 정제한 값
  tags              TEXT NOT NULL DEFAULT '[]', -- 출처가 준 그대로: GitHub Topics, HF tags, arXiv 분류
  language          TEXT,                  -- GitHub 주 언어
  license           TEXT,                  -- GitHub 라이선스 식별자, HF cardData.license
  extra             TEXT NOT NULL DEFAULT '{}', -- 출처별 추가 값. 키는 아래 표
  published_at      TEXT,                  -- 생성일, 공개일, 작성 시각
  first_seen        TEXT NOT NULL,
  last_seen         TEXT NOT NULL,
  links             TEXT NOT NULL DEFAULT '[]', -- 원문에서 찾은 공식 링크(normalize_url로 정규화)
  detail_checked_at TEXT,                  -- 상세 조회(README · 릴리스, 모델 카드)를 한 시각. 비어 있으면 아직 안 함
  UNIQUE (source, external_id)
);
CREATE INDEX idx_item_tech ON item(tech_id);

CREATE TABLE document (                    -- README · 모델 카드 원문. 정제하지 않는다
  item_id    INTEGER PRIMARY KEY REFERENCES item(id),
  kind       TEXT NOT NULL CHECK (kind IN ('readme','model_card')),
  body       TEXT NOT NULL,
  sha256     TEXT NOT NULL,                -- 요약을 다시 만들지 판단할 때 쓴다
  fetched_at TEXT NOT NULL
);

CREATE TABLE metric_snapshot (             -- 관측에 성공한 값만. 같은 키는 나중 값으로 덮어쓴다
  item_id         INTEGER NOT NULL REFERENCES item(id),
  captured_at     TEXT NOT NULL,
  stars           INTEGER,                 -- GitHub
  forks           INTEGER,                 -- GitHub
  downloads_30d   INTEGER,                 -- HF downloads(최근 30일)
  downloads_total INTEGER,                 -- HF downloadsAllTime(누적)
  likes           INTEGER,                 -- HF
  points          INTEGER,                 -- HN
  comments        INTEGER,                 -- HN
  PRIMARY KEY (item_id, captured_at)
);

CREATE TABLE item_version (                -- GitHub 릴리스 태그, arXiv 버전(v2 등. 알림은 안 함)
  item_id      INTEGER NOT NULL REFERENCES item(id),
  tag          TEXT NOT NULL,
  published_at TEXT,
  url          TEXT,
  first_seen   TEXT NOT NULL,
  PRIMARY KEY (item_id, tag)
);

CREATE TABLE sync_run (
  id          INTEGER PRIMARY KEY,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL CHECK (status IN ('running','ok','partial','failed')),
  counts      TEXT NOT NULL DEFAULT '{}',  -- {"github": 50, ...}
  errors      TEXT NOT NULL DEFAULT '{}'   -- {"arxiv": "timeout"}. 토큰 · 요청 헤더를 넣지 않는다
);

CREATE TABLE source_state (                -- 출처별 상태
  source          TEXT PRIMARY KEY,
  last_success_at TEXT,
  resume_at       TEXT,                    -- 한도 초과 때 서버가 알려 준 재개 시각
  query_offset    INTEGER NOT NULL DEFAULT 0, -- 다음 실행이 쓸 검색 질의 위치
  refresh_hour    TEXT,                    -- 순환 갱신을 센 시각(UTC, YYYY-MM-DDTHH)
  refresh_count   INTEGER NOT NULL DEFAULT 0 -- 그 시에 갱신한 건수
);

CREATE TABLE alert (                       -- 알림 기록
  id         INTEGER PRIMARY KEY,
  run_id     INTEGER NOT NULL REFERENCES sync_run(id),
  tech_id    INTEGER NOT NULL REFERENCES tech(id),
  kind       TEXT NOT NULL CHECK (kind IN ('new_tech','new_version')),
  detail     TEXT NOT NULL DEFAULT '{}',   -- {"tag": "v1.2.0"}
  created_at TEXT NOT NULL
);

CREATE TABLE profile (                     -- init이 쓴다(B). 한 행만 둔다
  id               INTEGER PRIMARY KEY CHECK (id = 1),
  fields           TEXT NOT NULL DEFAULT '[]', -- 분야 사전의 키
  keywords         TEXT NOT NULL DEFAULT '[]', -- 사용자가 더한 영어 키워드
  languages        TEXT NOT NULL DEFAULT '[]', -- 관심 언어 코드(예: ["ko"])
  os               TEXT NOT NULL CHECK (os IN ('windows','macos','linux')),
  memory_gb        INTEGER NOT NULL,
  accelerator      TEXT NOT NULL CHECK (accelerator IN ('none','nvidia','apple')),
  allow_remote_api INTEGER NOT NULL DEFAULT 0 CHECK (allow_remote_api IN (0,1)),
  updated_at       TEXT NOT NULL
);

CREATE TABLE summary (                     -- 선택 흐름 결과. B가 쓰고, 기술 합치기 때 A가 지운다
  tech_id       INTEGER NOT NULL REFERENCES tech(id),
  lang          TEXT NOT NULL CHECK (lang IN ('ko','en')),
  body          TEXT NOT NULL,             -- {"purpose": {...}, "features": [...], "sentences": {"3": "..."}}
  verified      INTEGER NOT NULL CHECK (verified IN (0,1)),
  source_sha256 TEXT NOT NULL,             -- 요약한 원문의 해시
  model         TEXT NOT NULL,             -- 모델 파일 이름
  created_at    TEXT NOT NULL,
  PRIMARY KEY (tech_id, lang)
);

CREATE TABLE settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
