# SPEC — Personal Job Application Pipeline

## WHAT WE ARE BUILDING
A local CLI tool that finds relevant job postings, scores them against
my profile, drafts tailored application material, and tracks outcomes.
I approve every submission. It is an assistant that removes the boring
90%, not an autonomous applicant.

## WHY IT IS BUILT THIS WAY
Mass-applying with identical material underperforms a smaller number of
tailored applications, and ATS systems dedupe and flag the former.
Target throughput: 20-30 strong applications per week. Quality of fit
and tailoring is the success metric, not application count.

## TWO SOURCE BRANCHES

Branch A — automatable, ends in an assisted submission:
  Public ATS endpoints for companies I target.
    Greenhouse  https://boards-api.greenhouse.io/v1/boards/{token}/jobs
    Lever       https://api.lever.co/v0/postings/{token}?mode=json
    Ashby       https://api.ashbyhq.com/posting-api/job-board/{token}
  Plus open job APIs and RSS (Adzuna, Remotive, Arbeitnow, WWR).
  These are public, documented, and meant to be consumed.

  AMENDED 2026-12-03 (D11) — Workday admitted, with conditions.
    Workday  POST https://{tenant}.wd{N}.myworkdayjobs.com
                  /wday/cxs/{tenant}/{site}/jobs
  Most large employers (NVIDIA, Salesforce, Adobe) run Workday, and after
  D1 removed the company-size filter they are explicitly in scope. This
  endpoint is public and unauthenticated — it is the same JSON the careers
  page itself calls — but it is UNDOCUMENTED, so it is admitted under
  stricter terms than the four above:
    - Read-only. Listings only. No submission through any undocumented
      endpoint, ever; submission stays the prefill-and-hand-over of D6.
    - A longer delay than for documented APIs: no published quota exists.
    - The schema-drift guard is mandatory, not optional. No deprecation
      notice will ever arrive for an endpoint nobody documents.
    - If it answers 403, 429 or a challenge, that source STOPS and logs.
      No User-Agent rotation, no proxy, no retrying around a block.
      Reading a public endpoint and evading a refusal are different acts,
      and the second one is out of scope for this project.

Branch B — manual, ends in a markdown file:
  LinkedIn job-alert emails delivered to my own inbox, read from a
  dedicated label over EITHER the Gmail API (preferred: OAuth, no app
  password, native label queries) OR generic IMAP (any provider), behind
  one MailboxReader interface chosen by config (D7).
  Parsed for title, company, location, and the canonical job URL.
  NO outbound request is ever made to LinkedIn — not the guest search
  endpoint, not a logged-in browser session, not a third-party wrapper.
  LinkedIn postings exist in this system only as email text I already
  received. Output is a ranked markdown file I act on by hand.

Both branches share one Posting schema, one scorer, one database.
Only the final step differs.

## PIPELINE
profile -> sources(list) -> normalize -> store -> filter -> sources(enrich)
        -> score -> tailor -> queue
        -> submit (branch A, after my approval) -> track
Each stage runs independently and is independently testable.
State lives in SQLite. Nothing is held in memory between stages.

AMENDED 2026-12-03 — two-phase fetch, forced by admitting Workday (D11).
Workday's list endpoint carries no description; the full text costs one
extra request per posting. Fetching 2,000 descriptions to then reject most
of them on title and location alone is an hour of requests spent on jobs
the free rules would have discarded. So the cheap rules run BEFORE the
expensive fetch: list -> filter -> enrich survivors -> LLM score.
`description` is already nullable, so this needs no schema change beyond a
column recording what has been enriched.

## STAGE CONTRACTS
profile    reads cv.md + target.md + voice.md; exposes a typed Profile
sources    each source returns raw records; failures are logged, never
           silent, and never abort the run
normalize  raw -> Posting(id, title, company, location, remote, url,
           source, description, posted_at, salary?, raw_hash)
           id must be stable so re-runs dedupe
store      upsert by id; never lose application history
filter     cheap rule-based rejection on title/location/years alone,
           before any description fetch or LLM call; every rejection
           logs the rule that fired
enrich     fetch full descriptions for filter survivors only
score      LLM fit score on enriched survivors; every rejection logs a
           reason
tailor     picks a REUSABLE CV variant from a small approved library and
           writes a per-application cover letter, both grounded strictly
           in cv.md. A new variant is generated only when no existing one
           fits, and joins the library once approved (D9).
queue      CLI review: show fit, gaps, angle; approve / skip / defer
submit     branch A only, one at a time, after explicit approval
track      status, follow-up dates, outcomes; reads the LinkedIn md
           checkboxes back into the DB

## HARD CONSTRAINTS
- No fabricated experience. Every claim traces to cv.md. If I don't
  meet a requirement, say so; don't invent it.
- No submission without my explicit per-application approval.
- Secrets in .env only, gitignored. CV and application history never
  committed to a public repo.
- Rate limit every outbound request; honest User-Agent.
- Never claim a test, fetch, or run happened unless it actually did.

## STACK
Python 3.11+ · SQLite · Pydantic · httpx · Click (CLI) · Claude API for
score + tailor only. No web UI until the core works. Flag disagreement
with these choices explicitly; don't substitute silently.

## BUILD ORDER
1. Posting schema + normalize + SQLite store  <- everything depends on this
2. Greenhouse + Lever + Ashby fetchers
3. Rule-based filters (cheap rejection before any LLM call)
4. IMAP reader + alert-email parser -> same Posting schema
5. LLM fit scoring
6. LinkedIn markdown digest
7. Tailoring
8. Approval queue + submission
9. Tracking + follow-ups

## DEFINITION OF DONE FOR EACH STAGE
Runs from the CLI. Has tests that exercise at least one real fixture.
Logs what it did. Fails loudly. I can inspect its output without
reading code.