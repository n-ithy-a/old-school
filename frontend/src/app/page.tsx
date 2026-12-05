"use client";

import { useEffect, useState } from "react";
import { Citation, Empty, Loading, TokenForm, getJson, useToken } from "@/components/echo";

type Dashboard = {
  counts: Record<"artifacts" | "records" | "decisions" | "decisions_at_risk" | "open_alerts" | "overdue_commitments", number>;
  at_risk: { id: string; title: string; risk_since: string | null; decided_by: string[]; broken: string[] }[];
  analogies: { id: string; title: string; problem?: string; past_fix: string; score: number; citations: Citation[];
               bridge?: { your_term: string; their_term: string; concept: string }[] }[];
  eval: { split: string; scored: number; metrics: { metric: string; echo: number | null; baseline: number | null }[] }[];
};

const pages = [
  ["/onboarding", "Start here", "A cited company brief: what we do, who to ask, key decisions, glossary."],
  ["/graph", "Relationship explorer", "Decisions, assumptions, problems, people and documents, connected."],
  ["/ask", "Ask", "Cited answers, or an honest decline. Pick an as-of date."],
  ["/decisions", "Decisions", "Why each decision was made and which assumptions still hold."],
  ["/monitor", "Premise Monitor", "Alerts when new evidence breaks an assumption."],
  ["/analogies", "Past fixes", "Forgotten fixes from other teams, bridged across jargon."],
  ["/scoreboard", "Scoreboard", "Echo vs a plain RAG baseline on a hidden answer key."],
  ["/sources", "Sources", "MongoDB and folder sources, sync and deletion cascade."],
];

const label = (metric: string) => metric.replaceAll("_", " ");

export default function Home() {
  const [token, setToken] = useToken();
  const [data, setData] = useState<Dashboard | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    setBusy(true);
    setError("");
    try {
      setData(await getJson<Dashboard>("/dashboard", token));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to load the dashboard.");
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (token && !data && !busy) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  const counts = data?.counts;
  const tiles: [string, number | undefined, string][] = [
    ["Artifacts", counts?.artifacts, "/sources"], ["Records", counts?.records, "/records"],
    ["Decisions At Risk", counts?.decisions_at_risk, "/decisions?risk=1"], ["Open alerts", counts?.open_alerts, "/monitor"],
    ["Overdue commitments", counts?.overdue_commitments, "/monitor"],
  ];
  return <main className="shell page">
    <section className="hero compact">
      <p className="eyebrow">ORGANIZATIONAL MEMORY</p>
      <h1>Remember why.<br /><span>Know when it changes.</span></h1>
      <p className="intro">Echo keeps the assumptions behind every decision, flags decisions At Risk when new evidence breaks
        one, finds forgotten fixes across teams, and answers only with verified citations.</p>
    </section>
    <a className="start-here" href="/onboarding"><strong>New here?</strong> Start with the company brief →</a>
    {error && <p className="error" role="alert">{error}</p>}
    {!data && !busy && <TokenForm token={token} setToken={setToken} busy={busy} onSubmit={load} label="Open dashboard" />}
    {busy && !data && <Loading label="Loading workspace…" />}
    {data && <>
      <section className="tiles" aria-label="Workspace counts">
        {tiles.map(([name, value, href]) => (
          <a key={name} className={`tile ${name.includes("Risk") && value ? "tile-risk" : ""}`} href={href}>
            <span className="tile-value">{value ?? "–"}</span><span>{name}</span>
          </a>
        ))}
      </section>
      <div className="columns">
        <section className="panel">
          <h2>Top At Risk decisions</h2>
          {data.at_risk.length === 0 && <Empty>No decision is At Risk. Every recorded assumption still holds.</Empty>}
          {data.at_risk.map((row) => (
            <a key={row.id} className="risk-row" href={`/decisions?id=${encodeURIComponent(row.id)}`}>
              <span className="pill pill-at-risk">At Risk</span>
              <strong>{row.title}</strong>
              <span className="meta">{row.risk_since ? `since ${row.risk_since}` : ""}
                {row.broken.length > 0 && ` · assumption: ${row.broken[0]}`}</span>
            </a>
          ))}
        </section>
        <section className="panel">
          <h2>Latest past fixes found</h2>
          {data.analogies.length === 0 && <Empty>No analogies yet. Describe a problem on <a href="/analogies">Past fixes</a>.</Empty>}
          {data.analogies.map((row) => (
            <a key={row.id} className="risk-row" href="/analogies">
              <strong>{row.title}</strong>
              {row.bridge && row.bridge.length > 0 && <span className="bridge">“{row.bridge[0].your_term}” ≈ “{row.bridge[0].their_term}”</span>}
              <span className="meta">{row.past_fix}</span>
            </a>
          ))}
        </section>
      </div>
      <section className="panel">
        <h2>Latest benchmark: Echo vs plain RAG</h2>
        {data.eval.length === 0 && <Empty>No benchmark runs yet (requires an admin token). See <a href="/scoreboard">Scoreboard</a>.</Empty>}
        {data.eval.map((run) => (
          <table key={run.split} className="table">
            <caption>{run.split} split · {run.scored} scored</caption>
            <thead><tr><th>Metric</th><th>Echo</th><th>Baseline</th></tr></thead>
            <tbody>{run.metrics.map((row) => (
              <tr key={row.metric}>
                <td>{label(row.metric)}</td>
                <td className={(row.echo ?? 0) >= (row.baseline ?? 0) ? "win" : undefined}>{row.echo ?? "–"}%</td>
                <td>{row.baseline ?? "–"}%</td>
              </tr>
            ))}</tbody>
          </table>
        ))}
      </section>
    </>}
    <section className="grid" aria-label="Echo pages">
      {pages.map(([href, name, description]) => (
        <a className="card" key={href} href={href}>
          <h2>{name}</h2>
          <p>{description}</p>
        </a>
      ))}
    </section>
    <footer>Every finding leads back to its source.</footer>
  </main>;
}
