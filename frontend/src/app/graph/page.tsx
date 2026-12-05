"use client";

import { useEffect, useMemo, useState } from "react";
import { Empty, Loading, TokenForm, getJson, useToken } from "@/components/echo";

type Node = { id: string; kind: string; title: string; degree: number; status: string | null };
type Edge = { source: string; target: string; type: string };
const COLUMNS = ["assumption", "decision", "commitment", "problem", "event", "conflict"];
const COLORS: Record<string, string> = { assumption: "#ffd27a", decision: "#69ddc1", commitment: "#9fb7ff",
  problem: "#ff9a9a", event: "#c9a6ff", conflict: "#ffb37a" };

export default function GraphPage() {
  const [token, setToken] = useToken();
  const [data, setData] = useState<{ nodes: Node[]; edges: Edge[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [hover, setHover] = useState<string | null>(null);
  const [connectedOnly, setConnectedOnly] = useState(true);
  async function load() {
    setBusy(true); setError("");
    try { setData(await getJson("/graph", token)); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "Unable to load."); }
    finally { setBusy(false); }
  }
  useEffect(() => { if (token && !data && !busy) void load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [token]);

  const layout = useMemo(() => {
    if (!data) return null;
    const nodes = data.nodes.filter((node) => !connectedOnly || node.degree > 0);
    const kinds = COLUMNS.filter((kind) => nodes.some((node) => node.kind === kind));
    const pos: Record<string, { x: number; y: number }> = {};
    const rowGap = 34;
    let height = 0;
    kinds.forEach((kind, column) => {
      const items = nodes.filter((node) => node.kind === kind).sort((a, b) => b.degree - a.degree);
      items.forEach((node, row) => { pos[node.id] = { x: 130 + column * 300, y: 50 + row * rowGap }; });
      height = Math.max(height, 80 + items.length * rowGap);
    });
    return { nodes, kinds, pos, width: 260 + kinds.length * 300, height };
  }, [data, connectedOnly]);

  const linked = new Set(hover && data ? data.edges.flatMap((e) => e.source === hover || e.target === hover ? [e.source, e.target] : []) : []);
  return <main className="shell page">
    <h1>Relationship graph</h1>
    <p className="intro">Which assumptions justify which decisions, and how problems, commitments and events connect.
      Hover a node to highlight its links; click a decision to open it.</p>
    {error && <p className="error" role="alert">{error}</p>}
    {!data && !busy && <TokenForm token={token} setToken={setToken} busy={busy} onSubmit={load} />}
    {busy && !data && <Loading label="Loading graph…" />}
    {layout && data && <>
      <div className="toolbar">
        <label><input type="checkbox" checked={connectedOnly} onChange={(e) => setConnectedOnly(e.target.checked)} /> Connected records only</label>
        <span className="meta">{layout.nodes.length} records · {data.edges.length} links</span>
      </div>
      {layout.nodes.length === 0 ? <Empty>No linked records yet.</Empty> :
      <div className="panel graph-wrap">
        <svg width={layout.width} height={layout.height} role="img" aria-label="Relationship graph">
          {layout.kinds.map((kind, column) => <text key={kind} x={130 + column * 300} y={22} fill={COLORS[kind]}
            textAnchor="middle" fontWeight={700} fontSize={13}>{kind.toUpperCase()}S</text>)}
          {data.edges.filter((e) => layout.pos[e.source] && layout.pos[e.target]).map((e, i) => {
            const a = layout.pos[e.source], b = layout.pos[e.target];
            const on = hover && (e.source === hover || e.target === hover);
            return <path key={i} d={`M${a.x},${a.y} C${(a.x + b.x) / 2},${a.y} ${(a.x + b.x) / 2},${b.y} ${b.x},${b.y}`}
              stroke={on ? "#eef3fc" : "#455676"} strokeWidth={on ? 2 : 1} fill="none" opacity={hover && !on ? 0.15 : 0.8}>
              <title>{e.type.replace("_", " ")}</title></path>;
          })}
          {layout.nodes.map((node) => {
            const p = layout.pos[node.id];
            const dim = hover && node.id !== hover && !linked.has(node.id);
            const risk = node.status === "At Risk";
            return <g key={node.id} transform={`translate(${p.x},${p.y})`} opacity={dim ? 0.25 : 1}
              onMouseEnter={() => setHover(node.id)} onMouseLeave={() => setHover(null)}
              style={{ cursor: node.kind === "decision" ? "pointer" : "default" }}
              onClick={() => { if (node.kind === "decision") window.location.href = `/decisions?id=${node.id}`; }}>
              <circle r={6 + Math.min(node.degree, 6)} fill={COLORS[node.kind] ?? "#8fa1bd"}
                stroke={risk ? "#ff4d6a" : "none"} strokeWidth={3} />
              <text x={16} y={4} fill="#eef3fc" fontSize={11}>{node.title.length > 36 ? node.title.slice(0, 36) + "…" : node.title}</text>
              <title>{node.kind}: {node.title}{risk ? " (At Risk)" : ""}</title>
            </g>;
          })}
        </svg>
      </div>}
    </>}
  </main>;
}
