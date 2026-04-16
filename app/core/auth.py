import base64
import binascii
import hashlib
import hmac
import os
import secrets

import psycopg

from luna.monitoring import init_monitoring_db

ACCESS_LEVEL_ADMIN = "admin"
ACCESS_LEVEL_PROJECTS = "projects"
ACCESS_LEVEL_STUDY = "study"
ACCESS_LEVELS = {
    ACCESS_LEVEL_ADMIN,
    ACCESS_LEVEL_PROJECTS,
    ACCESS_LEVEL_STUDY,
}


def get_conn():
    try:
        connect_timeout = max(2, int(os.getenv("DB_CONNECT_TIMEOUT", "4")))
    except ValueError:
        connect_timeout = 4
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "ingenieria_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
        connect_timeout=connect_timeout,
    )


def _pbkdf2_iterations() -> int:
    try:
        return max(120_000, int(os.getenv("LUNA_PBKDF2_ITERS", "180000")))
    except ValueError:
        return 180_000


def _hash_password(password: str) -> str:
    iterations = _pbkdf2_iterations()
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def _verify_password(password: str, stored_hash: str) -> bool:
    if stored_hash.startswith("pbkdf2_sha256$"):
        parts = stored_hash.split("$", 3)
        if len(parts) != 4:
            return False
        try:
            iterations = int(parts[1])
            salt = base64.b64decode(parts[2].encode("ascii"))
            expected = base64.b64decode(parts[3].encode("ascii"))
        except (ValueError, binascii.Error):
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(digest, expected)
    legacy = hashlib.sha256(password.encode("utf-8")).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)


def _needs_hash_upgrade(stored_hash: str) -> bool:
    return not stored_hash.startswith("pbkdf2_sha256$")


def _normalize_access_level(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in ACCESS_LEVELS else ACCESS_LEVEL_PROJECTS


def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS usuarios (
                    id SERIAL PRIMARY KEY,
                    usuario TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    access_level TEXT NOT NULL DEFAULT 'projects',
                    created_at TIMESTAMP DEFAULT now()
                );
                """
            )
            cur.execute(
                """
                DO $$ BEGIN
                    ALTER TABLE usuarios ADD COLUMN access_level TEXT;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$;
                """
            )
            cur.execute(
                """
                UPDATE usuarios
                SET access_level = 'projects'
                WHERE access_level IS NULL OR btrim(access_level) = '';
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS proyectos (
                    id SERIAL PRIMARY KEY,
                    nombre TEXT NOT NULL UNIQUE,
                    owner_user_id INTEGER,
                    archivo_word TEXT,
                    archivo_pdf TEXT,
                    created_at TIMESTAMP DEFAULT now()
                );
                """
            )
            cur.execute(
                """
                DO $$ BEGIN
                    ALTER TABLE proyectos ADD COLUMN owner_user_id INTEGER;
                EXCEPTION WHEN duplicate_column THEN NULL;
                END $$;
                """
            )
            for col in ("archivo_word TEXT", "archivo_pdf TEXT"):
                cur.execute(
                    f"""
                    DO $$ BEGIN
                        ALTER TABLE proyectos ADD COLUMN {col};
                    EXCEPTION WHEN duplicate_column THEN NULL;
                    END $$;
                    """
                )
            cur.execute("ALTER TABLE proyectos DROP CONSTRAINT IF EXISTS proyectos_nombre_key;")
            cur.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_proyectos_owner_name_unique
                ON proyectos (owner_user_id, lower(nombre));
                """
            )
            cur.execute("SELECT COUNT(*) FROM usuarios;")
            user_count = cur.fetchone()[0]
            bootstrap_user = os.getenv("APP_USER", "").strip()
            bootstrap_password = os.getenv("APP_PASSWORD", "").strip()
            if user_count == 0:
                if bootstrap_user and bootstrap_password:
                    cur.execute(
                        "INSERT INTO usuarios (usuario, password_hash, access_level) VALUES (%s, %s, %s);",
                        (bootstrap_user, _hash_password(bootstrap_password), ACCESS_LEVEL_ADMIN),
                    )
            if bootstrap_user:
                cur.execute(
                    "UPDATE usuarios SET access_level = %s WHERE usuario = %s;",
                    (ACCESS_LEVEL_ADMIN, bootstrap_user),
                )
            else:
                cur.execute("SELECT id FROM usuarios ORDER BY id ASC LIMIT 1;")
                first_user = cur.fetchone()
                if first_user:
                    cur.execute(
                        "UPDATE usuarios SET access_level = %s WHERE id = %s;",
                        (ACCESS_LEVEL_ADMIN, first_user[0]),
                    )
            cur.execute("SELECT id FROM usuarios ORDER BY id ASC LIMIT 1;")
            first_owner = cur.fetchone()
            if first_owner:
                cur.execute(
                    "UPDATE proyectos SET owner_user_id = %s WHERE owner_user_id IS NULL;",
                    (first_owner[0],),
                )
        conn.commit()
        init_monitoring_db(conn)


def _crear_token_sesion(usuario: str) -> str:
    token = secrets.token_urlsafe(32)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sesiones_token (
                    token TEXT PRIMARY KEY,
                    usuario TEXT NOT NULL,
                    creado_en TIMESTAMP DEFAULT now()
                );
                """
            )
            cur.execute(
                "DELETE FROM sesiones_token WHERE usuario=%s AND creado_en < now() - INTERVAL '7 days';",
                (usuario,),
            )
            cur.execute("INSERT INTO sesiones_token (token, usuario) VALUES (%s, %s);", (token, usuario))
        conn.commit()
    return token


def _verificar_token_sesion(token: str) -> str | None:
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT usuario FROM sesiones_token WHERE token=%s AND creado_en > now() - INTERVAL '7 days';",
                    (token,),
                )
                row = cur.fetchone()
                if row:
                    cur.execute("UPDATE sesiones_token SET creado_en = now() WHERE token=%s;", (token,))
                    conn.commit()
                    return row[0]
        return None
    except Exception:
        return None


def _revocar_token_sesion(token: str) -> None:
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM sesiones_token WHERE token=%s;", (token,))
            conn.commit()
    except Exception:
        pass


def _has_users() -> bool:
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM usuarios;")
                return (cur.fetchone() or [0])[0] > 0
    except psycopg.Error:
        return True


def get_user_by_username(usuario: str) -> dict | None:
    username = str(usuario or "").strip()
    if not username:
        return None
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, usuario, password_hash, access_level, created_at
                FROM usuarios
                WHERE usuario = %s;
                """,
                (username,),
            )
            row = cur.fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "usuario": row[1],
        "password_hash": row[2],
        "access_level": _normalize_access_level(row[3]),
        "created_at": row[4],
    }


def list_users() -> list[dict]:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    u.id,
                    u.usuario,
                    u.access_level,
                    u.created_at,
                    COUNT(p.id) AS project_count
                FROM usuarios u
                LEFT JOIN proyectos p ON p.owner_user_id = u.id
                GROUP BY u.id, u.usuario, u.access_level, u.created_at
                ORDER BY u.created_at ASC, u.id ASC;
                """
            )
            rows = cur.fetchall()
    return [
        {
            "id": row[0],
            "usuario": row[1],
            "access_level": _normalize_access_level(row[2]),
            "created_at": row[3],
            "project_count": int(row[4] or 0),
        }
        for row in rows
    ]


def create_user_account(usuario: str, password: str, access_level: str = ACCESS_LEVEL_PROJECTS) -> dict:
    username = str(usuario or "").strip()
    if not username:
        raise ValueError("El usuario es obligatorio.")
    if not str(password or "").strip():
        raise ValueError("La contrasena es obligatoria.")
    normalized_access = _normalize_access_level(access_level)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO usuarios (usuario, password_hash, access_level)
                VALUES (%s, %s, %s)
                RETURNING id, usuario, access_level, created_at;
                """,
                (username, _hash_password(password), normalized_access),
            )
            row = cur.fetchone()
        conn.commit()
    return {
        "id": row[0],
        "usuario": row[1],
        "access_level": _normalize_access_level(row[2]),
        "created_at": row[3],
    }


def update_user_access_level(user_id: int, access_level: str) -> None:
    normalized_access = _normalize_access_level(access_level)
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE usuarios SET access_level = %s WHERE id = %s;",
                (normalized_access, int(user_id)),
            )
        conn.commit()
