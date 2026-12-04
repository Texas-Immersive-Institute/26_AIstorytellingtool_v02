"""A stand-in for the H3 ComfyUI, speaking ComfyUI's HTTP API over httpx.MockTransport."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AISTORY_DATA_DIR", str(tmp_path / "appdata"))


class FakeComfy:
    def __init__(self) -> None:
        self.running = True  # False: nothing answers (connection refused)
        self.h3_nodes = True
        self.uploads: list[tuple[str, str]] = []  # (name, subfolder)
        self.prompts: dict[str, dict[str, Any]] = {}  # prompt id -> workflow
        self.state: dict[str, dict[str, Any]] = {}  # prompt id -> {"polls", "fail", "done"}
        self.log: list[str] = []  # calls that change state, in order
        self.fail_next: str | None = None
        self.polls_to_finish = 2
        self.node_errors: dict[str, Any] | None = None
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not self.running:
            raise httpx.ConnectError("refused", request=request)
        path, method = request.url.path, request.method
        ok = lambda body, status=200: httpx.Response(status, json=body)  # noqa: E731

        if path == "/system_stats":
            return ok(
                {"system": {"comfyui_version": "0.3.99"}, "devices": [{"name": "cuda:0 RTX"}]}
            )
        if m := re.fullmatch(r"/object_info/(\w+)", path):
            return ok({m[1]: {"input": {}}} if self.h3_nodes else {})
        if path == "/upload/image":
            body = request.content.decode("latin-1")
            name = re.search(r'filename="([^"]+)"', body)[1]
            sub = re.search(r'name="subfolder"\r\n\r\n([^\r]*)', body)[1]
            self.uploads.append((name, sub))
            return ok({"name": name, "subfolder": sub, "type": "input"})
        if path == "/prompt" and method == "POST":
            if self.node_errors:
                return ok(
                    {
                        "error": {"message": "Prompt outputs failed validation"},
                        "node_errors": self.node_errors,
                    },
                    400,
                )
            prompt_id = f"p{len(self.prompts) + 1}"
            self.prompts[prompt_id] = json.loads(request.content)["prompt"]
            self.state[prompt_id] = {
                "polls": 0,
                "fail": self.fail_next,
                "done": False,
                "removed": False,
            }
            self.fail_next = None
            self.log.append(f"queue {prompt_id}")
            return ok({"prompt_id": prompt_id, "number": 1, "node_errors": {}})
        if m := re.fullmatch(r"/history/(\w+)", path):
            st = self.state.get(m[1])
            if st is None or st["removed"]:
                return ok({})
            if not st["done"]:
                st["polls"] += 1
                if st["polls"] <= self.polls_to_finish:
                    return ok({})
                st["done"] = True
                self.log.append(f"done {m[1]}")
            return ok({m[1]: self._history(m[1], st)})
        if path == "/queue" and method == "GET":
            active = [pid for pid, st in self.state.items() if not st["done"] and not st["removed"]]
            return ok(
                {
                    "queue_running": [[0, pid, {}, {}] for pid in active[:1]],
                    "queue_pending": [[1, pid, {}, {}] for pid in active[1:]],
                }
            )
        if path == "/queue" and method == "POST":
            for pid in json.loads(request.content).get("delete", []):
                self.state[pid]["removed"] = True
                self.log.append(f"delete {pid}")
            return ok({})
        if path == "/interrupt":
            active = [pid for pid, st in self.state.items() if not st["done"] and not st["removed"]]
            if active:
                self.state[active[0]].update(done=True, fail="interrupted")
            self.log.append("interrupt")
            return ok({})
        if path == "/view":
            q = request.url.params
            return httpx.Response(
                200, content=f"bytes of {q['subfolder']}/{q['filename']}".encode()
            )
        return ok({"error": f"fake ComfyUI has no {method} {path}"}, 404)

    def _history(self, prompt_id: str, st: dict[str, Any]) -> dict[str, Any]:
        if st["fail"] == "interrupted":
            return {
                "status": {"status_str": "error", "messages": [["execution_interrupted", {}]]},
                "outputs": {},
            }
        if st["fail"]:
            return {
                "status": {
                    "status_str": "error",
                    "messages": [
                        [
                            "execution_error",
                            {"node_type": "KSampler", "exception_message": st["fail"]},
                        ]
                    ],
                },
                "outputs": {},
            }
        voice_folder = self.output_folder(prompt_id, "/take1")
        if voice_folder != "?":  # the voice stage saves three spoken takes
            return {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": {
                    f"60{n}": {
                        "audio": [
                            {
                                "filename": f"take{n}_00001.mp3",
                                "subfolder": f"h3/{voice_folder}",
                                "type": "output",
                            }
                        ]
                    }
                    for n in (1, 2, 3)
                },
            }
        folder = f"h3/{self.output_folder(prompt_id)}"
        return {
            "status": {"status_str": "success", "completed": True, "messages": []},
            "outputs": {
                "500": {
                    "gifs": [
                        {
                            "filename": "final_00001-audio.mp4",
                            "subfolder": folder,
                            "type": "output",
                            "fullpath": "C:/x",
                        }
                    ]
                },
                "501": {
                    "gifs": [
                        {"filename": "preview_00001.mp4", "subfolder": folder, "type": "output"}
                    ]
                },
                "502": {"images": [{"filename": "tmp_0001.png", "subfolder": "", "type": "temp"}]},
            },
        }

    def output_folder(self, prompt_id: str, ending: str = "/final") -> str:
        """The run id Takes wrote into the recipe's output names (h3/{run_id}/final)."""
        for node in self.prompts.get(prompt_id, {}).values():
            for value in node.get("inputs", {}).values():
                if isinstance(value, str) and value.startswith("h3/") and value.endswith(ending):
                    return value.split("/")[1]
        return "?"


@pytest.fixture
def fake_comfy() -> FakeComfy:
    return FakeComfy()


class FakeVideoTool:
    """A stand-in for the Comfy API Tool's video service (its /api/v1 web API), shaped after
    what the real one answered on 2026-11-18. It has the pack's recipes as workflows."""

    COOKIE = "device-secret"

    def __init__(self, stages: list[str]) -> None:
        self.running = True
        self.comfyui_reachable = True
        self.device: dict[str, Any] | None = None  # the paired device: pending or approved
        self.workflows = {
            f"wf-{stage}": f"C:\\Tools\\comfyui_apitool\\recipes\\{stage}.api.json"
            for stage in stages
        }
        self.config: dict[str, Any] = {"workflow_id": None, "parameters": {}}
        self.uploads: list[tuple[str, str]] = []
        self.runs: dict[str, dict[str, Any]] = {}
        self.polls_to_finish = 2
        self.fail_next: str | None = None
        self.log: list[str] = []
        self.cookies_seen: set[str] = set()
        self.transport = httpx.MockTransport(self.handle)

    def approve(self) -> None:
        assert self.device is not None
        self.device["status"] = "approved"

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not self.running:
            raise httpx.ConnectError("refused", request=request)
        path, method = request.url.path.removeprefix("/api/v1"), request.method
        ok = lambda body, status=200: httpx.Response(status, json=body)  # noqa: E731
        cookie = request.headers.get("cookie", "")
        if cookie:
            self.cookies_seen.add(f"{request.url.host}:{cookie}")
        known = self.device is not None and f"comfytool_device={self.COOKIE}" in cookie
        approved = known and self.device["status"] == "approved"

        if path == "/access/status":
            return ok(
                {
                    "service": "comfy-api-tool",
                    "role": "device" if known else "guest",
                    "status": self.device["status"] if known else "unpaired",
                    "device": self.device if known else None,
                }
            )
        if path == "/access/pair" and method == "POST":
            name = json.loads(request.content)["name"]
            self.device = {"id": "dev1", "name": name, "pairing_code": "00EF5DA5"}
            self.device["status"] = "pending"
            return httpx.Response(
                201,
                json=self.device,
                headers={"set-cookie": f"comfytool_device={self.COOKIE}; HttpOnly; Path=/api/v1"},
            )
        if not approved:
            return ok({"detail": "This device needs host approval"}, 401)
        if method in ("POST", "PUT") and request.headers.get("content-type") == "application/json":
            source = json.loads(request.content or b"{}").get("update_source")
            if source is not None and source not in ("ui", "cli", "system", "api"):
                return ok({"detail": [{"loc": ["body", "update_source"], "input": source}]}, 422)

        if path == "/capabilities":
            stats = {
                "system": {"comfyui_version": "0.43.1"},
                "devices": [{"name": "cuda:0 RTX 2080 Ti"}],
            }
            return ok({"comfyui": {"reachable": self.comfyui_reachable, "system_stats": stats}})
        if path == "/workflows":
            return ok([{"id": wid, "path": wp, "label": wid} for wid, wp in self.workflows.items()])
        if m := re.fullmatch(r"/workflows/([\w-]+)/load", path):
            # loading leaves whatever someone else set last; Takes sends every input itself
            self.config = {"workflow_id": m[1], "parameters": {"stale": "from someone else"}}
            self.log.append(f"load {m[1]}")
            return ok({"config": self.config})
        if path == "/config" and method == "PUT":
            self.config["parameters"].update(json.loads(request.content)["parameters"])
            self.log.append("config")
            return ok(self.config)
        if path == "/uploads/media":
            body = request.content.decode("latin-1")
            name = re.search(r'filename="([^"]+)"', body)[1]
            sub = re.search(r'name="subfolder"\r\n\r\n([^\r]*)', body)[1]
            self.uploads.append((name, sub))
            return ok({"name": name, "subfolder": sub, "type": "input"})
        if path == "/runs" and method == "POST":
            run_id = f"run{len(self.runs) + 1}"
            self.runs[run_id] = {
                "id": run_id,
                "status": "queued",
                "progress": None,
                "error": None,
                "workflow_source_id": self.config["workflow_id"],
                "parameters": json.loads(json.dumps(self.config["parameters"])),
                "artifacts": [],
                "polls": 0,
                "fail": self.fail_next,
            }
            self.fail_next = None
            self.log.append(f"submit {run_id}")
            return ok(self._public(self.runs[run_id]), 201)
        if m := re.fullmatch(r"/runs/(\w+)/cancel", path):
            run = self.runs[m[1]]
            if run["status"] in ("queued", "running"):
                run["status"] = "cancelled"
            self.log.append(f"cancel {m[1]}")
            return ok(self._public(run))
        if m := re.fullmatch(r"/runs/(\w+)", path):
            run = self.runs.get(m[1])
            if run is None:
                return ok({"detail": "Run not found"}, 404)
            if run["status"] in ("queued", "running"):
                run["polls"] += 1
                if run["polls"] <= self.polls_to_finish:
                    run["status"] = "running"
                    run["progress"] = run["polls"] / (self.polls_to_finish + 1)
                elif run["fail"]:
                    run["status"], run["error"] = "error", run["fail"]
                else:
                    run["status"], run["progress"] = "completed", 1.0
                    run["artifacts"] = self._artifacts(run)
            return ok(self._public(run))
        if m := re.fullmatch(r"/gallery/([\w-]+)/view", path):
            return httpx.Response(200, content=f"tool bytes of {m[1]}".encode())
        return ok({"detail": f"fake video tool has no {method} {path}"}, 404)

    @staticmethod
    def _public(run: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in run.items() if k not in ("polls", "fail")}

    def _artifacts(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        rid = run["id"]

        def artifact(name: str, node: str, file: str) -> dict[str, Any]:
            return {
                "id": f"{rid}-{name}",
                "node_id": node,
                "filename": file,
                "subfolder": f"h3\\{rid}",
                "file_type": "output",
                "unavailable": False,
            }

        if run["workflow_source_id"] == "wf-voice_takes":
            return [artifact(f"take{n}", f"60{n}", f"take{n}_00001.mp3") for n in (1, 2, 3)]
        return [
            artifact("final", "34", "final_00001-audio.mp4"),
            artifact("preview", "35", "preview_00001.mp4"),
        ]


@pytest.fixture
def fake_tool() -> FakeVideoTool:
    from takes_app.pack import Pack

    return FakeVideoTool([s for s in Pack().stages if not s.endswith("_none")])
