from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.views_session import _is_admin_users_panel_open, _resolve_study_topbar_state, _set_admin_users_panel


def test_resolve_study_topbar_state_prefers_query_params():
    fake_st = SimpleNamespace(
        query_params={
            "study_level": "pcs",
            "study_share_ip": "172.16.10.10",
            "study_share_root": r"\\172.16.10.10\planos",
        },
        session_state={
            "selected_share_ip": "",
            "selected_share_root": "",
        },
    )

    level, share_ip, share_root = _resolve_study_topbar_state(fake_st, {})

    assert level == "pcs"
    assert share_ip == "172.16.10.10"
    assert share_root == r"\\172.16.10.10\planos"


def test_resolve_study_topbar_state_falls_back_to_session_and_ctx():
    fake_st = SimpleNamespace(
        query_params={},
        session_state={
            "selected_share_ip": "172.16.10.20",
            "selected_share_root": r"\\172.16.10.20\docs",
        },
    )

    level, share_ip, share_root = _resolve_study_topbar_state(
        fake_st,
        {"get_data_level": lambda: "compartidos"},
    )

    assert level == "compartidos"
    assert share_ip == "172.16.10.20"
    assert share_root == r"\\172.16.10.20\docs"


def test_admin_users_panel_toggle_updates_query_params():
    fake_st = SimpleNamespace(query_params={})

    _set_admin_users_panel(fake_st, True)
    assert _is_admin_users_panel_open(fake_st) is True

    _set_admin_users_panel(fake_st, False)
    assert _is_admin_users_panel_open(fake_st) is False
