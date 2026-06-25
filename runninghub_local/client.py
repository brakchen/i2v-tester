from __future__ import annotations

import json
import mimetypes
import shutil
import uuid
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .workflow import extract_editable_params, find_first


BASE_URL = "https://www.runninghub.cn"


class RunningHubError(RuntimeError):
    pass


class RunningHubClient:
    def __init__(self, api_key: str, timeout_seconds: int = 60) -> None:
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def post_json(self, path: str, payload: dict[str, Any], include_api_key_in_body: bool = True) -> dict[str, Any]:
        body = dict(payload)
        if include_api_key_in_body:
            body.setdefault("apiKey", self.api_key)
        request = Request(
            BASE_URL + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Host": "www.runninghub.cn",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw_text = response.read().decode("utf-8")
        except HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            raise RunningHubError(f"HTTP {exc.code}: {raw}") from exc
        except URLError as exc:
            raise RunningHubError(f"Network error: {exc.reason}") from exc
        return self._parse_response(raw_text)

    def _parse_response(self, raw_text: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise RunningHubError(f"Invalid JSON response: {raw_text[:500]}") from exc
        self._raise_for_api_error(parsed)
        return parsed

    def _raise_for_api_error(self, response: dict[str, Any]) -> None:
        code = response.get("code")
        error_code = response.get("errorCode")
        if error_code:
            message = response.get("msg") or response.get("message") or response.get("errorMessage") or error_code
            raise RunningHubError(f"{error_code}: {message}")
        if code in (None, 0, 200, "0", "200"):
            return
        message = response.get("msg") or response.get("message") or response.get("errorMessage") or "RunningHub API error"
        raise RunningHubError(f"{code}: {message}")

    def get_workflow_params(self, workflow_id: str) -> dict[str, Any]:
        response = self.post_json("/api/openapi/getJsonApiFormat", {"workflowId": str(workflow_id)})
        data = response.get("data", response)
        prompt_value = data.get("prompt") if isinstance(data, dict) else None
        if prompt_value is None:
            raise RunningHubError("Workflow response does not contain data.prompt")
        if isinstance(prompt_value, str):
            try:
                prompt = json.loads(prompt_value)
            except json.JSONDecodeError as exc:
                raise RunningHubError("data.prompt is not valid JSON") from exc
        elif isinstance(prompt_value, dict):
            prompt = prompt_value
        else:
            raise RunningHubError("data.prompt must be a JSON string or object")
        params, skipped_links = extract_editable_params(prompt)
        return {
            "workflowId": str(workflow_id),
            "rawPrompt": prompt,
            "params": params,
            "skippedLinkFields": skipped_links,
            "rawNodeCount": len(prompt) if isinstance(prompt, dict) else 0,
        }

    def create_task(self, workflow_id: str, node_info_list: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        response = self.post_json(
            "/task/openapi/create",
            {"workflowId": str(workflow_id), "nodeInfoList": node_info_list},
        )
        task_id = find_first(response, ("taskId", "task_id", "id"))
        if not task_id:
            data = response.get("data")
            if isinstance(data, dict):
                task_id = find_first(data, ("taskId", "task_id", "id"))
        if not task_id:
            raise RunningHubError(f"Create task response did not contain taskId: {response}")
        return str(task_id), response

    def query_task(self, task_id: str) -> dict[str, Any]:
        return self.post_json("/openapi/v2/query", {"taskId": str(task_id)}, include_api_key_in_body=False)

    def upload_media_file(self, file_path: Path) -> dict[str, Any]:
        if not file_path.exists() or not file_path.is_file():
            raise RunningHubError(f"Upload file does not exist: {file_path}")
        boundary = "----runninghub-local-" + uuid.uuid4().hex
        filename = file_path.name
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        file_bytes = file_path.read_bytes()
        body = b"".join(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
                f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
                file_bytes,
                b"\r\n",
                f"--{boundary}--\r\n".encode("utf-8"),
            ]
        )
        request = Request(
            BASE_URL + "/openapi/v2/media/upload/binary",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw_text = response.read().decode("utf-8")
        except HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            raise RunningHubError(f"Upload HTTP {exc.code}: {raw}") from exc
        except URLError as exc:
            raise RunningHubError(f"Upload network error: {exc.reason}") from exc
        return self._parse_response(raw_text)

    def download_url(self, url: str, output_path: Path) -> None:
        request = Request(url, headers={"User-Agent": "runninghub-local-runner/1.0"})
        with urlopen(request, timeout=self.timeout_seconds) as response:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("wb") as handle:
                shutil.copyfileobj(response, handle)


def extract_query_payload(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data")
    if isinstance(data, dict) and ("status" in data or "results" in data or "taskStatus" in data):
        return data
    return response

