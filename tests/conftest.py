import pytest

from expandra import i18n


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """시험마다 임시 DB를 쓰고, 시각 고정과 화면 언어를 되돌린다(협업 문서 §8.1)."""
    monkeypatch.setenv("EXPANDRA_DB", str(tmp_path / "expandra.db"))
    monkeypatch.delenv("EXPANDRA_NOW", raising=False)
    i18n.set_lang("ko")
    yield
    i18n.set_lang("ko")
