# Echo: 5-minute demo script

**Setup (before the audience arrives):** run `powershell -ExecutionPolicy Bypass -File .\demo.ps1`. Open http://localhost:3000, click the workspace switcher in the top bar, choose **Add workspace** and paste the Northwind review token key from `ECHO_REVIEW_TOKENS` in `.env`. Add the Brightwater Clinics token the same way. The switcher remembers both, and the badge next to it shows whether the token is an admin token. Every answer below has been computed once and is served from the LLM disk cache, so the live demo makes no API calls.

**If anything breaks live:** run `make restore` (or the PowerShell line that `demo.ps1` prints) to load `demo/snapshot.sql`, then reload the page.

---

## 0. First day at Northwind (40 s)

On the **Overview** page, click **"New here? Start with the company brief"** (**/onboarding**).

> "Imagine it's your first day. Echo writes you a company brief from Northwind's own records, and every sentence is a verified claim with its source."

Scroll through what Northwind does, the key decisions and *why*, who to ask about what, what's happening now, and the glossary. Open **Move the shipment event bus to Ripplestream** and click **Explore connections**. The graph shows the decision, its assumptions, who decided it, and the source documents. Click a node to see its record and quotes, and double-click to re-center.

## 0b. Overview (20 s)

Click **Overview** in the sidebar.

> "This is Northwind's memory: 157 artifacts of chat, email, meetings, docs, tickets and MongoDB records. Echo turned them into decisions, assumptions, commitments and problems. Here are the decisions that are At Risk right now, the latest forgotten fixes, and our score against a plain RAG baseline."

## 1. "Why did we decide X?" → cited answer (45 s)

Open **Ask** and type:

> **Why did we move the shipment event bus to Ripplestream?**

Leave *As of* empty. Echo answers in atomic claims. Each claim carries citations showing the source type, date, author and the exact quote (ADR-009, 2026-02-10: cheapest managed option at $0.36 per 1M events). Click a citation to open the source with the quote highlighted.

## 2. A decision turns At Risk, and the evidence that broke it (60 s)

Open **Decisions & At-Risk** and select **Move the shipment event bus to Ripplestream managed streaming** (it opens selected, or click it on the Overview page).

- **Why:** the decision, who made it and when (2026-02-10).
- **Assumptions:** the cost assumption ("stays under $0.40 per 1M events") and its status.
- **Evidence that broke it:** the 2026-07-15 Ripplestream pricing email ($0.52 per 1M events), as a citation.
- **Timeline:** decided → assumption challenged/broken on 2026-07-15.

Now set **As of = 2026-07-01** and click **Apply**. The decision is **Holding**, because nothing had broken yet. Set **2026-07-20** and it is **At Risk**.

> "Echo remembers *why* we decided, and tells us the day the reason stopped being true. Renewal is 2026-10-01, so there is still time to re-evaluate."

The same alert appears on **Monitor** as "Decision At Risk", with a link back to this view.

## 3. A forgotten fix across teams with different jargon (60 s)

Open **Similar incidents** and paste:

> **Customers are seeing "ghost ETAs" after the 2026-09-02 release: the tracking page shows ETAs for deliveries that were already rescheduled.**

Echo links it to the earlier **"Ghost ETAs after releases"** problem. The *Jargon bridge* row shows how the new wording ("inconsistent data display / tracking service") maps to the same normalized failure ("stale data / cache") as the old record. The documented old fix was **putting the release version into the ETA cache key**, with citations.

Backup example with stronger jargon contrast: *"Carrier sync workers are running out of heap memory when a large carrier sends its daily batch."* Echo matches it to "Carrier sync workers OOMKilled for the two largest carriers" (bridge: "heap memory exhaustion" ↔ "OOMKilled").

> "Different team, different words, same problem. And the fix was already written down."

## 4. Earlier as_of → a different answer (40 s)

Back on **Ask**, set **As of = 2026-07-01** and ask:

> **What price per 1M events did Ripplestream charge?**

Echo answers **$0.36 per 1M events**, citing ADR-009 (2026-02-10), because that was all it knew on July 1. Now clear *As of* and ask:

> **What does Ripplestream cost per million events?**

Echo answers **$0.52 per 1M events**, citing the newer list-price evidence. (Use these exact two wordings. Both are cached. With the identical wording, the 2026-07-01 run declines because its only claim fails verification, which is honest but less visual.) For a same-question comparison, use the **As of** picker on **Decisions** (step 2): Ripplestream is Holding on 2026-07-01 and At Risk after 2026-07-15.

## 5. A question with no evidence → Echo declines (20 s)

> **What is Northwind's parental leave policy in Japan?**

Echo shows **"Echo declines to answer"**. No claim survives verification, and an answer that only says "the evidence doesn't say" is not presented as an answer.

## 5b. Any company, same format (30 s)

In the top bar, switch to **Brightwater Clinics**. That is a second, fictional company (dental clinics in Porto, 9 artifacts: Slack, email, docs, a meeting and tickets), imported with the same command and no code changes. The Overview, Start here and Decisions pages now show only Brightwater's records. Ask *"Which autoclave vendor did we choose, and why?"* and the citations come only from Brightwater's sources. Switch back to Northwind: none of Brightwater's evidence appears there.

> "Echo isn't tuned to one dataset. Point it at any export in this format and each workspace stays isolated."

## 6. The Scoreboard (45 s): be honest

Open **Scoreboard** (the admin token is required). The stored dev run compares Echo with a vector-only RAG baseline, scored against a hidden answer key that only the eval module reads.

- **Decoys (negative controls): Echo's false-alert rate is 0%, the baseline's is 100%.** Echo stayed silent on "duplicate billing webhooks" and "web-app memory leak", where a naive matcher raised false alarms.
- **Past-fix recall: the baseline wins (50% vs 0%) in this run.** Echo's evidence gate (0.74) rejected every candidate when given the raw Slack/ticket text. Say it plainly: Echo is tuned to say nothing rather than guess. In step 3 the same engine found the right fix for natural problem descriptions.
- At Risk scenarios were not scored in this run (see FINAL_NOTES). Show them live instead: step 2's Ripplestream case is exactly scenario SCN-01 (flagged At Risk on 2026-07-15).

See [FINAL_NOTES.md](FINAL_NOTES.md#eval-results).
