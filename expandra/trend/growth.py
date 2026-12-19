"""프로필 필터 적용 전, 전체 관측 표본의 상대 성장 계산(협업 문서 §3.2)."""

import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from itertools import groupby

from expandra.trend.change import ItemChanges, Status, load_changes

MIN_GROUP = 5


class Mode(StrEnum):
    GROWTH = "growth"
    POPULARITY = "popularity"
    OBSERVING = "observing"
    NO_METRIC = "no_metric"


@dataclass(frozen=True)
class Comparison:
    fields: tuple[str, ...]  # 빈 튜플이면 출처 전체
    size: int
    percentile: Fraction


@dataclass(frozen=True)
class Growth:
    tech_id: int
    score: Fraction
    mode: Mode
    selected: ItemChanges | None
    comparisons: tuple[Comparison, ...]
    items: tuple[ItemChanges, ...]

    @property
    def status(self) -> Status:
        if self.selected is not None and self.selected.primary is not None:
            return self.selected.primary.status
        return Status.NO_METRIC if self.mode == Mode.NO_METRIC else Status.OBSERVING


def _percentiles(
    values: dict[int, Fraction], members: Sequence[int]
) -> dict[int, Fraction]:
    """동점은 0부터 시작하는 순위의 평균을 쓴다. 단독 표본은 중립값이다."""
    if len(members) == 1:
        return {members[0]: Fraction(1, 2)}
    ranks = {}
    lower = 0
    ordered = sorted(members, key=values.__getitem__)
    for _, group in groupby(ordered, key=values.__getitem__):
        tied = list(group)
        rank = Fraction(2 * lower + len(tied) - 1, 2 * (len(members) - 1))
        for item_id in tied:
            ranks[item_id] = rank
        lower += len(tied)
    return ranks


def _compare_source(
    items: list[ItemChanges], values: dict[int, Fraction]
) -> dict[int, list[Comparison]]:
    """출처 안에서 분야별 표본을 만들고, 구성원이 같은 집단은 한 번만 반영한다."""
    by_field = defaultdict(list)
    members = []
    for item in items:
        members.append(item.item_id)
        for field in item.fields:
            by_field[field].append(item.item_id)

    # 모든 목록은 같은 순서로 만들었으므로 ID 튜플로 구성원 일치를 판별할 수 있다.
    groups = defaultdict(list)
    for field, ids in sorted(by_field.items()):
        if len(ids) >= MIN_GROUP:
            groups[tuple(ids)].append(field)

    result = defaultdict(list)
    for ids, fields in groups.items():
        ranks = _percentiles(values, ids)
        for item_id, rank in ranks.items():
            result[item_id].append(Comparison(tuple(fields), len(ids), rank))

    # 분야를 정할 수 없거나 한 분야라도 표본이 적으면 출처 전체를 한 번 쓴다.
    # 이미 분야 집단 하나가 전체와 같으면 같은 비교를 다시 더하지 않는다.
    if tuple(members) not in groups:
        fallback = [
            item.item_id
            for item in items
            if (
                not item.fields
                or any(len(by_field[f]) < MIN_GROUP for f in item.fields)
            )
        ]
        if fallback:
            ranks = _percentiles(values, members)
            for item_id in fallback:
                result[item_id].append(Comparison((), len(members), ranks[item_id]))
    return result


def _comparisons(items: list[ItemChanges], mode: Mode) -> dict[int, list[Comparison]]:
    # 실측과 현재 인기도는 유효한 표본부터 다르다. 집단 크기도 따로 센다.
    sources = defaultdict(list)
    values = {}
    for item in items:
        metric = item.primary
        if metric is None:
            continue
        value = metric.daily if mode == Mode.GROWTH else metric.current
        if value is not None:
            values[item.item_id] = Fraction(value)
            sources[item.source].append(item)
    result = {}
    for source_items in sources.values():
        result.update(_compare_source(source_items, values))
    return result


def analyze_growth(conn: sqlite3.Connection) -> dict[int, Growth]:
    """기술별 백분위와 그 근거를 반환한다. 실측 0점도 현재 인기도보다 우선한다."""
    items = load_changes(conn)
    by_tech = defaultdict(list)
    for item in items:
        by_tech[item.tech_id].append(item)

    results = {}
    for mode in (Mode.GROWTH, Mode.POPULARITY):
        if len(results) == len(by_tech):
            break
        comparisons = _comparisons(items, mode)
        for tech_id, linked in by_tech.items():
            if tech_id in results:
                continue
            best = None
            for item in linked:
                groups = comparisons.get(item.item_id)
                if not groups:
                    continue
                score = sum(c.percentile for c in groups) / len(groups)
                if best is None or score > best[0]:
                    best = score, item, tuple(groups)
            if best is not None:
                score, item, evidence = best
                results[tech_id] = Growth(
                    tech_id, score, mode, item, evidence, tuple(linked)
                )

    for tech_id, linked in by_tech.items():
        if tech_id not in results:
            mode = (
                Mode.NO_METRIC
                if all(i.primary is None for i in linked)
                else Mode.OBSERVING
            )
            results[tech_id] = Growth(
                tech_id, Fraction(0), mode, None, (), tuple(linked)
            )
    return results
