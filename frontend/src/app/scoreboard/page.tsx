"use client";

import { FormEvent, useState, useEffect } from "react";
import "./scoreboard.css";
import { Cite, Empty, ErrorNote, Loading, NeedsWorkspace, useToken } from "@/components/echo";

const api = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
type Split = "dev" | "test";
type Metric = { scenario: string; metric: string; cases: number; numerator: number; denominator: number; percent: number | null };
type Run = {
  id: string; created_at: string; dataset: string; scored: number; skipped_scenarios: number;
  reviewed_questions: number; analogy_threshold: number; provider: string;
  models: Record<string, string>; echo: Metric[]; baseline: Metric[];
};

const name = (scenario: string) => scenario === "qa" ? "Q&A" : scenario.replaceAll("_", " ");
const metricKey = (row: Metric) => row.scenario + "/" + row.metric;

function Score({ value }: { value?: Metric }) {
  if (!value || value.percent === null) return <span aria-label="No applicable results">—</span>;
  return (
    <span className="score-count">
      <strong>{value.percent}%</strong>
      <small>{Number(value.numerator.toFixed(3))} of {value.denominator}</small>
    </span>
  );
}

export default function Scoreboard() {
  const [token, setToken] = useToken();
  const [split, setSplit] = useState<Split>("dev");
  const [loaded, setLoaded] = useState<Split | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  async function load(event?: FormEvent) {
    event?.preventDefault();
    setPending(true);
    setError("");
    setLoaded(null);
    setRuns([]);
    setSelected("");
    try {
      const response = await fetch(api + "/eval/runs?split=" + split, {
        headers: { Authorization: "Bearer " + token }, cache: "no-store",
      });
      if (response.status === 401) throw new Error("The workspace token was not accepted.");
      if (response.status === 403) throw new Error("Use a workspace admin token.");
      if (!response.ok) throw new Error("The evaluation runs could not be loaded.");
      const data: { runs: Run[] } = await response.json();
      setLoaded(split);
      setRuns(data.runs);
      setSelected(data.runs[0]?.id ?? "");
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Unable to load the scoreboard.");
    } finally {
      setPending(false);
    }
  }

  useEffect(() => {
    if (token) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, split]);

  const run = loaded === split ? runs.find(item => item.id === selected) : undefined;
  const echo = new Map(run?.echo.map(row => [metricKey(row), row]));
  const baseline = new Map(run?.baseline.map(row => [metricKey(row), row]));
  const metrics = new Map([...(run?.echo ?? []), ...(run?.baseline ?? [])].map(row => [metricKey(row), row]));
  const scenarios = Array.from(new Set(Array.from(metrics.values(), row => row.scenario)));

  return (
    <main className="shell scoreboard">
      <header className="header">
        <a className="score-home" href="/">Echo</a>
        <a className="phase" href="/ask">Ask</a>
      </header>
      <section className="score-heading">
        <h1>Scoreboard</h1>
        <p>Compare Echo with a vector-only RAG baseline on saved evaluation runs.</p>
      </section>
      {!token && <NeedsWorkspace />}
      <form className="score-controls" onSubmit={load}>
        <label>Dataset split
          <select value={split} onChange={event => setSplit(event.target.value as Split)} disabled={pending}>
            <option value="test">Test</option>
            <option value="dev">Development</option>
          </select>
        </label>
        <button disabled={pending} type="submit">{pending ? "Loading…" : "Reload results"}</button>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}
      {pending && <Loading label="Loading evaluation runs…" lines={4} />}
      {loaded === split && !runs.length && <Empty icon="scoreboard">No completed {split === "dev" ? "development" : "test"} runs for this workspace yet. Run the evaluation from the command line (see FINAL_NOTES), then reload.</Empty>}
      {run && (
        <section className="score-report" aria-label="Evaluation results">
          <label>Run
            <select value={selected} onChange={event => setSelected(event.target.value)}>
              {runs.map(item => <option value={item.id} key={item.id}>{item.dataset} · {new Date(item.created_at).toLocaleString()}</option>)}
            </select>
          </label>
          <dl className="score-summary">
            <div><dt>Scored cases</dt><dd>{run.scored}</dd></div>
            <div><dt>Skipped scenarios</dt><dd>{run.skipped_scenarios}</dd></div>
            <div><dt>Reviewed questions</dt><dd>{run.reviewed_questions}</dd></div>
            <div><dt>Analogy threshold</dt><dd>{run.analogy_threshold}</dd></div>
          </dl>
          <p className="score-models">{run.provider} · {Array.from(new Set(Object.values(run.models))).join(" · ")}</p>
          <div className="score-table-wrap">
            <table>
              <caption>Results by scenario type</caption>
              <thead><tr><th scope="col">Scenario</th><th scope="col">Metric</th><th scope="col">Cases</th><th scope="col">Echo</th><th scope="col">Baseline RAG</th></tr></thead>
              {scenarios.map(scenario => {
                const rows = Array.from(metrics.values()).filter(row => row.scenario === scenario);
                return <tbody key={scenario}>
                  {rows.map((row, index) => <tr key={metricKey(row)}>
                    {index === 0 && <th scope="rowgroup" rowSpan={rows.length}>{name(scenario)}</th>}
                    <th scope="row">{row.metric}</th>
                    <td>{row.cases}</td>
                    <td><Score value={echo.get(metricKey(row))} /></td>
                    <td><Score value={baseline.get(metricKey(row))} /></td>
                  </tr>)}
                </tbody>;
              })}
            </table>
          </div>
          <p className="score-models">A dash indicates zero applicable observations. Lower is better for false-alert rate.</p>
        </section>
      )}
    </main>
  );
}
