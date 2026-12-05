"use client";

import { useEffect, useState } from "react";

export const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const KEY = "echo-review-token";

/** The workspace review token, remembered in this browser so every page opens with it. */
export function useToken(): [string, (value: string) => void] {
  const [token, setTokenState] = useState("");
  useEffect(() => {
    const saved = window.localStorage.getItem(KEY);
    if (saved) setTokenState(saved);
  }, []);
  function setToken(value: string) {
    setTokenState(value);
    if (value) window.localStorage.setItem(KEY, value);
    else window.localStorage.removeItem(KEY);
  }
  return [token, setToken];
}

export async function getJson<T>(path: string, token: string): Promise<T> {
  const response = await fetch(`${api}${path}`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
  if (response.status === 401) throw new Error("The workspace review token was not accepted.");
  if (!response.ok) {
    let detail = "";
    try { detail = (await response.json()).detail ?? ""; } catch { /* not JSON */ }
    throw new Error(typeof detail === "string" && detail ? detail : `Request failed (${response.status}).`);
  }
  return response.json();
}

export type Citation = {
  span_id: string; file: string; locator: string; quote: string;
  title?: string | null; date?: string | null; speaker?: string | null; url?: string | null; role?: string;
};

const SOURCE_TYPES: [RegExp, string][] = [
  [/^chat\/|slack/i, "Chat"], [/^email\//i, "Email"], [/^meetings?\//i, "Meeting"], [/^docs\//i, "Document"],
  [/^tickets\//i, "Ticket"], [/^hr\//i, "HR"], [/mongo|\.incidents|vendor_contracts|crm\./i, "Database record"],
  [/github/i, "GitHub"],
];

export function sourceType(file: string): string {
  return SOURCE_TYPES.find(([pattern]) => pattern.test(file))?.[1] ?? "Source";
}

export function shortDate(value?: string | null): string {
  return value ? String(value).slice(0, 10) : "undated";
}

/** A citation: source type, date, author and the verified quote snippet. */
export function Cite({ cite }: { cite: Citation }) {
  const quote = cite.quote.length > 360 ? `${cite.quote.slice(0, 360)}…` : cite.quote;
  return <figure className="cite">
    <figcaption>
      <span className="cite-type">{sourceType(cite.file)}</span>
      <span>{shortDate(cite.date)}</span>
      {cite.speaker && <span>{cite.speaker}</span>}
      <span className="cite-file" title={`${cite.file} · ${cite.locator}`}>
        {cite.url ? <a href={cite.url} target="_blank" rel="noreferrer">{cite.title || cite.file}</a> : (cite.title || cite.file)}
      </span>
    </figcaption>
    <blockquote>“{quote}”</blockquote>
  </figure>;
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return <p className="state-loading" role="status"><span className="spinner" aria-hidden /> {label}</p>;
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <p className="state-empty">{children}</p>;
}

export function TokenForm({ token, setToken, busy, onSubmit, label = "Open workspace" }: {
  token: string; setToken: (value: string) => void; busy: boolean; onSubmit: () => void; label?: string;
}) {
  return <form className="token-form" onSubmit={(event) => { event.preventDefault(); onSubmit(); }}>
    <label htmlFor="echo-token">Workspace review token</label>
    <input id="echo-token" type="password" required autoComplete="off" value={token}
           onChange={(event) => setToken(event.target.value)} />
    <button disabled={busy}>{busy ? "Opening…" : label}</button>
    <small>Configured in <code>ECHO_REVIEW_TOKENS</code> in <code>.env</code>. Remembered in this browser.</small>
  </form>;
}
