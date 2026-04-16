import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from luna.project_blocks import (
    block_upload_target,
    create_project_block,
    delete_project_block,
    list_project_blocks,
    load_project_block,
    update_project_block,
)
from app.core.projects import delete_project_storage, rename_project_storage


def test_create_and_list_project_blocks(tmp_path: Path):
    block = create_project_block(tmp_path, "Usicayos", "Bloque C")

    assert block["project_name"] == "Usicayos"
    assert block["block_name"] == "Bloque C"
    assert block["block_id"]
    assert block["review_history"] == {"word": [], "cad": []}
    assert block["selected_review_runs"] == {"word": "", "cad": ""}

    items = list_project_blocks(tmp_path, "Usicayos")
    assert len(items) == 1
    assert items[0]["block_id"] == block["block_id"]


def test_update_project_block_merges_nested_data(tmp_path: Path):
    block = create_project_block(tmp_path, "Usicayos", "Bloque A")
    updated = update_project_block(
        tmp_path,
        "Usicayos",
        block["block_id"],
        {
            "files": {"word_name": "memoria.docx"},
            "reviews": {"comparative": {"status": "running"}},
        },
    )

    assert updated is not None
    loaded = load_project_block(tmp_path, "Usicayos", block["block_id"])
    assert loaded is not None
    assert loaded["files"]["word_name"] == "memoria.docx"
    assert loaded["reviews"]["comparative"]["status"] == "running"


def test_block_upload_target_uses_block_scope(tmp_path: Path):
    target = block_upload_target(tmp_path, 7, "20260414_abc123", "plano.dwg", "plano")

    assert target.name == "plano.dwg"
    assert "blocks" in str(target)
    assert "20260414_abc123" in str(target)


def test_delete_project_block_removes_block_file(tmp_path: Path):
    block = create_project_block(tmp_path, "Usicayos", "Bloque Z")

    deleted = delete_project_block(tmp_path, "Usicayos", block["block_id"])

    assert deleted is True
    assert load_project_block(tmp_path, "Usicayos", block["block_id"]) is None


def test_rename_project_storage_moves_directory_and_updates_payload(tmp_path: Path):
    block = create_project_block(tmp_path, "Usicayos", "Bloque A")

    rename_project_storage(tmp_path, "Usicayos", "Usicayos Renombrado")

    moved = load_project_block(tmp_path, "Usicayos Renombrado", block["block_id"])
    assert moved is not None
    assert moved["project_name"] == "Usicayos Renombrado"
    assert list_project_blocks(tmp_path, "Usicayos") == []


def test_delete_project_storage_removes_blocks_and_uploads(tmp_path: Path):
    create_project_block(tmp_path, "Usicayos", "Bloque A")
    uploads_root = tmp_path / "uploads"
    project_upload = uploads_root / "7"
    project_upload.mkdir(parents=True, exist_ok=True)
    (project_upload / "archivo.txt").write_text("demo", encoding="utf-8")

    delete_project_storage(tmp_path, "Usicayos", upload_root=uploads_root, project_id=7)

    assert list_project_blocks(tmp_path, "Usicayos") == []
    assert not project_upload.exists()
