const sections = [
  { name: "Ask", description: "Evidence-backed answers", path: "#ask" },
  { name: "Decision Health", description: "Assumptions and impact chains", path: "#decisions" },
  { name: "Discoveries", description: "Past fixes and new risks", path: "#discoveries" },
  { name: "Sources", description: "Connected evidence", path: "#sources" },
  { name: "Scoreboard", description: "Evaluation results", path: "#scoreboard" },
];

export default function Home() {
  return (
    <main className="shell">
      <header className="header">
        <div className="brand"><span className="mark">◉</span> Echo</div>
        <nav aria-label="Echo tools" style={{ display: "flex", flexWrap: "wrap", justifyContent: "end", gap: 8 }}>
          <a className="phase" href="/ask">Ask</a>
          <a className="phase" href="/records">Evidence review</a>
          <a className="phase" href="/monitor">Premise Monitor</a>
          <a className="phase" href="/analogies">Similar incidents</a>
        </nav>
      </header>
      <section className="hero">
        <p className="eyebrow">ORGANIZATIONAL MEMORY</p>
        <h1>Remember why.<br /><span>Know when it changes.</span></h1>
        <p className="intro">Explore extracted decisions, assumptions, and other records with their original evidence and version history.</p>
      </section>
      <section className="grid" aria-label="Planned product areas">
        {sections.map((section, index) => (
          <div className="card" key={section.name}>
            <span className="number">0{index + 1}</span>
            <h2>{section.name}</h2>
            <p>{section.description}</p>
            <span className="coming">Coming in a later phase</span>
          </div>
        ))}
      </section>
      <footer>Every finding will lead back to its source.</footer>
    </main>
  );
}

