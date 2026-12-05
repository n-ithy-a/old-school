"use client";

import { FormEvent, useState, useEffect } from "react";
import "./sources.css";
import { GitHubCard } from "./github-card";
import { Cite, ErrorNote, Loading, NeedsWorkspace, useToken } from "@/components/echo";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
type Counts = Record<string, number>;
type Source = { id: string; kind: string; location: string; synced_at: string | null; needs_backfill: boolean; last_cascade: Counts | null; yaml: string | null };
type Artifact = { id: string; source_id: string; title: string; files: string[]; spans: number };
type Listing = { sources: Source[]; artifacts: Artifact[] };
type Preview = { title: string; removed: Counts };

async function request<T>(path: string, token: string, method = "GET", payload?: object): Promise<T> {
  const response = await fetch(api + path, {
    method, cache: "no-store",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: payload ? JSON.stringify(payload) : undefined,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Echo could not complete the request.");
  return data;
}

function Changes({ counts }: { counts: Counts }) {
  return <ul className="source-counts">
    {Object.entries(counts).filter(([, count]) => count > 0).map(([key, count]) =>
      <li key={key}>{count} {key.replaceAll("_", " ")}</li>)}
  </ul>;
}

export default function SourcesPage() {
  const [token, setToken] = useToken();
  const [listing, setListing] = useState<Listing | null>(null);
  const [stream, setStream] = useState("");
  const [yaml, setYaml] = useState("");
  const [useModel, setUseModel] = useState(false);
  const [sample, setSample] = useState<{ sampled: number; fields: Record<string, Record<string, number>> } | null>(null);
  const [preview, setPreview] = useState<(Preview & { id: string }) | null>(null);
  const [last, setLast] = useState<Counts | null>(null);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Unknown request error."); }
    finally { setBusy(false); }
  }

  async function refresh() {
    setListing(await request<Listing>("/sources", token));
  }

  function load(event: FormEvent) {
    event.preventDefault();
    void perform(refresh);
  }

  useEffect(() => {
    if (token && !listing) void perform(refresh);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  function draft() {
    void perform(async () => {
      const data = await request<{ yaml: string; sampled: number; fields: Record<string, Record<string, number>> }>(
        "/sources/mongodb/proposal", token, "POST", { stream, use_model: useModel },
      );
      setYaml(data.yaml);
      setSample(data);
      setStatus("");
    });
  }

  function approve(event: FormEvent) {
    event.preventDefault();
    void perform(async () => {
      const data = await request<{ id: string; yaml: string }>("/sources/mongodb", token, "POST", { yaml });
      setYaml(data.yaml);
      setStatus("Mapping approved. Start the sync worker with the source ID shown below.");
      await refresh();
    });
  }

  function inspect(item: Artifact) {
    setLast(null);
    setPreview(null);
    void perform(async () => {
      const data = await request<Preview>("/artifacts/" + item.id + "/cascade", token);
      setPreview({ ...data, id: item.id });
    });
  }

  function remove(id: string) {
    void perform(async () => {
      const data = await request<{ removed: Counts }>("/artifacts/" + id, token, "DELETE");
      setPreview(null);
      setLast(data.removed);
      await refresh();
    });
  }

  function resetToken(value: string) {
    setToken(value);
    setListing(null);
    setPreview(null);
    setLast(null);
    setStream("");
    setYaml("");
    setSample(null);
    setUseModel(false);
    setStatus("");
    setError("");
  }

  return (
    <main className="shell sources">
      <header className="header"><a className="sources-home" href="/">Echo</a><a className="phase" href="/records">Evidence review</a></header>
      <section className="sources-heading"><h1>Sources</h1><p>Connect MongoDB collections and manage imported evidence.</p></section>
      {!token && <NeedsWorkspace />}
      {token && !listing && busy && <Loading label="Loading sources…" lines={4} />}
      {error && <ErrorNote>{error}</ErrorNote>}
      {status && <p role="status">{status}</p>}
      {listing && <>
        <GitHubCard token={token} />
        <section className="source-panel" aria-labelledby="map-heading">
          <h2 id="map-heading">MongoDB field mapping</h2>
          <div className="source-row">
            <label>Database and collection<input placeholder="ops.incidents" value={stream} onChange={event => setStream(event.target.value)} /></label>
            <button type="button" disabled={busy || !stream.trim()} onClick={draft}>Sample fields</button>
          </div>
          <label className="source-opt-in"><input type="checkbox" checked={useModel} disabled={busy}
            onChange={event => setUseModel(event.target.checked)} /> Use the model to suggest fields. Sends field names and types to the model provider.</label>
          {sample && <details><summary>{sample.sampled} records sampled</summary>
            <ul>{Object.entries(sample.fields).map(([field, kinds]) =>
              <li key={field}><code>{field}</code> · {Object.keys(kinds).join(", ")}</li>)}</ul>
          </details>}
          <form onSubmit={approve}>
            <label>Mapping YAML<textarea required rows={12} value={yaml} onChange={event => setYaml(event.target.value)} /></label>
            <button disabled={busy || !yaml.trim()}>Approve mapping</button>
          </form>
        </section>
        <section aria-labelledby="connections-heading">
          <h2 id="connections-heading">Connections</h2>
          {!listing.sources.length && <p>No evidence sources yet.</p>}
          {listing.sources.map(source => <article className="source-panel" key={source.id}>
            <h3>{source.location}</h3>
            <p>{source.kind === "mongodb" ? (source.needs_backfill ? "Backfill pending" :
              source.synced_at ? "Last synced " + new Date(source.synced_at).toLocaleString() : "Ready for sync") : "Folder import"}</p>
            {source.yaml && <>
              <p>Source ID <code>{source.id}</code></p>
              <button type="button" disabled={busy} onClick={() => { setYaml(source.yaml ?? ""); setStream(source.location); setSample(null); }}>Edit mapping</button>
            </>}
            {source.last_cascade && <details><summary>Last MongoDB deletion</summary><Changes counts={source.last_cascade} /></details>}
          </article>)}
        </section>
        <section aria-labelledby="artifacts-heading">
          <h2 id="artifacts-heading">Evidence</h2>
          {!listing.artifacts.length && <p>No visible artifacts.</p>}
          {last && <div role="status"><strong>Artifact deleted</strong><Changes counts={last} /></div>}
          {listing.artifacts.map(item => <article className="source-panel" key={item.id}>
            <div className="source-row"><div><h3>{item.title}</h3><p>{item.files.join(", ")} · {item.spans} spans</p></div>
              <button type="button" disabled={busy} onClick={() => inspect(item)}>Preview deletion</button>
            </div>
            {preview?.id === item.id && <div className="source-preview">
              <h4>Remove {preview.title} from Echo?</h4>
              <p>Echo will remove the artifact and invalidate the records below. The original source document stays in MongoDB or its folder.</p>
              <Changes counts={preview.removed} />
              <div className="source-row">
                <button className="source-delete" type="button" disabled={busy} onClick={() => remove(item.id)}>Delete evidence</button>
                <button type="button" disabled={busy} onClick={() => setPreview(null)}>Cancel</button>
              </div>
            </div>}
          </article>)}
        </section>
      </>}
    </main>
  );
}
