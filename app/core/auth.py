import base64
import binascii
import hashlib
import hmac
import os
import secrets

import psycopg

from luna.monitoring import init_monitoring_db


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


def init_db():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS usuarios (
                    id SERIAL PRIMARY KEY,
                    usuario TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT now()
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS proyectos (
                    id SERIAL PRIMARY KEY,
                    nombre TEXT NOT NULL UNIQUE,
                    archivo_word TEXT,
                    archivo_pdf TEXT,
                    created_at TIMESTAMP DEFAULT now()
                );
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
            cur.execute("SELECT COUNT(*) FROM usuarios;")
            if cur.fetchone()[0] == 0:
                bootstrap_user = os.getenv("APP_USER", "").strip()
                bootstrap_password = os.getenv("APP_PASSWORD", "").strip()
                if bootstrap_user and bootstrap_password:
                    cur.execute(
                        "INSERT INTO usuarios (usuario, password_hash) VALUES (%s, %s);",
                        (bootstrap_user, _hash_password(bootstrap_password)),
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
