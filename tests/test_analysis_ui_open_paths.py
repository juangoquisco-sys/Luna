import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from app.views import analysis_ui
from app.core.api_client import BACKEND_CONTAINER_ROOT


class _FakePath:
    def __init__(self, resolved):
        self._resolved = resolved

    def exists(self):
        return True

    def resolve(self):
        return self._resolved


class AnalysisUiOpenPathTests(unittest.TestCase):
    def test_build_client_file_uri_maps_container_path_to_windows_repo_uri(self):
        fake_path = _FakePath(BACKEND_CONTAINER_ROOT / "data" / "review_downloads" / "demo final.docx")
        with patch.dict(os.environ, {"LUNA_HOST_PROJECT_ROOT": "D:/repo/luna"}, clear=False):
            uri = analysis_ui._build_client_file_uri(fake_path)

        self.assertEqual(uri, "file:///D:/repo/luna/data/review_downloads/demo%20final.docx")

    def test_build_client_file_uri_returns_empty_when_host_root_missing(self):
        fake_path = _FakePath(BACKEND_CONTAINER_ROOT / "data" / "review_downloads" / "demo.docx")
        with patch.dict(os.environ, {}, clear=True):
            uri = analysis_ui._build_client_file_uri(fake_path)

        self.assertEqual(uri, "")


if __name__ == "__main__":
    unittest.main()
