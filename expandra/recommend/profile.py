"""프로필을 저장하고 수집기가 사용할 검색 용어를 만든다(협업 문서 §3.1, §4.4)."""

import json
import logging
import sqlite3
from dataclasses import dataclass

from expandra.collect.http import safe_query
from expandra.common.timeutil import now_utc
from expandra.data.fields import load_fields
from expandra.store.settings import set_setting

log = logging.getLogger(__name__)

TERM_KEYS = ("github_topics", "hf_tasks", "keywords")


def profile_strings(raw: str) -> list[str]:
    values = json.loads(raw)
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError("문자열 배열이 필요합니다.")
    return values


@dataclass(frozen=True)
class Profile:
    fields: list[str]
    keywords: list[str]
    languages: list[str]
    os: str
    memory_gb: int
    accelerator: str
    allow_remote_api: bool


def save_profile(
    conn: sqlite3.Connection, profile: Profile, settings: dict[str, str]
) -> None:
    """입력과 모델 검증을 마친 뒤 프로필과 설정 전체를 한 번에 교체한다(§4.4)."""
    conn.execute("BEGIN")
    with conn:
        conn.execute(
            """
            INSERT INTO profile (id, fields, keywords, languages, os, memory_gb,
                                 accelerator, allow_remote_api, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                fields=excluded.fields, keywords=excluded.keywords,
                languages=excluded.languages, os=excluded.os,
                memory_gb=excluded.memory_gb, accelerator=excluded.accelerator,
                allow_remote_api=excluded.allow_remote_api, updated_at=excluded.updated_at
            """,
            (
                json.dumps(profile.fields),
                json.dumps(profile.keywords),
                json.dumps(profile.languages),
                profile.os,
                profile.memory_gb,
                profile.accelerator,
                profile.allow_remote_api,
                now_utc(),
            ),
        )
        for key, value in settings.items():
            if not set_setting(conn, key, value):
                # 다음 쓰기가 별도로 커밋되지 않도록 즉시 중단한다.
                raise sqlite3.DatabaseError("settings")


def _interests(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """두 열을 모두 검증한 뒤 사용한다. 손상된 프로필의 일부만 반영하지 않는다."""
    try:
        row = conn.execute(
            "SELECT fields, keywords FROM profile WHERE id = 1"
        ).fetchone()
        if row is None:
            return [], []
        return profile_strings(row[0]), profile_strings(row[1])
    except Exception:
        # §4.1 공유 함수. DB 경로나 원본 키워드가 예외 메시지에 포함될 수 있다.
        log.warning("관심사를 읽지 못해 기본 검색어만 사용합니다.")
        return [], []


def _add(target: dict[str, None], values: list[str]) -> None:
    for value in values:
        # 소문자 변환으로 허용되지 않은 원문 문자가 통과하지 않게 먼저 검사한다.
        term = safe_query(value)
        if term is not None:
            target[term.lower()] = None


def search_terms(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """프로필 분야 → 사용자 키워드 → 기본 분야 → 기본 AI 키워드 순으로 합친다.

    같은 종류 안에서는 소문자로 바꾼 첫 항목만 유지한다. 사용자 입력은
    keywords에만 넣으며 프로필이 없거나 읽기에 실패하면 기본값만 사용한다.
    """
    terms: dict[str, dict[str, None]] = {key: {} for key in TERM_KEYS}
    try:
        catalog = load_fields()
        fields = catalog["fields"]
        selected, keywords = _interests(conn)
        defaults = [name for name, field in fields.items() if field["default"]]
        names = [name.strip().lower() for name in selected]

        def add_fields(field_names: list[str]) -> None:
            for name in dict.fromkeys(field_names):
                # 사전에서 사라진 분야 ID는 검색어나 분류 태그로 보내지 않는다.
                if name in fields:
                    for key in TERM_KEYS:
                        _add(terms[key], fields[name][key])

        add_fields(names)
        _add(terms["keywords"], keywords)
        add_fields(defaults)
        _add(terms["keywords"], catalog["ai_keywords"])
    except Exception:
        log.warning("검색 용어를 만들지 못했습니다.")
        return {key: [] for key in TERM_KEYS}
    return {key: list(values) for key, values in terms.items()}
