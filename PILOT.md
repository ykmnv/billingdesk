# BillingDesk: 30-day founder pilot plan

**Hypothesis:** US bookkeeping firms that prepare monthly progress billing for
several commercial electrical subcontractors will pay for a recurring review across
clients, because the second month is cheaper than the first: mappings, owners and
earlier explanations are already there.

**Decision rule (initial, not proof of growth):** by day 30, **three paid pilots**
and, at their next cutoff, **two renewals**. Fewer means change the segment, the
offer or the problem before building anything else. Meeting the rule means the
offer is worth testing further, not that demand is proven.

Integrations are **not** in scope until this is validated.

## Weeks

| Week | Focus | Output |
| --- | --- | --- |
| 1 | List 40 firms that already do progress billing (AIA G702/G703, construction bookkeeping niches, NECA/ABC chapter directories, construction accounting communities). Send outreach. | 15 interviews booked |
| 2 | Interviews 1–10. Ask to see how they checked the last billing cycle. | Notes in feedback log; 3–5 pilot offers |
| 3 | Interviews 11–15. First pilot imports with redacted or sample exports, then real ones per DATA_HANDLING.md. | 3 paid pilots started |
| 4 | Support each pilot through a real cutoff. Measure. Ask for renewal at the next cutoff. | Metrics table, go/no-go |

## Interview guide (15 firms)

Ask to *see*, not to hear about:

1. Show me how you checked your last billing cycle for one client. What files did you open?
2. Which exports exist today for approved changes and for billing lines? From which systems? How long does it take to get them?
3. Tell me about the last approved change that was missed or billed wrong. How was it found? Who followed up? How long did it take?
4. Who is the project manager you ask, and how do you ask (email, meeting, phone)?
5. How much time per client per month goes into this check? Who does it?
6. How many clients do you do this for? How many contracts per client?
7. What would make you stop using a tool like this after one month?

With permission, collect **redacted** example exports (client names and amounts replaced).

## Offer

* **$149, one month, up to five clients.** Includes a setup call and help with the first import.
* Test **$299** (up to 15 clients) **only** with firms that have more than 10 active progress-billing clients.
* No annual contracts, no discounts for logos or testimonials.

## Metrics (per pilot firm)

| Metric | How measured |
| --- | --- |
| Time to first review | Signup → first confirmed import (snapshot `confirmed_at`) |
| Import preparation time | Ask: minutes to produce both exports; count mapping edits |
| Confirmed useful findings | Findings the bookkeeper marked useful in the feedback log |
| False alarms | Findings the bookkeeper says were wrong or noise, with the reason |
| Repeat use at next cutoff | Second confirmed snapshot within 7 days of the next cutoff |
| Paid renewals | Second payment |

Keep **actual amounts billed after a question** separate from **possible balances
flagged**. Only the first is evidence of recovered revenue, and only if the firm
confirms it was caused by the question. Never report flagged balances as savings.

**If exports are unavailable or need too much cleanup** (for example more than 30
minutes per client, or no export for billing lines), stop and investigate that
problem first: which systems, which reports, who owns them. Don't expand product scope until then.

## Outreach draft (do not send without review)

> Subject: How do you check change orders against the monthly billing?
>
> Hi {first name},
>
> I'm building a small tool for bookkeepers who prepare monthly progress billing
> for electrical subcontractors. It compares the approved change log with the
> billing lines and lists the few items worth asking the PM about before cutoff.
>
> I'm not selling anything on this call. I'd like 25 minutes to see how you checked
> your last billing cycle, which exports you had, and what slipped through.
> Happy to share what I learn from other firms.
>
> Would {two specific times} work?
>
> {name}

## Demonstration script (10 minutes)

1. **Home page (30 s):** the headline and the live October example. "This is fictional data calculated from two CSVs."
2. **Review a sample job → October (2 min):** $7,300 of positive balances, $200 above approval, $650 without an approved change, never netted. Point out that pending 011 is not evaluated.
3. **Open 007 (2 min):** two source rows (rows 2 and 5 of the billing file), the arithmetic, and the question "Is the remaining $4,500 scheduled for a later application?" for Dana Whitfield. Add a note.
4. **Switch to November 30 (2 min):** positive balance $4,500; 008 resolved by the new $2,800 line; 007 carried forward with October's note.
5. **Meeting sheet and email draft (1 min):** printable, editable, never sent.
6. **Ask (2 min):** "If you'd had this at your last cutoff, which client would you have run first? What would the exports look like?"

## Feedback log

| Date | Firm (code) | Clients | Exports available | Prep minutes | Useful findings | False alarms (why) | Next cutoff used? | Paid? | Renewed? | Notes |
| --- | --- | ---: | --- | ---: | ---: | --- | --- | --- | --- | --- |
| | | | | | | | | | | |
