from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR))

from luna import local_opener


class LocalOpenerTests(unittest.TestCase):
    def test_build_host_path_from_container_maps_to_windows_root(self):
        result = local_opener.build_host_path_from_container(
            "/opt/luna/data/review_downloads/demo.docx",
            "D:/repo/luna",
        )
        self.assertEqual(str(result), "D:\\repo\\luna\\data\\review_downloads\\demo.docx")

    def test_ensure_allowed_path_accepts_file_inside_root(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            target = root / "data" / "demo.docx"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"demo")

            resolved = local_opener.ensure_allowed_path(target, str(root))

            self.assertEqual(resolved, target.resolve())

    def test_ensure_allowed_path_rejects_file_outside_root(self):
        with tempfile.TemporaryDirectory() as root_dir, tempfile.TemporaryDirectory() as other_dir:
            target = Path(other_dir) / "demo.docx"
            target.write_bytes(b"demo")
            with self.assertRaises(PermissionError):
                local_opener.ensure_allowed_path(target, root_dir)

    def test_launch_local_file_uses_winword_when_available(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "demo.docx"
            target.write_bytes(b"demo")
            with patch.object(local_opener, "find_winword_executable", return_value="C:/Program Files/Word/winword.exe"), patch.object(
                local_opener.subprocess, "Popen"
            ) as popen_mock:
                launcher = local_opener.launch_local_file(target, app="word")

            self.assertEqual(launcher, "word")
            popen_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
