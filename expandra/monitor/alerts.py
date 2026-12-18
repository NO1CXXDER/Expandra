"""알림(A). 협업 문서 §3.1 "알림"과 "미룬 조회", §4.2 `alert`.

수집이 끝난 뒤 새 기술과 새 버전을 `filter_relevant()`로 걸러 `alert`에 적고 화면에 보일 글을
만든다. 수집한 자료는 이미 저장된 뒤이므로, 여기서 실패해도 자료는 남는다.

새 버전인지는 저장할 때 정한다(`refine/merge.py`). 릴리스를 조회한 적이 있는 저장소에서 처음 보는
태그만 여기로 온다.
"""

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from expandra.common.text import for_terminal, strip_control
from expandra.common.timeutil import now_utc
from expandra.i18n import t
from expandra.recommend.relevance import filter_relevant

if TYPE_CHECKING:  # watch.py가 이 모듈을 부르므로 서로 읽지 않게 한다
    from expandra.monitor.watch import RunReport

log = logging.getLogger(__name__)

NEW_TECH = "new_tech"
NEW_VERSION = "new_version"

# 화면에 보일 이름과 태그의 최대 길이. 이름은 이미 이 길이로 잘려 저장된다(`refine/clean.py`).
_NAME_MAX = 200
_TAG_MAX = 100


@dataclass(frozen=True)
class Alert:
    """알림 하나. `name`과 `tag`는 받은 그대로이므로 화면에는 `alert_lines()`로만 보인다."""

    kind: str
    tech_id: int
    name: str
    url: str
    tag: str | None = None


def record_alerts(conn: sqlite3.Connection, report: "RunReport") -> list[Alert]:
    """실행 하나의 알림을 적고, 화면에 보일 알림을 돌려준다."""
    save_alerts(conn, report)
    return load_alerts(conn, report.run_id)


def save_alerts(conn: sqlite3.Connection, report: "RunReport") -> None:
    """실행 하나의 알림을 한 트랜잭션으로 적는다. 이미 적힌 알림은 다시 적지 않는다.

    수집한 자료를 모두 저장한 뒤 트랜잭션 밖에서 부른다. DB 오류(`sqlite3.Error`)는 그대로 던진다
    (`run_cycle()`의 약속, §4.4). 그때 이 실행의 알림은 하나도 적히지 않고, 다음 실행에서는 이미 본
    것이므로 다시 나오지 않는다. 부른 쪽(`watch._close()`)이 실행 기록에 이유를 남긴다.
    """
    wanted: list[tuple[int, str, str | None]] = [
        *((tech_id, NEW_VERSION, tag) for tech_id, tag in report.new_versions),
        *((tech_id, NEW_TECH, None) for tech_id in _new_techs(report)),
    ]
    relevant = _relevant(conn, list(dict.fromkeys(i for i, _, _ in wanted)))
    created_at = now_utc()
    with conn:
        for tech_id, kind, tag in dict.fromkeys(wanted):
            if tech_id not in relevant or _is_recorded(conn, tech_id, kind, tag):
                continue
            detail = {} if tag is None else {"tag": tag}
            conn.execute(
                "INSERT INTO alert (run_id, tech_id, kind, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    report.run_id,
                    tech_id,
                    kind,
                    json.dumps(detail, ensure_ascii=False),
                    created_at,
                ),
            )


def load_alerts(conn: sqlite3.Connection, run_id: int) -> list[Alert]:
    """실행 하나가 남긴 알림. `run_cycle()`은 실행 ID만 돌려주므로 `watch`가 이것으로 읽는다."""
    rows = conn.execute(
        "SELECT kind, tech_id, name, canonical_url, detail FROM alert "
        "JOIN tech ON tech.id = alert.tech_id WHERE run_id = ? ORDER BY alert.id",
        (run_id,),
    )
    return [
        Alert(
            row["kind"],
            row["tech_id"],
            row["name"],
            row["canonical_url"],
            json.loads(row["detail"]).get("tag"),
        )
        for row in rows
    ]


def alert_lines(alerts: list[Alert]) -> list[str]:
    """화면에 보일 줄. `for_terminal()`을 거쳤으므로 Rich 마크업으로 출력한다."""
    if not alerts:
        return []
    lines = [t("collect.alert.title", count=len(alerts))]
    for alert in alerts:
        text = t(
            f"collect.alert.{alert.kind}",
            name=_one_line(alert.name, _NAME_MAX),
            tag=_one_line(alert.tag or "", _TAG_MAX),
            id=alert.tech_id,
        )
        # 이름과 태그를 따로 이스케이프하면 `[`와 `]`가 나뉘어 있다가 합쳐져 마크업이 된다.
        # 그래서 합친 줄을 한 번에 정리한다.
        lines += [
            for_terminal(f"  {text}"),
            for_terminal(f"    {_one_line(alert.url)}"),
        ]
    return lines


def _one_line(text: str, limit: int | None = None) -> str:
    """줄바꿈으로 다른 알림인 척하거나, 긴 글로 화면을 덮지 못하게 한다."""
    return " ".join(strip_control(text).split())[:limit]


def _new_techs(report: "RunReport") -> list[int]:
    """알릴 새 기술. 이번 실행 전에 성공한 적이 없는 출처에서 생긴 것은 뺀다(§3.1)."""
    first_time = {
        tech_id
        for source in report.sources
        if source.last_success_at is None
        for tech_id in source.new_tech_ids
    }
    return [i for i in report.new_tech_ids if i not in first_time]


def _relevant(conn: sqlite3.Connection, tech_ids: list[int]) -> set[int]:
    if not tech_ids:
        return set()
    try:
        return set(filter_relevant(conn, tech_ids))
    except sqlite3.Error:
        raise
    except Exception as exc:
        # 약속(§4.1의 2번)대로면 오지 않는다. 걸러 내지 못했다고 수집까지 실패로 만들지 않는다.
        log.warning("알림을 거르지 못해 내지 않습니다: %s", type(exc).__name__)
        return set()


def _is_recorded(
    conn: sqlite3.Connection, tech_id: int, kind: str, tag: str | None
) -> bool:
    """이미 알린 것인가. 기술을 합치면 예전 알림도 남은 기술로 옮겨진다(§3.1 "기술 합치기")."""
    rows = conn.execute(
        "SELECT detail FROM alert WHERE tech_id = ? AND kind = ?", (tech_id, kind)
    )
    return any(json.loads(row["detail"]).get("tag") == tag for row in rows)
