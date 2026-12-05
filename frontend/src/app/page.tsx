"use client";

import { useEffect, useState } from "react";
import { Cite, Citation, Empty, ErrorNote, Loading, StatusBadge, TokenForm, getJson, useToken } from "@/components/echo";
import { Icon } from "@/components/icons";

type Dashboard = {
  counts: Record<"artifacts" | "records" | "decisions" | "decisions_at_risk" | "open_alerts" | "overdue_commitments", number>;
  at_risk: { id: string; title: string; risk_since: string | null; decided_by: string[]; broken: string[] }[];
  insights: { id: string; kind: string; title: string; due: string | null; target_id: string; citation: Citation | null }[];
  analogies: { id: string; title: string; problem?: string; past_fix: string; score: number; citations: Citation[];
               bridge?: { your_term: string; their_term: string; concept: string }[] }[];
  eval: { split: string; scored: number; metrics: { metric: string; echo: number | null; baseline: number | null }[] }[];
};

const KIND: Record<string, string> = {
  decision_at_risk: "Decision At Risk", assumption_challenged: "Assumption challenged", assumption_broken: "Assumption broken",
  overdue_commitment: "Commitment overdue", contradiction: "Contradiction",
  stale_document: "A document still describes a decision that has changed", re_debate: "Settled decision re-debated",
};
const label = (metric: string) => metric.replaceAll("_", " ");

export default function Home() {
  const [token, setToken] = useToken();
  const [draft, setDraft] = useState("");
  const [data, setData] = useState<Dashboard | null>(null);
  const [workspace, setWorkspace] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function load(value = token) {
    setBusy(true);
    setError("");
    try {
      const [dashboard, who] = await Promise.all([
        getJson<Dashboard>("/dashboard", value), getJson<{ name: string }>("/workspace", value)]);
      setData(dashboard);
      setWorkspace(who.name);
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
  const tiles: [string, number | undefined, string, string][] = [
    ["Sources ingested", counts?.artifacts, "/sources", "chat, email, meetings, docs, tickets, databases"],
    ["Records extracted", counts?.records, "/records", "decisions, assumptions, problems, commitments"],
    ["Decisions At Risk", counts?.decisions_at_risk, "/decisions?risk=1", `of ${counts?.decisions ?? "–"} decisions`],
    ["Open alerts", counts?.open_alerts, "/monitor", `${counts?.overdue_commitments ?? 0} overdue commitments`],
  ];
  return <main className="shell page">
    <p className="eyebrow">Overview</p>
    <h1>{workspace ? `${workspace}'s memory` : "Echo: organizational memory"}</h1>
    <p className="intro">Echo remembers why each decision was made, flags it At Risk the day an assumption behind it
      breaks, finds forgotten fixes across teams, and answers only with verified citations.</p>

    <a className="start-here" href="/onboarding">
      <span className="source-icon"><Icon name="start" /></span>
      <span><strong>New here?</strong> Start with the company brief<br />
        <span className="meta">What we do, who to ask, key decisions and why, all cited.</span></span>
      <span className="button-link">Open the brief →</span>
    </a>

    {error && <ErrorNote>{error}</ErrorNote>}
    {!token && <TokenForm token={draft} setToken={setDraft} busy={busy} onSubmit={() => { setToken(draft); void load(draft); }} />}
    {token && busy && !data && <>
      <section className="tiles">{[0, 1, 2, 3].map((i) => <div key={i} className="tile"><Loading lines={2} /></div>)}</section>
      <div className="columns"><div className="panel"><Loading lines={5} /></div><div className="panel"><Loading lines={5} /></div></div>
    </>}
    {data && <>
      <section className="tiles" aria-label="Workspace counts">
        {tiles.map(([name, value, href, hint]) => (
          <a key={name} className={`tile ${name.includes("Risk") && value ? "tile-risk" : ""}`} href={href}>
            <span>{name}</span>
            <span className="tile-value">{value ?? "–"}</span>
            <span className="meta">{hint}</span>
          </a>
        ))}
      </section>
      <div className="columns">
        <section className="panel">
          <div className="panel-head"><h2>Top At Risk decisions</h2><a className="button-link" href="/decisions?risk=1">All →</a></div>
          {data.at_risk.length === 0 && <Empty icon="decisions">No decision is At Risk. Every recorded assumption still holds.</Empty>}
          {data.at_risk.map((row) => (
            <a key={row.id} className="risk-row" href={`/decisions?id=${encodeURIComponent(row.id)}`}>
              <StatusBadge status="At Risk" />
              <strong>{row.title}</strong>
              <span className="meta">{row.risk_since ? `Since ${row.risk_since}` : ""}
                {row.broken.length > 0 && ` · assumption: ${row.broken[0]}`}</span>
            </a>
          ))}
        </section>
        <section className="panel">
          <div className="panel-head"><h2>Recent insights</h2><a className="button-link" href="/monitor">Monitor →</a></div>
          {data.insights.length === 0 && data.analogies.length === 0 &&
            <Empty icon="monitor">Nothing new. Echo raises an insight when evidence breaks an assumption or a fix repeats.</Empty>}
          {data.insights.map((row) => (
            <a key={row.id} className="risk-row" href={row.kind === "decision_at_risk"
              ? `/decisions?id=${encodeURIComponent(row.target_id)}` : "/monitor"}>
              <StatusBadge status={row.kind.includes("broken") || row.kind.includes("risk") ? "At Risk" : "Watch"} />
              <strong>{row.title}</strong>
              <span className="meta">{KIND[row.kind] ?? label(row.kind)}{row.due ? ` · due ${row.due}` : ""}</span>
            </a>
          ))}
          {data.analogies.slice(0, 2).map((row) => (
            <a key={row.id} className="risk-row" href="/analogies">
              <span className="badge">Similar incident</span>
              <strong>{row.title}</strong>
              {row.bridge && row.bridge.length > 0 && <span className="bridge">“{row.bridge[0].your_term}” ≈ “{row.bridge[0].their_term}”</span>}
              <span className="meta">Past fix: {row.past_fix}</span>
            </a>
          ))}
        </section>
      </div>
      {data.eval.length > 0 && <section className="panel">
        <div className="panel-head"><h2>Benchmark: Echo vs plain RAG</h2><a className="button-link" href="/scoreboard">Scoreboard →</a></div>
        {data.eval.map((run) => (
          <table key={run.split} className="table">
            <caption>{run.split} split · {run.scored} scenarios scored against a hidden answer key</caption>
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
      </section>}
      {data.insights[0]?.citation && <section className="panel">
        <h2>Latest evidence Echo acted on</h2>
        <Cite cite={data.insights[0].citation} />
      </section>}
    </>}
  </main>;
}
