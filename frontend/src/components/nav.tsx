"use client";

import { usePathname } from "next/navigation";

const links = [
  ["/", "Dashboard"], ["/ask", "Ask"], ["/decisions", "Decisions"], ["/monitor", "Premise Monitor"],
  ["/analogies", "Past fixes"], ["/onboarding", "Onboarding"], ["/graph", "Graph"], ["/records", "Records"], ["/scoreboard", "Scoreboard"], ["/sources", "Sources"],
];

export function Nav() {
  const path = usePathname();
  return <nav className="topnav" aria-label="Echo">
    <a className="topnav-brand" href="/"><span className="mark">◉</span> Echo</a>
    <div className="topnav-links">
      {links.map(([href, label]) => {
        const active = href === "/" ? path === "/" : path?.startsWith(href);
        return <a key={href} href={href} className={active ? "active" : undefined}
                  aria-current={active ? "page" : undefined}>{label}</a>;
      })}
    </div>
  </nav>;
}
