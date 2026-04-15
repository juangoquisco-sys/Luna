from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    repo_dir: Path
    data_dir: Path
    storage_dir: Path
    schema_path: Path
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    db_connect_timeout: int
    redis_url: str


def _resolve_db_port(db_port_value: str | None, db_port_host_value: str | None) -> int:
    if db_port_value:
        return int(db_port_value)
    if db_port_host_value:
        return int(db_port_host_value)
    return 5432


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    repo_dir = Path(__file__).resolve().parents[2]
    load_dotenv(repo_dir / "app" / ".env")
    data_dir = repo_dir / "data"
    storage_dir = repo_dir / "storage"
    db_host = os.getenv("DB_HOST", "localhost")
    db_port = _resolve_db_port(os.getenv("DB_PORT"), os.getenv("DB_PORT_HOST"))
    return Settings(
        repo_dir=repo_dir,
        data_dir=data_dir,
        storage_dir=storage_dir,
        schema_path=repo_dir / "infra" / "sql" / "001_analysis_platform.sql",
        db_host=db_host,
        db_port=db_port,
        db_name=os.getenv("DB_NAME", "luna_db"),
        db_user=os.getenv("DB_USER", "postgres"),
        db_password=os.getenv("DB_PASSWORD", ""),
        db_connect_timeout=max(2, int(os.getenv("DB_CONNECT_TIMEOUT", "4"))),
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    )
