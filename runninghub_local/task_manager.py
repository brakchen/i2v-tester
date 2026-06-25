from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .client import RunningHubClient, RunningHubError, extract_query_payload
from .storage import TinyDBStore
from .workflow import has_local_uploads, normalize_saved_params, redact_response, safe_name


MAX_CONCURRENT_TASKS = 3
DEFAULT_POLL_INTERVAL_SECONDS = 5


class TaskManager:
    def __init__(
        self,
        store: TinyDBStore,
        max_concurrent: int = MAX_CONCURRENT_TASKS,
        poll_interval: int = DEFAULT_POLL_INTERVAL_SECONDS,
        client_factory=RunningHubClient,
    ) -> None:
        self.store = store
        self.max_concurrent = max_concurrent
        self.poll_interval = poll_interval
        self.client_factory = client_factory
        self.condition = threading.Condition()
        self.active_count = 0

    def submit(self, api_key: str, workflow_id: str, params: list[dict[str, Any]], preset_id: str | None = None) -> dict[str, Any]:
        job = self.store.create_job(workflow_id=str(workflow_id), params=params, preset_id=preset_id)
        thread = threading.Thread(target=self._run_job, args=(job["id"], api_key), daemon=True)
        thread.start()
        return public_job(job)

    def _acquire_slot(self, job_id: str) -> None:
        with self.condition:
            while self.active_count >= self.max_concurrent:
                self.store.update_job(job_id, status="waiting_for_slot")
                self.condition.wait(timeout=2)
            self.active_count += 1

    def _release_slot(self) -> None:
        with self.condition:
            self.active_count = max(0, self.active_count - 1)
            self.condition.notify_all()

    def _run_job(self, job_id: str, api_key: str) -> None:
        self._acquire_slot(job_id)
        try:
            job = self.store.update_job(job_id, status="submitting")
            client = self.client_factory(api_key)
            params = normalize_saved_params(job.get("params") or job["request"]["nodeInfoList"])
            if has_local_uploads(params):
                self.store.update_job(job_id, status="uploading_media")
            node_info_list, image_uploads = self.prepare_node_info_list(job_id, client, params)
            request_snapshot = {
                "workflowId": job["workflowId"],
                "nodeInfoList": node_info_list,
                "taskId": None,
                "imageUploads": image_uploads,
            }
            self.store.update_job(job_id, status="submitting", request=request_snapshot)
            task_id, create_response = client.create_task(job["workflowId"], node_info_list)
            request_snapshot["taskId"] = task_id
            self.store.update_job(
                job_id,
                status="running",
                taskId=task_id,
                request=request_snapshot,
                createResponse=redact_response(create_response),
            )
            self.store.append_event("task_created", {"jobId": job_id, "taskId": task_id, "request": request_snapshot})
            self._poll_until_done(job_id, task_id, client)
        except Exception as exc:
            message = str(exc)
            self.store.update_job(job_id, status="failed", error=message)
            self.store.append_event("job_failed", {"jobId": job_id, "error": message})
        finally:
            self._release_slot()

    def resume_unfinished(self, api_key: str | None, wait: bool = False) -> dict[str, int]:
        jobs = self.store.list_unfinished_jobs()
        summary = {"resumed": 0, "blocked": 0}
        if not jobs:
            return summary
        if not (api_key or "").strip():
            message = "Missing RUNNINGHUB_API_KEY; unfinished tasks cannot be resumed on service startup."
            for job in jobs:
                self.store.update_job(job["id"], status="blocked_missing_api_key", error=message)
                self.store.append_event("resume_blocked_missing_api_key", {"jobId": job["id"]})
                summary["blocked"] += 1
            return summary
        threads: list[threading.Thread] = []
        for job in jobs:
            task_id = job.get("taskId") or (job.get("request") or {}).get("taskId")
            target = self._resume_existing_job if task_id else self._run_job
            args = (job["id"], api_key)
            thread = threading.Thread(target=target, args=args, daemon=True)
            thread.start()
            threads.append(thread)
            summary["resumed"] += 1
        if wait:
            for thread in threads:
                thread.join()
        return summary

    def _resume_existing_job(self, job_id: str, api_key: str) -> None:
        self._acquire_slot(job_id)
        try:
            job = self.store.get_job(job_id)
            if not job:
                raise KeyError(f"Job not found: {job_id}")
            task_id = job.get("taskId") or (job.get("request") or {}).get("taskId")
            if not task_id:
                raise RunningHubError(f"Cannot resume existing RunningHub task without taskId: {job_id}")
            client = self.client_factory(api_key)
            self.store.update_job(job_id, status="running", error=None)
            self.store.append_event("task_resume_polling", {"jobId": job_id, "taskId": task_id})
            self._poll_until_done(job_id, str(task_id), client)
        except Exception as exc:
            message = str(exc)
            self.store.update_job(job_id, status="failed", error=message)
            self.store.append_event("job_failed", {"jobId": job_id, "error": message})
        finally:
            self._release_slot()

    def prepare_node_info_list(
        self,
        job_id: str,
        client: RunningHubClient,
        params: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        job = self.store.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        node_info_list: list[dict[str, Any]] = []
        image_uploads: list[dict[str, Any]] = []
        for param in params:
            field_value = param.get("fieldValue")
            upload_path_text = str(param.get("localUploadPath") or param.get("localImagePath") or "").strip()
            if param.get("inputKind") == "image_upload" and upload_path_text:
                upload_path = Path(upload_path_text).expanduser()
                if not upload_path.exists() or not upload_path.is_file():
                    raise RunningHubError(f"Image path does not exist for node {param.get('nodeId')}: {upload_path}")
                upload_response = client.upload_media_file(upload_path)
                upload_data = upload_response.get("data") if isinstance(upload_response.get("data"), dict) else upload_response
                file_name = upload_data.get("fileName") if isinstance(upload_data, dict) else None
                if not file_name:
                    raise RunningHubError(f"Upload response did not contain data.fileName for node {param.get('nodeId')}")
                field_value = file_name
                source_path = Path(str(param.get("localImagePath") or upload_path)).expanduser()
                source_path_text = str(source_path.resolve()) if source_path.exists() else str(upload_path.resolve())
                stored_path = str(upload_path.resolve()) if param.get("localUploadPath") else None
                bytes_count = upload_path.stat().st_size if upload_path.exists() else None
                asset = self.store.record_media_asset(
                    job_id=job_id,
                    workflow_id=job["workflowId"],
                    node_id=str(param.get("nodeId")),
                    field_name=str(param.get("fieldName")),
                    original_name=str(param.get("localOriginalName") or upload_path.name),
                    source_path=source_path_text,
                    stored_path=stored_path,
                    runninghub_file_name=str(file_name),
                    runninghub_download_url=upload_data.get("download_url") if isinstance(upload_data, dict) else None,
                    bytes_count=bytes_count,
                )
                upload_record = {
                    "nodeId": asset["nodeId"],
                    "fieldName": asset["fieldName"],
                    "sourcePath": asset["sourcePath"],
                    "storedPath": asset["storedPath"],
                    "originalName": asset["originalName"],
                    "fileName": asset["runninghubFileName"],
                    "downloadUrl": asset["runninghubDownloadUrl"],
                }
                image_uploads.append(upload_record)
                self.store.append_event("media_uploaded", {"jobId": job_id, **upload_record})
            node_info_list.append(
                {
                    "nodeId": str(param["nodeId"]),
                    "fieldName": str(param["fieldName"]),
                    "fieldValue": field_value,
                }
            )
        return node_info_list, image_uploads

    def _poll_until_done(self, job_id: str, task_id: str, client: RunningHubClient) -> None:
        while True:
            response = client.query_task(task_id)
            payload = extract_query_payload(response)
            remote_status = str(payload.get("status") or payload.get("taskStatus") or payload.get("state") or "").upper()
            self.store.update_job(
                job_id,
                status="running",
                remoteStatus=remote_status or "UNKNOWN",
                lastQueryAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                lastQueryResponse=redact_response(response),
            )
            if remote_status == "SUCCESS":
                self._download_results(job_id, task_id, payload.get("results") or [], client)
                self.store.update_job(job_id, status="completed", remoteStatus=remote_status, completedAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                self.store.append_event("job_completed", {"jobId": job_id, "taskId": task_id, "downloads": self.store.list_outputs(job_id=job_id)})
                return
            if remote_status in {"FAILED", "FAIL", "ERROR", "CANCELED", "CANCELLED"}:
                message = payload.get("msg") or payload.get("message") or payload.get("errorMessage") or f"Remote task ended with {remote_status}"
                self.store.update_job(job_id, status="failed", remoteStatus=remote_status, error=message)
                self.store.append_event("job_failed", {"jobId": job_id, "taskId": task_id, "error": message})
                return
            time.sleep(self.poll_interval)

    def _download_results(self, job_id: str, task_id: str, results: list[Any], client: RunningHubClient) -> list[dict[str, Any]]:
        downloads: list[dict[str, Any]] = []
        for index, item in enumerate(results):
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("fileUrl") or item.get("downloadUrl")
            if not url:
                continue
            output_type = str(item.get("outputType") or "").strip(".")
            parsed_path = Path(urlparse(str(url)).path)
            suffix = parsed_path.suffix.strip(".")
            extension = safe_name(output_type or suffix or "bin")
            output_path = self.store.downloads_dir / f"{safe_name(task_id)}_{index + 1}.{extension}"
            client.download_url(str(url), output_path)
            output = self.store.record_output(
                job_id=job_id,
                task_id=task_id,
                url=str(url),
                output_type=output_type or extension,
                local_path=str(output_path),
                bytes_count=output_path.stat().st_size if output_path.exists() else None,
            )
            downloads.append(output)
        return downloads


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in job.items() if key not in {"apiKey"}}
