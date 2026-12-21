"""옵션 없는 대화형 init. 확인 화면에서 저장하기 전까지 변경 사항은 메모리에만 둔다."""

import json
import platform
from pathlib import Path

import typer

from expandra.cli.choices import Picker
from expandra.cli.init_input import (
    ask,
    choice,
    interests,
    language_code,
    memory_gb,
    path_input,
)
from expandra.collect.http import safe_query
from expandra.common.timeutil import parse_interval
from expandra.data.fields import load_fields
from expandra.i18n import get_lang, set_lang, t
from expandra.llm.registration import local_pair, model_settings, server_setting
from expandra.recommend.profile import Profile, profile_strings
from expandra.store.settings import get_setting

_UI = {"ko": "한국어", "en": "English"}
_OS = {"macos": "macOS", "windows": "Windows", "linux": "Linux"}
_STEPS = ("ui", "fields", "keywords", "languages", "hardware", "interval", "model")


def _accelerator(system: str) -> str:
    """확인이 필요한 후보만 제시한다. 셸 명령이나 추가 드라이버를 실행하지 않는다."""
    try:
        if system == "macos" and platform.machine().lower() in ("arm64", "aarch64"):
            return "apple"
        if system == "windows":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Services\nvlddmkm\Enum",
            ) as key:
                if winreg.QueryValueEx(key, "Count")[0]:
                    return "nvidia"
        if system == "linux" and any(
            Path("/proc/driver/nvidia/gpus").glob("*/information")
        ):
            return "nvidia"
    except (ImportError, OSError):
        pass
    return "none"


def _previous(old, key, parse):
    try:
        items = profile_strings(old.get(key, "[]"))
        # 사전에 없는 옛 ID 하나 때문에 나머지 선택까지 사라지지 않게 한다.
        return list(
            dict.fromkeys(
                value.lower() for item in items if (value := parse(item.strip()))
            )
        )
    except (ValueError, TypeError):
        return []


def _period(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def _interval(pick, title, minutes):
    options = {
        "15m": t("ui.pick.minutes", n=15),
        "30m": t("ui.pick.minutes", n=30),
        "1h": t("ui.pick.hour"),
        "2h": t("ui.pick.hours", n=2),
    }
    current = _period(minutes) if minutes else ""
    if current and current not in options:
        options[current] = t("ui.pick.current", value=current)
    options["+"] = t("ui.pick.custom")
    value = pick(title, options, current, note=t("ui.pick.frequency"))
    if value == "+":
        return ask("interval", None, False, parse_interval)
    return parse_interval(value)


def _local(pick, title, paths):
    pair = local_pair()
    options = {"keep": t("ui.pick.keep" if any(paths.values()) else "ui.pick.later")}
    if pair:
        options["auto"] = t("ui.pick.found")
    options["manual"] = t("ui.pick.manual")
    if any(paths.values()):
        options["clear"] = t("ui.pick.clear")
    clear_server = {"llama.server_path": ""}
    clear_model = {"model.path": "", "model.checked": ""}
    while True:
        action = pick(title, options, note=t("ui.pick.files"))
        if action == "keep":
            return {}
        if action == "clear":
            return clear_server | clear_model
        if action == "manual":
            typer.echo(t("ui.pick.paths"))
            server = ask(
                "server", None, False, path_input(server_setting, clear_server)
            )
            model = ask("model", None, False, path_input(model_settings, clear_model))
            return server | model
        if action == "auto" and pair:
            try:
                typer.echo(t("ui.pick.verifying"))
                return server_setting(str(pair[0])) | model_settings(str(pair[1]))
            except (OSError, ValueError, RuntimeError):
                typer.echo(t("ui.pick.failed"), err=True)


def _language_names(codes):
    names = {
        k: t("ui.pick.lang_" + k) for k in ("ko", "en", "ja", "zh", "es", "fr", "de")
    }
    return names | {k: k for k in codes if k not in names}


def _languages(pick, title, selected):
    while True:
        options = _language_names(selected)
        options["+"] = t("ui.pick.more")
        if pick(title, options, selected=selected, note=t("ui.pick.optional")) != "+":
            return
        extra = interests("language", None, False, "[]", language_code)
        selected.extend(code for code in extra if code not in selected)


def _keywords(pick, title, values):
    options = {
        "keep": t("ui.pick.current", value=", ".join(values))
        if values
        else t("ui.pick.skip"),
        "edit": t("ui.pick.addwords"),
    }
    if values:
        options["clear"] = t("ui.pick.clear")
    action = pick(title, options, note=t("ui.pick.privacy"))
    if action == "edit":
        typer.echo(t("ui.pick.words"))
        return interests("keyword", None, False, json.dumps(values), safe_query)
    return [] if action == "clear" else values


class Setup:
    def __init__(self, conn, old, detected_memory, override):
        self.pick = Picker().pick
        self.override = override
        self.lang = get_setting(conn, "lang")
        self.catalog = load_fields()["fields"]
        self.fields = _previous(old, "fields", choice(self.catalog))
        self.keywords = _previous(old, "keywords", safe_query)
        self.languages = _previous(old, "languages", language_code)
        system = platform.system().lower()
        system = "macos" if system == "darwin" else system
        self.system = old.get("os", system)
        self.ram = old.get("memory_gb") or memory_gb(detected_memory)
        self.device = old.get("accelerator") or _accelerator(system)
        self.remote = bool(old.get("allow_remote_api"))
        raw = get_setting(conn, "interval.default")
        self.minutes = (
            int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 8 else 0
        )
        if self.minutes and parse_interval(_period(self.minutes)) != self.minutes:
            self.minutes = 0
        self.paths = {
            key: get_setting(conn, key) for key in ("llama.server_path", "model.path")
        }
        self.changes = {}

    def _names(self):
        return {key: field["name"][get_lang()] for key, field in self.catalog.items()}

    def _hardware(self, title):
        if self.system not in _OS:
            self.system = self.pick(t("ui.pick.os"), _OS)
        if not self.ram:
            self.ram = ask("memory", None, False, memory_gb)
        devices = {
            "none": t("ui.pick.cpu"),
            "apple": "Apple Silicon",
            "nvidia": "NVIDIA",
        }
        while True:
            rows = {
                "ok": t("ui.pick.confirm"),
                "os": t("ui.pick.os") + "  ·  " + _OS[self.system],
                "memory": t("ui.pick.ram") + f"  ·  {self.ram} GB",
                "device": t("ui.pick.device") + "  ·  " + devices[self.device],
                "remote": t("ui.pick.remote") + "  ·  " + self._permission(),
            }
            action = self.pick(title, rows, note=t("ui.pick.correct"))
            if action == "ok":
                return
            if action == "os":
                self.system = self.pick(t("ui.pick.os"), _OS, self.system)
            elif action == "memory":
                self.ram = ask("memory", None, False, memory_gb, str(self.ram))
            elif action == "device":
                self.device = self.pick(t("ui.pick.device"), devices, self.device)
            elif action == "remote":
                self.remote = not self.remote

    def _permission(self):
        return t("ui.pick.yes" if self.remote else "ui.pick.no")

    def edit(self, step):
        title = f"{_STEPS.index(step) + 1}/{len(_STEPS)}   " + t("ui.pick." + step)
        if step == "ui":
            self.lang = self.pick(title, _UI, self.lang)
            if not self.override:
                set_lang(self.lang)
        elif step == "fields":
            self.pick(
                title, self._names(), selected=self.fields, note=t("ui.pick.priority")
            )
        elif step == "keywords":
            self.keywords = _keywords(self.pick, title, self.keywords)
        elif step == "languages":
            _languages(self.pick, title, self.languages)
        elif step == "hardware":
            self._hardware(title)
        elif step == "interval":
            self.minutes = _interval(self.pick, title, self.minutes)
        elif step == "model":
            self.changes.update(_local(self.pick, title, self.paths | self.changes))

    @staticmethod
    def _summary(items):
        if len(items) > 2:
            return t("ui.pick.others", first=items[0], count=len(items) - 1)
        return ", ".join(items)

    def review(self):
        names = self._names()
        languages = _language_names(self.languages)
        enabled = [bool(self.changes.get(k, v)) for k, v in self.paths.items()]
        state = "ready" if all(enabled) else ("partial" if any(enabled) else "off")
        gpu = {"none": "CPU", "apple": "Apple Silicon", "nvidia": "NVIDIA"}[self.device]
        values = {
            "ui": _UI[self.lang],
            "fields": self._summary([names[k] for k in self.fields]),
            "keywords": self._summary(self.keywords),
            "languages": self._summary([languages[k] for k in self.languages]),
            "hardware": f"{_OS[self.system]} · {self.ram} GB · {gpu} · API {self._permission()}",
            "interval": _period(self.minutes),
            "model": t("ui.pick." + state),
        }
        options = {"save": t("ui.pick.save")}
        for key, value in values.items():
            options[key] = t("ui.pick." + key) + "  ·  " + (value or t("ui.pick.empty"))
        options["cancel"] = t("ui.pick.cancel")
        note = t("ui.pick.edit" if self.fields or self.keywords else "ui.pick.missing")
        return self.pick(t("ui.pick.review"), options, note=note)

    def run(self):
        for step in _STEPS:
            self.edit(step)
        while True:
            action = self.review()
            if action == "cancel":
                raise typer.Exit(1)
            if action == "save":
                profile = Profile(
                    self.fields,
                    self.keywords,
                    self.languages,
                    self.system,
                    self.ram,
                    self.device,
                    self.remote,
                )
                return profile, {
                    "lang": self.lang,
                    "interval.default": str(self.minutes),
                } | self.changes
            self.edit(action)
