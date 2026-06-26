from __future__ import annotations

import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - exercised only when dependencies are missing.
    psycopg = None
    dict_row = None
    Jsonb = None

from .workflow import clone_json, normalize_node_info_list, normalize_saved_params, safe_name, utc_now


COLLECTIONS = ("workflows", "presets", "jobs", "media_assets", "outputs", "events", "settings")


class MemoryCollection:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def get(self, doc_id: str) -> dict[str, Any] | None:
        doc = self.docs.get(str(doc_id))
        return clone_json(doc) if doc else None

    def insert(self, doc: dict[str, Any]) -> None:
        self.docs[str(doc["_id"])] = clone_json(doc)

    def upsert(self, doc: dict[str, Any]) -> None:
        self.docs[str(doc["_id"])] = clone_json(doc)

    def remove(self, doc_id: str) -> bool:
        return self.docs.pop(str(doc_id), None) is not None

    def all(self) -> list[dict[str, Any]]:
        return [clone_json(item) for item in self.docs.values()]

    def first(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
        for doc in self.all():
            if predicate(doc):
                return doc
        return None

    def filter(self, predicate: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        return [doc for doc in self.all() if predicate(doc)]


class PostgresCollection:
    def __init__(self, database_url: str, table_name: str) -> None:
        if psycopg is None or Jsonb is None or dict_row is None:
            raise RuntimeError("psycopg is required for PostgreSQL storage. Install requirements.txt first.")
        self.database_url = database_url
        self.table_name = table_name

    def _connect(self):
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def get(self, doc_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(f"SELECT doc FROM {self.table_name} WHERE _id = %s", (str(doc_id),))
                row = cursor.fetchone()
        return clone_json(row["doc"]) if row else None

    def insert(self, doc: dict[str, Any]) -> None:
        self.upsert(doc)

    def upsert(self, doc: dict[str, Any]) -> None:
        payload = clone_json(doc)
        created_at = str(payload.get("createdAt") or "")
        updated_at = str(payload.get("updatedAt") or created_at)
        with self._connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"""
                    INSERT INTO {self.table_name} (_id, doc, created_at, updated_at)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (_id) DO UPDATE
                    SET doc = EXCLUDED.doc,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (str(payload["_id"]), Jsonb(payload), created_at, updated_at),
                )

    def remove(self, doc_id: str) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(f"DELETE FROM {self.table_name} WHERE _id = %s", (str(doc_id),))
                return bool(cursor.rowcount)

    def all(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            with conn.cursor() as cursor:
                cursor.execute(f"SELECT doc FROM {self.table_name}")
                rows = cursor.fetchall()
        return [clone_json(row["doc"]) for row in rows]

    def first(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
        for doc in self.all():
            if predicate(doc):
                return doc
        return None

    def filter(self, predicate: Callable[[dict[str, Any]], bool]) -> list[dict[str, Any]]:
        return [doc for doc in self.all() if predicate(doc)]


class StoreBase:
    def __init__(
        self,
        root_dir: Path,
        data_dir: Path | None = None,
        downloads_dir: Path | None = None,
        uploads_dir: Path | None = None,
        max_concurrent_tasks: int = 3,
        poll_interval_seconds: int = 5,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.data_dir = data_dir or self.root_dir / "data"
        self.downloads_dir = downloads_dir or self.root_dir / "downloads"
        self.uploads_dir = uploads_dir or self.data_dir / "uploads"
        self.max_concurrent_tasks = max_concurrent_tasks
        self.poll_interval_seconds = poll_interval_seconds
        self.lock = threading.RLock()

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

        for name in COLLECTIONS:
            setattr(self, name, self._collection(name))
        self._ensure_settings()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "postgresql"

    def _collection(self, name: str):
        raise NotImplementedError

    def close(self) -> None:
        return None

    def _ensure_settings(self) -> None:
        now = utc_now()
        existing = self.settings.get("app")
        if existing:
            self.downloads_dir = self._resolve_runtime_path(existing.get("downloadsDir"), self.downloads_dir)
            self.uploads_dir = self._resolve_runtime_path(existing.get("uploadsDir"), self.uploads_dir)
            self.max_concurrent_tasks = min(3, max(1, int(existing.get("maxConcurrentTasks") or self.max_concurrent_tasks)))
            self.poll_interval_seconds = max(1, int(existing.get("pollIntervalSeconds") or self.poll_interval_seconds))
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        doc = {
            "_id": "app",
            "id": "app",
            "maxConcurrentTasks": self.max_concurrent_tasks,
            "pollIntervalSeconds": self.poll_interval_seconds,
            "downloadsDir": str(self.downloads_dir),
            "uploadsDir": str(self.uploads_dir),
            "dataDir": str(self.data_dir),
            "dbPath": str(self.db_path),
            "database": self.database_label,
            "createdAt": existing.get("createdAt", now) if existing else now,
            "updatedAt": now,
        }
        self.settings.upsert(doc)

    @property
    def database_label(self) -> str:
        return "memory"

    def get_settings(self) -> dict[str, Any]:
        with self.lock:
            return clone_json(self.settings.get("app") or {})

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            existing = self.get_settings()
            downloads_dir = self._resolve_runtime_path(updates.get("downloadsDir"), self.downloads_dir)
            uploads_dir = self._resolve_runtime_path(updates.get("uploadsDir"), self.uploads_dir)
            poll_interval = max(1, int(updates.get("pollIntervalSeconds") or existing.get("pollIntervalSeconds") or self.poll_interval_seconds))
            max_concurrent = min(3, max(1, int(updates.get("maxConcurrentTasks") or existing.get("maxConcurrentTasks") or self.max_concurrent_tasks)))
            downloads_dir.mkdir(parents=True, exist_ok=True)
            uploads_dir.mkdir(parents=True, exist_ok=True)

            self.downloads_dir = downloads_dir
            self.uploads_dir = uploads_dir
            self.poll_interval_seconds = poll_interval
            self.max_concurrent_tasks = max_concurrent
            updated = {
                **existing,
                "_id": "app",
                "id": "app",
                "dataDir": str(self.data_dir),
                "dbPath": str(self.db_path),
                "database": self.database_label,
                "downloadsDir": str(downloads_dir),
                "uploadsDir": str(uploads_dir),
                "pollIntervalSeconds": poll_interval,
                "maxConcurrentTasks": max_concurrent,
                "updatedAt": utc_now(),
            }
            updated.setdefault("createdAt", updated["updatedAt"])
            self.settings.upsert(updated)
            self.append_event("settings_updated", {"settings": updated})
            return clone_json(updated)

    def _resolve_runtime_path(self, value: Any, default: Path) -> Path:
        if value in (None, ""):
            return Path(default).resolve()
        path = Path(str(value))
        if not path.is_absolute():
            path = self.root_dir / path
        return path.resolve()

    def _list(self, collection, *, newest_first: bool = True) -> list[dict[str, Any]]:
        items = collection.all()
        return sorted(items, key=lambda item: item.get("createdAt", ""), reverse=newest_first)

    def save_workflow(
        self,
        workflow_id: str,
        raw_prompt: dict[str, Any],
        params: list[dict[str, Any]],
        skipped_link_fields: int,
    ) -> dict[str, Any]:
        workflow_id = str(workflow_id)
        now = utc_now()
        existing = self.workflows.get(workflow_id)
        doc = {
            "_id": workflow_id,
            "id": workflow_id,
            "workflowId": workflow_id,
            "rawPrompt": clone_json(raw_prompt),
            "params": normalize_saved_params(params),
            "rawNodeCount": len(raw_prompt) if isinstance(raw_prompt, dict) else 0,
            "skippedLinkFields": skipped_link_fields,
            "createdAt": existing.get("createdAt", now) if existing else now,
            "updatedAt": now,
        }
        with self.lock:
            self.workflows.upsert(doc)
            return clone_json(doc)

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self.lock:
            return self.workflows.get(str(workflow_id))

    def list_workflows(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._list(self.workflows)

    def append_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        doc = {
            "_id": uuid.uuid4().hex,
            "event": event,
            "createdAt": now,
            **clone_json(payload),
        }
        doc["id"] = doc["_id"]
        with self.lock:
            self.events.insert(doc)
            return clone_json(doc)

    def list_events(self, job_id: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            if job_id:
                items = self.events.filter(lambda item: item.get("jobId") == job_id)
                return sorted(items, key=lambda item: item.get("createdAt", ""))
            return self._list(self.events)

    def save_preset(self, name: str, workflow_id: str, params: list[dict[str, Any]]) -> dict[str, Any]:
        now = utc_now()
        saved_params = normalize_saved_params(params)
        preset_id = uuid.uuid4().hex
        preset = {
            "_id": preset_id,
            "id": preset_id,
            "name": name.strip() or f"preset-{datetime.now().strftime('%Y%m%d-%H%M%S')}",
            "workflowId": str(workflow_id),
            "params": saved_params,
            "nodeInfoList": normalize_node_info_list(saved_params),
            "createdAt": now,
            "updatedAt": now,
        }
        with self.lock:
            self.presets.insert(preset)
            self.append_event("preset_saved", {"presetId": preset_id, "workflowId": str(workflow_id), "preset": preset})
            return clone_json(preset)

    def list_presets(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._list(self.presets)

    def delete_preset(self, preset_id: str) -> bool:
        with self.lock:
            deleted = self.presets.remove(preset_id)
            if deleted:
                self.append_event("preset_deleted", {"presetId": preset_id})
            return deleted

    def create_job(self, workflow_id: str, params: list[dict[str, Any]], preset_id: str | None = None) -> dict[str, Any]:
        now = utc_now()
        job_id = uuid.uuid4().hex
        saved_params = normalize_saved_params(params)
        node_info_list = normalize_node_info_list(saved_params)
        job = {
            "_id": job_id,
            "id": job_id,
            "status": "queued",
            "workflowId": str(workflow_id),
            "presetId": preset_id,
            "params": saved_params,
            "request": {
                "workflowId": str(workflow_id),
                "nodeInfoList": node_info_list,
                "taskId": None,
                "imageUploads": [],
            },
            "createdAt": now,
            "updatedAt": now,
            "downloads": [],
            "error": None,
        }
        with self.lock:
            self.jobs.insert(job)
            self.append_event("job_queued", {"jobId": job_id, "workflowId": str(workflow_id), "nodeInfoList": node_info_list})
            return clone_json(job)

    def upsert_job(self, job: dict[str, Any]) -> None:
        with self.lock:
            if "_id" not in job and "id" in job:
                job = {**job, "_id": job["id"]}
            self.jobs.upsert(job)

    def update_job(self, job_id: str, **changes: Any) -> dict[str, Any]:
        with self.lock:
            existing = self.jobs.get(job_id)
            if not existing:
                raise KeyError(f"Job not found: {job_id}")
            updated = {**clone_json(existing), **clone_json(changes), "updatedAt": utc_now()}
            self.jobs.upsert(updated)
            return clone_json(updated)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._list(self.jobs)

    def list_unfinished_jobs(self) -> list[dict[str, Any]]:
        terminal_statuses = {"completed", "failed", "canceled", "cancelled"}
        with self.lock:
            jobs = [
                clone_json(job)
                for job in self.jobs.all()
                if str(job.get("status") or "").lower() not in terminal_statuses
            ]
            return sorted(jobs, key=lambda item: item.get("createdAt", ""))

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            return self.jobs.get(job_id)

    def record_media_asset(
        self,
        job_id: str,
        workflow_id: str,
        node_id: str,
        field_name: str,
        original_name: str,
        source_path: str,
        stored_path: str | None,
        runninghub_file_name: str,
        runninghub_download_url: str | None,
        bytes_count: int | None,
    ) -> dict[str, Any]:
        now = utc_now()
        media_id = uuid.uuid4().hex
        doc = {
            "_id": media_id,
            "id": media_id,
            "jobId": job_id,
            "workflowId": workflow_id,
            "nodeId": str(node_id),
            "fieldName": str(field_name),
            "originalName": original_name,
            "sourcePath": source_path,
            "storedPath": stored_path,
            "runninghubFileName": runninghub_file_name,
            "runninghubDownloadUrl": runninghub_download_url,
            "bytes": bytes_count,
            "createdAt": now,
        }
        with self.lock:
            self.media_assets.insert(doc)
            return clone_json(doc)

    def list_media_assets(self, job_id: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            if job_id:
                items = self.media_assets.filter(lambda item: item.get("jobId") == job_id)
                return sorted(items, key=lambda item: item.get("createdAt", ""))
            return self._list(self.media_assets)

    def record_output(
        self,
        job_id: str,
        task_id: str,
        url: str,
        output_type: str,
        local_path: str,
        bytes_count: int | None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.lock:
            existing = self.outputs.first(lambda item: item.get("jobId") == job_id and item.get("url") == url)
            if existing:
                doc = {
                    **clone_json(existing),
                    "taskId": task_id,
                    "outputType": output_type,
                    "localPath": local_path,
                    "path": local_path,
                    "bytes": bytes_count,
                    "updatedAt": now,
                }
                self.outputs.upsert(doc)
            else:
                output_id = uuid.uuid4().hex
                doc = {
                    "_id": output_id,
                    "id": output_id,
                    "jobId": job_id,
                    "taskId": task_id,
                    "url": url,
                    "outputType": output_type,
                    "localPath": local_path,
                    "path": local_path,
                    "bytes": bytes_count,
                    "createdAt": now,
                }
                self.outputs.insert(doc)
            job = self.jobs.get(job_id)
            if job:
                downloads = clone_json(job.get("downloads") or [])
                download = {"url": url, "outputType": output_type, "path": local_path, "bytes": bytes_count}
                downloads = [item for item in downloads if item.get("url") != url]
                downloads.append(download)
                self.update_job(job_id, downloads=downloads)
            return clone_json(doc)

    def list_outputs(self, job_id: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            if job_id:
                items = self.outputs.filter(lambda item: item.get("jobId") == job_id)
                return sorted(items, key=lambda item: item.get("createdAt", ""))
            return self._list(self.outputs)


class InMemoryStore(StoreBase):
    def __init__(self, root_dir: Path, **kwargs: Any) -> None:
        self._collections: dict[str, MemoryCollection] = {}
        super().__init__(root_dir=root_dir, **kwargs)

    def _collection(self, name: str) -> MemoryCollection:
        self._collections.setdefault(name, MemoryCollection())
        return self._collections[name]


class PostgresStore(StoreBase):
    def __init__(self, root_dir: Path, database_url: str, **kwargs: Any) -> None:
        self.database_url = str(database_url or "").strip()
        if not self.database_url:
            raise ValueError("DATABASE_URL is required for PostgreSQL storage.")
        self.table_names = {name: f"runninghub_{name}" for name in COLLECTIONS}
        self._ensure_schema()
        super().__init__(root_dir=root_dir, **kwargs)

    @property
    def db_path(self) -> str:
        return "postgresql://configured"

    @property
    def database_label(self) -> str:
        return "postgresql"

    def _connect(self):
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL storage. Install requirements.txt first.")
        return psycopg.connect(self.database_url, row_factory=dict_row)

    def _ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cursor:
                for table_name in self.table_names.values():
                    cursor.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS {table_name} (
                            _id text PRIMARY KEY,
                            doc jsonb NOT NULL,
                            created_at text,
                            updated_at text
                        )
                        """
                    )
                    cursor.execute(f"CREATE INDEX IF NOT EXISTS {table_name}_created_at_idx ON {table_name} (created_at)")
                    cursor.execute(f"CREATE INDEX IF NOT EXISTS {table_name}_updated_at_idx ON {table_name} (updated_at)")
                cursor.execute("CREATE INDEX IF NOT EXISTS runninghub_jobs_workflow_id_idx ON runninghub_jobs ((doc->>'workflowId'))")
                cursor.execute("CREATE INDEX IF NOT EXISTS runninghub_jobs_task_id_idx ON runninghub_jobs ((doc->>'taskId'))")
                cursor.execute("CREATE INDEX IF NOT EXISTS runninghub_jobs_status_idx ON runninghub_jobs ((doc->>'status'))")

    def _collection(self, name: str) -> PostgresCollection:
        return PostgresCollection(self.database_url, self.table_names[name])


def upload_target_path(store: StoreBase, original_name: str) -> Path:
    return store.uploads_dir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex}_{safe_name(original_name)}"
