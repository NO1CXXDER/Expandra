"""알림·지표 갱신과 추천이 공유하는 후보 판정(협업 문서 §3.2, §4.4)."""

import logging
import sqlite3
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby

from expandra.data.fields import load_fields
from expandra.data.matching import classify_item, matches_keyword
from expandra.recommend.profile import profile_strings
from expandra.recommend.requirements import Requirements, check_requirements

log = logging.getLogger(__name__)
_SOURCE_ORDER = ("github", "huggingface", "arxiv", "hackernews")


class MissingProfile(ValueError):
    """프로필을 먼저 설정해야 한다."""


@dataclass(frozen=True)
class Interests:
    fields: tuple[str, ...]
    keywords: tuple[str, ...]
    languages: tuple[str, ...]


@dataclass(frozen=True)
class Match:
    tech_id: int
    name: str
    published_at: str | None
    fields: tuple[str, ...]
    keywords: tuple[str, ...]
    languages: tuple[str, ...]
    language_score: Fraction
    sources: tuple[str, ...]

    @property
    def field_score(self) -> Fraction:
        if self.fields:
            return Fraction(1)
        return Fraction(1, 2) if self.keywords else Fraction(0)


@dataclass(frozen=True)
class Candidate:
    match: Match
    requirements: Requirements


def _interests(conn: sqlite3.Connection) -> Interests:
    row = conn.execute(
        "SELECT fields, keywords, languages FROM profile WHERE id=1"
    ).fetchone()
    if row is None:
        raise MissingProfile

    def terms(raw: str) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                v.strip().casefold() for v in profile_strings(raw) if v.strip()
            )
        )

    return Interests(*(terms(raw) for raw in row))


def _match(items: list[sqlite3.Row], profile: Interests, catalog: dict) -> Match:
    fields, keywords, hf_tags = set(), set(), set()
    dates: dict[str, str] = {}
    for item in items:
        source = item["source"]
        # DB 날짜는 UTC 고정 형식이다. 같은 출처에서는 최신 공개일을 쓴다.
        dates[source] = max(dates.get(source, ""), item["published_at"] or "")
        assigned, tags = classify_item(catalog, item)
        fields.update(assigned)
        texts = [item["title"], *tags]
        if source == "github" and item["summary"]:
            texts.append(item["summary"])
        if source == "huggingface":
            hf_tags.update(t.strip().casefold() for t in tags)
        for keyword in profile.keywords:
            if keyword not in keywords and any(
                matches_keyword(text, keyword) for text in texts
            ):
                keywords.add(keyword)

    languages = tuple(code for code in profile.languages if code in hf_tags)
    if not profile.languages or languages:
        language_score = Fraction(1)
    elif "huggingface" in dates:
        language_score = Fraction(0)
    else:
        language_score = Fraction(1, 2)
    sources = tuple(s for s in _SOURCE_ORDER if s in dates)
    return Match(
        items[0]["tech_id"],
        items[0]["name"],
        next((dates[s] for s in sources if dates[s]), None),
        tuple(f for f in profile.fields if f in fields),
        tuple(k for k in profile.keywords if k in keywords),
        languages,
        language_score,
        sources,
    )


def candidates(conn: sqlite3.Connection, tech_ids: list[int]) -> dict[int, Candidate]:
    """후보에 속하는 항목만 묶고, 관심사가 맞는 기술에 한해 원문을 검사한다."""
    profile = _interests(conn)
    if not profile.fields and not profile.keywords:
        return {}
    catalog = load_fields()
    ids = list(dict.fromkeys(tech_ids))
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    matches = {}
    for start in range(0, len(ids), 500):
        batch = ids[start : start + 500]
        marks = ",".join("?" for _ in batch)
        rows = cursor.execute(
            f"""SELECT i.tech_id, t.name, i.source, i.title, i.tags, i.extra,
                       CASE WHEN i.source='github' THEN i.summary END AS summary, i.published_at
                FROM item AS i JOIN tech AS t ON t.id=i.tech_id
                WHERE i.tech_id IN ({marks}) ORDER BY i.tech_id, i.id""",
            batch,
        )
        for tech_id, group in groupby(rows, key=lambda row: row["tech_id"]):
            match = _match(list(group), profile, catalog)
            if match.field_score:
                matches[tech_id] = match

    checks = check_requirements(conn, matches)
    return {
        key: Candidate(matches[key], checks[key])
        for key in ids
        if key in checks and not checks[key].excluded
    }


def filter_relevant(conn: sqlite3.Connection, tech_ids: list[int]) -> list[int]:
    """호출 순서대로 중복을 제거한다. 프로필이나 DB 오류 시 전체 알림을 방지한다."""
    try:
        return list(candidates(conn, tech_ids))
    except MissingProfile:
        log.warning("프로필이 없어 관심 기술을 고르지 못했습니다.")
    except Exception:
        # DB 경로, 사용자 키워드, 원문을 로그에 노출하지 않는다.
        log.warning("관심 기술을 고르지 못했습니다.")
    return []
