"""옵션, 줄 단위 입력, 대화형 설정에 공통인 검증 규칙."""

import json
import re

import typer

from expandra.i18n import t


def memory_gb(value: str) -> int | None:
    if re.fullmatch(r"[0-9]{1,18}", value):
        return int(value) or None
    return None


def language_code(value: str) -> str | None:
    return value if re.fullmatch(r"[a-zA-Z]{2,3}", value) else None


def choice(options):
    def parse(value):
        return value.lower() if value.lower() in options else None

    return parse


def parse_list(values, parse):
    result = {}
    for value in values:
        item = parse(value.strip())
        if not item:
            return None
        result[item.lower()] = None
    return list(result)


def ask(name, supplied, yes, parse, default=""):
    """사용자가 직접 입력한 값만 다시 묻는다. 옵션 오류에는 원문을 노출하지 않는다."""
    interactive = not yes and supplied is None
    while True:
        if interactive:
            raw = typer.prompt(
                t("ui.init." + name), default=default, show_default=bool(default)
            )
        else:
            raw = default if supplied is None else supplied
        result = parse(raw.strip() if isinstance(raw, str) else raw)
        if result is not None:
            return result
        typer.echo(t("ui.init.invalid_" + name), err=True)
        if not interactive:
            raise typer.Exit(1 if supplied is None else 2)


def interests(name, supplied, yes, old, parse):
    def read(raw):
        if isinstance(raw, str):
            if raw == "-":
                return []
            try:
                raw = raw.split(",") if raw else json.loads(old)
            except (TypeError, ValueError):
                return None
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            return None
        return parse_list(raw, parse)

    return ask(name, supplied or None, yes, read)


def path_input(verify, clear):
    def register(raw):
        if not raw:
            return {}
        if raw == "-":
            return clear
        try:
            return verify(raw)
        except (OSError, ValueError, RuntimeError):
            # 경로 오류에 홈 디렉터리 등 개인 정보가 들어 있을 수 있다.
            return None

    return register
