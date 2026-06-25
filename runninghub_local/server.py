from __future__ import annotations

import argparse
import json
import mimetypes
import os
import shutil
import uuid
import warnings
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .client import RunningHubClient, RunningHubError
from .config import load_app_config
from .storage import TinyDBStore, upload_target_path
from .task_manager import DEFAULT_POLL_INTERVAL_SECONDS, TaskManager, public_job

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import cgi


def resolve_api_key(body: dict[str, Any]) -> str:
    api_key = str(body.get("apiKey") or os.environ.get("RUNNINGHUB_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("Missing API key. Enter it in the page or set RUNNINGHUB_API_KEY.")
    return api_key


def require_text(body: dict[str, Any], name: str) -> str:
    value = str(body.get(name) or "").strip()
    if not value:
        raise ValueError(f"Missing required field: {name}")
    return value


def make_handler(store: TinyDBStore, task_manager: TaskManager, web_dir: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RunningHubLocalRunner/2.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.address_string()} - {fmt % args}")

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            try:
                if path == "/api/presets":
                    self.send_json({"presets": store.list_presets()})
                    return
                if path == "/api/jobs":
                    self.send_json({"jobs": [public_job(job) for job in store.list_jobs()], "activeLimit": task_manager.max_concurrent})
                    return
                if path == "/api/state":
                    settings = store.get_settings()
                    self.send_json(
                        {
                            "presets": store.list_presets(),
                            "jobs": [public_job(job) for job in store.list_jobs()],
                            "workflows": store.list_workflows(),
                            "activeLimit": task_manager.max_concurrent,
                            "dataDir": str(store.data_dir),
                            "downloadsDir": str(store.downloads_dir),
                            "uploadsDir": str(store.uploads_dir),
                            "dbPath": str(store.db_path),
                            "settings": settings,
                        }
                    )
                    return
                if path == "/api/settings":
                    self.send_json({"settings": store.get_settings()})
                    return
                self.serve_static(path, web_dir)
            except Exception as exc:
                self.send_error_json(500, str(exc))

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            try:
                if path == "/api/workflow/params":
                    body = self.read_json()
                    api_key = resolve_api_key(body)
                    workflow_id = require_text(body, "workflowId")
                    client = RunningHubClient(api_key)
                    result = client.get_workflow_params(workflow_id)
                    store.save_workflow(
                        workflow_id=workflow_id,
                        raw_prompt=result["rawPrompt"],
                        params=result["params"],
                        skipped_link_fields=result["skippedLinkFields"],
                    )
                    response = {key: value for key, value in result.items() if key != "rawPrompt"}
                    self.send_json(response)
                    return
                if path == "/api/presets":
                    body = self.read_json()
                    preset = store.save_preset(
                        name=str(body.get("name") or ""),
                        workflow_id=require_text(body, "workflowId"),
                        params=body.get("params") or body.get("nodeInfoList") or [],
                    )
                    self.send_json({"preset": preset})
                    return
                if path == "/api/settings":
                    body = self.read_json()
                    settings = store.update_settings(body)
                    task_manager.max_concurrent = int(settings["maxConcurrentTasks"])
                    task_manager.poll_interval = int(settings["pollIntervalSeconds"])
                    self.send_json({"settings": settings, "activeLimit": task_manager.max_concurrent})
                    return
                if path == "/api/submit":
                    body = self.read_submit_body()
                    api_key = resolve_api_key(body)
                    job = task_manager.submit(
                        api_key=api_key,
                        workflow_id=require_text(body, "workflowId"),
                        params=body.get("params") or body.get("nodeInfoList") or [],
                        preset_id=body.get("presetId"),
                    )
                    self.send_json({"job": job, "activeLimit": task_manager.max_concurrent})
                    return
                self.send_error_json(404, f"Unknown endpoint: {path}")
            except ValueError as exc:
                self.send_error_json(400, str(exc))
            except RunningHubError as exc:
                self.send_error_json(502, str(exc))
            except Exception as exc:
                self.send_error_json(500, str(exc))

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            try:
                prefix = "/api/presets/"
                if path.startswith(prefix):
                    preset_id = path[len(prefix) :]
                    deleted = store.delete_preset(preset_id)
                    self.send_json({"deleted": deleted})
                    return
                self.send_error_json(404, f"Unknown endpoint: {path}")
            except Exception as exc:
                self.send_error_json(500, str(exc))

        def read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def read_submit_body(self) -> dict[str, Any]:
            content_type = self.headers.get("Content-Type", "")
            if not content_type.lower().startswith("multipart/form-data"):
                return self.read_json()
            form = cgi.FieldStorage(
                fp=self.rfile,
                headers=self.headers,
                environ={
                    "REQUEST_METHOD": "POST",
                    "CONTENT_TYPE": content_type,
                    "CONTENT_LENGTH": self.headers.get("Content-Length", "0"),
                },
            )
            payload_field = form["payload"] if "payload" in form else None
            if payload_field is None:
                raise ValueError("Multipart submit is missing payload")
            payload = json.loads(payload_field.value)
            if not isinstance(payload, dict):
                raise ValueError("Multipart payload must be a JSON object")
            params = payload.get("params") or payload.get("nodeInfoList") or []
            for item in params:
                if not isinstance(item, dict):
                    continue
                upload_field = str(item.get("localUploadField") or "").strip()
                if not upload_field or upload_field not in form:
                    continue
                file_item = form[upload_field]
                if isinstance(file_item, list):
                    file_item = file_item[0]
                if not getattr(file_item, "filename", None):
                    continue
                original_name = Path(file_item.filename).name
                target = upload_target_path(store, original_name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("wb") as handle:
                    shutil.copyfileobj(file_item.file, handle)
                item["localUploadPath"] = str(target.resolve())
                item["localOriginalName"] = original_name
            payload["params"] = params
            return payload

        def send_json(self, value: Any, status: int = 200) -> None:
            payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def send_error_json(self, status: int, message: str) -> None:
            self.send_json({"error": message}, status=status)

        def serve_static(self, path: str, web_dir: Path) -> None:
            target = web_dir / "index.html" if path in {"", "/"} else web_dir / path.lstrip("/")
            try:
                resolved = target.resolve()
                web_root = web_dir.resolve()
                if web_root not in resolved.parents and resolved != web_root:
                    self.send_error_json(403, "Forbidden")
                    return
                if not resolved.exists() or not resolved.is_file():
                    self.send_error_json(404, "Not found")
                    return
                content = resolved.read_bytes()
                content_type, _ = mimetypes.guess_type(str(resolved))
                self.send_response(200)
                self.send_header("Content-Type", content_type or "application/octet-stream")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except OSError as exc:
                self.send_error_json(500, str(exc))

    return Handler


def build_server(
    root_dir: Path,
    host: str,
    port: int,
    data_dir: Path | None = None,
    downloads_dir: Path | None = None,
    uploads_dir: Path | None = None,
    db_path: Path | None = None,
    poll_interval: int = DEFAULT_POLL_INTERVAL_SECONDS,
    max_concurrent: int = 3,
) -> tuple[ThreadingHTTPServer, TinyDBStore]:
    store = TinyDBStore(
        root_dir=root_dir,
        data_dir=data_dir,
        downloads_dir=downloads_dir,
        uploads_dir=uploads_dir,
        db_path=db_path,
        max_concurrent_tasks=max_concurrent,
        poll_interval_seconds=max(1, poll_interval),
    )
    task_manager = TaskManager(store=store, max_concurrent=max_concurrent, poll_interval=max(1, poll_interval))
    task_manager.resume_unfinished(os.environ.get("RUNNINGHUB_API_KEY"))
    handler = make_handler(store, task_manager, root_dir / "web")
    server = ThreadingHTTPServer((host, port), handler)
    return server, store


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a local web UI for RunningHub ComfyUI workflows.")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--downloads-dir", type=Path)
    parser.add_argument("--uploads-dir", type=Path)
    parser.add_argument("--poll-interval", type=int)
    parser.add_argument("--max-concurrent", type=int)
    args = parser.parse_args()

    root_dir = Path(__file__).resolve().parent.parent
    config = load_app_config(root_dir=root_dir, config_path=args.config)
    host = args.host or config.host
    port = args.port if args.port is not None else config.port
    poll_interval = args.poll_interval if args.poll_interval is not None else config.poll_interval_seconds
    max_concurrent = args.max_concurrent if args.max_concurrent is not None else config.max_concurrent_tasks
    server, store = build_server(
        root_dir=root_dir,
        host=host,
        port=port,
        data_dir=args.data_dir or config.data_dir,
        downloads_dir=args.downloads_dir or config.downloads_dir,
        uploads_dir=args.uploads_dir or config.uploads_dir,
        db_path=config.db_path,
        poll_interval=poll_interval,
        max_concurrent=max_concurrent,
    )
    print(f"RunningHub local runner is listening on http://{host}:{port}")
    print(f"Config: {config.config_path}")
    print(f"Database: {store.db_path}")
    print(f"Data: {store.data_dir}")
    print(f"Downloads: {store.downloads_dir}")
    print(f"Uploads: {store.uploads_dir}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        store.close()
        server.server_close()
