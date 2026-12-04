import { useEffect, useRef, useState } from "react";
import { api, type ComfyMode, type ComfyStatus, type Pairing, type SettingsOut } from "../api";
import { ComfyBadge, useComfy } from "../ComfyBadge";

/** The video tool's usual port; an address on it is the tool, not ComfyUI. */
const TOOL_PORT = /:8766\/?$/;

const MODES: { mode: ComfyMode; label: string }[] = [
  { mode: "local", label: "This computer" },
  { mode: "network", label: "On the network" },
  { mode: "video_tool", label: "Through the video tool" },
];

export function Settings({ settings, onSaved }: { settings: SettingsOut; onSaved: (s: SettingsOut) => void }) {
  const [folder, setFolder] = useState(settings.projects_dir ?? "");
  const [mode, setMode] = useState<ComfyMode>(settings.comfyui_mode);
  const [url, setUrl] = useState(settings.comfyui_url ?? "");
  // An address typed in the other box is a good guess for the tool's, until one is saved here.
  const [toolUrl, setToolUrl] = useState(
    settings.video_tool_url ??
      (settings.comfyui_mode === "video_tool" || TOOL_PORT.test(settings.comfyui_url ?? "")
        ? (settings.comfyui_url ?? "")
        : ""),
  );
  const [found, setFound] = useState<ComfyStatus[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [pairing, setPairing] = useState<Pairing | null>(null);
  const [pairingBusy, setPairingBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [comfy, recheck] = useComfy();
  const recheckLater = useRef(recheck);
  recheckLater.current = recheck;

  async function store(address: string) {
    setError(null);
    setSaved(false);
    try {
      const out = await api.saveSettings({
        projects_dir: folder,
        comfyui_mode: mode,
        comfyui_url: address,
        video_tool_url: toolUrl,
      });
      onSaved(out);
      setUrl(out.comfyui_url ?? "");
      setToolUrl(out.video_tool_url ?? "");
      if (!out.video_tool_paired) setPairing(null);
      setSaved(true);
      recheck();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  function choose(next: ComfyMode) {
    setMode(next);
    if (next === "video_tool" && !toolUrl.trim() && url.trim()) setToolUrl(url.trim());
  }

  function save(e: React.FormEvent) {
    e.preventDefault();
    store(url);
  }

  async function search() {
    setSearching(true);
    setError(null);
    try {
      setFound(await api.searchComfyui());
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSearching(false);
    }
  }

  // The pairing as the video tool sees it, when Settings opens on a paired Takes.
  useEffect(() => {
    if (!settings.video_tool_paired) return;
    api.videoToolAccess().then(setPairing, () => undefined);
  }, [settings.video_tool_paired]);

  // While the owner hasn't approved yet, ask again every 3 s.
  useEffect(() => {
    if (pairing?.status !== "pending") return;
    const timer = window.setInterval(async () => {
      try {
        const now = await api.videoToolAccess();
        setPairing((p) => ({ ...now, code: now.code ?? p?.code }));
        if (now.status !== "pending") recheckLater.current();
      } catch {
        // the tool may be restarting; keep asking
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [pairing?.status]);

  async function pair() {
    setPairingBusy(true);
    setError(null);
    try {
      setPairing(await api.pairVideoTool(toolUrl));
      setMode("video_tool");
      onSaved(await api.settings());
      recheck();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setPairingBusy(false);
    }
  }

  async function forget() {
    setError(null);
    try {
      onSaved(await api.forgetVideoTool());
      setPairing(null);
      recheck();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  const toolChanged = toolUrl.trim().replace(/\/+$/, "") !== (settings.video_tool_url ?? "");
  const paired = settings.video_tool_paired && !toolChanged;

  return (
    <div className="page narrow">
      <header className="topbar">
        <h1>Settings</h1>
        <a className="button" href="#/">
          Back to projects
        </a>
      </header>
      <form className="card setup" onSubmit={save}>
        <label>
          Projects folder
          <input value={folder} onChange={(e) => setFolder(e.target.value)} />
        </label>
        <div className="field">
          Which ComfyUI
          <div className="toggle" role="radiogroup" aria-label="Which ComfyUI">
            {MODES.map((m) => (
              <button
                key={m.mode}
                type="button"
                role="radio"
                aria-checked={mode === m.mode}
                className={mode === m.mode ? "on" : ""}
                onClick={() => choose(m.mode)}
              >
                {m.label}
              </button>
            ))}
          </div>
          <span className="hint">
            {mode === "local" &&
              `Takes uses the ComfyUI running on this computer, at ${settings.default_comfyui_url}. ComfyUI must already be running.`}
            {mode === "network" &&
              "Takes looks for a ComfyUI with the H3 nodes on your local network and remembers the one it finds. ComfyUI must already be running."}
            {mode === "video_tool" &&
              "Takes sends each take to the Comfy API Tool's video service on another computer, which renders it on that computer's ComfyUI. Use this when that ComfyUI only listens to its own computer. No-picture takes need ComfyUI directly."}
          </span>
        </div>

        {mode === "network" && (
          <>
            <label>
              ComfyUI address on the network
              <input value={url} placeholder="Found automatically" onChange={(e) => setUrl(e.target.value)} />
              <span className="hint">
                Leave empty to have Takes find one, or type an address such as http://192.168.1.50:8188. On that
                computer, start ComfyUI with --listen 0.0.0.0 (or set ComfyUI Desktop to listen on 0.0.0.0) and let
                its port through the firewall.
              </span>
              {TOOL_PORT.test(url.trim()) && (
                <span className="error">
                  Port 8766 is the video tool, not ComfyUI. Choose “Through the video tool” to pair with it.
                </span>
              )}
            </label>
            <div className="field">
              <div className="buttons">
                <button type="button" onClick={search} disabled={searching}>
                  {searching ? "Searching…" : "Search the network"}
                </button>
                {found && !searching && (
                  <span className="muted">
                    {found.length === 0 ? "No ComfyUI answered on this network." : `Found ${found.length}.`}
                  </span>
                )}
              </div>
              {found && found.length > 0 && (
                <ul className="found-list">
                  {found.map((f) => (
                    <li key={f.url}>
                      <span className={`badge ${f.ready ? "ok" : "error"}`}>{f.ready ? "H3 ready" : "no H3 nodes"}</span>
                      <code>{f.url}</code>
                      {f.gpus.length > 0 && <span className="muted">{f.gpus.join(", ")}</span>}
                      {f.url === url ? (
                        <span className="muted">in use</span>
                      ) : (
                        <button type="button" onClick={() => store(f.url)} disabled={!f.ready} title={f.ready ? "" : f.message}>
                          Use this one
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </>
        )}

        {mode === "video_tool" && (
          <>
            <label>
              Video tool address
              <input value={toolUrl} placeholder="http://192.168.1.50:8766" onChange={(e) => setToolUrl(e.target.value)} />
              <span className="hint">
                The address the video tool shows for network access. A new address needs pairing again.
              </span>
            </label>
            <div className="field">
              {paired && pairing?.status === "approved" ? (
                <div className="buttons">
                  <span className="badge ok">Approved</span>
                  <span>as “{pairing.name ?? settings.video_tool_device_name}”</span>
                  <button type="button" onClick={forget}>
                    Forget pairing
                  </button>
                </div>
              ) : paired && pairing?.status === "pending" ? (
                <div className="pairing">
                  <div className="buttons">
                    <span className="badge">Waiting for approval</span>
                    <button type="button" onClick={forget}>
                      Cancel
                    </button>
                  </div>
                  <p>
                    On the computer running the video tool, open <strong>Device access</strong> and approve{" "}
                    <strong>“{pairing.name}”</strong>
                    {pairing.code && (
                      <>
                        {" "}
                        with code <code className="pair-code">{pairing.code}</code>
                      </>
                    )}
                    . Takes checks every few seconds.
                  </p>
                </div>
              ) : (
                <div className="buttons">
                  <button type="button" onClick={pair} disabled={pairingBusy || !toolUrl.trim()}>
                    {pairingBusy ? "Pairing…" : paired ? "Pair again" : "Pair with the video tool"}
                  </button>
                  <span className="hint">
                    {!toolUrl.trim()
                      ? "Type the video tool's address first."
                      : paired && pairing
                        ? `The video tool says this computer is ${pairing.status}.`
                        : "Its owner approves Takes once, under Device access in the video tool."}
                  </span>
                </div>
              )}
            </div>
          </>
        )}

        {error && <p className="error">{error}</p>}
        <div className="buttons">
          <button className="primary">Save</button>
          {saved && <span className="muted">Saved.</span>}
        </div>
      </form>

      <h2>ComfyUI</h2>
      <div className="card">
        <div className="buttons">
          <ComfyBadge status={comfy} />
          <button type="button" onClick={recheck}>
            Check again
          </button>
        </div>
        {comfy && (
          <dl className="facts">
            <dt>Address</dt>
            <dd>{comfy.url || "none found yet"}</dd>
            <dt>Using</dt>
            <dd>
              {comfy.via === "video_tool"
                ? "the video tool's ComfyUI, through the tool"
                : comfy.network
                  ? "a ComfyUI on the network"
                  : "the ComfyUI on this computer"}
            </dd>
            {comfy.version && (
              <>
                <dt>Version</dt>
                <dd>{comfy.version}</dd>
              </>
            )}
            {comfy.gpus.length > 0 && (
              <>
                <dt>GPU</dt>
                <dd>{comfy.gpus.join(", ")}</dd>
              </>
            )}
            {comfy.message && (
              <>
                <dt>Status</dt>
                <dd>{comfy.message}</dd>
              </>
            )}
          </dl>
        )}
      </div>
    </div>
  );
}
