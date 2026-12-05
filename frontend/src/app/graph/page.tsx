"use client";

import { useEffect, useRef, useState } from "react";
import type { Core } from "cytoscape";
import { Cite, Citation, Empty, ErrorNote, Loading, NeedsWorkspace, getJson, useToken } from "@/components/echo";

type Node = { id: string; kind: string; title: string; status: string | null; detail: string | null; citations: Citation[] };
type Edge = { source: string; target: string; type: string };
type Graph = { center: string | null; nodes: Node[]; edges: Edge[] };
const COLORS: Record<string, string> = { assumption: "#ffd27a", decision: "#69ddc1", commitment: "#9fb7ff",
  problem: "#ff9a9a", event: "#c9a6ff", conflict: "#ffb37a", person: "#eef3fc", document: "#7487a5" };

function Tree({ graph, onPick }: { graph: Graph; onPick: (id: string) => void }) {
  const byId = Object.fromEntries(graph.nodes.map((n) => [n.id, n]));
  const center = graph.center ?? graph.nodes[0]?.id;
  const near = graph.edges.filter((e) => e.source === center || e.target === center);
  return <ul className="tree"><li><strong>{byId[center!]?.title}</strong><ul>
    {near.map((e, i) => { const other = e.source === center ? e.target : e.source; return <li key={i}>
      <span className="meta">{e.type.replace("_", " ")} → </span>
      <button className="linklike" onClick={() => onPick(other)}>{byId[other]?.kind}: {byId[other]?.title}</button></li>; })}
  </ul></li></ul>;
}

export default function GraphPage() {
  const [token] = useToken();
  const autoCentered = useRef(false);
  const [center, setCenter] = useState<string | null>(null);
  const [data, setData] = useState<Graph | null>(null);
  const [selected, setSelected] = useState<Node | null>(null);
  const [hops, setHops] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [treeOnly, setTreeOnly] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const cy = useRef<Core | null>(null);

  async function load(id = center, depth = hops) {
    setBusy(true); setError("");
    try {
      const params = id ? `?center=${encodeURIComponent(id)}&hops=${depth}` : "";
      const graph = await getJson<Graph>(`/graph${params}`, token);
      if (!id && !autoCentered.current) {
        // Open on the most connected At Risk decision; "Show all records" still shows the full graph.
        autoCentered.current = true;
        const degree = (nodeId: string) => graph.edges.filter((e) => e.source === nodeId || e.target === nodeId).length;
        const pick = graph.nodes.filter((n) => n.status === "At Risk").sort((a, b) => degree(b.id) - degree(a.id))[0];
        if (pick) { setCenter(pick.id); return; }
      }
      setData(graph);
      setSelected(graph.nodes.find((n) => n.id === graph.center) ?? null);
    } catch (failure) { setError(failure instanceof Error ? failure.message : "Unable to load."); }
    finally { setBusy(false); }
  }
  useEffect(() => { setCenter(new URLSearchParams(window.location.search).get("id")); }, []);
  useEffect(() => { if (token && !busy) void load(center); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [token, center]);

  useEffect(() => {
    if (!data || !box.current || treeOnly) return;
    let disposed = false;
    import("cytoscape").then(({ default: cytoscape }) => {
      if (disposed || !box.current) return;
      cy.current?.destroy();
      cy.current = cytoscape({
        container: box.current,
        elements: [
          ...data.nodes.map((n) => ({ data: { id: n.id, label: n.title.length > 40 ? n.title.slice(0, 40) + "…" : n.title,
            kind: n.kind, risk: n.status === "At Risk" ? 1 : 0, center: n.id === data.center ? 1 : 0 } })),
          ...data.edges.map((e, i) => ({ data: { id: `e${i}`, source: e.source, target: e.target, label: e.type.replace("_", " ") } })),
        ],
        style: [
          { selector: "node", style: { "background-color": (el: cytoscape.NodeSingular) => COLORS[el.data("kind")] ?? "#8fa1bd",
            label: "data(label)", color: "#e8eef7", "font-size": 10, "text-background-color": "#121a26",
            "text-background-opacity": 0.85, "text-background-padding": "2px", "text-valign": "bottom", "text-margin-y": 4,
            "text-wrap": "wrap", "text-max-width": "140px", width: 18, height: 18 } },
          { selector: "node[kind = 'document']", style: { shape: "round-rectangle" } },
          { selector: "node[kind = 'person']", style: { shape: "diamond" } },
          { selector: "node[risk = 1]", style: { "border-width": 4, "border-color": "#ff4d6a" } },
          { selector: "node[center = 1]", style: { width: 30, height: 30, "font-weight": "bold" } },
          { selector: "edge", style: { width: 1.5, "line-color": "#455676", "curve-style": "bezier", label: "data(label)",
            "font-size": 8, color: "#8fa1bd", "text-background-color": "#121a26", "text-background-opacity": 1,
            "text-background-padding": "2px", "target-arrow-shape": "triangle", "target-arrow-color": "#455676" } },
          { selector: ":selected", style: { "border-width": 3, "border-color": "#eef3fc" } },
        ],
        maxZoom: 1.3,
        layout: { name: data.center ? "concentric" : "cose", animate: false,
          ...(data.center ? { concentric: (n: cytoscape.NodeSingular) => (n.data("center") ? 10 : n.degree(false)), levelWidth: () => 3, minNodeSpacing: 70 } : {}) } as cytoscape.LayoutOptions,
      });
      cy.current.on("tap", "node", (event) => setSelected(data.nodes.find((n) => n.id === event.target.id()) ?? null));
      cy.current.on("dbltap", "node", (event) => { if (!event.target.id().startsWith("doc:")) setCenter(event.target.id()); });
    }).catch(() => setTreeOnly(true));
    return () => { disposed = true; };
  }, [data, treeOnly]);

  function open(node: Node) {
    if (node.kind === "decision") window.location.href = `/decisions?id=${encodeURIComponent(node.id)}`;
    else setCenter(node.id);
  }
  return <main className="shell page wide">
    <h1>Relationship explorer</h1>
    <p className="intro">Decisions, assumptions, problems, people, events and source documents around a record. Click a node
      to see its record and sources, and double-click to re-center.</p>
    {error && <ErrorNote>{error}</ErrorNote>}
    {!token && <NeedsWorkspace />}
    {token && !data && !error && <div className="panel"><Loading label="Loading connections…" lines={6} /></div>}
    {data && <>
      <div className="toolbar">
        {center ? <button onClick={() => { autoCentered.current = true; setCenter(null); window.history.replaceState(null, "", "/graph"); }}>Show all records</button>
          : <span className="meta">All linked records. Pick one to see one or two hops around it.</span>}
        {center && <label>Hops <select value={hops} onChange={(e) => { const h = Number(e.target.value); setHops(h); void load(center, h); }}>
          <option value={1}>1</option><option value={2}>2</option></select></label>}
        <label><input type="checkbox" checked={treeOnly} onChange={(e) => setTreeOnly(e.target.checked)} /> Tree view</label>
        <span className="meta">{data.nodes.length} nodes · {data.edges.length} links</span>
      </div>
      {data.nodes.length === 0 ? <Empty>No connections found.</Empty> :
      <div className="split graph-split">
        <div className="panel graph-canvas">{treeOnly ? <Tree graph={data} onPick={(id) => setCenter(id)} /> : <div ref={box} className="cy" />}</div>
        <aside className="panel">
          {!selected ? <Empty>Select a node.</Empty> : <>
            <p className="meta">{selected.kind}{selected.status ? ` · ${selected.status}` : ""}</p>
            <h2>{selected.title}</h2>
            {selected.detail && <p>{selected.detail}</p>}
            {!selected.id.startsWith("doc:") && <button onClick={() => open(selected)}>
              {selected.kind === "decision" ? "Open decision" : "Center graph here"}</button>}
            {selected.citations.map((cite) => <Cite key={cite.span_id + cite.quote} cite={cite} />)}
          </>}
        </aside>
      </div>}
    </>}
  </main>;
}
