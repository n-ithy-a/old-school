"use client";

import { useEffect, useState } from "react";
import { Cite, Citation, Empty, ErrorNote, Loading, NeedsWorkspace, StatusBadge, getJson, shortDate, useToken } from "@/components/echo";

type Evidence = { verdict: string; status: string; date: string | null; confidence: number; citation: Citation };
type Assumption = {
  id: string; title: string; statement: string | null; criticality: string | null;
  status: "holding" | "challenged" | "broken"; citations: Citation[]; evidence: Evidence[];
};
type Event = { date: string | null; event: string; status: string; text: string; citation?: Citation };
type Decision = {
  id: string; version_ids: string[]; title: string; statement: string | null; decided_by: string[];
  decided_at: string | null; rationale: string | null; citations: Citation[]; status: "At Risk" | "Holding";
  at_risk: boolean; risk_since: string | null; alert: { id: string; review: string } | null;
  assumptions: Assumption[]; timeline: Event[];
};

const StatusPill = StatusBadge;

function Detail({ decision }: { decision: Decision }) {
  return <article className="panel decision-detail">
    <div className="row-between">
      <h2>{decision.title}</h2>
      <StatusPill status={decision.status} />
    </div>
    <p><a className="button-link" href={`/graph?id=${encodeURIComponent(decision.id)}`}>Explore connections →</a></p>
    {decision.statement && <p className="lead">{decision.statement}</p>}
    <p className="meta">
      Decided {decision.decided_at ? `on ${decision.decided_at}` : "(date not stated)"}
      {decision.decided_by.length > 0 && <> by {decision.decided_by.join(", ")}</>}
      {decision.at_risk && decision.risk_since && <> · <strong className="risk-text">At Risk since {decision.risk_since}</strong></>}
    </p>
    {decision.rationale && <p><strong>Why:</strong> {decision.rationale}</p>}

    <h3>Assumptions ({decision.assumptions.length})</h3>
    {decision.assumptions.length === 0 && <Empty>No recorded assumptions justify this decision.</Empty>}
    {decision.assumptions.map((assumption) => (
      <section key={assumption.id} className={`assumption assumption-${assumption.status}`}>
        <div className="row-between">
          <strong>{assumption.statement || assumption.title}</strong>
          <StatusPill status={assumption.status} />
        </div>
        {assumption.criticality && <p className="meta">{assumption.criticality.replace("_", "-")} assumption</p>}
        <details>
          <summary>Where this assumption was stated ({assumption.citations.length})</summary>
          {assumption.citations.map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
        </details>
        {assumption.evidence.filter((row) => row.status !== "holding").map((row) => (
          <div key={row.citation.span_id + row.verdict} className="challenge">
            <p className="meta">Evidence that {row.status === "broken" ? "broke" : "challenged"} it · {shortDate(row.date)} ·
              {" "}{Math.round(row.confidence * 100)}% confidence</p>
            <Cite cite={row.citation} />
          </div>
        ))}
      </section>
    ))}

    <h3>Status timeline</h3>
    <ol className="timeline">
      {decision.timeline.map((row, index) => (
        <li key={index} className={`tl-${row.status}`}>
          <span className="tl-date">{shortDate(row.date)}</span>
          <span>{row.text}</span>
        </li>
      ))}
    </ol>

    <details>
      <summary>Sources for the decision ({decision.citations.length})</summary>
      {decision.citations.map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
    </details>
  </article>;
}

export default function DecisionsPage() {
  const [token] = useToken();
  const [asOf, setAsOf] = useState("");
  const [data, setData] = useState<{ as_of: string | null; decisions: Decision[] } | null>(null);
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<"all" | "risk">("all");

  async function load(date = asOf) {
    setBusy(true);
    setError("");
    try {
      const result = await getJson<{ as_of: string | null; decisions: Decision[] }>(
        `/decisions${date ? `?as_of=${encodeURIComponent(date)}` : ""}`, token);
      setData(result);
      setSelected((current) => current || (result.decisions.find((row) => row.at_risk) ?? result.decisions[0])?.id || "");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to load decisions.");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("id")) setSelected(params.get("id")!);
    if (params.get("as_of")) setAsOf(params.get("as_of")!);
    if (params.get("risk")) setFilter("risk");
  }, []);
  useEffect(() => {
    if (token && !data && !busy) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  const rows = (data?.decisions ?? []).filter((row) => filter === "all" || row.at_risk);
  const current = data?.decisions.find((row) => row.id === selected || row.version_ids.includes(selected));
  return <main className="shell page">
    <h1>Decisions</h1>
    <p className="intro">Why each decision was made, the assumptions it rests on, and whether newer evidence has put it
      At Risk.</p>
    {error && <ErrorNote>{error}</ErrorNote>}
    {!token && <NeedsWorkspace />}
    {token && !data && !error && <div className="split"><div className="panel"><Loading lines={6} /></div>
      <div className="panel"><Loading label="Loading decisions…" lines={8} /></div></div>}
    {data && <>
      <form className="toolbar" onSubmit={(event) => { event.preventDefault(); void load(); }}>
        <label htmlFor="as-of"><strong>As of</strong></label>
        <input id="as-of" type="date" value={asOf} onChange={(event) => setAsOf(event.target.value)} />
        <button className="primary" disabled={busy}>{busy ? "Updating…" : "Apply"}</button>
        {asOf && <button type="button" disabled={busy} onClick={() => { setAsOf(""); void load(""); }}>Today</button>}
        <span className="spacer" />
        <label><input type="radio" checked={filter === "all"} onChange={() => setFilter("all")} /> All</label>
        <label><input type="radio" checked={filter === "risk"} onChange={() => setFilter("risk")} /> At Risk only</label>
      </form>
      <p className="meta">{data.as_of ? `Showing what Echo knew on ${data.as_of}.` : "Showing current status."}
        {" "}{data.decisions.filter((row) => row.at_risk).length} of {data.decisions.length} decisions At Risk.</p>
      <div className="split">
        <ul className="list">
          {rows.length === 0 && <Empty icon="decisions">{filter === "risk" ? "No decision is At Risk on this date." : "No decisions extracted yet."}</Empty>}
          {rows.map((row) => (
            <li key={row.id}>
              <button className={row.id === current?.id ? "list-item selected" : "list-item"}
                      onClick={() => setSelected(row.id)}>
                <span>{row.title}</span>
                <span className="meta">{row.decided_at ?? "undated"} · {row.assumptions.length} assumptions</span>
                <StatusPill status={row.status} />
              </button>
            </li>
          ))}
        </ul>
        {current ? <Detail decision={current} />
          : <div className="panel"><Empty>{selected ? "That decision had not been made yet on this date."
            : "Select a decision to see why it was made and what has changed since."}</Empty></div>}
      </div>
    </>}
  </main>;
}
