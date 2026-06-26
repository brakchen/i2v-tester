from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from .client import RunningHubClient, RunningHubError
from .config import AppConfig, load_app_config
from .storage import InMemoryStore, PostgresStore, StoreBase, upload_target_path
from .task_manager import DEFAULT_POLL_INTERVAL_SECONDS, TaskManager, public_job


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


def create_app(
    root_dir: Path,
    store: StoreBase | None = None,
    task_manager: TaskManager | None = None,
    config: AppConfig | None = None,
    resume_jobs: bool = False,
) -> Flask:
    root_dir = Path(root_dir).resolve()
    config = config or load_app_config(root_dir=root_dir)
    if store is None:
        store = PostgresStore(
            root_dir=root_dir,
            database_url=config.database_url,
            data_dir=config.data_dir,
            downloads_dir=config.downloads_dir,
            uploads_dir=config.uploads_dir,
            max_concurrent_tasks=config.max_concurrent_tasks,
            poll_interval_seconds=config.poll_interval_seconds,
        )
    if task_manager is None:
        task_manager = TaskManager(
            store=store,
            max_concurrent=store.max_concurrent_tasks,
            poll_interval=store.poll_interval_seconds,
        )
    if resume_jobs:
        task_manager.resume_unfinished(os.environ.get("RUNNINGHUB_API_KEY"))

    app = Flask(
        __name__,
        template_folder=str(root_dir / "templates"),
        static_folder=str(root_dir / "web"),
        static_url_path="/static",
    )
    app.config["RUNNINGHUB_STORE"] = store
    app.config["RUNNINGHUB_TASK_MANAGER"] = task_manager

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/api/presets")
    def list_presets():
        return jsonify({"presets": store.list_presets()})

    @app.get("/api/jobs")
    def list_jobs():
        return jsonify({"jobs": [public_job(job) for job in store.list_jobs()], "activeLimit": task_manager.max_concurrent})

    @app.get("/api/state")
    def state():
        settings = store.get_settings()
        return jsonify(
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

    @app.get("/api/settings")
    def get_settings():
        return jsonify({"settings": store.get_settings()})

    @app.post("/api/workflow/params")
    def workflow_params():
        try:
            body = read_json_body()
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
            return jsonify({key: value for key, value in result.items() if key != "rawPrompt"})
        except ValueError as exc:
            return json_error(400, str(exc))
        except RunningHubError as exc:
            return json_error(502, str(exc))

    @app.post("/api/presets")
    def save_preset():
        try:
            body = read_json_body()
            preset = store.save_preset(
                name=str(body.get("name") or ""),
                workflow_id=require_text(body, "workflowId"),
                params=body.get("params") or body.get("nodeInfoList") or [],
            )
            return jsonify({"preset": preset})
        except ValueError as exc:
            return json_error(400, str(exc))

    @app.post("/api/settings")
    def update_settings():
        try:
            settings = store.update_settings(read_json_body())
            task_manager.max_concurrent = int(settings["maxConcurrentTasks"])
            task_manager.poll_interval = int(settings["pollIntervalSeconds"])
            return jsonify({"settings": settings, "activeLimit": task_manager.max_concurrent})
        except ValueError as exc:
            return json_error(400, str(exc))

    @app.post("/api/submit")
    def submit():
        try:
            body = read_submit_body(store)
            api_key = resolve_api_key(body)
            job = task_manager.submit(
                api_key=api_key,
                workflow_id=require_text(body, "workflowId"),
                params=body.get("params") or body.get("nodeInfoList") or [],
                preset_id=body.get("presetId"),
            )
            return jsonify({"job": job, "activeLimit": task_manager.max_concurrent})
        except ValueError as exc:
            return json_error(400, str(exc))
        except RunningHubError as exc:
            return json_error(502, str(exc))

    @app.delete("/api/presets/<preset_id>")
    def delete_preset(preset_id: str):
        return jsonify({"deleted": store.delete_preset(preset_id)})

    @app.errorhandler(Exception)
    def unexpected_error(exc: Exception):
        if isinstance(exc, HTTPException):
            return json_error(exc.code or 500, exc.description)
        return json_error(500, str(exc))

    return app


def read_json_body() -> dict[str, Any]:
    parsed = request.get_json(silent=True)
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ValueError("JSON body must be an object")
    return parsed


def read_submit_body(store: StoreBase) -> dict[str, Any]:
    content_type = request.content_type or ""
    if not content_type.lower().startswith("multipart/form-data"):
        return read_json_body()
    payload_text = request.form.get("payload")
    if not payload_text:
        raise ValueError("Multipart submit is missing payload")
    payload = json.loads(payload_text)
    if not isinstance(payload, dict):
        raise ValueError("Multipart payload must be a JSON object")
    params = payload.get("params") or payload.get("nodeInfoList") or []
    for item in params:
        if not isinstance(item, dict):
            continue
        upload_field = str(item.get("localUploadField") or "").strip()
        if not upload_field or upload_field not in request.files:
            continue
        file_item = request.files[upload_field]
        if not file_item.filename:
            continue
        original_name = Path(file_item.filename).name
        target = upload_target_path(store, original_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        file_item.save(target)
        item["localUploadPath"] = str(target.resolve())
        item["localOriginalName"] = original_name
    payload["params"] = params
    return payload


def json_error(status: int, message: str):
    response = jsonify({"error": message})
    response.status_code = status
    return response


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
    if args.data_dir is not None:
        config = AppConfig(**{**config.__dict__, "data_dir": args.data_dir})
    if args.downloads_dir is not None:
        config = AppConfig(**{**config.__dict__, "downloads_dir": args.downloads_dir})
    if args.uploads_dir is not None:
        config = AppConfig(**{**config.__dict__, "uploads_dir": args.uploads_dir})
    if args.poll_interval is not None:
        config = AppConfig(**{**config.__dict__, "poll_interval_seconds": max(1, args.poll_interval)})
    if args.max_concurrent is not None:
        config = AppConfig(**{**config.__dict__, "max_concurrent_tasks": min(3, max(1, args.max_concurrent))})

    host = args.host or config.host
    port = args.port if args.port is not None else config.port
    app = create_app(root_dir=root_dir, config=config, resume_jobs=True)
    store: StoreBase = app.config["RUNNINGHUB_STORE"]

    print(f"RunningHub local runner is listening on http://{host}:{port}")
    print(f"Config: {config.config_path}")
    print(f"Database: {store.database_label}")
    print(f"Data: {store.data_dir}")
    print(f"Downloads: {store.downloads_dir}")
    print(f"Uploads: {store.uploads_dir}")
    app.run(host=host, port=port, threaded=True, use_reloader=False)


__all__ = ["create_app", "InMemoryStore", "PostgresStore", "main"]
