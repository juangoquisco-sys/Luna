from pathlib import Path
import os
import sys
import tempfile
from datetime import datetime


PROJECT_DIR = Path(__file__).resolve().parents[1]
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import app.main as app_main


def test_ensure_review_download_archives_review_source():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        source_path = tmp_path / "memoria_v1.docx"
        source_path.write_bytes(b"demo")

        original_root = app_main.REVIEW_DOWNLOADS_ROOT
        app_main.REVIEW_DOWNLOADS_ROOT = tmp_path / "review_downloads"
        app_main.st.session_state.active_analysis_block_id = "bloque_demo"

        try:
            review = {
                "reviewed_at": "2026-04-14T10:15:00",
                "path": str(source_path),
                "name": "memoria_v1.docx",
                "marked_docx_bytes": b"word-marked",
                "marked_docx_name": "memoria_revisado_ia.docx",
                "observations": [{"titulo_ia": "Obs 1"}],
            }

            ensured = app_main._ensure_review_download("word", review, "Proyecto Demo")
            history_entry = app_main._build_review_history_entry("word", ensured, str(source_path), "memoria_v1.docx")

            assert Path(ensured["download_path"]).exists()
            assert Path(ensured["source_archive_path"]).exists()
            assert Path(ensured["review_json_path"]).exists()
            assert history_entry is not None
            assert history_entry["source_archive_path"] == ensured["source_archive_path"]
            assert history_entry["review_json_path"] == ensured["review_json_path"]
            assert history_entry["observations_count"] == 1
        finally:
            app_main.REVIEW_DOWNLOADS_ROOT = original_root


def test_ensure_review_download_archives_cad_review_json_when_download_exists():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        source_path = tmp_path / "plano_v1.dwg"
        source_path.write_bytes(b"demo-dwg")
        review_docx = tmp_path / "plano_revision.docx"
        review_docx.write_bytes(b"docx")

        original_root = app_main.REVIEW_DOWNLOADS_ROOT
        app_main.REVIEW_DOWNLOADS_ROOT = tmp_path / "review_downloads"
        app_main.st.session_state.active_analysis_block_id = "bloque_demo"

        try:
            review = {
                "reviewed_at": "2026-04-15T10:15:00",
                "path": str(source_path),
                "name": "plano_v1.dwg",
                "download_path": str(review_docx),
                "download_name": review_docx.name,
                "observations": [{"titulo_ia": "Obs plano"}],
            }

            ensured = app_main._ensure_review_download("cad", review, "Proyecto Demo")

            assert Path(ensured["download_path"]).exists()
            assert Path(ensured["review_json_path"]).exists()
        finally:
            app_main.REVIEW_DOWNLOADS_ROOT = original_root


def test_ensure_review_download_skips_placeholder_running_review_outputs():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        source_path = tmp_path / "memoria_v1.docx"
        source_path.write_bytes(b"demo")

        original_root = app_main.REVIEW_DOWNLOADS_ROOT
        app_main.REVIEW_DOWNLOADS_ROOT = tmp_path / "review_downloads"

        try:
            review = {
                "status": "running",
                "path": str(source_path),
                "name": "memoria_v1.docx",
                "request_id": "req-123",
            }

            ensured = app_main._ensure_review_download("word", review, "Proyecto Demo")

            assert ensured.get("download_path", "") == ""
            assert ensured.get("report_download_path", "") == ""
            assert ensured.get("review_json_path", "") == ""
        finally:
            app_main.REVIEW_DOWNLOADS_ROOT = original_root


def test_ensure_review_download_regenerates_word_report_when_template_version_is_old():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        source_path = tmp_path / "memoria_v1.docx"
        source_path.write_bytes(b"demo")
        marked_docx = tmp_path / "memoria_revisado_ia.docx"
        marked_docx.write_bytes(b"marked")
        old_report = tmp_path / "memoria_informe_observaciones.docx"
        old_report.write_bytes(b"old-report")

        original_root = app_main.REVIEW_DOWNLOADS_ROOT
        original_builder = app_main._build_review_report_bytes
        app_main.REVIEW_DOWNLOADS_ROOT = tmp_path / "review_downloads"

        try:
            def fake_build_review_report_bytes(review, label):
                review["report_template_version"] = app_main.REVIEW_REPORT_VERSION
                return b"new-report", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

            app_main._build_review_report_bytes = fake_build_review_report_bytes
            review = {
                "reviewed_at": "2026-04-16T00:07:50",
                "path": str(source_path),
                "name": "memoria_v1.docx",
                "download_path": str(marked_docx),
                "download_name": marked_docx.name,
                "report_download_path": str(old_report),
                "report_download_name": old_report.name,
                "report_template_version": app_main.REVIEW_REPORT_VERSION - 1,
                "observations": [{"titulo_ia": "Obs 1"}],
            }

            ensured = app_main._ensure_review_download("word", review, "Proyecto Demo")

            assert ensured["report_template_version"] == app_main.REVIEW_REPORT_VERSION
            assert Path(ensured["report_download_path"]).exists()
            assert Path(ensured["report_download_path"]).read_bytes() == b"new-report"
            assert ensured["report_download_path"] != str(old_report)
        finally:
            app_main.REVIEW_DOWNLOADS_ROOT = original_root
            app_main._build_review_report_bytes = original_builder


def test_selected_review_source_path_uses_selected_run():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        archived_old = tmp_path / "memoria_v1.docx"
        archived_new = tmp_path / "memoria_v2.docx"
        archived_old.write_bytes(b"v1")
        archived_new.write_bytes(b"v2")

        block_data = {
            "review_history": {
                "word": [
                    {
                        "run_id": "run-new",
                        "reviewed_at": "2026-04-14T12:30:00",
                        "source_archive_path": str(archived_new),
                        "review_json_path": str(archived_new.with_suffix(".json")),
                        "source_name": "memoria_v2.docx",
                    },
                    {
                        "run_id": "run-old",
                        "reviewed_at": "2026-04-14T09:00:00",
                        "source_archive_path": str(archived_old),
                        "review_json_path": str(archived_old.with_suffix(".json")),
                        "source_name": "memoria_v1.docx",
                    },
                ],
                "cad": [],
            },
            "selected_review_runs": {"word": "run-old", "cad": ""},
        }

        archived_old.with_suffix(".json").write_text("{}", encoding="utf-8")
        archived_new.with_suffix(".json").write_text("{}", encoding="utf-8")

        selected = app_main._resolve_selected_review_run(block_data, "word")

        assert selected is not None
        assert selected["run_id"] == "run-old"
        assert app_main._selected_review_source_path(block_data, "word") == archived_old
        assert app_main._selected_review_json_path(block_data, "word") == archived_old.with_suffix(".json")


def test_selected_review_json_path_rehydrates_missing_selected_run_json():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        review_docx = tmp_path / "plano_revision.docx"
        review_docx.write_bytes(b"docx")

        original_root = app_main.REVIEW_DOWNLOADS_ROOT
        app_main.REVIEW_DOWNLOADS_ROOT = tmp_path / "review_downloads"
        original_project_name = app_main.st.session_state.get("proyecto_nombre")

        try:
            app_main.st.session_state.proyecto_nombre = "Proyecto Demo"
            block_data = {
                "review_history": {
                    "word": [],
                    "cad": [
                        {
                            "run_id": "run-cad-1",
                            "kind": "cad",
                            "reviewed_at": "2026-04-15T11:30:00",
                            "download_path": str(review_docx),
                            "download_name": review_docx.name,
                            "observations_count": 1,
                            "observations": [{"titulo_ia": "Obs plano"}],
                            "summary": "Plano revisado",
                            "name": "plano_revision.docx",
                        }
                    ],
                },
                "selected_review_runs": {"word": "", "cad": "run-cad-1"},
            }

            selected_json_path = app_main._selected_review_json_path(block_data, "cad")

            assert selected_json_path is not None
            assert selected_json_path.exists()
            assert block_data["review_history"]["cad"][0]["review_json_path"] == str(selected_json_path)
        finally:
            app_main.REVIEW_DOWNLOADS_ROOT = original_root
            if original_project_name is None:
                app_main.st.session_state.pop("proyecto_nombre", None)
            else:
                app_main.st.session_state.proyecto_nombre = original_project_name


def test_block_review_history_prefers_latest_file_when_review_dates_are_missing():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        older_json = tmp_path / "older_review.json"
        newer_json = tmp_path / "newer_review.json"
        older_json.write_text("{}", encoding="utf-8")
        newer_json.write_text("{}", encoding="utf-8")
        os.utime(older_json, (1000, 1000))
        os.utime(newer_json, (2000, 2000))

        block_data = {
            "review_history": {
                "word": [
                    {"run_id": "run-old", "review_json_path": str(older_json)},
                    {"run_id": "run-new", "review_json_path": str(newer_json)},
                ],
                "cad": [],
            },
            "selected_review_runs": {"word": "", "cad": ""},
        }

        history = app_main._block_review_history(block_data, "word")

        assert [item["run_id"] for item in history] == ["run-new", "run-old"]


def test_history_entry_effective_reviewed_at_uses_file_mtime_when_missing_dates():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        review_json = tmp_path / "review.json"
        review_json.write_text("{}", encoding="utf-8")
        os.utime(review_json, (1713170700, 1713170700))

        effective = app_main._history_entry_effective_reviewed_at({"review_json_path": str(review_json)})

        assert effective == datetime.fromtimestamp(1713170700, tz=app_main.APP_TIMEZONE).isoformat(timespec="seconds")


def test_history_entry_effective_reviewed_at_converts_naive_review_time_to_lima_timezone():
    effective = app_main._history_entry_effective_reviewed_at({"reviewed_at": "2026-04-15T07:51:20"})

    assert effective == "2026-04-15T02:51:20-05:00"


def test_block_review_history_filters_placeholder_running_entries():
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        placeholder_json = tmp_path / "placeholder.json"
        completed_json = tmp_path / "completed.json"
        placeholder_json.write_text(
            '{"status":"running","path":"D:/demo.docx","request_id":"req-1"}',
            encoding="utf-8",
        )
        completed_json.write_text(
            '{"status":"done","reviewed_at":"2026-04-16T05:07:50","observations":[{"titulo_ia":"Obs 1"}]}',
            encoding="utf-8",
        )

        block_data = {
            "review_history": {
                "word": [
                    {"run_id": "run-placeholder", "status": "running", "review_json_path": str(placeholder_json)},
                    {"run_id": "run-complete", "status": "done", "review_json_path": str(completed_json)},
                ],
                "cad": [],
            },
            "selected_review_runs": {"word": "run-placeholder", "cad": ""},
        }

        history = app_main._block_review_history(block_data, "word")

        assert [item["run_id"] for item in history] == ["run-complete"]
