"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import "./review.css";
import { Cite, Empty, ErrorNote, Loading, NeedsWorkspace, useToken } from "@/components/echo";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type Citation = { span_id: string; file: string; locator: string; quote: string; role: string };
type Version = {
  id: string;
  version: number;
  kind: string;
  title: string;
  recorded_at: string;
  body: Record<string, unknown>;
  citations: Citation[];
};
type Entry = { entity_id: string; versions: Version[] };
type Link = { source: string; target: string; type: string };
type Graph = { records: Entry[]; edges: Link[] };
type Term = {
  id: string;
  term: string;
  concept: string;
  team: string | null;
  approved: boolean;
  examples: Citation[];
};
type Glossary = { can_review: boolean; entries: Term[] };

async function request<T>(path: string, token: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${api}/extraction${path}`, {
    ...init,
    cache: "no-store",
    headers: { Authorization: `Bearer ${token}`, ...init?.headers },
  });
  if (response.status === 401) throw new Error("The review token was not accepted.");
  if (!response.ok) throw new Error("Echo could not load or save the workspace data.");
  return response.json();
}

function label(value: string) {
  return value.replaceAll("_", " ");
}

function valueText(value: unknown): string {
  if (Array.isArray(value)) return value.map(valueText).join("; ");
  if (value && typeof value === "object") {
    return Object.entries(value)
      .filter(([, part]) => part !== null)
      .map(([key, part]) => `${label(key)}: ${valueText(part)}`).join(", ");
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string" && /^[a-z]+(_[a-z]+)+$/.test(value)) return value.replaceAll("_", " ");
  return String(value ?? "");
}

function RecordCard({ entry, edges, names }: { entry: Entry; edges: Link[]; names: Map<string, string> }) {
  const [selected, setSelected] = useState(entry.versions[0].id);
  const version = entry.versions.find((item) => item.id === selected) ?? entry.versions[0];
  const fields = Object.entries(version.body).filter(([, value]) => valueText(value) !== "");
  return (
    <article className="review-card">
      <p className="review-kind">{version.kind}</p>
      <h2>{version.title}</h2>
      <p><a className="button-link" href={`/graph?id=${encodeURIComponent(entry.versions[0].id)}`}>Explore connections →</a></p>
      <label>
        Version
        <select value={version.id} onChange={(event) => setSelected(event.target.value)}>
          {entry.versions.map((item, index) => (
            <option key={item.id} value={item.id}>
              {item.version}{index === 0 ? " (current)" : ""} · {new Date(item.recorded_at).toLocaleDateString()}
            </option>
          ))}
        </select>
      </label>
      <dl>{fields.map(([key, value]) => (
        <div key={key}><dt>{label(key)}</dt><dd>{valueText(value)}</dd></div>
      ))}</dl>
      {edges.some((edge) => edge.source === version.id || edge.target === version.id) && (
        <ul className="review-links" aria-label="Related records">
          {edges.filter((edge) => edge.source === version.id || edge.target === version.id).map((edge) => (
            <li key={`${edge.source}-${edge.type}-${edge.target}`}>
              {names.get(edge.source)} {label(edge.type)} {names.get(edge.target)}
            </li>
          ))}
        </ul>
      )}
      <h3>Evidence</h3>
      {version.citations.map((source) => (
        <Cite key={`${source.span_id}-${source.quote}`} cite={source} />
      ))}
    </article>
  );
}

function GlossaryCard({ term, editable, onSave }: {
  term: Term;
  editable: boolean;
  onSave: (id: string, concept: string, approved: boolean) => Promise<void>;
}) {
  const [concept, setConcept] = useState(term.concept);
  const [approved, setApproved] = useState(term.approved);
  const [saving, setSaving] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    try {
      await onSave(term.id, concept, approved);
    } finally {
      setSaving(false);
    }
  }

  return (
    <article className="review-card">
      <h3>{term.term}</h3>
      <p>{term.approved ? "Approved" : "Pending review"}{term.team ? ` · ${term.team}` : ""}</p>
      {editable ? (
        <form onSubmit={save}>
          <label>Normalized concept <input required maxLength={300} value={concept} onChange={(event) => setConcept(event.target.value)} /></label>
          <label className="review-check"><input type="checkbox" checked={approved} onChange={(event) => setApproved(event.target.checked)} /> Approve term</label>
          <button disabled={saving || (concept === term.concept && approved === term.approved)}>Save term</button>
        </form>
      ) : <p>{term.concept}</p>}
      {term.examples.map((source) => (
        <Cite key={`${source.span_id}-${source.quote}`} cite={source} />
      ))}
    </article>
  );
}

export default function RecordsPage() {
  const [token, setToken] = useToken();
  const [graph, setGraph] = useState<Graph | null>(null);
  const [glossary, setGlossary] = useState<Glossary | null>(null);
  const [tab, setTab] = useState<"records" | "glossary">("records");
  const [kind, setKind] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const generation = useRef(0);

  async function open(event?: FormEvent) {
    event?.preventDefault();
    setError("");
    setLoading(true);
    try {
      const [records, terms] = await Promise.all([
        request<Graph>("/records", token),
        request<Glossary>("/glossary", token),
      ]);
      setGraph(records);
      setGlossary(terms);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Echo could not connect.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (token && !graph && !loading) void open();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  async function save(id: string, concept: string, approved: boolean) {
    const session = generation.current;
    setError("");
    try {
      const result = await request<Pick<Term, "concept" | "approved">>(`/glossary/${id}`, token, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ concept, approved }),
      });
      if (session !== generation.current) return;
      setGlossary((current) => current && ({
        ...current,
        entries: current.entries.map((term) => term.id === id ? { ...term, ...result } : term),
      }));
    } catch (failure) {
      if (session === generation.current) setError(failure instanceof Error ? failure.message : "Echo could not save the term.");
    }
  }

  function close() {
    setGraph(null);
    setGlossary(null);
    setToken("");
    setError("");
    setKind("");
    setTab("records");
    generation.current += 1;
  }

  const kinds = [...new Set(graph?.records.map((entry) => entry.versions[0].kind))];
  const names = new Map(graph?.records.flatMap((entry) => entry.versions.map((version) => [version.id, version.title])));
  const visible = graph?.records.filter((entry) => !kind || entry.versions[0].kind === kind) ?? [];
  return (
    <main className="shell review">
      <header className="header">
        <a href="/" className="brand">Echo</a>
        {graph && <button onClick={close}>Close workspace</button>}
      </header>
      <h1>Records</h1>
      <p className="intro">Everything Echo extracted from the sources: decisions, assumptions, problems, commitments and
        events, each with its versions, links and the quotes it came from. Review glossary terms on the second tab.</p>
      {token && loading && !graph && <Loading label="Loading records…" lines={5} />}
      {!token && <NeedsWorkspace />}
      {error && <ErrorNote>{error}</ErrorNote>}
      {graph && (
        <>
          <nav className="review-tabs" aria-label="Workspace review">
            <button aria-pressed={tab === "records"} onClick={() => setTab("records")}>Records</button>
            <button aria-pressed={tab === "glossary"} onClick={() => setTab("glossary")}>Glossary</button>
          </nav>
          {tab === "records" ? (
            <>
              {kinds.length > 0 && <label>Record type
                <select value={kind} onChange={(event) => setKind(event.target.value)}>
                  <option value="">All types</option>
                  {kinds.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </label>}
              {visible.length === 0 && <Empty icon="records">No records yet. Import sources and run extraction to fill this view.</Empty>}
              <div className="review-list">
                {visible.map((entry) => <RecordCard key={entry.entity_id} entry={entry} edges={graph.edges} names={names} />)}
              </div>
            </>
          ) : (
            <div className="review-list">
              {!glossary?.entries.length && <Empty>No glossary terms have been extracted yet.</Empty>}
              {glossary?.entries.map((term) => (
                <GlossaryCard key={term.id} term={term} editable={glossary.can_review} onSave={save} />
              ))}
            </div>
          )}
        </>
      )}
    </main>
  );
}
