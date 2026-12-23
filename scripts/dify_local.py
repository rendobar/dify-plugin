"""Drive a local self-hosted Dify (docker compose) over its console API: install the package, set the
API key, build a one-node workflow and run it with a file. Used for the end-to-end proof in the report.

    python scripts/dify_local.py install ../rendobar-0.1.0.difypkg
    RENDOBAR_API_KEY=rb_... python scripts/dify_local.py credentials
    python scripts/dify_local.py run <tool> '<json: {"params": {...}, "config": {...}}>' [--file clip.mp4]

In "params" a plain value is typed text; {"var": "video"} reads the start node's file variable "video".
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx

BASE = os.environ.get("DIFY_URL", "http://localhost:8480")
EMAIL = os.environ.get("DIFY_EMAIL", "admin@example.test")
PASSWORD = os.environ.get("DIFY_PASSWORD", "Admin12345678")
PROVIDER = "rendobar/rendobar/rendobar"


def session() -> httpx.Client:
    client = httpx.Client(base_url=f"{BASE}/console/api", timeout=120.0)
    login = client.post("/login", json={"email": EMAIL, "password": base64.b64encode(PASSWORD.encode()).decode(), "remember_me": True})
    login.raise_for_status()
    client.headers["X-CSRF-Token"] = client.cookies.get("csrf_token") or ""
    return client


def install(package: str) -> None:
    client = session()
    with open(package, "rb") as handle:
        uploaded = client.post("/workspaces/current/plugin/upload/pkg", files={"pkg": (Path(package).name, handle)})
    uploaded.raise_for_status()
    identifier = uploaded.json()["unique_identifier"]
    print("uploaded", identifier)
    task = client.post("/workspaces/current/plugin/install/pkg", json={"plugin_unique_identifiers": [identifier]})
    task.raise_for_status()
    body = task.json()
    print("install", body)
    task_id = body.get("task_id")
    for _ in range(60):
        if not task_id or body.get("all_installed"):
            break
        time.sleep(3)
        status = client.get(f"/workspaces/current/plugin/tasks/{task_id}").json()["task"]
        print("task", status["status"], [p["status"] for p in status["plugins"]])
        if status["status"] in ("success", "failed"):
            break


def credentials() -> None:
    client = session()
    reply = client.post(
        f"/workspaces/current/tool-provider/builtin/{PROVIDER}/add",
        json={"credentials": {"api_key": os.environ["RENDOBAR_API_KEY"]}, "type": "api-key", "name": "staging"},
    )
    print(reply.status_code, reply.text[:400])


def run(tool: str, spec: dict, file: str | None) -> None:
    client = session()
    app = client.post("/apps", json={"name": f"rendobar-{tool}-{int(time.time())}", "mode": "workflow", "icon_type": "emoji", "icon": "movie_camera", "icon_background": "#FFEAD5", "description": ""})
    app.raise_for_status()
    app_id = app.json()["id"]
    parameters = {
        name: ({"type": "variable", "value": ["start", value["var"]]} if isinstance(value, dict) and "var" in value else {"type": "mixed", "value": value})
        for name, value in spec.get("params", {}).items()
    }
    start_vars = []
    if file:
        start_vars.append({"variable": "video", "label": "video", "type": "file", "required": True, "max_length": 1,
                           "allowed_file_types": ["video", "image", "audio", "document", "custom"], "allowed_file_extensions": [], "allowed_file_upload_methods": ["local_file", "remote_url"]})
    graph = {
        "nodes": [
            {"id": "start", "type": "custom", "position": {"x": 0, "y": 0}, "data": {"type": "start", "title": "Start", "variables": start_vars}},
            {"id": "tool", "type": "custom", "position": {"x": 300, "y": 0}, "data": {
                "type": "tool", "title": tool, "provider_id": PROVIDER, "provider_type": "builtin", "provider_name": PROVIDER,
                "tool_name": tool, "tool_label": tool, "tool_configurations": spec.get("config", {}), "tool_parameters": parameters}},
            {"id": "end", "type": "custom", "position": {"x": 600, "y": 0}, "data": {"type": "end", "title": "End", "outputs": [
                {"variable": "text", "value_selector": ["tool", "text"]},
                {"variable": "files", "value_selector": ["tool", "files"]},
                {"variable": "json", "value_selector": ["tool", "json"]}]}},
        ],
        "edges": [
            {"id": "e1", "source": "start", "target": "tool", "sourceHandle": "source", "targetHandle": "target", "type": "custom", "data": {"sourceType": "start", "targetType": "tool"}},
            {"id": "e2", "source": "tool", "target": "end", "sourceHandle": "source", "targetHandle": "target", "type": "custom", "data": {"sourceType": "tool", "targetType": "end"}},
        ],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }
    draft = client.post(f"/apps/{app_id}/workflows/draft", json={"graph": graph, "features": {}})
    print("draft", draft.status_code, draft.text[:300])
    draft.raise_for_status()
    inputs: dict = {}
    if file:
        with open(file, "rb") as handle:
            uploaded = client.post("/files/upload", files={"file": (Path(file).name, handle)})
        uploaded.raise_for_status()
        inputs["video"] = {"transfer_method": "local_file", "upload_file_id": uploaded.json()["id"], "type": "video"}
    started = time.time()
    with client.stream("POST", f"/apps/{app_id}/workflows/draft/run", json={"inputs": inputs}, timeout=400.0) as response:
        print("run", response.status_code)
        for line in response.iter_lines():
            if not line.startswith("data:"):
                continue
            event = json.loads(line[5:])
            kind = event.get("event")
            if kind in ("node_finished", "workflow_finished"):
                data = event.get("data", {})
                print(kind, data.get("node_id", ""), data.get("status"), data.get("error") or "", f"{time.time() - started:.1f}s")
                if kind == "node_finished" and data.get("node_id") == "tool":
                    print("  inputs ", json.dumps(data.get("inputs"))[:600])
                    print("  outputs", json.dumps(data.get("outputs"))[:1400])
                if kind == "workflow_finished":
                    print("  outputs", json.dumps(data.get("outputs"))[:1400])


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "install":
        install(sys.argv[2])
    elif command == "credentials":
        credentials()
    elif command == "run":
        argv = sys.argv[4:]
        run(sys.argv[2], json.loads(Path(sys.argv[3][1:]).read_text(encoding="utf-8") if sys.argv[3].startswith("@") else sys.argv[3]),argv[argv.index("--file") + 1] if "--file" in argv else None)
    else:
        raise SystemExit(__doc__)
