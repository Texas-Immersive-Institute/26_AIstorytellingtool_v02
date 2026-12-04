import asyncio
import json

import httpx
import pytest
from pydantic import ValidationError
from takes_app.comfyui import (
    ComfyUI,
    Progress,
    check,
    lan_hosts,
    outputs_of,
    port_open,
    read_progress,
    run_error,
    search_network,
)
from takes_app.pack import Pack, PackError
from takes_app.settings import AppSettings
from takes_app.stages import (
    ASPECT_RATIOS,
    GenerateRequest,
    estimate_spoken_s,
    fit_duration,
    stage_for,
)

PIC = {"kind": "picture", "name": "a.png", "subfolder": "minimax_h3"}


@pytest.fixture(scope="module")
def pack():
    return Pack()


def test_toggles_pick_the_stage(pack):
    assert stage_for("first", "native", False) == "video_1take_native_first"
    assert stage_for("last", "clip", False) == "video_1take_audio_last"
    assert stage_for("firstlast", "native", True) == "video_upscale_native_firstlast"
    # every toggle combination exists in the pack
    assert stage_for("none", "native", False) == "video_1take_native_none"
    for frames in ("none", "first", "last", "firstlast"):
        for audio in ("native", "clip"):
            for upscale in (False, True):
                pack.stage(stage_for(frames, audio, upscale))


def test_request_checks_inputs_against_toggles():
    GenerateRequest(prompt="p", pictures=["a"])
    GenerateRequest(prompt="p", frames="firstlast", pictures=["a", "b"])
    assert GenerateRequest(prompt="p", frames="none").stage == "video_1take_native_none"
    ext = GenerateRequest(prompt="p", frames="none", continues="take_1")
    assert ext.stage == "video_extend_native" and ext.media_ids() == []
    assert ext.model_copy(update={"upscale": True}).stage == "video_extend_upscale_native"
    with pytest.raises(ValidationError, match="takes no pictures"):
        GenerateRequest(prompt="p", continues="take_1", pictures=["a"])
    with pytest.raises(ValidationError, match="native audio only"):
        GenerateRequest(prompt="p", continues="t", audio="clip", audio_clip="c", upscale=True)
    with pytest.raises(ValidationError, match="uses no pictures"):
        GenerateRequest(prompt="p", frames="none", pictures=["a"])
    with pytest.raises(ValidationError, match="first and a last frame"):
        GenerateRequest(prompt="p", frames="firstlast", pictures=["a"])
    with pytest.raises(ValidationError, match="audio clip"):
        GenerateRequest(prompt="p", audio="clip", pictures=["a"])
    with pytest.raises(ValidationError, match="video size"):
        GenerateRequest(prompt="p", pictures=["a"], aspect_ratio="5:4")
    with pytest.raises(ValidationError, match="voice reference"):
        GenerateRequest(prompt="p", audio="voice", pictures=["a"])
    voiced = GenerateRequest(
        prompt="p", audio="voice", pictures=["a"], voice={"clip": "v", "line": "Hi."}
    )
    assert voiced.stage == "video_1take_audio_first" and voiced.media_ids() == ["a", "v"]
    with pytest.raises(ValidationError, match="only used with 'voice reference'"):
        GenerateRequest(prompt="p", pictures=["a"], voice={"clip": "v", "line": "Hi."})


def test_lengths_snap_up_to_h3_lengths():
    assert fit_duration(2.0) == 5.17
    assert fit_duration(6.2) == 6.58
    assert fit_duration(8.0) == 8.0
    assert fit_duration(40) == 15.0
    assert estimate_spoken_s("The lamp is out.") == 2.08


def test_voice_stage_inputs_exist(pack):
    stage = pack.stage("voice_takes")
    for name in (
        "voice_ref_file",
        "line",
        "tone",
        "length_s",
        "seed",
        "voice_ref_start_s",
        "voice_ref_duration_s",
    ):
        stage.param(name)
    assert stage.param("voice_ref_file").upload_subfolder == "minimax_h3"


def test_pack_sizes_match_takes_options(pack):
    sizes = pack.stage("video_1take_native_first").param("aspect_ratio").enum_options
    assert tuple(sizes) == ASPECT_RATIOS


def test_filling_a_recipe_sets_bound_inputs_only(pack):
    stage = pack.stage("video_1take_native_first")
    wf = pack.fill(
        stage.id,
        {"prompt": "A keeper.", "references": [PIC], "duration_s": 5.17, "seed": 7},
        run_id="job1",
    )
    get = lambda name: wf[stage.param(name).node_id]["inputs"][stage.param(name).input_name]  # noqa: E731
    assert get("prompt") == "A keeper."
    assert get("duration_s") == 5.17
    assert get("seed") == 7
    assert get("output_final") == "h3/job1/final"  # {run_id} names this run's output folder
    assert get("take") == "a"  # value_map: take 1 renders on the seed itself
    state = json.loads(get("references"))
    assert state == [
        {
            "kind": "picture",
            "file": "minimax_h3/a.png [input]",
            "name": "a.png",
            "uid": "ref0",
            "has_audio": False,
            "audio_mode": "off",
        }
    ]
    # each fill starts from a fresh copy of the recipe
    again = pack.fill(stage.id, {"prompt": "x", "references": [PIC]}, run_id="j2")
    assert again[stage.param("prompt").node_id]["inputs"]["prompt"] == "x"
    assert get("prompt") == "A keeper."


def test_no_picture_stages_drop_the_frame_guide(pack):
    audio = {"kind": "audio", "name": "a.mp3"}
    for sid in [s for s in pack.stages if s.endswith("_none")]:
        sound = [] if "native" in sid else [audio]
        wf = pack.fill(sid, {"prompt": "p", "references": sound}, run_id="j")
        first_id = sid.removesuffix("_none") + "_first"
        first = pack.fill(first_id, {"prompt": "p", "references": [PIC, *sound]}, run_id="j")
        assert not any(n["class_type"] == "MiniMaxH3AddGuide" for n in wf.values())
        # the guide and the picture resize that only fed it are gone; nothing else changed
        assert sorted(set(first) - set(wf)) == ["272", "274", "276"], sid
        assert first["272"]["inputs"]["positive"] == ["459", 0]
        assert wf["125:14"]["inputs"]["conditioning"] == ["459", 0], sid
        assert all(_links_resolve(wf)), sid
    assert {s for s in pack.stages if s.endswith("_none")} >= {
        "video_1take_native_none",
        "video_1take_audio_none",
        "video_upscale_native_none",
        "video_upscale_audio_none",
    }
    with pytest.raises(PackError, match="Reference media"):  # the audio is still needed
        pack.fill("video_1take_audio_none", {"prompt": "p", "references": []}, run_id="j")


def _links_resolve(wf):
    for node in wf.values():
        for v in node["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
                yield str(v[0]) in wf


def test_pack_refuses_bad_values(pack):
    with pytest.raises(PackError, match="Prompt"):
        pack.fill("video_1take_native_first", {"references": [PIC]}, run_id="j")
    with pytest.raises(PackError, match="needs 1 audio"):
        pack.fill("video_1take_audio_first", {"prompt": "p", "references": [PIC]}, run_id="j")
    with pytest.raises(PackError, match="fixed by the workflow pack"):
        pack.fill(
            "video_1take_native_first",
            {"prompt": "p", "references": [PIC], "steps": 30},
            run_id="j",
        )
    with pytest.raises(PackError, match="no stage"):
        pack.stage("video_9takes")


def test_history_parsing():
    ok = {
        "status": {"status_str": "success"},
        "outputs": {
            "1": {"gifs": [{"filename": "final.mp4", "subfolder": "h3/x", "type": "output"}]},
            "2": {"images": [{"filename": "t.png", "subfolder": "", "type": "temp"}]},
        },
    }
    assert [f["filename"] for f in outputs_of(ok)] == ["final.mp4"]
    assert run_error(ok) is None
    bad = {
        "status": {
            "status_str": "error",
            "messages": [
                ["execution_error", {"node_type": "VAEDecode", "exception_message": "OOM "}]
            ],
        }
    }
    assert run_error(bad) == "VAEDecode failed: OOM"


async def test_ready_when_the_h3_comfyui_answers(fake_comfy):
    status = await check(None, transport=fake_comfy.transport)
    assert status.ready and status.reachable and status.h3_nodes and not status.manual
    assert status.url == "http://127.0.0.1:8188"
    assert status.version == "0.3.99" and status.gpus == ["cuda:0 RTX"]


async def test_says_to_start_comfyui_when_nothing_answers(fake_comfy):
    fake_comfy.running = False
    status = await check(None, transport=fake_comfy.transport)
    assert not status.reachable and not status.ready
    assert "isn't running" in status.message


async def test_tells_another_comfyui_apart(fake_comfy):
    fake_comfy.h3_nodes = False
    status = await check(None, transport=fake_comfy.transport)
    assert status.reachable and not status.ready
    assert "H3 nodes" in status.message


async def test_manual_address(fake_comfy):
    status = await check("http://10.0.0.5:8190/", transport=fake_comfy.transport)
    assert status.manual and status.url == "http://10.0.0.5:8190" and status.ready


def test_progress_messages_are_read_for_our_runs_only():
    runs = {"p1": {"7": "SamplerCustomAdvanced", "9": "VAEDecode"}}
    read = lambda kind, **data: read_progress({"type": kind, "data": data}, runs)  # noqa: E731
    assert read("executing", node="9", prompt_id="p1") == Progress("p1", "VAEDecode")
    assert read("progress", node="7", value=4, max=6, prompt_id="p1") == Progress(
        "p1", "SamplerCustomAdvanced", 4, 6
    )
    state = {"7": {"state": "running", "value": 2, "max": 6, "node_id": "7"}}
    assert read("progress_state", prompt_id="p1", nodes=state) == Progress(
        "p1", "SamplerCustomAdvanced", 2, 6
    )
    assert read("progress", node="7", value=1, max=6, prompt_id="someone-else") is None
    assert read("executing", node=None, prompt_id="p1") is None  # the run finished
    assert read_progress({"type": "status", "data": {"status": {}}}, runs) is None


async def test_progress_comes_from_comfyuis_websocket():
    import asyncio

    from websockets.asyncio.server import serve

    paths = []

    async def comfy_ws(ws):
        paths.append(ws.request.path)
        await ws.send(b"\x00\x01preview image")
        await ws.send(
            json.dumps(
                {"type": "progress", "data": {"prompt_id": "p1", "node": "7", "value": 3, "max": 6}}
            )
        )
        await ws.send(
            json.dumps(
                {"type": "progress", "data": {"prompt_id": "p9", "node": "7", "value": 1, "max": 6}}
            )
        )
        await asyncio.sleep(1)

    async with serve(comfy_ws, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with ComfyUI(f"http://127.0.0.1:{port}") as comfy:
            comfy.runs["p1"] = {"7": "SamplerCustomAdvanced"}
            seen, connected = [], asyncio.Event()
            task = asyncio.create_task(comfy.watch(seen.append, connected))
            await asyncio.wait_for(connected.wait(), 5)
            for _ in range(50):
                if seen:
                    break
                await asyncio.sleep(0.02)
            task.cancel()
    assert paths == [f"/ws?clientId={comfy.client_id}"]
    assert seen == [Progress("p1", "SamplerCustomAdvanced", 3, 6)]


async def test_no_websocket_means_no_progress_not_a_failure():
    import asyncio

    async with ComfyUI("http://127.0.0.1:9") as comfy:  # nothing listens on port 9
        connected = asyncio.Event()
        await asyncio.wait_for(comfy.watch(lambda p: None, connected), 10)
        assert connected.is_set()


# -- ComfyUI on the local network --------------------------------------------------------------


def test_network_search_covers_this_computers_local_networks():
    hosts = lan_hosts(["192.168.1.37", "127.0.0.1", "8.8.8.8", "169.254.3.4", "192.168.1.9"])
    assert hosts[0] == "192.168.1.1" and hosts[-1] == "192.168.1.254"
    assert len(hosts) == 254  # one /24, searched once; no loopback, public or link-local
    assert "192.168.1.37" in hosts  # this computer too: its ComfyUI may listen on the network
    assert len(lan_hosts(["10.0.5.2", "192.168.1.37"])) == 508


async def test_port_open_knocks_on_a_real_port():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    assert await port_open("127.0.0.1", port)
    server.close()
    await server.wait_closed()
    assert not await port_open("127.0.0.1", port)


def lan(machines):
    """A stand-in network: {host: "h3" | "comfy" | "web"} answering ComfyUI's HTTP API."""

    def handle(request):
        kind = machines.get(request.url.host)
        if kind is None:
            raise httpx.ConnectError("refused", request=request)
        if kind == "web":
            return httpx.Response(404, text="not here")
        if request.url.path == "/system_stats":
            return httpx.Response(200, json={"system": {}, "devices": [{"name": "cuda:0"}]})
        node = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={node: {}} if kind == "h3" else {})

    return httpx.MockTransport(handle)


async def test_network_search_finds_comfyuis_ready_ones_first():
    open_ports = {("10.0.0.4", 8188), ("10.0.0.5", 8000), ("10.0.0.6", 8188)}

    async def is_open(host, port):
        return (host, port) in open_ports

    transport = lan({"10.0.0.4": "web", "10.0.0.5": "comfy", "10.0.0.6": "h3"})
    found = await search_network(
        hosts=["10.0.0.4", "10.0.0.5", "10.0.0.6", "10.0.0.7"], transport=transport, is_open=is_open
    )
    assert [(s.url, s.ready) for s in found] == [
        ("http://10.0.0.6:8188", True),  # the H3 ComfyUI
        ("http://10.0.0.5:8000", False),  # a ComfyUI (Desktop's port) without the H3 nodes
    ]  # the plain web server on 10.0.0.4 isn't ComfyUI
    assert all(s.network and not s.manual for s in found)


def test_older_settings_keep_the_comfyui_they_used():
    assert AppSettings().comfyui_mode == "local"
    # an address alone (before the toggle) meant "use that one"
    by_address = AppSettings.model_validate({"comfyui_url": "http://10.0.0.6:8188"})
    assert by_address.comfyui_mode == "network"
    # the on/off network toggle that came before the mode
    old = {"comfyui_url": "http://10.0.0.6:8188", "comfyui_network": False}
    assert AppSettings.model_validate(old).comfyui_mode == "local"
    assert AppSettings.model_validate({"comfyui_network": True}).comfyui_mode == "network"
    assert AppSettings.model_validate({"comfyui_mode": "video_tool"}).comfyui_mode == "video_tool"
