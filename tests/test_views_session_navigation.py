from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.views_session import _resolve_topbar_back_destination


def test_topbar_back_returns_to_project_blocks_when_block_is_active():
    result = _resolve_topbar_back_destination(
        in_study_section=False,
        active_block_id="block-1",
        has_project=True,
        current_study_level="redlocal",
        selected_share_ip="",
        selected_share_root="",
    )

    assert result == "project_blocks"


def test_topbar_back_returns_to_project_selector_when_project_home_is_open():
    result = _resolve_topbar_back_destination(
        in_study_section=False,
        active_block_id="",
        has_project=True,
        current_study_level="redlocal",
        selected_share_ip="",
        selected_share_root="",
    )

    assert result == "project_selector"


def test_topbar_back_walks_up_study_hierarchy():
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="extraccion",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_detail"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="detalle",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_users"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="usuarios",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_pcs"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="pcs",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_redlocal"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="redlocal",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_projects"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="compartidos",
        selected_share_ip="172.16.10.10",
        selected_share_root="",
    ) == "study_share_roots"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="compartidos",
        selected_share_ip="",
        selected_share_root="",
    ) == "study_redlocal"
    assert _resolve_topbar_back_destination(
        in_study_section=True,
        active_block_id="",
        has_project=False,
        current_study_level="compartidos",
        selected_share_ip="172.16.10.10",
        selected_share_root=r"\\172.16.10.10\planos",
    ) == "study_share_ip"
