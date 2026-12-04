# Takes can also render through the Comfy API Tool's video service

_2026-11-18. Adds a third way to reach ComfyUI next to [ADR-0006](0006-takes-talks-to-comfyui-directly.md), which still holds for the other two._

The user's H3 ComfyUI on another computer listens only on that computer (`127.0.0.1:8188`). What that computer opens to the network is the Comfy API Tool's video service (port 8766), which only serves devices its owner has approved. So Takes' Settings has three choices for which ComfyUI renders: **This computer** and **On the network** talk to ComfyUI directly, as in ADR-0006; **Through the video tool** sends each run to the video tool, which renders it on its own ComfyUI.

Through the video tool, Takes pairs once: it asks the tool to pair (`POST /api/v1/access/pair` with a name like "Takes on <computer>"), shows the name and code, and the tool's owner approves it under Device access. The tool then knows Takes by its `comfytool_device` cookie, kept in Takes' settings file and never sent to the web UI. A new address forgets the pairing, so the cookie only goes to the tool that issued it. For each run Takes loads the tool's workflow for the H3 stage (found by its recipe file name, which matches Takes' stage ids), sets the stage's inputs (Takes' values and the pack's defaults for the rest; locked inputs are left to the tool), uploads references, submits, polls the run and downloads its files from the tool's gallery. Progress is the run's percentage. The generator calls one `run_stage(pack, stage, values)` on either connection, so everything else (voice reference, extend, upscale, one take at a time, resuming after a restart) is shared.

Costs and limits:

- The tool fills recipes in from its own copy of the pack, so a stage Takes builds itself can't run there: no-picture takes need ComfyUI directly, and Takes says so.
- The tool's active workflow and settings are shared and the last change wins. Takes loads, sets and submits in one go, and the run keeps a snapshot of its settings once submitted, but someone editing the tool at that same moment could still change a Takes run. Takes also leaves its last workflow and settings loaded in the tool.
- Render progress is the percentage only, not the node and sampler step that ComfyUI's websocket gives.
- The tool's address comes from the router and can change; a new address means pairing again.
- The tool's web API is not documented for other clients. Takes follows what its own web page calls (2026-11-18), so a change in the tool may need a change here.
