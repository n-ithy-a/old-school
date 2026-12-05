"use client";

import { FormEvent, useRef, useState } from "react";
import "./ask.css";
import { Cite, useToken } from "@/components/echo";

const endpoint = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Citation = { span_id: string; title: string; file: string; locator: string; quote: string; date: string | null; speaker: string | null };
type Claim = { text: string; citations: Citation[] };
type Answer = { claims: Claim[]; abstained: boolean; message: string | null; removed_claims: number };
type Turn = { question: string; answer: Answer; asOf: string | null };
type Source = { citation: Citation; text: string };

async function request<T>(path: string, token: string, signal: AbortSignal, body?: unknown): Promise<T> {
  const response = await fetch(`${endpoint}${path}`, {
    method: body ? "POST" : "GET",
    headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    cache: "no-store",
    signal,
  });
  if (response.status === 401) throw new Error("The workspace review token was not accepted.");
  if (response.status === 404) throw new Error("This source is unavailable to your workspace token.");
  if (response.status === 429) throw new Error("Grok's request quota is exhausted. Try again after it resets or use a key with available quota.");
  if (response.status === 503) throw new Error("Add a valid XAI_API_KEY to the backend environment to ask questions.");
  if (!response.ok) throw new Error("Echo couldn’t complete the request. Try again.");
  return response.json();
}

function Excerpt({ source }: { source: Source }) {
  const { text, citation } = source;
  const index = text.indexOf(citation.quote);
  return index < 0 ? <p>The cited text has changed. Ask the question again for the latest evidence.</p> : (
    <blockquote>{text.slice(0, index)}<mark>{citation.quote}</mark>{text.slice(index + citation.quote.length)}</blockquote>
  );
}

export default function AskPage() {
  const [token, setToken] = useToken();
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [date, setDate] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [source, setSource] = useState<Source | null>(null);
  const [sourcePending, setSourcePending] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [sourceError, setSourceError] = useState("");
  const askRequest = useRef<AbortController | null>(null);
  const sourceRequest = useRef<AbortController | null>(null);

  function closeWorkspace() {
    askRequest.current?.abort();
    sourceRequest.current?.abort();
    setPending(false);
    setSourcePending(false);
    setToken("");
    setOpen(false);
    setQuestion("");
    setDate("");
    setTurns([]);
    setSource(null);
    setError("");
    setSourceError("");
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const text = question.trim();
    if (!text || pending) return;
    const asOf = date ? `${date}T23:59:59.999Z` : null;
    const controller = new AbortController();
    askRequest.current = controller;
    setPending(true);
    setError("");
    try {
      const answer = await request<Answer>("/ask", token, controller.signal, {
        question: text,
        history: turns.slice(-6).map((turn) => ({ role: "user", content: turn.question })),
        as_of: asOf,
      });
      if (controller.signal.aborted) return;
      setTurns((history) => [...history, { question: text, answer, asOf }]);
      setQuestion("");
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Echo could not answer.");
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  async function openSource(citation: Citation, asOf: string | null) {
    sourceRequest.current?.abort();
    const controller = new AbortController();
    sourceRequest.current = controller;
    setSourcePending(true);
    setSourceError("");
    setSource(null);
    const search = asOf ? `?as_of=${encodeURIComponent(asOf)}` : "";
    try {
      const result = await request<{ text: string }>(
        `/evidence/spans/${encodeURIComponent(citation.span_id)}${search}`, token, controller.signal,
      );
      if (!controller.signal.aborted) setSource({ citation, text: result.text });
    } catch (failure) {
      if (!controller.signal.aborted) setSourceError(failure instanceof Error ? failure.message : "Could not open the source.");
    } finally {
      if (!controller.signal.aborted) setSourcePending(false);
    }
  }

  return (
    <main className="shell ask">
      <header className="header">
        <a className="brand" href="/">Echo</a>
        {open && <button onClick={closeWorkspace}>Close workspace</button>}
      </header>
      <h1>Ask Echo</h1>
      {!open ? (
        <form className="ask-panel ask-login" onSubmit={(event) => { event.preventDefault(); setOpen(true); }}>
          <label htmlFor="ask-token">Workspace review token</label>
          <input id="ask-token" type="password" autoComplete="off" value={token} required
                 onChange={(event) => setToken(event.target.value)} />
          <button>Open workspace</button>
        </form>
      ) : (
        <>
          <section className="ask-turns" aria-label="Conversation" aria-live="polite">
            {turns.map((turn, i) => (
              <article className="ask-panel" key={i}>
                <h2>{turn.question}</h2>
                {turn.asOf && <p className="ask-muted">Evidence through {turn.asOf.slice(0, 10)} (UTC)</p>}
                {turn.answer.claims.length === 0 ? <div className="decline" role="status"><strong>Echo declines to answer.</strong> {turn.answer.message ?? "No verified evidence answers this question."}</div>
                  : turn.answer.message && <p>{turn.answer.message}</p>}
                {turn.answer.claims.map((claim, index) => (
                  <div className="ask-claim" key={index}>
                    <p>{claim.text}</p>
                    {claim.citations.map((citation, k) => <Cite key={`c-${k}`} cite={citation} />)}
                    <ul aria-label="Citations">
                      {claim.citations.map((citation, sourceIndex) => (
                        <li key={`${citation.span_id}-${sourceIndex}`}>
                          <button type="button" title={citation.quote} onClick={() => openSource(citation, turn.asOf)}>
                            {citation.title}
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
                {turn.answer.removed_claims > 0 && (
                  <p className="ask-muted">Echo omitted {turn.answer.removed_claims} {turn.answer.removed_claims === 1 ? "claim" : "claims"} it couldn’t verify.</p>
                )}
              </article>
            ))}
          </section>
          <form className="ask-panel ask-form" onSubmit={send}>
            <label htmlFor="ask-question">Question</label>
            <textarea id="ask-question" required maxLength={2000} rows={3} value={question} disabled={pending}
                      onChange={(event) => setQuestion(event.target.value)} />
            <div className="ask-controls">
              <label htmlFor="ask-date"><strong>As of</strong> (answer with only what was known on this date)</label>
              <input id="ask-date" type="date" value={date} onChange={(event) => setDate(event.target.value)} />
              <button disabled={pending || !question.trim()}>{pending ? "Checking evidence…" : "Ask"}</button>
            </div>
            <p className="ask-muted">Leave As of blank to include sources without dates. Dated searches exclude them.</p>
            {error && <p className="ask-error" role="alert">{error}</p>}
          </form>
          {(sourcePending || sourceError || source) && (
            <aside className="ask-panel ask-source" aria-label="Cited source" aria-live="polite">
              <div className="ask-controls">
                <h2>{source?.citation.title ?? "Cited source"}</h2>
                <button onClick={() => {
                  sourceRequest.current?.abort();
                  setSource(null);
                  setSourcePending(false);
                  setSourceError("");
                }}>Close source</button>
              </div>
              {sourcePending && <p>Loading source…</p>}
              {sourceError && <p className="ask-error" role="alert">{sourceError}</p>}
              {source && (
                <>
                  <p className="ask-muted">{source.citation.file} · {source.citation.locator}
                    {source.citation.speaker ? ` · ${source.citation.speaker}` : ""}
                  </p>
                  <Excerpt source={source} />
                </>
              )}
            </aside>
          )}
        </>
      )}
    </main>
  );
}
