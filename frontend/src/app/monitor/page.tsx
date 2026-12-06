"use client";

import { FormEvent, useState, useEffect } from "react";
import "./monitor.css";
import { Cite, Empty, Loading, NeedsWorkspace, StatusBadge, useToken } from "@/components/echo";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const labels: Record<string, string> = {
  decision_at_risk: "Decision At Risk",
  re_debate: "Decision reopened",
  stale_document: "Document cites a superseded record",
  overdue_commitment: "Overdue commitment",
};
type Review = "open" | "acknowledged" | "dismissed";
type Citation = { span_id: string; title?: string; quote: string; file: string; locator: string; date?: string | null; speaker?: string | null };
type Alert = {
  id: string;
  kind: string;
  target_node_id: string;
  review: Review;
  path: { id: string; title: string; kind: string; version: number }[];
  citations: Citation[];
  owners: string[];
  due: string | null;
  verdict: string | null;
  premise_status?: "challenged" | "unconfirmed";
};
type Monitor = {
  can_review: boolean;
  alerts: Alert[];
  checks: { id: string; title: string; verdict: string; confidence: number; citation: Citation }[];
  decisions: { id: string; title: string; owners: string[]; version: number; at_risk: boolean }[];
};

async function request<T>(path: string, token: string, body?: object): Promise<T> {
  const response = await fetch(`${api}/monitor${path}`, {
    method: body ? "PATCH" : "GET",
    headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
  });
  if (response.status === 401) throw new Error("The workspace review token was not accepted.");
  if (!response.ok) throw new Error("The review could not be loaded or updated.");
  return response.json();
}

function Source({ cite }: { cite: Citation }) {
  return <Cite cite={cite} />;
}

export default function MonitorPage() {
  const [token, setToken] = useToken();
  const [data, setData] = useState<Monitor | null>(null);
  const [busy, setBusy] = useState(false);
  const [showDismissed, setShowDismissed] = useState(false);
  const [error, setError] = useState("");

  async function load(event?: FormEvent) {
    event?.preventDefault();
    setBusy(true);
    setError("");
    try {
      setData(await request<Monitor>("", token));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to load the monitor.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (token && !data && !busy) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  async function review(id: string, state: Review) {
    setBusy(true);
    setError("");
    try {
      await request(`/alerts/${encodeURIComponent(id)}`, token, { review: state });
      setData(await request<Monitor>("", token));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to update the alert.");
    } finally {
      setBusy(false);
    }
  }

  function close() {
    setData(null);
    setToken("");
    setShowDismissed(false);
    setError("");
  }

  const alerts = data?.alerts.filter((alert) => showDismissed || alert.review !== "dismissed") ?? [];
  return (
    <main className="shell monitor">
      <header className="header">
        <a className="brand" href="/">Echo</a>
        {data && <button disabled={busy} onClick={close}>Close workspace</button>}
      </header>
      <h1>Premise Monitor</h1>
      {error && <p className="monitor-error" role="alert">{error}</p>}
      <p className="intro">Echo re-checks every decision's assumptions as new evidence arrives, and raises an alert the
        day one is challenged or broken, a commitment goes overdue, or a document still describes a changed decision.</p>
      {!data ? (token ? <div className="monitor-card"><Loading label="Loading alerts…" lines={4} /></div> :
        <NeedsWorkspace />
      ) : <>
        <section aria-labelledby="signals-label">
          <div className="monitor-controls">
            <h2 id="signals-label">Alerts</h2>
            <label><input type="checkbox" checked={showDismissed}
                          onChange={(event) => setShowDismissed(event.target.checked)} /> Show dismissed</label>
            <button disabled={busy} onClick={() => load()}>Refresh</button>
          </div>
          {alerts.length === 0 && <Empty icon="monitor">No alerts. Every monitored assumption still holds.</Empty>}
          {alerts.map((alert) => (
            <article className="monitor-card" key={alert.id}>
              <div className="row-between"><h3>{labels[alert.kind] ?? alert.kind.replaceAll("_", " ")}</h3>
                <StatusBadge status={alert.kind === "decision_at_risk" ? "At Risk" : "Watch"} /></div>
              <p className="monitor-path">{alert.path.map((node) => node.title).join(" → ")}</p>
              {alert.kind === "decision_at_risk" && <p><a className="monitor-link" href={`/decisions?id=${encodeURIComponent(alert.target_node_id)}`}>Open the decision: why it was made and what broke →</a></p>}
              {alert.kind === "stale_document" && <p>Earlier version {alert.path[0].version} → current version {alert.path.at(-1)?.version}</p>}
              {alert.kind === "re_debate" && <p>{alert.premise_status === "challenged"
                ? "A visible risk alert challenges one of this decision’s premises."
                : "This decision was reopened. Its premise status is unconfirmed."}</p>}
              {alert.owners.length > 0 && <p>Decision makers: {alert.owners.join(", ")}</p>}
              {alert.due && <p>Due {alert.due}. No completion was found in the monitored evidence.</p>}
              {alert.verdict && <p>Evidence verdict: {alert.verdict.toLowerCase().replaceAll("_", " ")}</p>}
              <details>
                <summary>Sources ({alert.citations.length})</summary>
                {alert.citations.map((cite) => <Source key={`${cite.span_id}-${cite.quote}`} cite={cite} />)}
              </details>
              <div className="monitor-controls">
                <StatusBadge status={alert.review === "acknowledged" ? "Acknowledged" : alert.review === "dismissed" ? "Dismissed" : "Open"} />
                {data.can_review && alert.review === "open" &&
                  <button disabled={busy} onClick={() => review(alert.id, "acknowledged")}>Acknowledge</button>}
                {data.can_review && alert.review !== "dismissed" &&
                  <button disabled={busy} onClick={() => review(alert.id, "dismissed")}>Dismiss</button>}
                {data.can_review && alert.review !== "open" &&
                  <button disabled={busy} onClick={() => review(alert.id, "open")}>Reopen</button>}
              </div>
            </article>
          ))}
        </section>
        <section aria-labelledby="decisions-label">
          <h2 id="decisions-label">Decisions</h2>
          {data.decisions.length === 0 && <Empty icon="decisions">No decisions extracted yet.</Empty>}
          <ul className="monitor-list">{data.decisions.map((decision) => (
            <li key={decision.id}>
              <a href={`/decisions?id=${encodeURIComponent(decision.id)}`}>{decision.title}</a>
              <StatusBadge status={decision.at_risk ? "At Risk" : "Holding"} />
            </li>
          ))}</ul>
        </section>
        {data.checks.length > 0 && <section aria-labelledby="checks-label">
          <h2 id="checks-label">Evidence checks</h2>
          {data.checks.map((check) => <details className="monitor-card" key={check.id}>
            <summary>{check.title} · {check.verdict.toLowerCase().replaceAll("_", " ")} · {Math.round(check.confidence * 100)}%</summary>
            <Source cite={check.citation} />
          </details>)}
        </section>}
      </>}
    </main>
  );
}
