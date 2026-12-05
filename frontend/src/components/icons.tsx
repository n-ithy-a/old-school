/** Small inline stroke icons (24px grid), so the UI needs no icon library. */

const PATHS: Record<string, React.ReactNode> = {
  home: <path d="M3 11l9-7 9 7v9h-6v-6H9v6H3z" />,
  start: <><path d="M5 21V4" /><path d="M5 4h12l-2.5 4L17 12H5" /></>,
  ask: <><path d="M4 5h16v11H10l-5 4v-4H4z" /><path d="M9 10h6" /></>,
  decisions: <><path d="M12 3l8 3.5V12c0 4.6-3.4 8-8 9-4.6-1-8-4.4-8-9V6.5z" /><path d="M8.5 12l2.5 2.5 4.5-5" /></>,
  monitor: <path d="M3 12h4l3-7 4 14 3-7h4" />,
  similar: <><circle cx="9" cy="12" r="5.5" /><circle cx="15" cy="12" r="5.5" /></>,
  records: <><ellipse cx="12" cy="6" rx="7" ry="3" /><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6" /><path d="M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3" /></>,
  graph: <><circle cx="6" cy="6" r="2.5" /><circle cx="18" cy="8" r="2.5" /><circle cx="10" cy="18" r="2.5" /><path d="M8.4 6.4l7.2 1.2M6.9 8.4l2.2 7.2M16.5 10l-5 6" /></>,
  scoreboard: <path d="M5 20V11M11 20V5M17 20v-6M3 20h18" />,
  sources: <><path d="M3 6.5h7l2 2h9V19H3z" /></>,
  chat: <path d="M4 5h16v11H10l-5 4v-4H4z" />,
  email: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M3.5 7l8.5 6 8.5-6" /></>,
  meeting: <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 3v4M16 3v4" /></>,
  document: <><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4M9 12h6M9 16h6" /></>,
  ticket: <><path d="M3 12V4h8l10 10-8 8z" /><circle cx="7.5" cy="8.5" r="1.5" /></>,
  person: <><circle cx="12" cy="8" r="4" /><path d="M4 21c0-4 3.6-7 8-7s8 3 8 7" /></>,
  github: <><circle cx="6" cy="5" r="2" /><circle cx="6" cy="19" r="2" /><circle cx="18" cy="7" r="2" /><path d="M6 7v10M18 9c0 4-6 4-11.5 8.5" /></>,
  external: <><path d="M14 4h6v6M20 4l-9 9" /><path d="M18 14v6H4V6h6" /></>,
  close: <path d="M6 6l12 12M18 6L6 18" />,
  chevron: <path d="M7 10l5 5 5-5" />,
  plus: <path d="M12 5v14M5 12h14" />,
  alert: <><path d="M12 3l10 18H2z" /><path d="M12 10v5M12 18v.01" /></>,
  inbox: <><path d="M3 13l3-8h12l3 8v6H3z" /><path d="M3 13h5l1 3h6l1-3h5" /></>,
};

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18, label }: { name: IconName | string; size?: number; label?: string }) {
  return <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
              strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round"
              role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
    {PATHS[name] ?? PATHS.document}
  </svg>;
}
