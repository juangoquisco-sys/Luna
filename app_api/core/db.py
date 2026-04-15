from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row

from app_api.core.settings import get_settings


@contextmanager
def get_db_connection() -> Iterator[psycopg.Connection]:
    settings = get_settings()
    conn = psycopg.connect(
        host=settings.db_host,
        port=settings.db_port,
        dbname=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        connect_timeout=settings.db_connect_timeout,
        row_factory=dict_row,
    )
    try:
        yield conn
    finally:
        conn.close()
