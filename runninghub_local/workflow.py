from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_name(value: str, default: str = "file") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    return cleaned or default


def clone_json(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def find_first(mapping: dict[str, Any], names: tuple[str, ...]) -> Any:
    for name in names:
        if mapping.get(name):
            return mapping[name]
    return None


def is_comfy_link(value: Any, node_ids: set[str]) -> bool:
    if not isinstance(value, list) or len(value) != 2:
        return False
    source, index = value
    return isinstance(index, int) and str(source) in node_ids


def infer_value_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if value is None:
        return "null"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def is_image_upload_field(class_type: str, field_name: str) -> bool:
    normalized_class = class_type.lower()
    normalized_field = field_name.lower()
    return normalized_field == "image" and "loadimage" in normalized_class and "url" not in normalized_class


def extract_editable_params(prompt: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    node_ids = {str(node_id) for node_id in prompt.keys()}
    params: list[dict[str, Any]] = []
    skipped_links = 0
    for node_id in sorted(prompt.keys(), key=lambda item: (not str(item).isdigit(), int(item) if str(item).isdigit() else str(item))):
        node = prompt[node_id]
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs", {})
        if not isinstance(inputs, dict):
            continue
        class_type = str(node.get("class_type", ""))
        meta = node.get("_meta") if isinstance(node.get("_meta"), dict) else {}
        meta_title = str(meta.get("title") or "")
        for field_name, field_value in inputs.items():
            if is_comfy_link(field_value, node_ids):
                skipped_links += 1
                continue
            param = {
                "nodeId": str(node_id),
                "classType": class_type,
                "fieldName": str(field_name),
                "fieldValue": field_value,
                "valueType": infer_value_type(field_value),
            }
            if meta_title:
                param["metaTitle"] = meta_title
            if is_image_upload_field(class_type, str(field_name)):
                param["inputKind"] = "image_upload"
            params.append(param)
    return params, skipped_links


def normalize_node_info_list(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in params:
        if not isinstance(item, dict):
            continue
        if "nodeId" not in item or "fieldName" not in item:
            continue
        normalized.append(
            {
                "nodeId": str(item["nodeId"]),
                "fieldName": str(item["fieldName"]),
                "fieldValue": item.get("fieldValue"),
            }
        )
    return normalized


def normalize_saved_params(params: list[dict[str, Any]]) -> list[dict[str, Any]]:
    saved: list[dict[str, Any]] = []
    for item in params:
        if not isinstance(item, dict):
            continue
        if "nodeId" not in item or "fieldName" not in item:
            continue
        field_value = item.get("fieldValue")
        saved_item = {
            "nodeId": str(item["nodeId"]),
            "classType": str(item.get("classType") or ""),
            "fieldName": str(item["fieldName"]),
            "fieldValue": field_value,
            "valueType": str(item.get("valueType") or infer_value_type(field_value)),
        }
        for key in ("inputKind", "localImagePath", "localUploadPath", "localOriginalName", "metaTitle"):
            if item.get(key):
                saved_item[key] = str(item[key])
        saved.append(saved_item)
    return saved


def has_local_uploads(params: list[dict[str, Any]]) -> bool:
    return any(
        str(item.get("localUploadPath") or item.get("localImagePath") or "").strip()
        for item in params
        if item.get("inputKind") == "image_upload"
    )


def redact_response(response: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(response, dict):
        return {}
    redacted = clone_json(response)
    if isinstance(redacted, dict):
        redacted.pop("apiKey", None)
    return redacted

