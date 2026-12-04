"""Renders through the Comfy API Tool's video service on another computer, for when ComfyUI there
only listens to its own computer and the video tool is what's open to the network (ADR-0007).

Takes pairs with the tool once (the tool's owner approves it under Device access); the tool then
knows Takes by a `comfytool_device` cookie. For each run Takes loads the tool's workflow for the
H3 stage, sets the stage's inputs, uploads references, submits, polls the run and downloads its
files. The tool fills the recipe in and talks to ComfyUI itself, so a stage Takes builds on its
own (no-picture) can't run this way. VideoTool has the methods the generator uses on ComfyUI.
"""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from takes_app.comfyui import ComfyError, ComfyStatus, ComfyUnreachable, Progress

if TYPE_CHECKING:
    from takes_app.pack import Pack

DEVICE_COOKIE = "comfytool_device"
SERVICE = "comfy-api-tool"
ACTIVE = {"pending", "submitting", "queued", "running"}
UPDATE_SOURCE = "api"  # the tool accepts ui, cli, system or api
# Shown as the running "node" while the tool renders; the web UI shows it with a percentage.
RENDERING = "Rendering on the video tool"


class NotApproved(ComfyError):
    """The video tool doesn't know Takes yet, or its owner hasn't approved it."""


def device_name() -> str:
    host = socket.gethostname().split(".")[0].strip() or "this computer"
    return f"Takes on {host}"[:60]


def stage_of(path: str) -> str:
    """The pack stage a tool workflow runs, from its recipe file: …/video_1take_native_first.api.json"""
    name = re.split(r"[\\/]", path)[-1]
    return name.removesuffix(".json").removesuffix(".api")


class VideoTool:
    def __init__(
        self,
        base_url: str,
        *,
        device: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=f"{self.base_url}/api/v1",
            cookies={DEVICE_COOKIE: device} if device else None,
            transport=transport,
            timeout=timeout,
        )
        self._stages: dict[str, str] | None = None  # stage id -> tool workflow id
        self._on_progress: Callable[[Progress], None] | None = None
        self._active: set[str] = set()

    async def __aenter__(self) -> VideoTool:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise ComfyUnreachable(f"No answer from the video tool at {self.base_url}") from exc
        if response.status_code == 401:
            raise NotApproved(
                "The video tool hasn't approved Takes. Pair Takes in Settings, then approve it "
                "under Device access in the video tool on that computer."
            )
        if response.status_code >= 400:
            raise ComfyError(
                f"The video tool answered {response.status_code} to {path}: {_detail(response)}"
            )
        return response

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self._call(method, path, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise ComfyError(f"The video tool sent something that isn't JSON from {path}") from exc

    # -- pairing and status --------------------------------------------------------------------

    async def access(self) -> dict[str, Any]:
        """Who the tool thinks Takes is: {"service", "role", "status": unpaired|pending|approved…}."""
        body = await self._json("GET", "/access/status")
        return body if isinstance(body, dict) else {}

    async def pair(self, name: str) -> tuple[dict[str, Any], str]:
        """Ask to be approved; returns the device record (with its pairing code) and the cookie
        that identifies Takes to the tool from now on."""
        response = await self._call("POST", "/access/pair", json={"name": name})
        device = response.json()
        cookie = response.cookies.get(DEVICE_COOKIE)
        if not cookie:
            raise ComfyError("The video tool paired but didn't give Takes its device cookie")
        return device, cookie

    async def capabilities(self) -> dict[str, Any]:
        body = await self._json("GET", "/capabilities")
        return body if isinstance(body, dict) else {}

    async def stages(self) -> dict[str, str]:
        """The pack stages the tool has a workflow for: {stage id: workflow id}."""
        if self._stages is None:
            body = await self._json("GET", "/workflows")
            items = body if isinstance(body, list) else (body or {}).get("items") or []
            self._stages = {
                stage_of(str(w.get("path") or "")): str(w["id"])
                for w in items
                if isinstance(w, dict) and w.get("id")
            }
        return self._stages

    # -- what the generator uses ---------------------------------------------------------------

    async def upload(self, path: Path, subfolder: str = "") -> dict[str, str]:
        with path.open("rb") as fh:
            body = await self._json(
                "POST",
                "/uploads/media",
                files={"file": (path.name, fh, "application/octet-stream")},
                data={"subfolder": subfolder},
            )
        return {
            "name": str(body.get("name") or path.name),
            "subfolder": str(body.get("subfolder") or subfolder),
        }

    async def run_stage(
        self, pack: Pack, stage: str, values: dict[str, Any], *, run_id: str
    ) -> str:
        """Load the tool's workflow for `stage`, set its inputs and submit; returns the run id.
        The tool's active workflow and settings are shared, so this is done in one go."""
        workflow = (await self.stages()).get(stage)
        if workflow is None:
            hint = (
                " A no-picture take is built by Takes and only runs on ComfyUI directly: choose "
                "'This computer' or 'On the network' in Settings."
                if stage.endswith("_none")
                else ""
            )
            raise ComfyError(f"The video tool has no workflow for {stage}.{hint}")
        parameters = pack.values(stage, values)
        await self._call(
            "POST", f"/workflows/{workflow}/load", json={"update_source": UPDATE_SOURCE}
        )
        await self._call(
            "PUT", "/config", json={"parameters": parameters, "update_source": UPDATE_SOURCE}
        )
        run = await self._json("POST", "/runs", json={"update_source": UPDATE_SOURCE})
        if not isinstance(run, dict) or not run.get("id"):
            raise ComfyError(f"The video tool didn't return a run id: {run}")
        if run.get("status") == "error":
            raise ComfyError(f"The video tool couldn't start the run: {run.get('error')}")
        return str(run["id"])

    def track(self, run_id: str) -> None:
        pass  # progress comes with each poll

    async def watch(
        self, on_progress: Callable[[Progress], None], connected: asyncio.Event
    ) -> None:
        """Progress arrives with each poll of the run (history), so this only keeps the callback."""
        self._on_progress = on_progress
        connected.set()
        await asyncio.Event().wait()

    async def history(self, run_id: str) -> dict[str, Any] | None:
        """The finished run as a ComfyUI-style history entry, or None while it is still going."""
        run = await self._json("GET", f"/runs/{run_id}")
        status = str(run.get("status") or "")
        if status in ACTIVE:
            self._active.add(run_id)
            fraction = run.get("progress")
            if self._on_progress and status == "running" and isinstance(fraction, int | float):
                self._on_progress(Progress(run_id, RENDERING, round(fraction * 100), 100))
            return None
        self._active.discard(run_id)
        if status == "completed":
            outputs: dict[str, dict[str, list[dict[str, Any]]]] = {}
            for artifact in run.get("artifacts") or []:
                if not isinstance(artifact, dict) or artifact.get("unavailable"):
                    continue
                outputs.setdefault(str(artifact.get("node_id") or "tool"), {"files": []})[
                    "files"
                ].append(
                    {
                        "filename": artifact.get("filename"),
                        "subfolder": artifact.get("subfolder") or "",
                        "type": artifact.get("file_type") or "output",
                        "artifact_id": artifact.get("id"),
                    }
                )
            return {"status": {"status_str": "success", "messages": []}, "outputs": outputs}
        if status in ("cancelled", "canceled", "interrupted"):
            messages: list[Any] = [["execution_interrupted", {}]]
        else:
            error = str(run.get("error") or f"the run ended as {status or 'unknown'}")
            messages = [
                [
                    "execution_error",
                    {"node_type": "The video tool's run", "exception_message": error},
                ]
            ]
        return {"status": {"status_str": "error", "messages": messages}, "outputs": {}}

    async def queue(self) -> tuple[set[str], set[str]]:
        """(running, pending) as last seen; a cancelled run shows up through history instead."""
        return set(self._active), set()

    async def cancel(self, run_id: str) -> None:
        await self._call("POST", f"/runs/{run_id}/cancel")

    async def download(self, file: dict[str, Any], dest: Path) -> int:
        artifact = file.get("artifact_id")
        if not artifact:
            raise ComfyError(f"The video tool didn't say how to fetch {file.get('filename')}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        size = 0
        try:
            async with self._http.stream("GET", f"/gallery/{artifact}/view") as response:
                if response.status_code >= 400:
                    raise ComfyError(
                        f"The video tool couldn't send {file.get('filename')} ({response.status_code})"
                    )
                with tmp.open("wb") as out:
                    async for chunk in response.aiter_bytes():
                        out.write(chunk)
                        size += len(chunk)
        except httpx.TransportError as exc:
            tmp.unlink(missing_ok=True)
            raise ComfyUnreachable(
                f"Lost the video tool while downloading {file.get('filename')}"
            ) from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(dest)
        return size


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:300]
    if isinstance(body, dict) and body.get("detail"):
        return str(body["detail"])[:300]
    return str(body)[:300]


async def check_video_tool(
    url: str | None,
    device: str | None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ComfyStatus:
    """Is the video tool there, has it approved Takes, and can it render H3 video?"""
    url = (url or "").rstrip("/")
    status = ComfyStatus(url=url, manual=True, network=True, via="video_tool")
    if not url:
        status.message = "Type the video tool's address in Settings, e.g. http://192.168.1.50:8766."
        return status
    async with VideoTool(url, device=device, transport=transport, timeout=5.0) as tool:
        try:
            access = await tool.access()
        except ComfyUnreachable:
            status.message = (
                f"The video tool isn't answering at {url}. Start it on that computer and check "
                "it's open to the network."
            )
            return status
        except ComfyError as exc:
            status.message = f"Something at {url} answered, but not as the video tool: {exc}"
            return status
        if access.get("service") != SERVICE:
            status.message = f"Something at {url} answered, but it isn't the Comfy API Tool."
            return status
        status.reachable = True
        state = access.get("status")
        name = (access.get("device") or {}).get("name") or device_name()
        if not device or state in (None, "unpaired"):
            status.message = (
                "Pair Takes with the video tool in Settings, then approve it on that computer."
            )
            return status
        if state != "approved":
            status.message = (
                f"Waiting for approval: in the video tool on that computer, open Device access and "
                f"approve “{name}”."
            )
            return status
        try:
            comfy = (await tool.capabilities()).get("comfyui") or {}
            stages = await tool.stages()
        except ComfyError as exc:
            status.message = (
                f"The video tool approved Takes but couldn't say what it can run: {exc}"
            )
            return status
    stats = comfy.get("system_stats") or {}
    status.version = (stats.get("system") or {}).get("comfyui_version")
    status.gpus = [str(d.get("name")) for d in stats.get("devices") or [] if d.get("name")]
    if not comfy.get("reachable"):
        status.message = (
            "The video tool is running but can't reach its ComfyUI. Start ComfyUI on that computer."
        )
        return status
    status.h3_nodes = any(s.startswith("video_") for s in stages)
    if not status.h3_nodes:
        status.message = "The video tool has no H3 video workflows loaded."
        return status
    status.ready = True
    status.message = f"Connected to the video tool at {url}, approved as “{name}”."
    return status
