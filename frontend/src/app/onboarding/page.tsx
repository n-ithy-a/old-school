"use client";

import { useEffect, useState } from "react";
import { Cite, Citation, Empty, ErrorNote, Loading, StatusBadge, TokenForm, getJson, api, shortDate, useToken } from "@/components/echo";

type Claim = { text: string; citations: Citation[] };
type Section = { question: string; claims: Claim[]; declined: boolean };
type RecordLink = { record_id: string; kind: string; title: string; citation: Citation };
type Onboarding = {
  workspace: string;
  brief: { generated_at?: string; sections?: Record<string, Section> };
  people: { name: string; ask_about: string[]; records: RecordLink[] }[];
  key_decisions: { id: string; title: string; rationale: string | null; decided_by: string[]; decided_at: string | null;
                   status: string; citations: Citation[] }[];
  timeline: { date: string; kind: string; record_id: string; title: string; citation: Citation }[];
  now: {
    at_risk: { id: string; title: string; risk_since: string | null }[];
    overdue: { record_id: string; title: string; due: string | null; citations: Citation[] }[];
    open_problems: { record_id: string; title: string; citations: Citation[] }[];
  };
  glossary: { concept: string; terms: { term: string; team: string | null; citation: Citation }[] }[];
};

const explore = (id: string) => `/graph?id=${encodeURIComponent(id)}`;

function Claims({ section }: { section?: Section }) {
  if (!section) return <Empty icon="start">Not generated yet. An admin can click “Generate brief” to write it from verified claims.</Empty>;
  if (section.declined) return <p className="decline"><strong>Echo declined.</strong> No verified evidence answers: {section.question}</p>;
  return <>{section.claims.map((claim, i) => <div key={i} className="brief-claim">
    <p>{claim.text}</p>
    {claim.citations.slice(0, 2).map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
  </div>)}</>;
}

export default function OnboardingPage() {
  const [token, setToken] = useToken();
  const [data, setData] = useState<Onboarding | null>(null);
  const [busy, setBusy] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState("");
  async function load() {
    setBusy(true); setError("");
    try { setData(await getJson<Onboarding>("/onboarding", token)); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Unable to load."); }
    finally { setBusy(false); }
  }
  async function generate() {
    setGenerating(true); setError("");
    try {
      const response = await fetch(`${api}/onboarding/brief`, { method: "POST", headers: { Authorization: `Bearer ${token}` } });
      if (!response.ok) throw new Error((await response.json()).detail ?? "Could not generate the brief.");
      await load();
    } catch (failure) { setError(failure instanceof Error ? failure.message : "Could not generate the brief."); }
    finally { setGenerating(false); }
  }
  useEffect(() => { if (token && !data && !busy) void load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [token]);

  const sections = data?.brief.sections ?? {};
  const company = data?.workspace || "the company";
  return <main className="shell page">
    <p className="eyebrow">Start here</p>
    <h1>Your first day at {company}</h1>
    <p className="intro">A company brief built only from {company}’s own records. Every sentence links to its sources;
      click any quote to read it in context.</p>
    {error && <ErrorNote>{error}</ErrorNote>}
    {!data && !busy && <TokenForm token={token} setToken={setToken} busy={busy} onSubmit={load} />}
    {busy && !data && <><div className="tiles">{[0, 1, 2, 3].map((i) => <div key={i} className="tile"><Loading lines={2} /></div>)}</div>
      <div className="panel"><Loading label="Preparing your brief…" lines={5} /></div></>}
    {data && <>
      <section className="tiles" aria-label="At a glance">
        <a className="tile" href="#decisions"><span>Key decisions</span><span className="tile-value">{data.key_decisions.length}</span>
          <span className="meta">with the reasons behind them</span></a>
        <a className={`tile ${data.now.at_risk.length ? "tile-risk" : ""}`} href="#now"><span>At Risk now</span>
          <span className="tile-value">{data.now.at_risk.length}</span><span className="meta">decisions to know about</span></a>
        <a className="tile" href="#people"><span>People to ask</span><span className="tile-value">{data.people.length}</span>
          <span className="meta">by what they own and decided</span></a>
        <a className="tile" href="#glossary"><span>Glossary terms</span><span className="tile-value">{data.glossary.length}</span>
          <span className="meta">jargon mapped across teams</span></a>
      </section>
      <nav className="section-nav" aria-label="Brief sections">
        <a href="#company">What we do</a><a href="#decisions">Systems and decisions</a><a href="#now">Happening now</a>
        <a href="#people">Who to ask</a><a href="#glossary">Glossary</a><a href="#timeline">Timeline</a>
      </nav>
      <section className="panel" id="company">
        <div className="row-between"><h2>What Northwind does, and for whom</h2>
          <button className="small" disabled={generating} onClick={generate}>{generating ? "Generating…" : data.brief.generated_at ? "Regenerate" : "Generate brief"}</button></div>
        <Claims section={sections.company} />
        {data.brief.generated_at && <p className="meta">Generated {shortDate(data.brief.generated_at)} from verified claims only.</p>}
      </section>

      <section className="panel" id="decisions">
        <h2>Systems, projects and vendors</h2>
        <Claims section={sections.systems} />
        <h3>Key decisions behind them</h3>
        {data.key_decisions.map((row) => <details key={row.id} className="assumption">
          <summary><strong>{row.title}</strong> <span className="meta">{row.decided_at ?? ""}
            {row.decided_by.length > 0 && ` · ${row.decided_by.join(", ")}`}</span>{" "}
            <StatusBadge status={row.status} /></summary>
          {row.rationale && <p><strong>Why:</strong> {row.rationale}</p>}
          {row.citations.map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
          <p><a className="monitor-link" href={`/decisions?id=${row.id}`}>Assumptions and timeline</a> ·{" "}
            <a className="monitor-link" href={explore(row.id)}>Explore connections</a></p>
        </details>)}
      </section>

      <section className="panel" id="now">
        <h2>What’s happening now</h2>
        <div className="columns">
          <div>
            <h3>Decisions At Risk</h3>
            {data.now.at_risk.length === 0 && <Empty>None. Every recorded assumption still holds.</Empty>}
            {data.now.at_risk.map((row) => <a key={row.id} className="risk-row" href={`/decisions?id=${row.id}`}>
              <StatusBadge status="At Risk" /><strong>{row.title}</strong>
              {row.risk_since && <span className="meta">since {row.risk_since}</span>}</a>)}
            <h3>Overdue commitments</h3>
            {data.now.overdue.length === 0 && <Empty>None overdue.</Empty>}
            {data.now.overdue.map((row) => <div key={row.record_id}><a href={explore(row.record_id)}><strong>{row.title}</strong></a>
              <span className="meta"> due {row.due}</span>{row.citations.map((c) => <Cite key={c.span_id} cite={c} />)}</div>)}
          </div>
          <div>
            <h3>Recent open problems</h3>
            {data.now.open_problems.length === 0 && <Empty>No open problems.</Empty>}
            {data.now.open_problems.map((row) => <details key={row.record_id}>
              <summary><a href={explore(row.record_id)}>{row.title}</a></summary>
              {row.citations.map((c) => <Cite key={c.span_id} cite={c} />)}</details>)}
          </div>
        </div>
      </section>

      <div className="columns">
        <section className="panel" id="people">
          <h2>Teams and people: who to ask</h2>
          {data.people.length === 0 && <Empty icon="person">No people found in the sources yet.</Empty>}
          {data.people.map((row) => <details key={row.name}>
            <summary><strong>{row.name}</strong> <span className="meta">{row.ask_about.join(" · ")}</span></summary>
            {row.records.map((link) => <div key={link.record_id}>
              <a className="monitor-link" href={explore(link.record_id)}>{link.kind}: {link.title}</a>
              <Cite cite={link.citation} /></div>)}
          </details>)}
        </section>
        <section className="panel" id="glossary">
          <h2>Glossary: different words, same thing</h2>
          {data.glossary.length === 0 && <Empty>No glossary terms yet.</Empty>}
          {data.glossary.map((group) => <details key={group.concept}>
            <summary><strong>{group.concept}</strong>: {group.terms.map((t) => `“${t.term}”${t.team ? ` (${t.team})` : ""}`).join(" = ")}</summary>
            {group.terms.map((t) => <Cite key={t.citation.span_id + t.term} cite={t.citation} />)}
          </details>)}
        </section>
      </div>

      <section className="panel" id="timeline">
        <h2>Timeline of key events and decisions</h2>
        {data.timeline.length === 0 && <Empty>No dated decisions or events yet.</Empty>}
        <ol className="timeline">{data.timeline.map((row) => <li key={row.record_id} className={row.kind === "decision" ? "tl-holding" : "tl-event"}>
          <span className="tl-date">{row.date}</span>
          <span><a href={row.kind === "decision" ? `/decisions?id=${row.record_id}` : explore(row.record_id)}>{row.title}</a>
            <span className="meta"> · {row.kind} · <span title={row.citation.quote}>{row.citation.file}</span></span></span>
        </li>)}</ol>
      </section>
    </>}
  </main>;
}
