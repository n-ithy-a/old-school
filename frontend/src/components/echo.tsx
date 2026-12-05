"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./icons";

export const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const KEY = "echo-review-token";
const WORKSPACES = "echo-workspaces";

export type SavedWorkspace = { token: string; id: string; name: string; admin: boolean };

/** The active token. A `#token=` link stores it once (used by demo links) and is removed from the address bar. */
export function storedToken(): string {
  if (typeof window === "undefined") return "";
  const match = window.location.hash.match(/token=([^&]+)/);
  if (match) {
    window.localStorage.setItem(KEY, decodeURIComponent(match[1]));
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  return window.localStorage.getItem(KEY) ?? "";
}

export function savedWorkspaces(): SavedWorkspace[] {
  try { return JSON.parse(window.localStorage.getItem(WORKSPACES) ?? "[]"); } catch { return []; }
}

export function rememberWorkspace(entry: SavedWorkspace) {
  const rows = savedWorkspaces().filter((row) => row.id !== entry.id && row.token !== entry.token);
  window.localStorage.setItem(WORKSPACES, JSON.stringify([...rows, entry]));
}

export function forgetWorkspace(token: string) {
  window.localStorage.setItem(WORKSPACES, JSON.stringify(savedWorkspaces().filter((row) => row.token !== token)));
}

/** Make a token the active one; pages reload so every view shows only that workspace. */
export function activateToken(token: string) {
  if (token) window.localStorage.setItem(KEY, token);
  else window.localStorage.removeItem(KEY);
  window.location.reload();
}

/** The workspace review token, remembered in this browser so every page opens with it. */
export function useToken(): [string, (value: string) => void] {
  const [token, setTokenState] = useState("");
  useEffect(() => {
    const saved = storedToken();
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
  let response: Response;
  try {
    response = await fetch(`${api}${path}`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
  } catch {
    throw new Error("Echo's API is not reachable. Check that the backend is running, then reload.");
  }
  if (response.status === 401) throw new Error("This workspace token was not accepted. Pick another workspace in the top bar.");
  if (!response.ok) {
    let detail = "";
    try { detail = (await response.json()).detail ?? ""; } catch { /* not JSON */ }
    throw new Error(typeof detail === "string" && detail ? `${detail}.`.replace(/\.\.$/, ".") : `Request failed (${response.status}).`);
  }
  return response.json();
}

export type Citation = {
  span_id: string; file: string; locator: string; quote: string;
  title?: string | null; date?: string | null; speaker?: string | null; url?: string | null; role?: string;
};

const SOURCE_TYPES: [RegExp, string, string][] = [
  [/^chat\/|slack/i, "Chat", "chat"], [/^email\//i, "Email", "email"], [/^meetings?\//i, "Meeting", "meeting"],
  [/^docs\//i, "Document", "document"], [/^tickets\//i, "Ticket", "ticket"], [/^hr\//i, "HR", "person"],
  [/mongo|\.incidents|vendor_contracts|crm\./i, "Database record", "records"], [/github/i, "GitHub", "github"],
];

export function sourceType(file: string): string {
  return SOURCE_TYPES.find(([pattern]) => pattern.test(file))?.[1] ?? "Source";
}

function sourceIcon(file: string): string {
  return SOURCE_TYPES.find(([pattern]) => pattern.test(file))?.[2] ?? "document";
}

export function shortDate(value?: string | null): string {
  return value ? String(value).slice(0, 10) : "undated";
}

/** "Ana Ruiz <ana@x.example>" → "Ana Ruiz"; a bare address stays as it is. */
function person(value?: string | null): string {
  return (value || "").replace(/\s*<[^>]+>\s*$/, "").trim();
}

function fileName(file: string): string {
  const parts = file.split("/").filter(Boolean);
  const last = parts.pop() || file;
  // Generic names such as 01.eml or thread.json read better with their folder: "2026-07-15_pricing-update / 01.eml".
  return /^(\d+|thread|message|index|transcript)\.\w+$/i.test(last) && parts.length ? `${parts.pop()} / ${last}` : last;
}

/** A readable source title: the artifact title, or its file name when the title is only an ID like ART-00-003. */
function sourceTitle(cite: Citation): string {
  const title = (cite.title || "").trim();
  return title && !/^[A-Z]{2,}[-_][\w-]*\d$/.test(title) ? title : fileName(cite.file);
}

/** The cited span in full, with the quote highlighted where it appears. */
function SourceModal({ cite, asOf, onClose }: { cite: Citation; asOf?: string | null; onClose: () => void }) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    const query = asOf ? `?as_of=${encodeURIComponent(asOf)}` : "";
    getJson<{ text: string }>(`/evidence/spans/${encodeURIComponent(cite.span_id)}${query}`, storedToken())
      .then((row) => setText(row.text))
      .catch((failure) => setError(failure instanceof Error ? failure.message : "Could not open the source."));
    return () => window.removeEventListener("keydown", onKey);
  }, [cite.span_id, asOf, onClose]);

  let body: React.ReactNode = null;
  if (text !== null) {
    const at = text.indexOf(cite.quote);
    body = at < 0
      ? <><p className="meta">The quote spans formatting in the source; it is shown first, then the full passage.</p>
        <blockquote className="source-quote"><mark>{cite.quote}</mark></blockquote>
        <div className="source-text">{text}</div></>
      : <div className="source-text">{text.slice(0, at)}<mark>{cite.quote}</mark>{text.slice(at + cite.quote.length)}</div>;
  }
  return createPortal(<div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="modal" role="dialog" aria-modal="true" aria-labelledby="source-title">
      <header className="modal-head">
        <span className="source-icon"><Icon name={sourceIcon(cite.file)} /></span>
        <div>
          <h2 id="source-title">{sourceTitle(cite)}</h2>
          <p className="meta">{sourceType(cite.file)} · {shortDate(cite.date)}{cite.speaker ? ` · ${person(cite.speaker)}` : ""}
            {" · "}<span className="mono">{cite.file}</span> · {cite.locator}</p>
        </div>
        <button ref={closeRef} className="icon-button" onClick={onClose} aria-label="Close source"><Icon name="close" /></button>
      </header>
      {error && <ErrorNote>{error}</ErrorNote>}
      {text === null && !error && <Loading label="Opening the source…" lines={4} />}
      {body}
      {cite.url && <p><a className="button-link" href={cite.url} target="_blank" rel="noreferrer">Open in the original system</a></p>}
    </section>
  </div>, document.body);
}

/** A citation: source-type icon, title, date, author and the verified quote. Click to open the span in context. */
const isGitHub = (cite: Citation) => /^https:\/\/github\.com\//.test(cite.url ?? "");

export function Cite({ cite, asOf }: { cite: Citation; asOf?: string | null }) {
  const [open, setOpen] = useState(false);
  const github = isGitHub(cite);
  const type = github ? "GitHub issue" : sourceType(cite.file);
  const quote = cite.quote.length > 320 ? `${cite.quote.slice(0, 320)}…` : cite.quote;
  return <>
    <button type="button" className="cite" onClick={() => setOpen(true)}
            title="Open the source with this quote highlighted">
      <span className="cite-head">
        <span className="source-icon" title={type}><Icon name={github ? "github" : sourceIcon(cite.file)} size={16} /></span>
        <span className="cite-title">{sourceTitle(cite)}</span>
        <span className="cite-meta">{type} · {shortDate(cite.date)}{cite.speaker ? ` · ${person(cite.speaker)}` : ""}</span>
      </span>
      <span className="cite-quote"><mark>{quote}</mark></span>
    </button>
    {github && <a className="cite-link" href={cite.url!} target="_blank" rel="noreferrer">
      Open issue on GitHub <Icon name="external" size={12} /></a>}
    {open && <SourceModal cite={cite} asOf={asOf} onClose={() => setOpen(false)} />}
  </>;
}

/** A skeleton placeholder in the shape of content, with a screen-reader label. */
export function Loading({ label = "Loading…", lines = 3 }: { label?: string; lines?: number }) {
  return <div className="skeleton-block" role="status" aria-live="polite">
    <span className="sr-only">{label}</span>
    {Array.from({ length: lines }, (_, index) => (
      <span key={index} className="skeleton" style={{ width: `${[92, 78, 85, 64, 70][index % 5]}%` }} />
    ))}
  </div>;
}

export function Empty({ children, icon = "inbox" }: { children: React.ReactNode; icon?: string }) {
  return <div className="state-empty"><Icon name={icon} size={22} /><p>{children}</p></div>;
}

export function ErrorNote({ children }: { children: React.ReactNode }) {
  return <div className="error" role="alert"><Icon name="alert" size={18} /><span>{children}</span></div>;
}

export function StatusBadge({ status }: { status: string }) {
  const key = status.toLowerCase().replace(/\s+/g, "-");
  return <span className={`badge badge-${key}`}>{status}</span>;
}

export function TokenForm({ token, setToken, busy, onSubmit, label = "Open workspace" }: {
  token: string; setToken: (value: string) => void; busy: boolean; onSubmit: () => void; label?: string;
}) {
  return <form className="token-form" onSubmit={(event) => { event.preventDefault(); onSubmit(); }}>
    <div className="token-form-head">
      <span className="source-icon" aria-hidden><Icon name="decisions" size={18} /></span>
      <h2>Open a workspace</h2>
    </div>
    <p className="meta">Paste a workspace review token. You can also switch or add workspaces from the top bar.</p>
    <label htmlFor="echo-token">Workspace review token</label>
    <input id="echo-token" type="password" placeholder="Paste review token…" required autoComplete="off" value={token}
           onChange={(event) => setToken(event.target.value)} />
    <button className="primary" disabled={busy}>{busy ? "Opening…" : label}</button>
    <small>Configured via <code>ECHO_REVIEW_TOKENS</code> in <code>.env</code> and stored locally in this browser.</small>
  </form>;
}

/** Shown when no workspace is open: points at the switcher and accepts a token once (no request per keystroke). */
export function NeedsWorkspace() {
  const [draft, setDraft] = useState("");
  return <TokenForm token={draft} setToken={setDraft} busy={false} onSubmit={() => activateToken(draft.trim())} />;
}
