from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .task_manager import DEFAULT_POLL_INTERVAL_SECONDS, MAX_CONCURRENT_TASKS


@dataclass(frozen=True)
class AppConfig:
    root_dir: Path
    config_path: Path
    host: str
    port: int
    data_dir: Path
    downloads_dir: Path
    uploads_dir: Path
    db_path: Path
    database_url: str
    poll_interval_seconds: int
    max_concurrent_tasks: int


def load_app_config(root_dir: Path, config_path: Path | None = None) -> AppConfig:
    root_dir = Path(root_dir).resolve()
    config_path = (config_path or root_dir / "config.json").resolve()
    raw = _read_config(config_path)
    data_dir = _resolve_path(root_dir, raw.get("dataDir"), root_dir / "data")
    downloads_dir = _resolve_path(root_dir, raw.get("downloadsDir"), root_dir / "downloads")
    uploads_dir = _resolve_path(root_dir, raw.get("uploadsDir"), data_dir / "uploads")
    db_path = _resolve_path(root_dir, raw.get("dbPath"), data_dir / "postgresql")
    database_url = str(os.environ.get("DATABASE_URL") or raw.get("databaseUrl") or "").strip()
    return AppConfig(
        root_dir=root_dir,
        config_path=config_path,
        host=str(raw.get("host") or "127.0.0.1"),
        port=int(raw.get("port") or 8765),
        data_dir=data_dir,
        downloads_dir=downloads_dir,
        uploads_dir=uploads_dir,
        db_path=db_path,
        database_url=database_url,
        poll_interval_seconds=max(1, int(raw.get("pollIntervalSeconds") or DEFAULT_POLL_INTERVAL_SECONDS)),
        max_concurrent_tasks=min(MAX_CONCURRENT_TASKS, max(1, int(raw.get("maxConcurrentTasks") or MAX_CONCURRENT_TASKS))),
    )


def _read_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    with config_path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Config file must contain a JSON object: {config_path}")
    return value


def _resolve_path(root_dir: Path, value: Any, default: Path) -> Path:
    if value in (None, ""):
        return Path(default).resolve()
    path = Path(str(value))
    if not path.is_absolute():
        path = root_dir / path
    return path.resolve()
