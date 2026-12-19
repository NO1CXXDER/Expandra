"""개인화 추천 점수와 추천 근거(협업 문서 §3.2)."""

import sqlite3
from dataclasses import dataclass
from fractions import Fraction

from expandra.common.text import for_terminal
from expandra.data.fields import load_fields
from expandra.i18n import SOURCE_NAMES, get_lang, t
from expandra.recommend.relevance import Candidate, candidates
from expandra.trend.change import Status
from expandra.trend.growth import Growth, Mode, analyze_growth


@dataclass(frozen=True)
class Recommendation:
    candidate: Candidate
    growth: Growth

    @property
    def tech_id(self) -> int:
        return self.candidate.match.tech_id

    @property
    def interest(self) -> Fraction:
        match = self.candidate.match
        return (4 * match.field_score + match.language_score) / 5

    @property
    def score(self) -> Fraction:
        return (3 * self.interest + 2 * self.growth.score) / 5


def rank(conn: sqlite3.Connection, limit: int | None = None) -> list[Recommendation]:
    """프로필과 지표를 같은 시점에서 읽는다. 프로필이 없으면 MissingProfile을 전달한다."""
    if limit is not None and limit < 0:
        raise ValueError("limit must be non-negative")
    conn.execute("SAVEPOINT expandra_rank")
    try:
        # 관심사·환경으로 표본을 좁히기 전에 전체 출처와 분야에서 백분위를 계산한다.
        growth = analyze_growth(conn)
        eligible = candidates(conn, list(growth))
    finally:
        conn.execute("RELEASE expandra_rank")
    result = [
        Recommendation(candidate, growth[key]) for key, candidate in eligible.items()
    ]
    # 안정 정렬로 동점 처리. 공개일이 없으면 뒤로, 날짜도 같으면 ID 오름차순이다.
    result.sort(key=lambda row: row.tech_id)
    result.sort(
        key=lambda row: (row.score, row.candidate.match.published_at or ""),
        reverse=True,
    )
    return result[:limit]


def reasons(row: Recommendation) -> tuple[str, ...]:
    """현재 화면 언어로 실제 점수에 기여한 항목을 설명한다. 원문이나 모델을 사용하지 않는다."""
    match = row.candidate.match
    if match.fields:
        catalog = load_fields()["fields"]
        names = [
            catalog.get(f, {}).get("name", {}).get(get_lang(), f) for f in match.fields
        ]
        interest = t("ui.rank.fields", values=for_terminal(", ".join(names)))
    else:
        interest = t("ui.rank.keywords", values=for_terminal(", ".join(match.keywords)))
    if match.languages:
        language = t(
            "ui.rank.language", values=for_terminal(", ".join(match.languages))
        )
    elif not match.language_score:
        language = t("ui.rank.unconfirmed")
    elif match.language_score == 1:
        language = t("ui.rank.any")
    else:
        language = t("ui.rank.neutral")

    growth = row.growth
    parts = [interest, language]
    if growth.status == Status.CHECK:
        parts.append(t("ui.rank.check"))
    if growth.mode in (Mode.GROWTH, Mode.POPULARITY) and growth.selected is not None:
        parts.append(
            t(
                f"ui.rank.{growth.mode.value}",
                source=SOURCE_NAMES[growth.selected.source],
                value=f"{float(growth.score) * 100:.1f}",
            )
        )
    else:
        parts.append(t(f"ui.rank.{growth.mode.value}"))
    return tuple(parts)
