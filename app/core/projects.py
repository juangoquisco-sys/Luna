from pathlib import Path

from app.core.auth import get_conn


def save_project(nombre: str) -> int:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO proyectos (nombre)
                VALUES (%s)
                ON CONFLICT (nombre) DO UPDATE SET nombre = EXCLUDED.nombre
                RETURNING id;
                """,
                (nombre,),
            )
            project_id = cur.fetchone()[0]
        conn.commit()
    return project_id


def load_projects():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, nombre, archivo_word, archivo_pdf FROM proyectos ORDER BY created_at DESC;")
            return cur.fetchall()


def load_project_files(project_id: int) -> tuple[Path | None, Path | None]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT archivo_word, archivo_pdf FROM proyectos WHERE id=%s;", (project_id,))
            row = cur.fetchone()
            if not row:
                return None, None
            word_path, cad_path = row
            return (Path(word_path) if word_path else None, Path(cad_path) if cad_path else None)


def update_project_files(project_id: int, word_path: Path | None, cad_path: Path | None):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE proyectos SET archivo_word=%s, archivo_pdf=%s WHERE id=%s;",
                (str(word_path) if word_path else None, str(cad_path) if cad_path else None, project_id),
            )
        conn.commit()
