"use client";

import { useCallback, useEffect, useState } from "react";
import { Icon } from "@/components/icons";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Status = {
  configured: boolean; repo: string | null; url?: string; private?: boolean | null; connection: string;
  following?: boolean; last_sync_at?: string | null; issues_imported?: number; pending?: number; can_sync?: boolean;
};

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
  useEffect(() => { void load(); }, [load]);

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
    </>}
    {note && <p role="status">{note}</p>}
  </section>;
}
