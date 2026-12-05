# Echo demo: verified run

Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\demo.ps1` from a fresh PowerShell window. It is safe to run again: Northwind's 162 artifacts are left unchanged, the monitor performs a five-batch bounded pass, and the dev benchmark is opt-in with `-RunEval`. The Groq key and review tokens must be set in `.env`.

Open `http://localhost:3000`, add the Northwind and Brightwater review tokens in the workspace switcher, and use the admin token for Overview, Monitor and Scoreboard. Both workspaces are isolated.

## Verified page walkthrough

1. **Overview** (`/`): Northwind has 162 imported artifacts. The dashboard loads with current decision and monitor summaries.
2. **Start here** (`/onboarding`): the API returns the Northwind brief, 10 key decisions, 12 people, two stored brief sections, and three current at-risk items. Each displayed citation should open its source span.
3. **Decisions & At-Risk** (`/decisions`): select **Move the shipment event bus to Ripplestream managed streaming**. The date filter is verified: `As of = 2026-07-01` shows **Holding**; clear the date and it shows **At Risk**, with `risk_since = 2026-07-15`.
4. **Ask** (`/ask`), Northwind:

   - Ask: **Why did the ADR choose Ripplestream managed streaming for the shipment event bus?** The live answer cites ADR-009's roughly $120/day at 11M events/day and its under-$0.40-per-million assumption. The returned quotes opened the matching source spans.
   - Ask: **What does Ripplestream cost per million events?** The live answer cites $0.36 in ADR-009 and a later signed renewal at $0.41 per million events. All three citations opened and matched their source text.
   - Ask: **What is Northwind's parental leave policy in Japan?** Echo declines with “I don't have enough evidence to answer that.” No claims or citations are returned.

5. **Ask**, Brightwater Clinics: ask **Which autoclave vendor did we choose, and why?** The live answer names Steamline, citing the 22-minute sterilisation cycle, 40 instrument trays per day, and a 48-hour repair guarantee. All three citations opened and matched.
6. **Similar incidents** (`/analogies`): enter **Customers are seeing "ghost ETAs" after the 2026-09-02 release: the tracking page shows ETAs for deliveries that were already rescheduled.** Echo returns **Ghost ETAs after releases** with a `via: signature` bridge. Its returned citation opens to the ETA-103 source span.
7. **Connections** (`/graph?id=<decision-id>`): from the Ripplestream decision click **Explore connections**. The centered graph API response contains 8 nodes (the decision, four assumptions and three cited documents) and 11 edges. The rendered graph interaction still needs browser verification.
8. **Scoreboard** (`/scoreboard`): one stored dev run is available. It predates the Groq-only run and is historical; do not present it as a current Groq benchmark.

## Live Ask measurements

Measurements from the verified Groq run. `120b` is the main model; `20b` is the fast model. Calls marked declined are live model declines, not quota fallbacks. Times include the whole Ask request; token figures sum input and output usage recorded by Echo.

| Input | Result | Model(s) | Time | Tokens (in / out) | Citation check |
|---|---|---|---:|---:|---|
| Why did the ADR choose Ripplestream managed streaming for the shipment event bus? | Cost and volume assumptions cited | `openai/gpt-oss-120b` + `openai/gpt-oss-20b` | 3.0 s | 1,612 / 960 | 3 spans opened and matched |
| What does Ripplestream cost per million events? | $0.36 ADR price; $0.41 signed renewal | same | 20.9 s | 1,757 / 500 | 3 spans opened and matched |
| What price per 1M events did Ripplestream charge? (`As of 2026-07-01`) | Declined; historical Ask query did not return the expected $0.36 | same | 18.6 s | 3,581 / 420 | No citations |
| What is Northwind's parental leave policy in Japan? | Declined | same | 16.9 s | 3,152 / 73 | No citations |
| Which autoclave vendor did we choose, and why? | Steamline; cycle capacity and repair terms | same | 21.9 s | 1,835 / 523 | 3 spans opened and matched |
| What happened to the Pune read replica after it was approved? | Planned for mid-August | same | 14.2 s | 1,950 / 339 | 2 spans opened and matched |
| Why was the shipment event bus partitioned by carrier, and did Daniel document that rationale before leaving? (`As of 2026-08-28`) | Daniel intended to write a note; the evidence does not show it was completed | same | 2.3 s | 1,975 / 566 | 2 spans opened and matched |
| **What important rationale about Daniel holds the only rationale for per-carrier partitioning is only in historical evidence and should be captured? The bus was partitioned by carrier in Oct 2025 (ordering per carrier, partition limit 500). Only Daniel knows why; he leaves 2026-08-28.** (`As of 2026-08-28`, SCN-22) | Declined; see Known gaps | same | 16.3 s | 4,398 / 684 | No citations |

For the SCN-10 analogy request, Echo matched **Ghost ETAs after releases** with score `0.7768`; signature bridge and ETA-103 source citation were returned. The three model calls used 2,964 tokens total and took about 13.4 seconds.

## Live GitHub update

> **Status: not yet run.** This step needs `GITHUB_TOKEN`, `GITHUB_REPO` and `GITHUB_WEBHOOK_SECRET` in `.env`. The text below is the planned issue; replace this note with the observed result after the first run.

The per-carrier partition decision (PLAT-101) assumes "Current carrier count is 312, the cluster cap is 500 partitions." A new issue contradicts it:

- **Title:** `Carrier onboarding will exceed the 500-partition cap`
- **Body:** `Partnerships signed 240 new regional carriers this quarter, so we will have 552 carriers by March. With one partition per carrier on shipment-events, that is above the cluster cap of 500 partitions.`

1. Open the issue in the GitHub repository (no header line; it is a native issue).
2. The webhook delivers it within seconds (or press **Sync now** on `/sources` as an admin).
3. Open `/decisions`: the partition decision turns **At Risk**, and the alert cites the new issue with a GitHub icon and an "Open issue on GitHub" link.

## Known gaps / next steps

- The Ask **As of** price question declined, although the decision page correctly changes from Holding on July 1 to At Risk from July 15. Use the decision date filter to demonstrate the verified historical change; do not promise a historical Ask price answer.
- The Pune Ask result only reports the planned mid-August launch. It did not surface the later pause discussed on August 19.
- The natural SCN-22 paraphrase verifies that Daniel planned to document the reason and that no completed note appears in the cited evidence. It does not state the original rationale or raise a dedicated knowledge-at-risk alert. The exact SCN-22 benchmark wording declined.
- The SCN-10 analogy result's `past_fix` says to add the release version to the ETA cache key, but its returned citation is the ETA-103 issue span rather than the separate resolution-comment span. That comment exists in `tickets/github_issues.json` and should be included in analogy citations before presenting the fix as fully source-verified.
- A per-minute Groq 429 interrupted the optional dev benchmark. The stored scoreboard report predates this Groq run; label it historical. Rerun `demo.ps1 -RunEval` after rate limits reset if a fresh benchmark is needed.
- Rendered browser check (headless Edge, 1280px): on Decisions, Start here, Records and Monitor, clicking a citation opened the source with the quote highlighted in context, with no console errors. Clicking citations on a live Ask answer in the browser is still manual.
- During rate limiting, Ask returns the top relevant source citations with **AI answers paused: showing most relevant sources**. No keys are rotated or providers silently changed.
