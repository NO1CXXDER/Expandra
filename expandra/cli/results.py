"""추천 목록과 기술 상세 화면. 읽기와 로컬 추론을 분리한다."""

import json
from urllib.parse import urlsplit

import typer
from rich.markup import render

from expandra.cli.layout import grouped, output_width
from expandra.common.limits import SOURCES
from expandra.common.text import for_terminal
from expandra.common.timeutil import parse_utc
from expandra.guide.extract import SECTIONS, clean, extract
from expandra.i18n import SOURCE_NAMES, t
from expandra.monitor.screen import local_time as collection_time
from expandra.monitor.watch import limit_error, split_errors
from expandra.refine.merge import current_tech_id, declared_links, official_url
from expandra.trend.change import Status

METRICS = {
    "stars": "Stars",
    "forks": "Forks",
    "downloads_total": "Downloads",
    "likes": "Likes",
    "points": "Points",
    "comments": "Comments",
}
CONDITIONS = ("os", "memory", "accelerator", "remote_api")


def text(value: str) -> str:
    # Rich의 이스케이프를 평문으로 풀어 명령과 대괄호를 그대로 출력한다.
    return render(for_terminal(clean(str(value))), emoji=False).plain


def line(value: str) -> str:
    return " ".join(text(value).split())


def link(url: str) -> str:
    try:
        parts = urlsplit(url)
        if (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not parts.username
            and clean(url) == url
            and not any(c.isspace() for c in url)
        ):
            return line(url)
    except ValueError:
        pass
    return t("ui.result.unknown")


def local_time(stamp):
    when = parse_utc(stamp) if stamp else None
    return (
        when.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        if when
        else t("ui.result.unknown")
    )


def _problem_parts(source, count, error, last, resume):
    """수집과 지표 갱신을 구분하고 내부 오류 문구는 화면에 보내지 않는다."""
    name = SOURCE_NAMES[source]
    search, refresh, refresh_limit = split_errors(
        source, error if isinstance(error, str) else ""
    )
    limited = limit_error(source, "") in (search or "")
    if not search and (refresh or refresh_limit):
        yield t("ui.result.refresh_incomplete", source=name)
    elif type(count) is int and count >= 0:
        # counts의 키는 검색이 끝났다는 뜻이다. 저장 건수가 0일 수도 있다.
        yield t("ui.result.partial", source=name, count=count)
    elif limited:
        yield t("ui.result.deferred", source=name)
    else:
        yield t("ui.result.failed", source=name, last=local_time(last))

    if limited or refresh_limit:
        yield t("ui.result.rate_limit")
        if resume:
            yield t("ui.result.resume", time=collection_time(resume, round_up=True))


def problems(conn, width=None):
    # 최근 실행에서 생략된 출처는 그 출처의 마지막 시도까지 거슬러 올라간다.
    remaining = set(SOURCES)
    states = {
        source: (last, resume)
        for source, last, resume in conn.execute(
            "SELECT source,last_success_at,resume_at FROM source_state"
        )
    }
    for counts, errors in conn.execute(
        "SELECT counts,errors FROM sync_run WHERE status!='running' ORDER BY id DESC"
    ):
        try:
            saved, failed = json.loads(counts), json.loads(errors)
        except ValueError:
            continue
        if not isinstance(saved, dict) or not isinstance(failed, dict):
            continue
        for source in SOURCES:
            if source in remaining and source in failed:
                last, resume = states.get(source, (None, None))
                parts = _problem_parts(
                    source, saved.get(source), failed[source], last, resume
                )
                yield grouped(parts, " · ", width, "")
        remaining.difference_update(saved, failed)
        if not remaining:
            break


def conditions(checks, detail=False):
    if checks is None:
        yield t("ui.result.profile")
        return
    for key in CONDITIONS:
        condition = getattr(checks, key)
        yield t("ui.result." + key) + " · " + t("ui.result." + condition.status.value)
        if detail:
            for e in condition.evidence:
                yield f"  {SOURCE_NAMES[e.source]} L{e.line}  {line(e.quote)}"
    if detail:
        for size in checks.estimated_bytes.values():
            yield t("ui.result.estimate", size=f"{size / 1e9:.2f}")


def metrics(item, *, width=None, prefix=""):
    parts = []
    for name, m in item.metrics.items():
        label = METRICS[name]
        value = f"{m.current:,}" if m.current is not None else "—"
        if (
            m.status in (Status.MEASURED, Status.CHECK)
            and m.delta is not None
            and m.seconds is not None
        ):
            delta = t(
                "ui.result.delta",
                delta=f"{m.delta:+,}",
                hours=f"{m.seconds / 3600:.2f}".rstrip("0").rstrip("."),
            )
            if m.status == Status.CHECK:
                delta += " · " + t("ui.result.check")
        else:
            delta = t("ui.result." + m.status.value)
        parts.append(f"{label} {value} ({delta})")
    if item.downloads_30d is not None:
        parts.append(t("ui.result.month", count=f"{item.downloads_30d:,}"))
    if not parts:
        parts.append(t("ui.result.no_metric"))
    if prefix:
        parts[0] = f"{prefix}  {parts[0]}"
    return grouped(parts, " · ", width, "   " if prefix else "")


def trends(conn, limit):
    if not conn.execute("SELECT 1 FROM profile WHERE id=1").fetchone():
        typer.echo(t("ui.result.profile"))
        raise typer.Exit(1)
    from expandra.recommend.rank import rank, reasons

    rows = rank(conn, limit)
    typer.echo(t("ui.result.top", count=len(rows)))
    width = output_width()
    for message in problems(conn, width):
        typer.echo(message)
    if not rows:
        stored = conn.execute("SELECT 1 FROM tech LIMIT 1").fetchone()
        hint = t("ui.result.no_match" if stored else "ui.result.empty")
        typer.echo(grouped([hint], " ", width, ""))
        return
    for pos, row in enumerate(rows, 1):
        match = row.candidate.match
        title = f"{pos}. {line(match.name)}"
        score = t("ui.result.score", value=f"{float(row.score):.2f}")
        typer.echo(
            "\n" + grouped([title, f"ID {row.tech_id}", score], "  ·  ", width, "")
        )
        reasons_text = (render(s, emoji=False).plain for s in reasons(row))
        typer.echo(grouped(reasons_text, " / ", width))
        typer.echo(grouped(conditions(row.candidate.requirements), "   ", width))
        for item in row.growth.items:
            typer.echo(metrics(item, width=width, prefix=SOURCE_NAMES[item.source]))
    if len(rows) < limit:
        typer.echo(t("ui.result.short", limit=limit, count=len(rows)))


def details(conn, key):
    return conn.execute(
        """
        SELECT i.*, d.body, d.fetched_at,
          (SELECT tag FROM item_version v WHERE v.item_id=i.id
           ORDER BY coalesce(v.published_at,v.first_seen) DESC, v.first_seen DESC,v.tag LIMIT 1) AS version
        FROM item i LEFT JOIN document d ON d.item_id=i.id AND
          ((i.source='github' AND d.kind='readme') OR (i.source='huggingface' AND d.kind='model_card'))
        WHERE i.tech_id=? ORDER BY CASE i.source WHEN 'github' THEN 1 WHEN 'huggingface' THEN 2
          WHEN 'arxiv' THEN 3 ELSE 4 END,i.id
    """,
        (key,),
    ).fetchall()


def official(items):
    """같은 기술에 직접 연결된 양방향 선언만 인정한다."""
    links = {}
    for item in items:
        source = item["source"]
        if source == "hackernews":
            continue
        url = official_url(source, item["external_id"])
        links[url] = declared_links(
            item["summary"] if source == "arxiv" else item["body"]
        )
    return {
        url
        for url, targets in links.items()
        if url.startswith("https://github.com/")
        and any(
            target.startswith(("https://huggingface.co/", "https://arxiv.org/abs/"))
            and url in links.get(target, ())
            for target in targets
        )
    }


def source_lines(item, confirmed):
    source = item["source"]
    url = link(item["url"])
    yield f"\n{SOURCE_NAMES[source]} · {line(item['external_id'])}"
    yield url
    yield t("ui.result.date", date=local_time(item["published_at"]))
    if item["summary"]:
        yield line(item["summary"])
    if source not in ("github", "huggingface"):
        return
    license_id = (item["license"] or "").strip()
    if not license_id or license_id.upper() == "NOASSERTION":
        license_id = t("ui.result.unknown")
    yield t("ui.result.license", value=line(license_id))
    if source == "github":
        status = (
            "official"
            if official_url(source, item["external_id"]) in confirmed
            else "self"
        )
        yield (
            t("ui.result.owner", name=line(item["external_id"].partition("/")[0]))
            + " · "
            + t("ui.result." + status)
        )
    else:
        try:
            gated = json.loads(item["extra"]).get("gated")
        except (ValueError, AttributeError):
            gated = None
        mode = (
            "open"
            if gated is False
            else gated
            if gated in ("manual", "auto")
            else "unknown"
        )
        yield t("ui.result.gated", value=t("ui.result." + mode))
        if not item["body"]:
            yield t("ui.result.hf_check") + " · " + url
    if not item["body"]:
        yield t("ui.result.missing")
        return
    version = (
        line(item["version"]) if item["version"] else local_time(item["fetched_at"])
    )
    yield t("ui.result.guide", version=version, url=url)
    yield t("ui.result.review")
    sections = extract(item["body"])
    for key in SECTIONS:
        yield "  " + t("ui.result." + key)
        excerpt = sections.get(key)
        if not excerpt:
            yield "    " + t("ui.result.missing")
            continue
        if excerpt.removed:
            yield "    " + t("ui.result.hidden")
        for is_code, content in excerpt.parts:
            if is_code:
                yield "    ┌─ " + t("ui.result.code")
            yield text(content)
            if is_code:
                yield "    └────"


def show(conn, tech_id, *, retry_summary=False):
    conn.execute("SAVEPOINT expandra_show")
    try:
        key = current_tech_id(conn, tech_id) if 0 < tech_id < 2**63 else None
        if key is None:
            typer.echo(t("ui.result.not_found", tech_id=tech_id))
            raise typer.Exit(1)
        name = conn.execute("SELECT name FROM tech WHERE id=?", (key,)).fetchone()[0]
        items = details(conn, key)
        checks = None
        if conn.execute("SELECT 1 FROM profile WHERE id=1").fetchone():
            from expandra.recommend.requirements import check_requirements

            checks = check_requirements(conn, [key]).get(key)
    finally:
        conn.execute("RELEASE expandra_show")
    typer.echo(f"{line(name)}  ·  ID {key}")
    from expandra.llm.summary import prepare, summarize

    prepared = prepare(items)
    if prepared.flagged:
        typer.echo(t("ui.result.warning"))
    typer.echo(t("ui.result.compatibility"))
    for message in conditions(checks, detail=True):
        typer.echo(message)
    confirmed = official(items)
    for item in items:
        for message in source_lines(item, confirmed):
            typer.echo(message)
    summarize(
        conn,
        key,
        items,
        lambda msg: typer.echo(text(msg)),
        prepared=prepared,
        retry=retry_summary,
    )
