import sys
from pathlib import Path
from types import SimpleNamespace

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.views import components


def test_build_study_route_href_preserves_session_token(monkeypatch):
    fake_st = SimpleNamespace(query_params={"t": "token-123"})
    monkeypatch.setattr(components, "st", fake_st)

    href = components.build_study_route_href("pcs")

    assert href.startswith("?t=token-123&")
    assert "app_section=Estudio" in href
    assert "study_level=pcs" in href


def test_build_study_route_href_omits_empty_session_token(monkeypatch):
    fake_st = SimpleNamespace(query_params={})
    monkeypatch.setattr(components, "st", fake_st)

    href = components.build_study_route_href("compartidos")

    assert href == "?app_section=Estudio&study_level=compartidos"
