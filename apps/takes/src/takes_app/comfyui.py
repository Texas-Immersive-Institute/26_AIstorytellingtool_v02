"""Talks to ComfyUI directly over its HTTP API (ADR-0006). Takes expects ComfyUI to be running
already, on 127.0.0.1:8188 unless settings say otherwise; it never starts ComfyUI itself.
With "on the network" chosen in settings, it can also look for a ComfyUI on the local network.
Progress while a run renders comes from ComfyUI's websocket, when it can be reached.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import socket
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

if TYPE_CHECKING:
    from takes_app.pack import Pack

log = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:8188"
# A node the H3 workflows use; if ComfyUI doesn't know it, this isn't the H3 ComfyUI.
MARKER_NODE = "H3PromptIDE"


class ComfyError(Exception):
    """ComfyUI refused something, or a run failed."""


class ComfyUnreachable(ComfyError):
    """Nothing answered at ComfyUI's address."""


class ComfyUI:
    def __init__(
        self,
        base_url: str = DEFAULT_URL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
        watch_progress: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.client_id = uuid.uuid4().hex
        self.watch_progress = watch_progress
        # prompt id -> {node id: node type} for the runs this client queued (for progress)
        self.runs: dict[str, dict[str, str]] = {}
        self._http = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=timeout)

    async def __aenter__(self) -> ComfyUI:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.TransportError as exc:
            raise ComfyUnreachable(f"No answer from ComfyUI at {self.base_url}") from exc
        if response.status_code >= 400:
            raise ComfyError(
                f"ComfyUI answered {response.status_code} to {path}: {response.text[:300]}"
            )
        return response

    async def system_stats(self) -> dict[str, Any]:
        return (await self._call("GET", "/system_stats")).json()

    async def has_node(self, class_type: str) -> bool:
        return class_type in ((await self._call("GET", f"/object_info/{class_type}")).json() or {})

    async def upload(self, path: Path, subfolder: str = "") -> dict[str, str]:
        """Copy a file into ComfyUI's input folder. /upload/image takes any media file."""
        with path.open("rb") as fh:
            response = await self._call(
                "POST",
                "/upload/image",
                files={"image": (path.name, fh, "application/octet-stream")},
                data={"overwrite": "false", "type": "input", "subfolder": subfolder},
            )
        body = response.json()
        return {
            "name": str(body.get("name") or path.name),
            "subfolder": str(body.get("subfolder") or subfolder),
        }

    async def queue_prompt(self, workflow: dict[str, Any]) -> str:
        try:
            response = await self._http.post(
                "/prompt", json={"prompt": workflow, "client_id": self.client_id}
            )
        except httpx.TransportError as exc:
            raise ComfyUnreachable(f"No answer from ComfyUI at {self.base_url}") from exc
        body = _json(response)
        if response.status_code >= 400 or body.get("node_errors"):
            raise ComfyError(
                _prompt_error(body) or f"ComfyUI refused the workflow ({response.status_code})"
            )
        if not body.get("prompt_id"):
            raise ComfyError(f"ComfyUI didn't return a prompt id: {body}")
        prompt_id = str(body["prompt_id"])
        self.runs[prompt_id] = {
            str(nid): str(node.get("class_type") or nid)
            for nid, node in workflow.items()
            if isinstance(node, dict)
        }
        return prompt_id

    async def run_stage(
        self, pack: Pack, stage: str, values: dict[str, Any], *, run_id: str
    ) -> str:
        """Fill in the stage's recipe and queue it; returns the prompt id."""
        return await self.queue_prompt(pack.fill(stage, values, run_id=run_id))

    def track(self, prompt_id: str) -> None:
        """Follow the progress of a run queued earlier (node types unknown)."""
        self.runs.setdefault(prompt_id, {})

    async def watch(
        self, on_progress: Callable[[Progress], None], connected: asyncio.Event
    ) -> None:
        """Report progress of this client's runs until cancelled; `connected` is set once the
        websocket is open, or as soon as it can't be. Progress is a nicety: failures are quiet."""
        if not self.watch_progress:
            connected.set()
            return
        scheme, rest = self.base_url.split("://", 1)
        url = f"{'wss' if scheme == 'https' else 'ws'}://{rest}/ws?clientId={self.client_id}"
        try:
            async with ws_connect(url, open_timeout=5, max_size=None) as ws:
                connected.set()
                async for raw in ws:
                    if not isinstance(raw, str):
                        continue  # binary frames are preview images
                    try:
                        message = json.loads(raw)
                    except ValueError:
                        continue
                    progress = read_progress(message, self.runs)
                    if progress:
                        on_progress(progress)
        except (OSError, WebSocketException, TimeoutError) as exc:
            log.info("No progress from ComfyUI's websocket at %s: %s", url, exc)
        finally:
            connected.set()

    async def history(self, prompt_id: str) -> dict[str, Any] | None:
        """The finished run's record, or None while it is still queued or running."""
        body = (await self._call("GET", f"/history/{prompt_id}")).json() or {}
        return body.get(prompt_id)

    async def queue(self) -> tuple[set[str], set[str]]:
        """(running, pending) prompt ids."""
        body = (await self._call("GET", "/queue")).json() or {}

        def ids(key: str) -> set[str]:
            return {
                str(item[1])
                for item in body.get(key) or []
                if isinstance(item, list) and len(item) > 1
            }

        return ids("queue_running"), ids("queue_pending")

    async def cancel(self, prompt_id: str) -> None:
        """Drop it from the queue, or interrupt it if it is the one rendering (and only then)."""
        running, pending = await self.queue()
        if prompt_id in pending:
            await self._call("POST", "/queue", json={"delete": [prompt_id]})
        elif prompt_id in running:
            await self._call("POST", "/interrupt")

    async def download(self, file: dict[str, Any], dest: Path) -> int:
        params = {
            "filename": file["filename"],
            "subfolder": file.get("subfolder", ""),
            "type": file.get("type", "output"),
        }
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        size = 0
        try:
            async with self._http.stream("GET", "/view", params=params) as response:
                if response.status_code >= 400:
                    raise ComfyError(
                        f"ComfyUI couldn't send {file['filename']} ({response.status_code})"
                    )
                with tmp.open("wb") as out:
                    async for chunk in response.aiter_bytes():
                        out.write(chunk)
                        size += len(chunk)
        except httpx.TransportError as exc:
            tmp.unlink(missing_ok=True)
            raise ComfyUnreachable(f"Lost ComfyUI while downloading {file['filename']}") from exc
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(dest)
        return size


@dataclass
class Progress:
    """Where a run is: the node running now (its type) and, while it counts, its step."""

    prompt_id: str
    node: str | None
    step: int | None = None
    steps: int | None = None


def read_progress(message: Any, runs: dict[str, dict[str, str]]) -> Progress | None:
    """What a websocket message says about one of `runs`, or None if it says nothing."""
    if not isinstance(message, dict) or not isinstance(message.get("data"), dict):
        return None
    kind, data = message.get("type"), message["data"]
    prompt_id = str(data.get("prompt_id") or "")
    if prompt_id not in runs:
        return None
    names = runs[prompt_id]

    def name(node: Any) -> str | None:
        return None if node is None else names.get(str(node), str(node))

    if kind == "executing":
        node = data.get("display_node") or data.get("node")
        return None if node is None else Progress(prompt_id, name(node))
    if kind == "progress":
        return Progress(
            prompt_id, name(data.get("node")), _int(data.get("value")), _int(data.get("max"))
        )
    if kind == "progress_state":  # newer ComfyUI: every node's state at once
        for node_id, state in (data.get("nodes") or {}).items():
            if isinstance(state, dict) and state.get("state") == "running":
                node = state.get("display_node_id") or state.get("node_id") or node_id
                return Progress(
                    prompt_id, name(node), _int(state.get("value")), _int(state.get("max"))
                )
    return None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def outputs_of(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """Files a finished run saved. Video nodes report under "gifs", audio under "audio".
    Temp previews are dropped when the run also saved real outputs."""
    files: list[dict[str, Any]] = []
    for node_id, node_out in (entry.get("outputs") or {}).items():
        if not isinstance(node_out, dict):
            continue
        for key in ("images", "gifs", "audio", "files", "videos"):
            for item in node_out.get(key) or []:
                if isinstance(item, dict) and item.get("filename"):
                    files.append(
                        {
                            "filename": str(item["filename"]),
                            "subfolder": str(item.get("subfolder") or ""),
                            "type": str(item.get("type") or "output"),
                            "node_id": str(node_id),
                            # the video tool's id for the file, to download it by
                            **(
                                {"artifact_id": str(item["artifact_id"])}
                                if item.get("artifact_id")
                                else {}
                            ),
                        }
                    )
    if any(f["type"] == "output" for f in files):
        files = [f for f in files if f["type"] == "output"]
    return files


def run_error(entry: dict[str, Any]) -> str | None:
    """The reason a finished run failed, or None if it succeeded."""
    status = entry.get("status") or {}
    if status.get("status_str") != "error":
        return None
    for kind, data in status.get("messages") or []:
        if kind == "execution_interrupted":
            return "The run was interrupted"
        if kind == "execution_error" and isinstance(data, dict):
            node = data.get("node_type") or data.get("node_id") or "a node"
            return f"{node} failed: {data.get('exception_message', '').strip() or 'unknown error'}"
    return "The run failed in ComfyUI"


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {"error": {"message": response.text[:300]}}
    return body if isinstance(body, dict) else {}


def _prompt_error(body: dict[str, Any]) -> str | None:
    parts: list[str] = []
    error = body.get("error")
    if isinstance(error, dict) and error.get("message"):
        parts.append(str(error["message"]))
    for node_id, info in (body.get("node_errors") or {}).items():
        for err in (info or {}).get("errors") or []:
            parts.append(
                f"node {node_id} ({info.get('class_type', '?')}): {err.get('message')} {err.get('details', '')}".strip()
            )
    return "; ".join(parts) or None


# -- is ComfyUI there, and is it the H3 one? ------------------------------------------------------


@dataclass
class ComfyStatus:
    url: str
    reachable: bool = False
    h3_nodes: bool = False
    ready: bool = False
    manual: bool = False  # the address came from settings
    network: bool = False  # settings say to use a ComfyUI on the network
    via: str = (
        "comfyui"  # "comfyui" (directly) or "video_tool" (the Comfy API Tool's video service)
    )
    version: str | None = None
    gpus: list[str] = field(default_factory=list)
    message: str = ""


async def check(
    manual_url: str | None, *, transport: httpx.AsyncBaseTransport | None = None
) -> ComfyStatus:
    url = (manual_url or DEFAULT_URL).rstrip("/")
    status = ComfyStatus(url=url, manual=bool(manual_url))
    async with ComfyUI(url, transport=transport, timeout=5.0) as comfy:
        try:
            stats = await comfy.system_stats()
        except ComfyError as exc:
            status.message = (
                f"ComfyUI isn't running at {url}. Start the H3 ComfyUI, then try again."
                if isinstance(exc, ComfyUnreachable)
                else f"Something at {url} answered, but not as ComfyUI: {exc}"
            )
            return status
        status.reachable = True
        system = stats.get("system") or {}
        status.version = system.get("comfyui_version")
        status.gpus = [str(d.get("name")) for d in stats.get("devices") or [] if d.get("name")]
        try:
            status.h3_nodes = await comfy.has_node(MARKER_NODE)
        except ComfyError as exc:
            status.message = f"ComfyUI answered but couldn't list its nodes: {exc}"
            return status
    if not status.h3_nodes:
        status.message = (
            f"The ComfyUI at {url} doesn't have the MiniMax H3 nodes. Point Takes at the "
            "H3 ComfyUI in settings, or install the H3 nodes there."
        )
    else:
        status.ready = True
        status.message = f"Connected to ComfyUI at {url}."
    return status


# -- looking for ComfyUI on the local network -------------------------------------------------

# ComfyUI's usual port, and the one ComfyUI Desktop uses.
SEARCH_PORTS = (8188, 8000)
MAX_NETWORKS = 4  # this computer's networks to search (e.g. Wi-Fi and Ethernet), each a /24


def local_addresses() -> set[str]:
    """This computer's IPv4 addresses."""
    found: set[str] = set()
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))  # sends nothing; picks the interface traffic leaves by
        found.add(s.getsockname()[0])
    with contextlib.suppress(OSError):
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(str(info[4][0]))
    return found


def lan_hosts(addresses: Iterable[str]) -> list[str]:
    """Every address on the /24 around each private address of this computer, this one included
    (a ComfyUI here that listens on the network answers there too)."""
    networks: list[ipaddress.IPv4Network] = []
    for address in sorted(addresses):
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if not ip.is_private or ip.is_loopback or ip.is_link_local:
            continue
        network = ipaddress.IPv4Network(f"{ip}/24", strict=False)
        if network not in networks:
            networks.append(network)
    return [str(host) for network in networks[:MAX_NETWORKS] for host in network.hosts()]


async def port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


async def search_network(
    *,
    hosts: Iterable[str] | None = None,
    ports: Iterable[int] = SEARCH_PORTS,
    transport: httpx.AsyncBaseTransport | None = None,
    is_open: Callable[[str, int], Awaitable[bool]] = port_open,
    at_once: int = 256,
) -> list[ComfyStatus]:
    """Every ComfyUI answering on this computer's local network, ready (H3) ones first."""
    hosts = lan_hosts(local_addresses()) if hosts is None else list(hosts)
    ports = list(ports)
    gate = asyncio.Semaphore(at_once)

    async def knock(host: str, port: int) -> str | None:
        async with gate:
            return f"http://{host}:{port}" if await is_open(host, port) else None

    urls = [u for u in await asyncio.gather(*(knock(h, p) for h in hosts for p in ports)) if u]
    checked = await asyncio.gather(*(check(u, transport=transport) for u in urls))
    found = [s for s in checked if s.reachable]
    for status in found:
        status.manual, status.network = False, True
    return sorted(found, key=lambda s: not s.ready)


class NetworkFinder:
    """Searches the network at most once every `every_s` seconds, answering from the last search
    in between: the status is checked often and a search takes a second or two."""

    def __init__(self, search: Callable[[], Awaitable[list[ComfyStatus]]], every_s: float = 30.0):
        self._search = search
        self.every_s = every_s
        self._found: list[ComfyStatus] = []
        self._at: float | None = None
        self._lock = asyncio.Lock()

    async def find(self, fresh: bool = False) -> list[ComfyStatus]:
        async with self._lock:
            if fresh or self._at is None or time.monotonic() - self._at > self.every_s:
                self._found = await self._search()
                self._at = time.monotonic()
            return list(self._found)
