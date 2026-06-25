from __future__ import annotations

import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from tinydb import Query, TinyDB

from .workflow import clone_json, normalize_node_info_list, normalize_saved_params, safe_name, utc_now


class TinyDBStore:
    def __init__(
        self,
        root_dir: Path,
        data_dir: Path | None = None,
        downloads_dir: Path | None = None,
        uploads_dir: Path | None = None,
        db_path: Path | None = None,
        max_concurrent_tasks: int = 3,
        poll_interval_seconds: int = 5,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.data_dir = data_dir or self.root_dir / "data"
        self.downloads_dir = downloads_dir or self.root_dir / "downloads"
        self.uploads_dir = uploads_dir or self.data_dir / "uploads"
        self.db_path = db_path or self.data_dir / "runninghub_db.json"
        self.max_concurrent_tasks = max_concurrent_tasks
        self.poll_interval_seconds = poll_interval_seconds
        self.lock = threading.RLock()

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.db = TinyDB(self.db_path, ensure_ascii=False, indent=2)
        self.workflows = self.db.table("workflows")
        self.presets = self.db.table("presets")
        self.jobs = self.db.table("jobs")
        self.media_assets = self.db.table("media_assets")
        self.outputs = self.db.table("outputs")
        self.events = self.db.table("events")
        self.settings = self.db.table("settings")
        self._ensure_settings()

    def close(self) -> None:
        self.db.close()

    def _ensure_settings(self) -> None:
        now = utc_now()
        existing = self.settings.get(Query()._id == "app")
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
            "createdAt": existing.get("createdAt", now) if existing else now,
            "updatedAt": now,
        }
        self.settings.upsert(doc, Query()._id == "app")

    def get_settings(self) -> dict[str, Any]:
        with self.lock:
            return clone_json(self.settings.get(Query()._id == "app") or {})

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
                "downloadsDir": str(downloads_dir),
                "uploadsDir": str(uploads_dir),
                "pollIntervalSeconds": poll_interval,
                "maxConcurrentTasks": max_concurrent,
                "updatedAt": utc_now(),
            }
            updated.setdefault("createdAt", updated["updatedAt"])
            self.settings.upsert(clone_json(updated), Query()._id == "app")
            self.append_event("settings_updated", {"settings": updated})
            return clone_json(updated)

    def _resolve_runtime_path(self, value: Any, default: Path) -> Path:
        if value in (None, ""):
            return Path(default).resolve()
        path = Path(str(value))
        if not path.is_absolute():
            path = self.root_dir / path
        return path.resolve()

    def _upsert(self, table, doc: dict[str, Any]) -> dict[str, Any]:
        table.upsert(clone_json(doc), Query()._id == doc["_id"])
        return clone_json(doc)

    def _list(self, table, *, newest_first: bool = True) -> list[dict[str, Any]]:
        items = [clone_json(item) for item in table.all()]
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
        existing = self.workflows.get(Query()._id == workflow_id)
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
            return self._upsert(self.workflows, doc)

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self.lock:
            item = self.workflows.get(Query()._id == str(workflow_id))
            return clone_json(item) if item else None

    def list_workflows(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._list(self.workflows)

    def append_event(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        doc = {
            "_id": uuid.uuid4().hex,
            "id": uuid.uuid4().hex,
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
                items = self.events.search(Query().jobId == job_id)
                return sorted([clone_json(item) for item in items], key=lambda item: item.get("createdAt", ""))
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
            self.presets.insert(clone_json(preset))
            self.append_event("preset_saved", {"presetId": preset_id, "workflowId": str(workflow_id), "preset": preset})
            return clone_json(preset)

    def list_presets(self) -> list[dict[str, Any]]:
        with self.lock:
            return self._list(self.presets)

    def delete_preset(self, preset_id: str) -> bool:
        with self.lock:
            removed = self.presets.remove(Query()._id == preset_id)
            deleted = bool(removed)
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
            self.jobs.insert(clone_json(job))
            self.append_event("job_queued", {"jobId": job_id, "workflowId": str(workflow_id), "nodeInfoList": node_info_list})
            return clone_json(job)

    def upsert_job(self, job: dict[str, Any]) -> None:
        with self.lock:
            if "_id" not in job and "id" in job:
                job = {**job, "_id": job["id"]}
            self._upsert(self.jobs, job)

    def update_job(self, job_id: str, **changes: Any) -> dict[str, Any]:
        with self.lock:
            existing = self.jobs.get(Query()._id == job_id)
            if not existing:
                raise KeyError(f"Job not found: {job_id}")
            updated = {**clone_json(existing), **clone_json(changes), "updatedAt": utc_now()}
            self.jobs.upsert(updated, Query()._id == job_id)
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
            item = self.jobs.get(Query()._id == job_id)
            return clone_json(item) if item else None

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
            self.media_assets.insert(clone_json(doc))
            return clone_json(doc)

    def list_media_assets(self, job_id: str | None = None) -> list[dict[str, Any]]:
        with self.lock:
            if job_id:
                items = self.media_assets.search(Query().jobId == job_id)
                return sorted([clone_json(item) for item in items], key=lambda item: item.get("createdAt", ""))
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
            Output = Query()
            existing = self.outputs.get((Output.jobId == job_id) & (Output.url == url))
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
                self.outputs.upsert(clone_json(doc), Query()._id == doc["_id"])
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
                self.outputs.insert(clone_json(doc))
            job = self.jobs.get(Query()._id == job_id)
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
                items = self.outputs.search(Query().jobId == job_id)
                return sorted([clone_json(item) for item in items], key=lambda item: item.get("createdAt", ""))
            return self._list(self.outputs)


def upload_target_path(store: TinyDBStore, original_name: str) -> Path:
    return store.uploads_dir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex}_{safe_name(original_name)}"
