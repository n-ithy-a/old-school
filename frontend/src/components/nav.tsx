"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import {
  SavedWorkspace, activateToken, api, forgetWorkspace, rememberWorkspace, savedWorkspaces, storedToken,
} from "./echo";
import { Icon } from "./icons";

const NAV_GROUPS: { label: string; items: [string, string, string][] }[] = [
  {
    label: "Workspace",
    items: [
      ["/", "Overview", "home"],
      ["/onboarding", "Start here", "start"],
      ["/ask", "Ask", "ask"],
    ],
  },
  {
    label: "Decision Intelligence",
    items: [
      ["/decisions", "Decisions & At-Risk", "decisions"],
      ["/monitor", "Monitor", "monitor"],
      ["/analogies", "Similar incidents", "similar"],
      ["/graph", "Connections", "graph"],
    ],
  },
  {
    label: "Evidence & Eval",
    items: [
      ["/records", "Records", "records"],
      ["/sources", "Sources", "sources"],
      ["/scoreboard", "Scoreboard", "scoreboard"],
    ],
  },
];

const PROVIDER_NAMES: Record<string, string> = {
  groq: "Groq",
  gemini: "Gemini",
  xai: "Grok",
};

type Status = "none" | "checking" | "ok" | "rejected" | "offline";

async function whoAmI(token: string): Promise<SavedWorkspace | "rejected" | "offline"> {
  try {
    const response = await fetch(`${api}/workspace`, { headers: { Authorization: `Bearer ${token}` }, cache: "no-store" });
    if (response.status === 401) return "rejected";
    if (!response.ok) return "offline";
    const row = await response.json();
    return { token, id: row.id, name: row.name, admin: row.admin };
  } catch {
    return "offline";
  }
}

function WorkspaceSwitcher() {
  const [status, setStatus] = useState<Status>("checking");
  const [current, setCurrent] = useState<SavedWorkspace | null>(null);
  const [saved, setSaved] = useState<SavedWorkspace[]>([]);
  const [open, setOpen] = useState(false);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState("");
  const [addError, setAddError] = useState("");
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const token = storedToken();
    setSaved(savedWorkspaces());
    if (!token) { setStatus("none"); return; }
    void whoAmI(token).then((result) => {
      if (typeof result === "string") { setStatus(result); return; }
      rememberWorkspace(result);
      setSaved(savedWorkspaces());
      setCurrent(result);
      setStatus("ok");
    });
  }, []);
  useEffect(() => {
    const onClick = (event: MouseEvent) => { if (!box.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  async function add(event: FormEvent) {
    event.preventDefault();
    setAddError("");
    const result = await whoAmI(draft.trim());
    if (result === "rejected") { setAddError("That token was not accepted."); return; }
    if (result === "offline") { setAddError("Echo's API is not reachable."); return; }
    rememberWorkspace(result);
    activateToken(result.token);
  }

  const label = status === "ok" && current ? current.name
    : status === "checking" ? "Checking workspace…" : status === "rejected" ? "Token not accepted"
      : status === "offline" ? "API offline" : "No workspace open";
  return <div className="switcher" ref={box}>
    <button className="switcher-button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
      <span className={`dot dot-${status}`} aria-hidden />
      <span className="switcher-label">
        <small>Workspace</small>
        <strong>{label}</strong>
      </span>
      <Icon name="chevron" size={16} />
    </button>
    {open && <div className="switcher-menu" role="menu">
      {saved.map((row) => (
        <div key={row.token} className={row.id === current?.id ? "switcher-item active" : "switcher-item"}>
          <button role="menuitem" onClick={() => activateToken(row.token)}>
            <strong>{row.name}</strong>
            <small>{row.admin ? "Admin token" : "Reviewer token"}</small>
          </button>
          {row.id !== current?.id && <button className="icon-button" aria-label={`Forget ${row.name}`}
                                             onClick={() => { forgetWorkspace(row.token); setSaved(savedWorkspaces()); }}>
            <Icon name="close" size={14} /></button>}
        </div>
      ))}
      {adding ? <form className="switcher-add" onSubmit={add}>
        <label htmlFor="switcher-token">Workspace review token</label>
        <input id="switcher-token" type="password" placeholder="Paste token…" autoComplete="off" required autoFocus value={draft}
               onChange={(event) => setDraft(event.target.value)} />
        {addError && <small className="risk-text">{addError}</small>}
        <div className="switcher-add-actions">
          <button type="button" onClick={() => { setAdding(false); setAddError(""); }}>Cancel</button>
          <button className="primary">Open</button>
        </div>
      </form> : <button className="switcher-new" onClick={() => setAdding(true)}><Icon name="plus" size={16} /> Add workspace</button>}
      {current && <button className="switcher-new danger" onClick={() => activateToken("")}>Sign out of this workspace</button>}
    </div>}
    <span className={`token-status token-${status}`}>
      {status === "ok" ? (current?.admin ? "Admin token" : "Reviewer token")
        : status === "rejected" ? "Token rejected" : status === "none" ? "No token" : status === "offline" ? "Offline" : "…"}
    </span>
  </div>;
}

function LLMStatus() {
  const [state, setState] = useState<"live" | "limit" | "offline">("offline");
  const [provider, setProvider] = useState("groq");
  useEffect(() => {
    let active = true;
    async function refresh() {
      try {
        const response = await fetch(`${api}/health/llm`, { cache: "no-store" });
        const data = await response.json();
        if (active) {
          if (typeof data.provider === "string" && data.provider) setProvider(data.provider);
          setState(data.state === "live" ? "live" : data.state === "limit" ? "limit" : "offline");
        }
      } catch {
        if (active) setState("offline");
      }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 15000);
    return () => { active = false; window.clearInterval(timer); };
  }, []);
  const name = PROVIDER_NAMES[provider] ?? provider;
  const text = state === "live" ? `${name} live`
    : state === "limit" ? `${name} limit reached` : "LLM offline";
  return <span className={`llm-status llm-${state}`} aria-live="polite"><span className="llm-dot" aria-hidden />{text}</span>;
}

export function Nav() {
  const path = usePathname();
  return <>
    <header className="topbar">
      <a className="logo" href="/">
        <span className="logo-mark" aria-hidden>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
            <circle cx="12" cy="12" r="9" opacity="0.45" />
            <circle cx="12" cy="12" r="5" opacity="0.8" />
            <circle cx="12" cy="12" r="1.8" fill="currentColor" stroke="none" />
          </svg>
        </span>
        Echo
        <span className="logo-tag">Organizational memory</span>
      </a>
      <div className="topbar-tools"><LLMStatus /><WorkspaceSwitcher /></div>
    </header>
    <nav className="sidebar" aria-label="Echo">
      {NAV_GROUPS.map((group) => (
        <div key={group.label} className="nav-group">
          <div className="nav-group-label">{group.label}</div>
          {group.items.map(([href, label, icon]) => {
            const active = href === "/" ? path === "/" : path?.startsWith(href);
            return <a key={href} href={href} className={active ? "active" : undefined}
                      aria-current={active ? "page" : undefined} title={label}>
              <Icon name={icon} /> <span>{label}</span>
            </a>;
          })}
        </div>
      ))}
    </nav>
  </>;
}
