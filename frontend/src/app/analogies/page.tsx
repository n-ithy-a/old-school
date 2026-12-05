"use client";

import { FormEvent, useState } from "react";
import "./analogies.css";
import { Cite, ErrorNote, Loading, NeedsWorkspace, useToken } from "@/components/echo";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Citation = { span_id: string; file: string; locator: string; quote: string; date?: string | null; title?: string | null; speaker?: string | null; url?: string | null };
type Bridge = { concept: string; your_term: string; your_team: string | null; their_term: string; their_team: string | null };
type Suggestion = {
  id: string;
  title: string;
  score: number;
  reason: string;
  differences: string;
  past_fix: string;
  citations: Citation[];
  bridge?: Bridge[];
};
type SearchResult = { suggestions: Suggestion[]; threshold: number; calibrating: boolean };
type VoteResult = { saved: boolean; threshold: number; calibrating: boolean };

async function post<T>(path: string, token: string, payload: object): Promise<T> {
  const response = await fetch(`${api}/analogies${path}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    cache: "no-store",
  });
  if (response.status === 401) throw new Error("The workspace review token was not accepted.");
  if (response.status === 429) throw new Error("The model request quota is exhausted. Try again after it resets.");
  if (response.status === 503) throw new Error("Add a valid GEMINI_API_KEY (or XAI_API_KEY) before searching.");
  if (!response.ok) throw new Error("Echo couldn’t complete the request. Try again.");
  return response.json();
}

export default function AnalogiesPage() {
  const [token, setToken] = useToken();
  const [problem, setProblem] = useState("");
  const [result, setResult] = useState<SearchResult | null>(null);
  const [votes, setVotes] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function search(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setResult(null);
    setVotes({});
    setError("");
    try {
      setResult(await post<SearchResult>("/search", token.trim(), { problem: problem.trim() }));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to search for past fixes.");
    } finally {
      setBusy(false);
    }
  }

  async function vote(suggestion: Suggestion, helpful: boolean) {
    setBusy(true);
    setError("");
    try {
      const outcome = await post<VoteResult>(`/${encodeURIComponent(suggestion.id)}/feedback`, token.trim(), { helpful });
      setVotes((previous) => ({ ...previous, [suggestion.id]: helpful }));
      setResult((previous) => previous && { ...previous, threshold: outcome.threshold, calibrating: outcome.calibrating });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to save the vote.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="shell analogies">
      <header className="header"><a className="brand" href="/">Echo</a></header>
      <h1>Similar incidents</h1>
      <p className="intro">Describe what is going wrong in your own words. Echo finds past problems that failed the same
        way, even when another team used different jargon, and shows the fix that worked, with citations.</p>
      {!token && <NeedsWorkspace />}
      <form className="analogies-panel analogies-form" onSubmit={search}>
        <label htmlFor="analogy-problem">What’s happening?</label>
        <textarea id="analogy-problem" required minLength={2} maxLength={4000} rows={4} value={problem} disabled={busy}
          onChange={(event) => setProblem(event.target.value)}
          placeholder="Describe the symptom, when it started, and what changed." />
        <button className="primary" disabled={busy || problem.trim().length < 2}>{busy && !result ? "Finding past fixes…" : "Find past fixes"}</button>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}
      {busy && !result && <div className="analogies-panel"><Loading label="Finding past fixes…" lines={4} /></div>}
      {result && <section aria-label="Past fixes" aria-live="polite">
        <p className="analogies-muted">Review threshold {Math.round(result.threshold * 100)}%{result.calibrating ? " · Calibrating with feedback" : ""}</p>
        {!result.suggestions.length && <p>No verified match met the review threshold.</p>}
        {result.suggestions.map((item) => (
          <article key={item.id} className="analogies-panel">
            <header className="analogies-row"><h2>{item.title}</h2><span>Match score {Math.round(item.score * 100)}%</span></header>
            <dl>
              <dt>Why it might match</dt><dd>{item.reason}</dd>
              {item.bridge && item.bridge.length > 0 && <><dt>Jargon bridge</dt><dd>{item.bridge.map((b) => (
                <span key={b.your_term + b.their_term} className="bridge-chip">your “{b.your_term}”{b.your_team ? ` (${b.your_team})` : ""} = their “{b.their_term}”{b.their_team ? ` (${b.their_team})` : ""} → {b.concept}</span>
              ))}</dd></>}
              <dt>Documented past fix</dt><dd>{item.past_fix}</dd>
              <dt>Differences to check</dt><dd>{item.differences}</dd>
            </dl>
            <details>
              <summary>Sources ({item.citations.length})</summary>
              {item.citations.map((cite) => <Cite key={`${cite.span_id}-${cite.quote}`} cite={cite} />)}
            </details>
            <div className="analogies-row analogies-votes">
              <button disabled={busy} aria-pressed={votes[item.id] === true} onClick={() => vote(item, true)}>Helpful</button>
              <button disabled={busy} aria-pressed={votes[item.id] === false} onClick={() => vote(item, false)}>Not helpful</button>
              {votes[item.id] !== undefined && <span className="analogies-muted">Feedback saved</span>}
            </div>
          </article>
        ))}
      </section>}
    </main>
  );
}
