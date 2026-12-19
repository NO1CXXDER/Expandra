from pathlib import Path

import pytest

from expandra import i18n


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """시험마다 임시 DB를 쓰고, 시각 고정과 화면 언어를 되돌린다(협업 문서 §8.1).

    수집은 늘 오프라인이다. 시험이 실제 네트워크에 나가거나 사용자의 토큰을 쓰지 않게 한다.
    """
    monkeypatch.setenv("EXPANDRA_OFFLINE", "1")
    monkeypatch.setenv(
        "EXPANDRA_FIXTURE_DIR", str(Path(__file__).resolve().parent / "fixtures")
    )
    monkeypatch.delenv("EXPANDRA_FIXTURE_SET", raising=False)
    monkeypatch.delenv("EXPANDRA_GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("EXPANDRA_DB", str(tmp_path / "expandra.db"))
    monkeypatch.delenv("EXPANDRA_NOW", raising=False)
    i18n.set_lang("ko")
    yield
    i18n.set_lang("ko")
