"""Takes settings, kept in %LOCALAPPDATA%/AIStoryTool/takes/config.json."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from aistory_core.paths import app_data_dir
from aistory_core.settings_file import load_model, save_model
from pydantic import BaseModel, Field, model_validator

APP_NAME = "takes"
ComfyMode = Literal["local", "network", "video_tool"]
DEFAULT_PORT = 8778


class AppSettings(BaseModel):
    projects_dir: str | None = None  # chosen on first start (shots and takes, next milestone)
    port: int = Field(default=DEFAULT_PORT, ge=1024, le=65535)
    # Which ComfyUI renders: "local" = the one on this computer (http://127.0.0.1:8188);
    # "network" = one on the local network, at comfyui_url, or looked for when that is None or
    # silent; "video_tool" = through the Comfy API Tool's video service at video_tool_url.
    comfyui_mode: ComfyMode = "local"
    # The network ComfyUI's address (typed, or the one found last). Kept in the other modes.
    comfyui_url: str | None = None
    video_tool_url: str | None = None
    # The cookie the video tool knows this computer by once paired (a secret; never sent to the
    # web UI) and the name it was paired under.
    video_tool_device: str | None = None
    video_tool_device_name: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _older_settings(cls, data: Any) -> Any:
        # Before the mode: a comfyui_network toggle (2026-11-18), and before that comfyui_url
        # alone, where an address meant "use that one".
        if isinstance(data, dict) and "comfyui_mode" not in data:
            network = data.get("comfyui_network")
            if network is None:
                network = bool(data.get("comfyui_url"))
            data = {**data, "comfyui_mode": "network" if network else "local"}
        return data


def settings_path() -> Path:
    return app_data_dir(APP_NAME) / "config.json"


def data_dir() -> Path:
    return app_data_dir(APP_NAME)


def load_settings() -> AppSettings:
    return load_model(settings_path(), AppSettings)


def save_settings(settings: AppSettings) -> None:
    save_model(settings_path(), settings)
