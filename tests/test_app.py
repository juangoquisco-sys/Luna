from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

import app.main as app_main
from luna.utils import project_rows_to_records


class ProjectRowsToRecordsTests(unittest.TestCase):
    def test_maps_database_rows_to_named_records(self):
        rows = [
            (7, "Puente Norte", "Lima", "2026-04-10 08:30:00"),
            (6, "Via Expresa", "Cusco", "2026-04-09 16:15:00"),
        ]

        result = project_rows_to_records(rows)

        self.assertEqual(
            result,
            [
                {
                    "id": 7,
                    "nombre": "Puente Norte",
                    "ubicacion": "Lima",
                    "created_at": "2026-04-10 08:30:00",
                },
                {
                    "id": 6,
                    "nombre": "Via Expresa",
                    "ubicacion": "Cusco",
                    "created_at": "2026-04-09 16:15:00",
                },
            ],
        )


class BlockFileResolutionTests(unittest.TestCase):
    def test_resolve_block_file_state_uses_legacy_or_review_path_when_nested_files_are_empty(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            memory_path = Path(tmp_dir) / "memoria.docx"
            memory_path.write_bytes(b"demo")
            block_data = {
                "word_path": str(memory_path),
                "word_file_name": "memoria.docx",
                "files": {
                    "word_path": "",
                    "word_name": "memoria.docx",
                    "cad_path": "",
                    "cad_name": "",
                },
                "reviews": {
                    "word": {"path": str(memory_path)},
                    "cad": {},
                    "comparative": {},
                },
            }

            resolved_path, resolved_name = app_main._resolve_block_file_state(block_data, "word")

            self.assertEqual(resolved_path, memory_path)
            self.assertEqual(resolved_name, "memoria.docx")

    def test_resolve_uploaded_project_files_rehydrates_missing_word_without_losing_existing_cad(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            memory_path = tmp_path / "memoria.docx"
            cad_path = tmp_path / "plano.dxf"
            memory_path.write_bytes(b"word")
            cad_path.write_bytes(b"cad")

            state_keys = [
                "proyecto_id",
                "uploaded_word_path",
                "uploaded_word_name",
                "uploaded_word_signature",
                "uploaded_cad_path",
                "uploaded_cad_name",
                "uploaded_cad_signature",
            ]
            previous_state = {key: app_main.st.session_state.get(key) for key in state_keys}

            try:
                app_main.st.session_state.proyecto_id = 7
                app_main.st.session_state.uploaded_word_path = None
                app_main.st.session_state.uploaded_word_name = ""
                app_main.st.session_state.uploaded_word_signature = ""
                app_main.st.session_state.uploaded_cad_path = str(cad_path)
                app_main.st.session_state.uploaded_cad_name = cad_path.name
                app_main.st.session_state.uploaded_cad_signature = "cad-sig"

                def fake_hydrate(project_id: int) -> None:
                    self.assertEqual(project_id, 7)
                    app_main.st.session_state.uploaded_word_path = str(memory_path)
                    app_main.st.session_state.uploaded_word_name = memory_path.name
                    app_main.st.session_state.uploaded_word_signature = "word-sig"

                with patch.object(app_main, "hydrate_project_upload_state", side_effect=fake_hydrate), patch.object(
                    app_main, "update_project_files", return_value=None
                ):
                    resolved_word, resolved_cad = app_main.resolve_uploaded_project_files(None, None)

                self.assertEqual(resolved_word, memory_path)
                self.assertEqual(resolved_cad, cad_path)
                self.assertEqual(app_main.st.session_state.uploaded_word_path, str(memory_path))
                self.assertEqual(app_main.st.session_state.uploaded_cad_path, str(cad_path))
            finally:
                for key, value in previous_state.items():
                    app_main.st.session_state[key] = value


if __name__ == "__main__":
    unittest.main()
