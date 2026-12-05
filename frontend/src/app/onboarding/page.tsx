"use client";

import { useEffect, useState } from "react";
import { Cite, Citation, Empty, Loading, TokenForm, getJson, useToken } from "@/components/echo";

type Onboarding = {
  key_decisions: { id: string; title: string; statement: string | null; rationale: string | null; decided_by: string[];
                   decided_at: string | null; status: string; citations: Citation[] }[];
  at_risk: { id: string; title: string; risk_since: string | null }[];
  people: { name: string; weight: number }[];
  glossary: { term: string; concept: string; team: string | null; example: Citation }[];
  commitments: { id: string; title: string; due: string | null; owner: string | null; citations: Citation[] }[];
  knowledge_at_risk: { id: string; title: string; holder: string; rationale: string }[];
};

export default function OnboardingPage() {
  const [token, setToken] = useToken();
  const [data, setData] = useState<Onboarding | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function load() {
    setBusy(true); setError("");
    try { setData(await getJson<Onboarding>("/onboarding", token)); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Unable to load."); }
    finally { setBusy(false); }
  }
  useEffect(() => { if (token && !data && !busy) void load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [token]);

  return <main className="shell page">
    <h1>Onboarding</h1>
    <p className="intro">Your first day at Northwind: the decisions that shape the work and why they were made, the words
      each team uses, who to ask, and what is promised.</p>
    {error && <p className="error" role="alert">{error}</p>}
    {!data && !busy && <TokenForm token={token} setToken={setToken} busy={busy} onSubmit={load} />}
    {busy && !data && <Loading label="Preparing your brief…" />}
    {data && <>
      {data.at_risk.length > 0 && <section className="panel">
        <h2>Heads up: decisions At Risk</h2>
        {data.at_risk.map((row) => <a key={row.id} className="risk-row" href={`/decisions?id=${row.id}`}>
          <span className="pill pill-at-risk">At Risk</span><strong>{row.title}</strong>
          {row.risk_since && <span className="meta">since {row.risk_since}</span>}</a>)}
      </section>}
      <section className="panel">
        <h2>Key decisions and why</h2>
        {data.key_decisions.length === 0 && <Empty>No decisions extracted yet.</Empty>}
        {data.key_decisions.map((row) => <details key={row.id} className="assumption">
          <summary><strong>{row.title}</strong> <span className="meta">{row.decided_at ?? ""}
            {row.decided_by.length > 0 && ` · ${row.decided_by.join(", ")}`}</span>{" "}
            <span className={`pill pill-${row.status.toLowerCase().replace(" ", "-")}`}>{row.status}</span></summary>
          {row.rationale && <p><strong>Why:</strong> {row.rationale}</p>}
          {row.citations.slice(0, 2).map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
          <a className="monitor-link" href={`/decisions?id=${row.id}`}>Assumptions and timeline →</a>
        </details>)}
      </section>
      <div className="columns">
        <section className="panel">
          <h2>Team jargon</h2>
          {data.glossary.length === 0 && <Empty>No glossary terms yet.</Empty>}
          <table className="table"><tbody>{data.glossary.map((row) => <tr key={row.term + row.team}>
            <td><strong>{row.term}</strong></td><td>{row.concept}</td><td className="meta">{row.team ?? ""}</td></tr>)}</tbody></table>
        </section>
        <section className="panel">
          <h2>Who to ask</h2>
          {data.people.length === 0 && <Empty>No people found.</Empty>}
          <ul className="plain">{data.people.map((row) => <li key={row.name}>{row.name}</li>)}</ul>
          <h2>Knowledge held by one person</h2>
          {data.knowledge_at_risk.length === 0 && <Empty>No single-holder rationales found.</Empty>}
          {data.knowledge_at_risk.map((row) => <p key={row.id}><strong>{row.title}</strong><br />
            <span className="meta">Only {row.holder} has stated why. Capture it before they move on.</span></p>)}
        </section>
      </div>
      <section className="panel">
        <h2>Open commitments</h2>
        {data.commitments.length === 0 && <Empty>No commitments recorded.</Empty>}
        <table className="table"><thead><tr><th>Commitment</th><th>Owner</th><th>Due</th></tr></thead>
          <tbody>{data.commitments.map((row) => <tr key={row.id}><td>{row.title}</td><td>{row.owner ?? "–"}</td>
            <td>{row.due ?? "–"}</td></tr>)}</tbody></table>
      </section>
      <p><a className="monitor-link" href="/graph">See how decisions, assumptions and problems connect →</a></p>
    </>}
  </main>;
}
