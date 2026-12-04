import { useEffect, useState } from "react";
import { api, type ComfyStatus } from "./api";

/** Is the H3 ComfyUI ready? Checked every 15 s. */
export function useComfy(): [ComfyStatus | null, () => void] {
  const [status, setStatus] = useState<ComfyStatus | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    const load = () =>
      api
        .comfyui()
        .then((s) => live && setStatus(s))
        .catch(() => live && setStatus(null));
    load();
    const timer = window.setInterval(load, 15000);
    return () => {
      live = false;
      window.clearInterval(timer);
    };
  }, [tick]);
  return [status, () => setTick((t) => t + 1)];
}

/** The badge's words: which ComfyUI, and what's missing. */
export function badgeLabel(status: ComfyStatus): string {
  if (status.via === "video_tool") {
    if (status.ready) return "Video tool ready";
    if (!status.url) return "Video tool: no address";
    return status.reachable ? "Video tool: not ready" : "Video tool not answering";
  }
  if (status.ready) return "ComfyUI ready";
  if (status.reachable) return "ComfyUI: no H3 nodes";
  return status.network && !status.url ? "ComfyUI: none found" : "ComfyUI not running";
}

export function ComfyBadge({ status }: { status: ComfyStatus | null }) {
  if (!status) return <span className="badge">ComfyUI: checking…</span>;
  return (
    <a
      href="#/settings"
      className={`badge ${status.ready ? "ok" : "error"}`}
      title={status.message || status.url}
    >
      {badgeLabel(status)}
    </a>
  );
}
