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

    def test_local_opener_url_uses_browser_host_for_lan_sessions(self):
        fake_context = type("Context", (), {"url": "http://172.16.10.37:8502/"})()
        with patch.dict(os.environ, {"LUNA_LOCAL_OPENER_URL": "http://127.0.0.1:8711"}, clear=False), patch.object(
            analysis_ui.st, "context", fake_context
        ):
            opener_url = analysis_ui._local_opener_url()

        self.assertEqual(opener_url, "http://172.16.10.37:8711")

    def test_local_opener_url_keeps_explicit_non_loopback_host(self):
        fake_context = type("Context", (), {"url": "http://172.16.10.37:8502/"})()
        with patch.dict(os.environ, {"LUNA_LOCAL_OPENER_URL": "http://192.168.1.50:9900"}, clear=False), patch.object(
            analysis_ui.st, "context", fake_context
        ):
            opener_url = analysis_ui._local_opener_url()

        self.assertEqual(opener_url, "http://192.168.1.50:9900")


if __name__ == "__main__":
    unittest.main()
