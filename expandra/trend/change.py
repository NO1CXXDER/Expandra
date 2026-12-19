"""항목별 관측 간격과 실제 변화량(협업 문서 §3.2)."""

import json
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from itertools import groupby

from expandra.common.timeutil import now_utc, parse_utc
from expandra.data.fields import load_fields
from expandra.data.matching import match_fields

DAY = 24 * 60 * 60
# 첫 번째가 성장 비교용 대표 지표다. 최근 30일 다운로드는 현재값만 보관한다.
METRICS = {
    "github": ("stars", "forks"),
    "huggingface": ("downloads_total", "likes"),
    "hackernews": ("points", "comments"),
    "arxiv": (),
}


class Status(StrEnum):
    MEASURED = "measured"
    OBSERVING = "observing"
    CHECK = "check"
    NO_METRIC = "no_metric"


@dataclass(frozen=True)
class Change:
    current: int | None
    previous: int | None = None
    previous_at: str | None = None
    seconds: int | None = None
    delta: int | None = None
    daily: Fraction | None = None
    status: Status = Status.OBSERVING


@dataclass(frozen=True)
class ItemChanges:
    item_id: int
    tech_id: int
    source: str
    fields: frozenset[str]
    captured_at: str | None
    metrics: dict[str, Change]
    downloads_30d: int | None

    @property
    def primary(self) -> Change | None:
        names = METRICS[self.source]
        return self.metrics[names[0]] if names else None


# 하나의 SELECT에서 같은 시점의 자료를 읽는다. 복합 기본 키로 항목마다
# 최신 시각을 찾은 뒤 그 시각 기준 18~30시간 전 구간만 읽는다.
_OBSERVATIONS = """
SELECT i.id, i.tech_id, i.source, i.title, i.tags, i.extra,
       CASE WHEN i.source = 'github' THEN i.summary END AS summary,
       s.captured_at, s.downloads_30d,
       s.stars, s.forks, s.downloads_total, s.likes, s.points, s.comments,
       p.captured_at AS previous_at,
       p.stars AS prev_stars, p.forks AS prev_forks,
       p.downloads_total AS prev_downloads_total, p.likes AS prev_likes,
       p.points AS prev_points, p.comments AS prev_comments
FROM item AS i
LEFT JOIN metric_snapshot AS s ON s.item_id = i.id AND s.captured_at = (
    SELECT max(captured_at) FROM metric_snapshot
    WHERE item_id = i.id AND captured_at <= ?
)
LEFT JOIN metric_snapshot AS p ON p.item_id = i.id AND p.captured_at BETWEEN
    strftime('%Y-%m-%dT%H:%M:%SZ', s.captured_at, '-30 hours') AND
    strftime('%Y-%m-%dT%H:%M:%SZ', s.captured_at, '-18 hours')
ORDER BY i.id
"""


def _change(
    name: str, current: int | None, history: list[tuple[int, sqlite3.Row]]
) -> Change:
    if current is None:
        return Change(None)
    # 같은 거리면 더 최근 관측을 선택한다. 지표마다 결측 시점이 다를 수 있다.
    for seconds, row in history:
        previous = row[f"prev_{name}"]
        if previous is None:
            continue
        delta = current - previous
        if name == "downloads_total" and delta < 0:
            return Change(
                current,
                previous,
                row["previous_at"],
                seconds,
                delta,
                status=Status.CHECK,
            )
        return Change(
            current,
            previous,
            row["previous_at"],
            seconds,
            delta,
            Fraction(delta * DAY, seconds),
            Status.MEASURED,
        )
    return Change(current)


def _fields(catalog: dict, item: sqlite3.Row) -> frozenset[str]:
    try:
        tags = json.loads(item["tags"])
    except ValueError:
        tags = []
    try:
        extra = json.loads(item["extra"])
    except ValueError:
        extra = {}
    pipeline = extra.get("pipeline_tag") if isinstance(extra, dict) else None
    return frozenset(
        match_fields(
            catalog,
            item["source"],
            title=item["title"],
            tags=[t for t in tags if isinstance(t, str)]
            if isinstance(tags, list)
            else (),
            pipeline_tag=pipeline if isinstance(pipeline, str) else None,
            summary=item["summary"],
        )
    )


def load_changes(conn: sqlite3.Connection) -> list[ItemChanges]:
    """미래 관측을 제외한다. 이력이 없거나 지표가 없는 항목도 결과에 남긴다."""
    catalog = load_fields()
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    rows = cursor.execute(_OBSERVATIONS, (now_utc(),))
    results = []
    for item_id, group in groupby(rows, key=lambda row: row["id"]):
        observations = list(group)
        item = observations[0]
        latest = parse_utc(item["captured_at"]) if item["captured_at"] else None
        history = []
        if latest is not None:
            for row in observations:
                if row["previous_at"] and (previous := parse_utc(row["previous_at"])):
                    history.append((int((latest - previous).total_seconds()), row))
        history.sort(key=lambda pair: (abs(pair[0] - DAY), pair[0]))
        source = item["source"]
        results.append(
            ItemChanges(
                item_id,
                item["tech_id"],
                source,
                _fields(catalog, item),
                item["captured_at"],
                {name: _change(name, item[name], history) for name in METRICS[source]},
                item["downloads_30d"] if source == "huggingface" else None,
            )
        )
    return results
