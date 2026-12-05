"use client";

import { FormEvent, useState } from "react";
import "./analogies.css";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Citation = { span_id: string; file: string; locator: string; quote: string };
type Suggestion = {
  id: string;
  title: string;
  score: number;
  reason: string;
  differences: string;
  past_fix: string;
  citations: Citation[];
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
  if (response.status === 429) throw new Error("Both Gemini keys have exhausted their request quota. Try again after it resets.");
  if (response.status === 503) throw new Error("Add a valid Gemini API key before searching.");
  if (!response.ok) throw new Error("Echo couldn’t complete the request. Try again.");
  return response.json();
}

export default function AnalogiesPage() {
  const [token, setToken] = useState("");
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
      <h1>Find similar incidents</h1>
      <form className="analogies-panel analogies-form" onSubmit={search}>
        <label htmlFor="analogy-token">Workspace review token</label>
        <input id="analogy-token" type="password" required autoComplete="off" value={token} disabled={busy}
          onChange={(event) => { setToken(event.target.value); setResult(null); setVotes({}); }} />
        <label htmlFor="analogy-problem">What’s happening?</label>
        <textarea id="analogy-problem" required minLength={2} maxLength={4000} rows={4} value={problem} disabled={busy}
          onChange={(event) => setProblem(event.target.value)}
          placeholder="Describe the symptom, when it started, and what changed." />
        <button disabled={busy || problem.trim().length < 2}>{busy && !result ? "Finding past fixes…" : "Find past fixes"}</button>
      </form>
      {error && <p className="analogies-error" role="alert">{error}</p>}
      {result && <section aria-label="Past fixes" aria-live="polite">
        <p className="analogies-muted">Review threshold {Math.round(result.threshold * 100)}%{result.calibrating ? " · Calibrating with feedback" : ""}</p>
        {!result.suggestions.length && <p>No verified match met the review threshold.</p>}
        {result.suggestions.map((item) => (
          <article key={item.id} className="analogies-panel">
            <header className="analogies-row"><h2>{item.title}</h2><span>Match score {Math.round(item.score * 100)}%</span></header>
            <dl>
              <dt>Why it might match</dt><dd>{item.reason}</dd>
              <dt>Documented past fix</dt><dd>{item.past_fix}</dd>
              <dt>Differences to check</dt><dd>{item.differences}</dd>
            </dl>
            <details>
              <summary>Sources ({item.citations.length})</summary>
              {item.citations.map((cite) => <figure key={`${cite.span_id}-${cite.quote}`}>
                <blockquote>{cite.quote}</blockquote>
                <figcaption>{cite.file} · {cite.locator}</figcaption>
              </figure>)}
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
