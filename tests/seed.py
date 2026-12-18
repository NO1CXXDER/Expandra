"""협업 문서 §4.8의 개발용 DB. 수집기·모델 없이 가상 관측 결과를 만든다.

새 파일을 EXPANDRA_DB로 지정한 뒤 uv run python tests/seed.py 를 실행한다.
--day 1은 첫날만, --day 2(기본)는 첫날을 포함한 둘째 날까지 생성한다.
--profile mac(기본)은 §8.2 시연 조건이다. 다른 프로필은 --help 참고.
알림과 실행 기록은 예상 상태이며 실제 sync의 동작은 별도로 시험한다.
"""

import argparse
import csv
import hashlib
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from expandra.store.db import connect
from expandra.store.lock import reject_reserved_path
from expandra.store.settings import set_setting

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROFILES = sorted(p.stem for p in (FIXTURES / "profiles").glob("*.json"))
TIMES = ("2026-12-17T03:00:00Z", "2026-12-18T03:00:00Z")
OWNER = "expandra-fixture"
BASE = {
    "github": "https://github.com/",
    "huggingface": "https://huggingface.co/",
    "arxiv": "https://arxiv.org/abs/",
    "hackernews": "https://news.ycombinator.com/item?id=",
}
# catalog.tsv의 day1, day2 열에 나열된 값 순서. arXiv는 버전만 기록한다.
METRICS = {
    "github": ("stars", "forks"),
    "huggingface": ("downloads_total", "likes", "downloads_30d"),
    "hackernews": ("points", "comments"),
}
PUBLISHED = {
    "github": "2026-11-20",
    "huggingface": "2026-10-08",
    "arxiv": "2026-12-01",
    "hackernews": "2026-12-16",
}


def _insert(conn, table, **values):
    """테이블과 열 이름은 코드에 정의된 것만 쓰고 표본 값은 바인딩한다."""
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    conn.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )


def _profile(conn, name):
    data = json.loads(
        (FIXTURES / "profiles" / f"{name}.json").read_text(encoding="utf-8")
    )
    _insert(
        conn,
        "profile",
        id=1,
        fields=json.dumps(data["fields"]),
        keywords=json.dumps(data["keywords"]),
        languages=json.dumps(data["languages"]),
        os=data["os"],
        memory_gb=data["memory_gb"],
        accelerator=data["accelerator"],
        allow_remote_api=data["allow_remote_api"],
        updated_at=TIMES[0],
    )
    for key, value in (("lang", "ko"), ("interval.default", "120")):
        if not set_setting(conn, key, value):
            raise ValueError(f"설정을 저장하지 못했습니다 ({key}).")


def _external_id(row):
    number = int(row["item_id"])
    if row["source"] == "arxiv":
        return f"2612.{99000 + number}"
    if row["source"] == "hackernews":
        return str(99000000 + number)
    return f"{OWNER}/{row['title']}"


def _extra(row, day):
    if row["source"] == "github":
        return {"owner": OWNER, "homepage": None, "fork": False, "archived": False}
    if row["source"] == "huggingface":
        return {
            "pipeline_tag": row["task"],
            "gated": "manual" if row["title"] == "slide-lens" else False,
            "params": 12_000_000_000 if row["title"] == "asr-c" else None,
        }
    if row["source"] == "arxiv":
        return {"primary_category": row["tag"], "version": row[f"day{day}"]}
    return {}


def _document(conn, row):
    prefix, kind = {"github": ("gh", "readme"), "huggingface": ("hf", "model_card")}[
        row["source"]
    ]
    path = FIXTURES / "docs" / f"{prefix}__{OWNER}__{row['title']}.md"
    if not path.is_file():
        return
    raw = path.read_bytes()
    _insert(
        conn,
        "document",
        item_id=int(row["item_id"]),
        kind=kind,
        body=raw.decode("utf-8"),
        sha256=hashlib.sha256(raw).hexdigest(),
        fetched_at=TIMES[0],
    )


def _observations(conn, row, times, url, published):
    source, item_id = row["source"], int(row["item_id"])
    for day, captured in enumerate(times, 1):
        value = row[f"day{day}"]
        if source in METRICS:
            metrics = dict(zip(METRICS[source], map(int, value.split()), strict=True))
            _insert(
                conn,
                "metric_snapshot",
                item_id=item_id,
                captured_at=captured,
                **metrics,
            )

        if source == "arxiv":
            if day == 2 and value == row["day1"]:
                continue
            tag, version_url = value, url + value
        elif row["title"] == "ko-asr":
            tag = ("v1.0.0", "v1.1.0")[day - 1]
            version_url = f"{url}/releases/tag/{tag}"
        else:
            continue
        _insert(
            conn,
            "item_version",
            item_id=item_id,
            tag=tag,
            url=version_url,
            published_at=published if day == 1 else "2026-12-18T01:00:00Z",
            first_seen=captured,
        )


def _populate(conn, day, profile):
    times = TIMES[:day]
    with (FIXTURES / "catalog.tsv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    urls = {int(r["item_id"]): BASE[r["source"]] + _external_id(r) for r in rows}
    counts = Counter(r["source"] for r in rows)
    _profile(conn, profile)
    for run_id, captured in enumerate(times, 1):
        _insert(
            conn,
            "sync_run",
            id=run_id,
            started_at=captured,
            finished_at=captured,
            status="ok",
            counts=json.dumps(counts),
        )
    for source in counts:
        _insert(conn, "source_state", source=source, last_success_at=times[-1])

    # 대표 자료의 ID가 기술 ID다. 1과 31은 상호 공식 링크, 31→2는 단순 비교다.
    for row in rows:
        item_id, tech_id = int(row["item_id"]), int(row["tech_id"])
        if item_id == tech_id:
            _insert(
                conn,
                "tech",
                id=tech_id,
                name=row["title"],
                canonical_url=urls[item_id],
                first_seen=times[0],
            )
    for row in rows:
        item_id, source, title = int(row["item_id"]), row["source"], row["title"]
        links = [urls[n] for n in {1: [31], 31: [1, 2]}.get(item_id, [])]
        date = "2026-12-10" if title == "edge-asr" else PUBLISHED[source]
        published = f"{date}T00:{item_id:02d}:00Z"
        license_id = {"github": "MIT", "huggingface": "apache-2.0"}.get(source)
        _insert(
            conn,
            "item",
            id=item_id,
            tech_id=int(row["tech_id"]),
            source=source,
            external_id=_external_id(row),
            url=urls[item_id],
            title=title,
            summary=row["purpose"].split(" · ")[0],
            tags=json.dumps([row["tag"]] if row["tag"] else []),
            language="Python" if source == "github" else None,
            license="NOASSERTION" if title == "patch-scribe" else license_id,
            extra=json.dumps(_extra(row, day)),
            published_at=published,
            first_seen=times[0],
            last_seen=times[-1],
            links=json.dumps(links),
            detail_checked_at=times[0] if source in ("github", "huggingface") else None,
        )
        if source in ("github", "huggingface"):
            _document(conn, row)
        _observations(conn, row, times, urls[item_id], published)

    if day == 2:
        _insert(
            conn,
            "alert",
            run_id=2,
            tech_id=1,
            kind="new_version",
            detail=json.dumps({"tag": "v1.1.0"}),
            created_at=times[-1],
        )


def build(day: int = 2, profile: str = "mac") -> Path:
    """실제 사용자 DB로 대체하지 않고 지정된 새 경로에만 완성본을 만든다."""
    filename = os.environ.get("EXPANDRA_DB", "")
    if not filename.strip():
        raise ValueError("EXPANDRA_DB에 새 시험용 DB 경로를 지정하세요.")
    if day not in (1, 2) or profile not in PROFILES:
        raise ValueError("날짜 또는 프로필이 잘못되었습니다.")
    target = Path(filename)
    reject_reserved_path(target)
    # 이전 DB의 저널이 남은 경로에 새 DB를 두면 다음 연결에서 섞일 수 있다.
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = Path(filename + suffix)
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 같은 파일 시스템에서 완성본만 연결한다. 기존 파일이나 링크를 덮어쓰지 않는다.
    with TemporaryDirectory(dir=target.parent) as directory:
        temp = Path(directory) / "seed.sqlite"
        with closing(connect(temp)) as conn, conn:
            conn.execute("BEGIN")
            _populate(conn, day, profile)
        target.hardlink_to(temp)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", type=int, choices=(1, 2), default=2)
    parser.add_argument("--profile", choices=PROFILES, default="mac")
    args = parser.parse_args()
    try:
        path = build(args.day, args.profile)
    except FileExistsError:
        parser.error("기존 파일은 바꾸지 않습니다. EXPANDRA_DB에 새 경로를 지정하세요.")
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(f"{path} · day{args.day} · {args.profile}")


if __name__ == "__main__":
    main()
