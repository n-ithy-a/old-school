"use client";

import { FormEvent, useRef, useState } from "react";
import "./ask.css";
import { Cite, Citation, ErrorNote, Loading, TokenForm, api, useToken } from "@/components/echo";

type Claim = { text: string; citations: Citation[] };
type Answer = {
  claims: Claim[]; abstained: boolean; message: string | null; removed_claims: number;
  answered_by?: string[]; fallback_used?: boolean;  // sent to admin tokens only
  answered_live?: boolean; provider?: string; elapsed_seconds?: number; llm_status?: string;
  admin_notice?: string; search_only?: boolean; sources?: Citation[];
};
type Turn = { question: string; answer: Answer; asOf: string | null };

const EXAMPLES = [
  "Why did we choose Ripplestream, and is that decision still safe?",
  "What is project Kestrel?",
  "Was the Pune read replica approved?",
];

async function request<T>(path: string, token: string, signal: AbortSignal, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${api}${path}`, {
      method: body ? "POST" : "GET",
      headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
      cache: "no-store",
      signal,
    });
  } catch (failure) {
    if (signal.aborted) throw failure;
    throw new Error("Echo's API is not reachable. Check that the backend is running.");
  }
  if (response.status === 401) throw new Error("This workspace token was not accepted. Pick another workspace in the top bar.");
  if (response.status === 429) throw new Error("The model's request quota is used up for now. Cached questions still work; try again after the quota resets.");
  if (response.status === 503) throw new Error("The model provider is unavailable or rejected the API key. Check the key in the backend environment.");
  if (!response.ok) throw new Error("Echo couldn’t complete the request. Try again in a moment.");
  return response.json();
}

export default function AskPage() {
  const [token, setToken] = useToken();
  const [question, setQuestion] = useState("");
  const [date, setDate] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const askRequest = useRef<AbortController | null>(null);

  async function send(event?: FormEvent, text = question.trim()) {
    event?.preventDefault();
    if (!text || pending) return;
    const asOf = date ? `${date}T23:59:59.999Z` : null;
    const controller = new AbortController();
    askRequest.current = controller;
    setQuestion(text);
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

  return (
    <main className="shell ask">
      <h1>Ask Echo</h1>
      <p className="intro">Every answer is a set of verified claims. Each claim cites the exact quote it rests on; click a
        citation to open the source with the quote highlighted. If nothing can be verified, Echo declines.</p>
      {!token ? (
        <TokenForm token={draft} setToken={setDraft} busy={false} onSubmit={() => setToken(draft)} />
      ) : (
        <>
          <section className="ask-turns" aria-label="Conversation" aria-live="polite">
            {turns.map((turn, i) => (
              <article className="ask-panel" key={i}>
                <h2>{turn.question}</h2>
                {turn.asOf && <p className="ask-muted">Using only evidence known on {turn.asOf.slice(0, 10)}</p>}
                {turn.answer.admin_notice && <div className="risk-banner" role="alert">{turn.answer.admin_notice}</div>}
                {turn.answer.search_only ? <div className="search-only" role="status">
                  <strong>AI answers paused: showing most relevant sources</strong>
                  <p>These are source matches, not a generated or verified answer.</p>
                </div> : turn.answer.claims.length === 0 ? <div className="decline" role="status"><strong>Echo declines to answer.</strong>{" "}
                  {turn.answer.message ?? "No verified evidence answers this question."}</div>
                  : turn.answer.message && <p>{turn.answer.message}</p>}
                {turn.answer.search_only && <div className="search-sources">
                  {(turn.answer.sources ?? []).map((citation, k) => <Cite key={`s-${k}`} cite={citation} asOf={turn.asOf} />)}
                  {!turn.answer.sources?.length && <p className="ask-muted">No matching sources were found.</p>}
                </div>}
                {turn.answer.claims.map((claim, index) => (
                  <div className="ask-claim" key={index}>
                    <p>{claim.text}</p>
                    {claim.citations.map((citation, k) => <Cite key={`c-${k}`} cite={citation} asOf={turn.asOf} />)}
                  </div>
                ))}
                {turn.answer.answered_live && turn.answer.provider === "groq" && turn.answer.answered_by?.length ? (
                  <p className="ask-muted">Answered live by {turn.answer.answered_by.map((model) => `groq/${model}`).join(", ")}
                    {` in ${turn.answer.elapsed_seconds ?? 0} s`}</p>
                ) : !turn.answer.search_only && turn.answer.answered_by?.length ? (
                  <p className="ask-muted">Answered from verified cache by {turn.answer.answered_by.map((model) => `groq/${model}`).join(", ")}</p>
                ) : null}
                {turn.answer.removed_claims > 0 && (
                  <p className="ask-muted">Echo omitted {turn.answer.removed_claims} {turn.answer.removed_claims === 1 ? "claim" : "claims"} it couldn’t verify.</p>
                )}
              </article>
            ))}
            {pending && <article className="ask-panel"><h2>{question}</h2><Loading label="Checking the evidence…" lines={4} /></article>}
          </section>
          <form className="ask-panel ask-form" onSubmit={send}>
            <label htmlFor="ask-question"><strong>Question</strong></label>
            <textarea id="ask-question" required maxLength={2000} rows={3} value={question} disabled={pending}
                      placeholder="Why did we decide…?" onChange={(event) => setQuestion(event.target.value)} />
            {turns.length === 0 && !pending && <div className="ask-examples">
              <span className="ask-muted">Try:</span>
              {EXAMPLES.map((text) => <button type="button" key={text} className="chip-button" onClick={() => void send(undefined, text)}>{text}</button>)}
            </div>}
            <div className="ask-controls">
              <label htmlFor="ask-date"><strong>As of</strong> <span className="ask-muted">(answer with only what was known on this date)</span></label>
              <input id="ask-date" type="date" value={date} onChange={(event) => setDate(event.target.value)} />
              <button className="primary" disabled={pending || !question.trim()}>{pending ? "Checking evidence…" : "Ask"}</button>
            </div>
            {error && <ErrorNote>{error}</ErrorNote>}
          </form>
        </>
      )}
    </main>
  );
}
