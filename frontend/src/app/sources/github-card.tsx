"use client";

import { useCallback, useEffect, useState } from "react";
import { Icon } from "@/components/icons";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Activity = {
  at: string; number?: number; key: string; title: string; change: string; via: "webhook" | "sync";
  status: "queued" | "paused" | "checked" | "stored" | "removed"; paused_reason?: string | null;
  checks_added?: number; active_alerts?: number;
};

type Status = {
  configured: boolean; repo: string | null; url?: string; private?: boolean | null; connection: string;
  following?: boolean; last_sync_at?: string | null; issues_imported?: number; pending?: number; can_sync?: boolean;
  activity?: Activity[];
};

function ago(iso: string, now: number) {
  const seconds = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (seconds < 60) return `${seconds}s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

function statusLabel(item: Activity) {
  switch (item.status) {
    case "queued": return "Extracting and checking decisions…";
    case "paused": return `Paused: ${item.paused_reason ?? "model unavailable"}`;
    case "checked": {
      const checks = item.checks_added ?? 0;
      return `Checked against decisions${checks ? ` · ${checks} new check${checks === 1 ? "" : "s"}` : ""}`;
    }
    case "removed": return "Removed from Echo";
    default: return "Stored (no text change)";
  }
}

export function GitHubCard({ token }: { token: string }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const response = await fetch(`${api}/github/status`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
      if (response.ok) setStatus(await response.json());
    } catch {
      setNote("Echo's API is not reachable.");
    }
  }, [token]);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    void load();
    // Poll so GitHub webhook activity appears within seconds while the page is open.
    const timer = window.setInterval(() => { setNow(Date.now()); if (!document.hidden) void load(); }, 5000);
    return () => window.clearInterval(timer);
  }, [load]);

  async function syncNow() {
    setBusy(true);
    setNote("");
    try {
      const response = await fetch(`${api}/github/sync`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
      const body = await response.json().catch(() => ({}));
      setNote(response.ok ? "Sync started. Changed issues are re-extracted and checked against decisions."
        : body.detail ?? "Sync could not start.");
      window.setTimeout(() => void load(), 5000);
    } finally {
      setBusy(false);
    }
  }

  if (!status) return null;
  const connected = status.connection === "connected";
  return <section className="source-panel github-card" aria-labelledby="github-heading">
    <h2 id="github-heading"><Icon name="github" size={18} /> GitHub issues</h2>
    {!status.configured ? <p>Not configured. Set <code>GITHUB_REPO</code> and <code>GITHUB_TOKEN</code> in <code>.env</code>.</p> : <>
      <div className="github-stats">
        <div><small>Repository</small><strong>{status.repo}{status.private ? " (private)" : ""}</strong></div>
        <div><small>Status</small><strong className={connected ? undefined : "risk-text"}>{connected ? "Connected" : status.connection}</strong></div>
        <div><small>Last sync</small><strong>{status.last_sync_at ? new Date(status.last_sync_at).toLocaleString() : "Never"}</strong></div>
        <div><small>Issues</small><strong>{status.issues_imported ?? 0}</strong></div>
        {!!status.pending && <div><small>Queued for extraction</small><strong>{status.pending}</strong></div>}
      </div>
      <div className="github-actions">
        {status.can_sync && <button className="primary" disabled={busy} onClick={() => void syncNow()}>{busy ? "Starting…" : "Sync now"}</button>}
        {status.url && <a href={status.url} target="_blank" rel="noreferrer">Open repo <Icon name="external" size={12} /></a>}
      </div>
      <div className="github-activity">
        <h3>Recent activity <small>live from GitHub</small></h3>
        {!status.activity?.length ? <p className="github-activity-empty">No changes yet. Edit or comment on an issue in {status.repo} and it appears here within seconds.</p> :
          <ul aria-live="polite">
            {status.activity.map((item, index) => <li key={`${item.at}-${index}`}>
              <div className="github-activity-head">
                <strong>{item.key}</strong>
                <span>{item.change}</span>
                <span className={`github-activity-status ${item.status}`}>{statusLabel(item)}</span>
                <time dateTime={item.at}>{ago(item.at, now)}</time>
              </div>
              <div className="github-activity-title">
                {item.number && status.url ? <a href={`${status.url}/issues/${item.number}`} target="_blank" rel="noreferrer">#{item.number} {item.title}</a> : item.title}
                {item.via === "sync" && <small> · via sync</small>}
              </div>
            </li>)}
          </ul>}
      </div>
    </>}
    {note && <p role="status">{note}</p>}
  </section>;
}
