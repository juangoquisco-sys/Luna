from __future__ import annotations

import json
import shutil
from pathlib import Path

from app.core.auth import get_conn
from luna.project_blocks import blocks_root, safe_slug


def save_project(nombre: str, owner_user_id: int) -> int:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id
                FROM proyectos
                WHERE owner_user_id = %s AND lower(nombre) = lower(%s)
                LIMIT 1;
                """,
                (int(owner_user_id), nombre),
            )
            existing = cur.fetchone()
            if existing:
                project_id = existing[0]
            else:
                cur.execute(
                    """
                    INSERT INTO proyectos (nombre, owner_user_id)
                    VALUES (%s, %s)
                    RETURNING id;
                    """,
                    (nombre, int(owner_user_id)),
                )
                project_id = cur.fetchone()[0]
        conn.commit()
    return project_id


def load_projects(owner_user_id: int | None = None, *, include_all: bool = False):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute(
                    """
                    SELECT p.id, p.nombre, u.usuario, p.archivo_word, p.archivo_pdf
                    FROM proyectos p
                    LEFT JOIN usuarios u ON u.id = p.owner_user_id
                    ORDER BY p.created_at DESC;
                    """
                )
            else:
                cur.execute(
                    """
                    SELECT p.id, p.nombre, u.usuario, p.archivo_word, p.archivo_pdf
                    FROM proyectos p
                    LEFT JOIN usuarios u ON u.id = p.owner_user_id
                    WHERE p.owner_user_id = %s
                    ORDER BY p.created_at DESC;
                    """,
                    (int(owner_user_id or 0),),
                )
            return cur.fetchall()


def load_project_files(project_id: int, owner_user_id: int | None = None, *, include_all: bool = False) -> tuple[Path | None, Path | None]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute("SELECT archivo_word, archivo_pdf FROM proyectos WHERE id=%s;", (project_id,))
            else:
                cur.execute(
                    "SELECT archivo_word, archivo_pdf FROM proyectos WHERE id=%s AND owner_user_id=%s;",
                    (project_id, int(owner_user_id or 0)),
                )
            row = cur.fetchone()
            if not row:
                return None, None
            word_path, cad_path = row
            return (Path(word_path) if word_path else None, Path(cad_path) if cad_path else None)


def update_project_files(
    project_id: int,
    word_path: Path | None,
    cad_path: Path | None,
    owner_user_id: int | None = None,
    *,
    include_all: bool = False,
):
    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute(
                    "UPDATE proyectos SET archivo_word=%s, archivo_pdf=%s WHERE id=%s;",
                    (str(word_path) if word_path else None, str(cad_path) if cad_path else None, project_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE proyectos
                    SET archivo_word=%s, archivo_pdf=%s
                    WHERE id=%s AND owner_user_id=%s;
                    """,
                    (
                        str(word_path) if word_path else None,
                        str(cad_path) if cad_path else None,
                        project_id,
                        int(owner_user_id or 0),
                    ),
                )
        conn.commit()


def _project_blocks_storage_dir(data_dir: Path, project_name: str) -> Path:
    return blocks_root(data_dir) / safe_slug(project_name or "proyecto")


def _rewrite_project_block_names(directory: Path, project_name: str) -> None:
    if not directory.exists():
        return
    for path in directory.glob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        payload["project_name"] = project_name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def rename_project_storage(data_dir: Path, old_name: str, new_name: str) -> None:
    old_dir = _project_blocks_storage_dir(data_dir, old_name)
    if not old_dir.exists():
        return

    new_dir = _project_blocks_storage_dir(data_dir, new_name)
    if old_dir == new_dir:
        _rewrite_project_block_names(old_dir, new_name)
        return

    if new_dir.exists():
        new_dir.mkdir(parents=True, exist_ok=True)
        for path in old_dir.glob("*.json"):
            shutil.move(str(path), str(new_dir / path.name))
        shutil.rmtree(old_dir, ignore_errors=True)
    else:
        old_dir.rename(new_dir)

    _rewrite_project_block_names(new_dir, new_name)


def delete_project_storage(data_dir: Path, project_name: str, upload_root: Path | None = None, project_id: int | None = None) -> None:
    shutil.rmtree(_project_blocks_storage_dir(data_dir, project_name), ignore_errors=True)
    if upload_root is not None and project_id is not None:
        shutil.rmtree(upload_root / str(project_id), ignore_errors=True)


def update_project_name(
    project_id: int,
    nombre: str,
    owner_user_id: int | None = None,
    *,
    include_all: bool = False,
    data_dir: Path | None = None,
) -> tuple[int, str] | None:
    final_name = (nombre or "").strip()
    if not final_name:
        raise ValueError("El nombre del proyecto es obligatorio")

    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute("SELECT nombre FROM proyectos WHERE id=%s;", (project_id,))
            else:
                cur.execute(
                    "SELECT nombre FROM proyectos WHERE id=%s AND owner_user_id=%s;",
                    (project_id, int(owner_user_id or 0)),
                )
            row = cur.fetchone()
            if not row:
                return None
            previous_name = str(row[0] or "").strip()
            if include_all:
                cur.execute(
                    "UPDATE proyectos SET nombre=%s WHERE id=%s RETURNING id, nombre;",
                    (final_name, project_id),
                )
            else:
                cur.execute(
                    "UPDATE proyectos SET nombre=%s WHERE id=%s AND owner_user_id=%s RETURNING id, nombre;",
                    (final_name, project_id, int(owner_user_id or 0)),
                )
            updated_row = cur.fetchone()
        conn.commit()

    if updated_row and data_dir is not None and previous_name and previous_name != final_name:
        rename_project_storage(data_dir, previous_name, final_name)
    return (updated_row[0], updated_row[1]) if updated_row else None


def delete_project(
    project_id: int,
    owner_user_id: int | None = None,
    *,
    include_all: bool = False,
    data_dir: Path | None = None,
    upload_root: Path | None = None,
) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute("SELECT nombre FROM proyectos WHERE id=%s;", (project_id,))
            else:
                cur.execute(
                    "SELECT nombre FROM proyectos WHERE id=%s AND owner_user_id=%s;",
                    (project_id, int(owner_user_id or 0)),
                )
            row = cur.fetchone()
            if not row:
                return False
            project_name = str(row[0] or "").strip()
            if include_all:
                cur.execute("DELETE FROM proyectos WHERE id=%s;", (project_id,))
            else:
                cur.execute(
                    "DELETE FROM proyectos WHERE id=%s AND owner_user_id=%s;",
                    (project_id, int(owner_user_id or 0)),
                )
            deleted = cur.rowcount > 0
        conn.commit()

    if deleted and data_dir is not None:
        delete_project_storage(data_dir, project_name, upload_root=upload_root, project_id=project_id)
    return deleted


def user_can_access_project(project_id: int, owner_user_id: int | None = None, *, include_all: bool = False) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            if include_all:
                cur.execute("SELECT 1 FROM proyectos WHERE id=%s;", (project_id,))
            else:
                cur.execute(
                    "SELECT 1 FROM proyectos WHERE id=%s AND owner_user_id=%s;",
                    (project_id, int(owner_user_id or 0)),
                )
            return cur.fetchone() is not None
