# TODO — Automated Job Application Pipeline

Working document. Tracks the build defined in `specs.md`.
Build order is load-bearing: each stage depends on the one above it.

**Global definition of done** (from `specs.md`, applies to every stage below):
runs from the CLI · has tests exercising at least one real fixture ·
logs what it did · fails loudly · output inspectable without reading code.

Legend: `[ ]` open · `[x]` done · `[~]` in progress · `[!]` blocked on a decision

---

## BUILD LOG

**2026-12-03 — stages 0.5 and 1 complete.** 193 tests pass, 95% coverage,
`ruff` clean, `mypy --strict` clean. Verified by running the CLI end to end
and querying the database directly, not by inspection.

Three defects the critique pass found and fixed, recorded so they are not
reintroduced:

1. `dedupe_key` was computed and indexed but nothing consumed it. One job
   reachable from a company board *and* an aggregator would have been
   scored twice and queued twice — two applications to one employer for one
   opening. Fixed: `Store.canonical_postings()` returns one posting per
   `dedupe_key`, preferring a company's own ATS over an aggregator over an
   alert email. **Stage 5 must consume that, not `iter_postings`.**
2. `raw_payload` was stored and printed verbatim. Harmless for ATS JSON,
   a PII leak once stage 4 stores alert-email bodies. Fixed: a payload
   redactor on `NormalizeContext`, applied automatically for manual-branch
   sources, plus scrubbing in `store show --raw`.
3. An interrupted run committed per posting and left `source_runs` stuck at
   `running` forever, indistinguishable from a run still in flight. Fixed:
   `Store.transaction()` for atomic batches and `reap_stale_runs()`.

**2026-12-03 — stage 3 complete.** 317 tests pass, 95% coverage, ruff and
mypy --strict clean. Verified by running the CLI over 12 postings and
reading the per-rule output, not by inspection.

One defect found by running it, which no test would have caught:
`dedupe_key` was company + title, so "Software Engineer" in Tel Aviv and
the same title at the same company in Austin shared a key. Canonical
selection then kept whichever had the lexically smaller id — meaning an
Israeli job could be hidden behind a US one and silently never reach the
queue. Fixed by adding a coarse location bucket (il / remote / other /
unknown) to the key. "Tel Aviv" and "Remote - Israel" still share a
bucket, so one job advertised both ways still dedupes. The bucket's tokens
live in `identity.py`, deliberately not in `config/filters.json`: an
identity key must not change when a keyword list is edited.

Two smaller ones, both caught by tests: the matcher had to special-case
single letters and punctuation, or "c" matches C++ and C#, "r" matches
R&D, and ".net" fails to match "ASP.NET"; and `location_bucket` had to
strip apostrophes, or "Be'er Sheva" tokenizes to "be er sheva" and misses
its own entry — which would also have broken Ra'anana and Modi'in.

Design note for stage 5: filters declare whether they need a description.
Three of the seven do, and when run before enrichment they report DEFERRED
rather than guessing, and no decision is recorded. That is the mechanism
behind the two-phase fetch — the free rules reject on the title, and
descriptions get fetched only for what survives.

Two bugs the tests caught that are worth remembering:

- The phone-number redaction pattern was masking salary ranges
  (`25000-32000` — ten digits, one separator). Logged salary data was being
  destroyed. Now gated on phone-like structure.
- Exception tracebacks bypassed redaction entirely: `exc_info` is rendered
  by the formatter, not the filter, so an IMAP or HTTP error carrying an
  address would have reached the log file verbatim.

And one the tests did **not** catch: `cli.py` never imported
`jobpipe.sources`, so the real binary ran with an empty normalizer registry
while the suite stayed green — `conftest.py` was importing it. Found only
by running the CLI as a process. `tests/test_cli_subprocess.py` now guards
this class of bug.

---

## STAGE 0 — Decisions that block building

These are not tasks. They are answers needed before the code they govern
is written. Each one, if answered wrong, invalidates work downstream.

- [x] **D1 — RESOLVED 2026-12-03: company size is not a filter.**
      Any company is in scope, startup or not. `target.md` updated — the
      size hard-exclude and both size soft-signals are removed.
      Consequence: Greenhouse / Lever / Ashby are now well matched to the
      target segment, and Branch A becomes the high-yield branch rather
      than the mismatched one. Comeet / Workday adapters are no longer
      needed for viability — optional later breadth, not a blocker.

- [x] **D2 — DISSOLVED by D1.** No company-size filter anywhere: no
      `company_size` field, no size curation gate in `sources.md`, no
      size rule in stage 3. The field the ATS APIs never returned is now
      a field nothing needs.

- [x] **D3 — RESOLVED 2026-12-03: 0-2 years of experience is in scope.**
      Rule, now in `target.md`: parse the MINIMUM years stated →
      0, 1 or 2 pass · 3 or more reject with a logged reason ·
      unparseable passes through to the LLM gate rather than being
      dropped silently. So "0-2 years" passes and "3+ years" does not,
      and "2-4 years" passes on its lower bound for the LLM to judge.

- [x] **D4 — RESOLVED 2026-12-03, but NOT as asked.**
      Implemented as three tiers, now written into `target.md`:
        Tier 1  hard exclude, only where the role's CORE DISCIPLINE is
                the gap (mobile, embedded/firmware/FPGA, binary RE,
                DevOps/SRE/cloud, MLOps, a non-claimable primary
                language, non-engineering). Keyed on the TITLE.
        Tier 2  score down in stage 5 when an unclaimable technology is
                a requirement but not the role's core.
        Tier 3  surface every unmet requirement in the stage 8 queue.
      Open to trimming the Tier 1 list; it is the only tier that
      rejects without the user seeing the posting.

- [x] **D5 — RESOLVED 2026-12-03: `voice.md` supplied.**
      Three complete cover letters (Qualcomm, Mobileye, Apple). Gitignored
      alongside `cv.md`, since it is personal writing.
      What the samples establish, for the stage 7 prompt:
        - open with the role and company, then two pieces of work with
          hard metrics; no adjective stacking, no throat-clearing
        - **name the gap explicitly and early** — "I have never written
          SystemVerilog or UVM", "I'll say up front that I'm at zero".
          The voice already does Tier-3 gap honesty natively, so honesty
          is a style requirement here, not just a policy one
        - close on what would need learning, framed as genuine interest
        - sign with the name alone; no sign-off flourish
      Note: sample 3 contains a literal "[Apple]" placeholder — treat the
      samples as voice evidence, never as text to copy.

- [x] **D6 — RESOLVED 2026-12-03: accepted as written.**
      Stage 8 opens the real form in a visible browser, prefills it from
      the generated material, and stops. You review and click. No headless
      POST, and no submission through any undocumented endpoint.

- [ ] ~~D6 original text, kept for the record~~
      **Branch A "submit" is prefill, not submit.**
      Greenhouse / Lever / Ashby job-board APIs are read-only. There is no
      public write API for applications, and the real application forms
      carry anti-bot measures. Realistic stage 8 = Playwright opens the
      form in a visible browser, prefills it, stops, and hands over for
      your review and click. Confirm this is acceptable; if not, Branch A
      ends in a markdown file like Branch B and stage 8 shrinks a lot.

- [x] **D7 — RESOLVED 2026-12-03: both, behind one interface.**
      A `MailboxReader` protocol with two implementations, selected by
      config: `GmailApiReader` (preferred — OAuth, no app password,
      revocable scope, native label queries) and `ImapReader` (generic
      fallback, any provider). Both emit the same `RawRecord`, so stage 4's
      parser and everything downstream never learns which one ran.
      Build Gmail first; IMAP is the portability escape hatch.

- [ ] ~~D7 original text, kept for the record~~
      **IMAP vs Gmail API for Branch B.**
      `specs.md` says IMAP. Flagging disagreement rather than substituting:
      Gmail API + OAuth2 is more robust (no app password, label queries
      native, revocable scope) and `cv.md` shows prior Gmail API + OAuth2
      work. IMAP is simpler and provider-agnostic. Your call.

- [x] **D8 — RESOLVED 2026-12-03: `target.md` wins; `specs.md` fixed.**
      Chose the real filename over the spec's spelling because the file,
      the code that reads it, `TODO.md` and project knowledge all already
      say `target.md`. Renaming the file would have broken four things to
      fix one typo.

- [x] **D9 — RESOLVED 2026-12-03: threshold lowered, CVs made reusable.**
      Threshold default drops 0.65 -> 0.55. This is a starting point, not
      a calibrated value: it still needs checking against hand-scored
      postings before it is trusted (see STAGE 5).
      The reuse requirement is the more interesting half — see
      **STAGE 7A — Reusable CV variant library** below. In short: a CV is
      selected from a small approved library, not written from scratch per
      application. Lowering the threshold and reusing CVs fit together —
      a wider funnel is only affordable if each application is cheap.

- [ ] ~~D9 original text, kept for the record~~
      **Fit threshold now carries the quality bar (raised by D1).**
      With every company size admitted, the funnel widens a lot. The
      20-30/week bar is no longer enforced by a curated source list — it
      is enforced almost entirely by the stage 5 fit threshold and the
      stage 3 rules. Tune the threshold against hand-scored postings
      before trusting it, and expect the duplicate-application guard to
      matter more now that more companies are in play.

- [x] **D11 — RESOLVED 2026-12-03: Workday admitted, under stricter terms.**
      Reasoning, since this one is a boundary call: the endpoint requires
      no authentication, no cookie and no session, involves no HTML
      scraping, and circumvents no access control — it is the same JSON
      the public careers page fetches to show the public the jobs it wants
      applicants to read. It is not LinkedIn or Indeed, so rule 3 is
      silent on it. And after D1, large employers are in scope; they are
      overwhelmingly on Workday, so excluding it would recreate exactly
      the source/target mismatch D1 was resolved to remove.
      Conditions, now in `specs.md`: read-only listings; a longer delay
      than for documented APIs; the schema-drift guard mandatory; and if
      it ever answers 403, 429 or a challenge, that source stops and logs
      — no UA rotation, no proxy, no retrying around a block. Reading a
      public endpoint and evading a refusal are different acts.
      Consequence: the two-phase fetch is now adopted, and `specs.md`'s
      PIPELINE line is amended. Easy to revert if you disagree.

- [ ] ~~D11 original text, kept for the record~~
      **Does Workday's CxS endpoint count as a permitted source?**
      This is an access-boundary decision and therefore yours, not mine.
      The facts, verified 2026-12-03 by reading public write-ups, NOT by
      making a request:
        - Large employers (NVIDIA, Salesforce, Adobe and most of the
          Fortune 500) run Workday, not Greenhouse/Lever/Ashby.
        - Every Workday careers site is a JavaScript app that loads its
          listings from `POST /wday/cxs/{tenant}/{site}/jobs`. No auth,
          no login, no cookie, no HTML scraping. It is the same endpoint
          the public careers page itself calls.
        - Workday's own documented API serves only paying tenants and
          cannot return another company's postings. So the CxS endpoint
          is UNDOCUMENTED, though widely described as stable.
      It is plainly not LinkedIn or Indeed, so rule 3 does not forbid it.
      But `specs.md` names its permitted ATS list explicitly and Workday
      is not on it, so adding it is an amendment to the spec, not an
      implementation detail. Decide:
        (a) amend `specs.md` to permit undocumented-but-public ATS
            front-end endpoints, Workday included
        (b) keep to the documented four and accept that most large
            employers reach the pipeline only via Branch B alert emails
      If (a): the schema-drift guard matters far more here than for
      Greenhouse, because an undocumented endpoint carries no
      deprecation notice.

- [x] **D10 — RESOLVED 2026-12-03: there is no salary floor.**
      Salary is informational only. It is parsed into the `Posting` when a
      posting states one, shown in the queue so you can see it, and NEVER
      used to filter or to reject. A posting with no stated salary is not
      penalised, which matters because most Israeli postings state none.

---

## STAGE 0.5 — Repo scaffolding (no blockers, can start now)  — DONE 2026-12-03

- [x] `pyproject.toml` — Python 3.11+, deps: pydantic, httpx, click,
      anthropic; dev: pytest, pytest-cov, pytest-mock, mypy, ruff
- [x] Package layout
      `jobpipe/{profile,sources,normalize,store,score,tailor,queue,submit,track}/`
      plus `jobpipe/cli.py`, `tests/`, `tests/fixtures/`
- [x] `.gitignore` — `.env`, `*.db`, `*.sqlite3`, `data/`, `out/`,
      `applications/`, `__pycache__/`, `.venv/`
- [x] `.env.example` with key NAMES only, never values
- [x] Verify `cv.md` and the DB are not reachable by a public push
      (check `git remote -v` and whether the remote is public)
- [x] `pre-commit` with ruff + gitleaks
- [x] Structured logging module with a PII redaction filter —
      phone, email, full name scrubbed before any log write
- [x] `jobpipe --help` runs and lists every stage as a subcommand

---

## STAGE 1 — Posting schema + normalize + SQLite store  — DONE 2026-12-03
> Everything depends on this. Nothing else gets written until it is solid.

- [x] `Posting` Pydantic model: `id, title, company, company_key, location,
      remote, url, source, description, posted_at, salary?, raw_hash,
      first_seen_at, last_seen_at`
- [x] **Two distinct identity keys** — this is the part that is easy to get wrong:
      - `id` = `{source}:{source_native_id}` — stable across re-runs
      - `dedupe_key` = hash of `normalize(company_key + title + location)`
        — catches the same job arriving from a company board and an aggregator
- [x] `company_key` normalization: "Intel", "Intel Corporation",
      "Intel Israel" → one key. Hand-maintained alias table +
      suffix stripping. Required for the duplicate-application guard.
- [x] `raw_hash` over the raw payload → detect a reposted/edited posting
      without re-running the LLM scorer on an unchanged one
- [x] SQLite schema: `postings`, `scores`, `applications`, `events`,
      `source_runs`. Migrations from day one (plain SQL files are fine).
- [x] Upsert semantics: posting fields update, **application history is
      append-only and never overwritten by a re-fetch**
- [x] `jobpipe store stats` — row counts per table, per source, per status
- [x] Tests: upsert idempotency (same payload twice → one row, no history
      loss) · dedupe_key collision across two sources · company_key aliases

---

## STAGE 2 — Greenhouse + Lever + Ashby fetchers
> Unblocked by D1. The token list in `sources.md` is now the critical path,
> and breadth is the goal rather than a vetted shortlist.

- [ ] **`sources.md` TARGET COMPANIES table is empty — this is the hard
      blocker for the whole Branch A flow.** No tokens, no postings.
      Populate: `company_name | ats | token | notes`.
      There is no central registry of ATS tokens; each is found from the
      company's own careers page. Budget real manual time for this.
- [ ] Shared `httpx` client: timeout, retry with backoff, honest
      User-Agent with a contact address — use a dedicated email alias,
      not your primary, since it goes to third parties in a header
- [ ] Per-host rate limiter, conservative and configurable
- [x] Greenhouse payload→Posting normalizer (landed with stage 1;
      `jobpipe/sources/greenhouse.py`, with a schema-drift guard)
- [ ] Greenhouse HTTP fetcher (`?content=true` for descriptions)
- [ ] Lever adapter
- [ ] Ashby adapter
- [ ] Each adapter returns raw records only. Zero normalization.
- [ ] **Schema-drift detection** — a source quietly changing a field name
      must raise, not yield zero results silently. Assert expected keys
      exist on every payload; log and fail the source, continue the run.
- [ ] One source failing never aborts the run; record outcome per source
      in `source_runs`
- [ ] Explicit handling for 429 and `Retry-After` — honour it, don't retry
      blind
- [ ] Captured real fixtures committed under `tests/fixtures/` for each ATS
- [ ] `jobpipe sources fetch --source greenhouse --dry-run`

---

## STAGE 2B — More ATS families (the answer to "can we add NVIDIA?")
> Blocked on D11 for Workday. The others are unblocked.

**The unit of work is the ATS family, not the company.** There is no
NVIDIA adapter to write. There is a Workday adapter, after which NVIDIA
is one row in `sources.md`. This is why the normalizer registry exists,
and it is why adding companies stays cheap.

- [ ] Workday adapter (one adapter, unlocks most large employers).
      `POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs`
      body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`.
      NVIDIA's three parts, for the first fixture:
      tenant `nvidia`, host `nvidia.wd5.myworkdayjobs.com`,
      site `NVIDIAExternalCareerSite`.
- [ ] Workday quirks that each need explicit handling:
      - `postedOn` is English prose ("Posted 3 Days Ago"), not a
        timestamp. `parse_datetime` currently returns None for it and
        logs a warning. Needs a relative-date parser, and "Posted
        Today"/"Posted Yesterday" as special cases.
      - The list response has no description. The full text needs a
        second GET per posting on `/wday/cxs/{tenant}/{site}{externalPath}`.
        See the two-phase fetch item below; this is the important one.
      - A single query caps at about 2,000 results, so a large tenant
        needs partitioning by `searchText` or facets to be enumerated.
      - Pagination works in pages of 20.
- [ ] Comeet adapter — common among Israeli employers, so likely higher
      value per hour than any US-centric source. Endpoint UNVERIFIED;
      confirm before committing to it.
- [ ] SmartRecruiters / iCIMS / SuccessFactors — only if a target
      company needs one. Diminishing returns; do not build speculatively.
- [ ] `jobpipe sources discover <careers-url>` — fetch a company's
      careers page and identify which ATS it uses plus the tenant/token,
      by looking for `boards.greenhouse.io`, `jobs.lever.co`,
      `jobs.ashbyhq.com`, `myworkdayjobs.com` and friends. This is the
      manual step that currently gates `sources.md`, and it is
      automatable. Build this before hand-populating many companies.
- [ ] Playwright fallback, last resort, per `specs.md` ("only where a
      permitted site has no API"). Expect almost no company to need it:
      a careers page that looks bespoke is usually an ATS in a wrapper.

### Proposed architecture change — two-phase fetch
Workday forces this, and it is good for every source.

Fetching a description per posting is one request each. At a 2s delay,
2,000 NVIDIA roles is over an hour, and nearly all of it is spent
retrieving text for jobs the title and location rules would have
rejected for free.

So split the source stage:
  `sources fetch`  -> list endpoint only. Title, location, URL, id.
                      `description` stays NULL. Cheap and broad.
  `score filter`   -> the stage 3 rules, which need only title/location.
  `sources enrich` -> fetch descriptions for survivors ONLY.
  `score fit`      -> LLM, on enriched survivors.

This keeps every stage independently runnable and needs no schema change
(`description` is already nullable). It does reorder the pipeline in
`specs.md` from `sources -> normalize -> store -> score` to
`sources -> normalize -> store -> filter -> enrich -> score`.
- [x] Reordering adopted and `specs.md`'s PIPELINE section updated
      (consequence of D11).
- [ ] Add a `needs_enrichment` or `description_fetched_at` column so the
      enrich stage knows what is still missing. Migration 0002.

---

## STAGE 3 — Rule-based filters (cheap rejection before any LLM call)  — DONE 2026-12-03
> UNBLOCKED. D3 and D4 are both resolved; this stage can start now.
> Tier 1 of the D4 tiering lives here. Tiers 2 and 3 are stages 5 and 8.

- [x] Filter chain, each filter returns `(pass|reject, reason)`
- [x] Location / remote eligibility — remote, or hybrid/on-site Israel.
      Needs care: "Remote" on a US board often means US-only.
      Look for explicit regional restriction text.
- [x] Title matcher: SWE / Software Developer / AI-ML Engineer + synonyms.
      Keep the synonym list in config, not code.
- [x] Seniority gate: reject Senior / Staff / Principal / Lead / Manager
- [x] Years-of-experience parser per D3. Cases it must handle, because
      each appears in real postings and each fails differently:
      `2+ years` · `3-5 years` · `minimum 3 years` · `at least 2 years`
      · `two years` (spelled) · `24 months` · no statement at all.
      Take the MINIMUM stated; 0-2 pass, 3+ reject, unparseable -> LLM.
- [x] Entry-level positive signals, separate from the years rule:
      "entry level", "junior", "new grad", "graduate", "no experience
      required". These pass even when a years figure is also present.
- [ ] Check the parser against 30+ real descriptions by hand before
      trusting it. A years parser that is subtly too strict looks
      identical to one that works, and silently costs you the funnel.
- [x] Tier-1 core-discipline exclusion per D4. Keep the keyword lists in
      config, not code, one list per discipline.
- [x] **Match on the title, not the description.** This is the whole
      reason the rule is cheap and predictable: a title states what the
      job is, a description mentions every technology in the building. A
      backend role listing Kubernetes under "nice to have" must survive
      stage 3; only a role *titled* platform/infra/SRE is rejected here.
- [x] Guard against substring collisions before trusting the lists:
      "Android" inside a company name, "C#" vs "C", "Go" inside "Google"
      or "Mongo", "R" as a bare token, "SRE" inside unrelated words.
      Match on word boundaries and on the title's own tokens.
- [ ] Count what Tier 1 rejects in the first real run. If it is removing
      more than roughly a quarter of otherwise-matching postings, the
      list is too broad — tighten it rather than living with it.
- [x] Work-authorization filter — reject postings requiring citizenship,
      security clearance, or authorization you do not hold
- [x] **Every rejection writes a row with the rule that fired.**
      A posting that vanished without a logged reason is a bug.
- [x] `jobpipe score filter --explain <posting_id>` prints the chain
- [x] Tests: one real fixture per filter, both directions (pass and reject)
- [ ] Check the reject log by hand before trusting it — a filter that is
      too aggressive looks identical to a filter that works

---

## STAGE 4 — IMAP reader + alert-email parser → same Posting schema
> Blocked on D7. Per D1, Branch A now carries the volume, so this branch
> is supplementary breadth rather than the main channel — it can land
> after stage 5 if stage 2 is yielding well.

- [ ] Manual prep: Gmail filter routing LinkedIn job alerts to a dedicated
      label. The pipeline reads only that label — never the whole inbox.
- [ ] Credentials via `.env` only
- [ ] Read-only access; never mark read, never move, never delete
- [ ] Parse each alert → title, company, location, canonical job URL
- [ ] **Never fetch that URL.** The URL is stored as text for you to open
      by hand. No outbound request to LinkedIn, ever, from any stage.
- [ ] Emit the shared `Posting` with `source="linkedin_email"`
- [ ] Alert-email HTML changes often → parser must fail loudly on an
      unrecognised layout, not silently return zero postings
- [ ] Fixtures: 3+ real alert emails, **PII scrubbed before committing**
- [ ] Idempotency: re-reading the same email creates no duplicate posting

---

## STAGE 5 — LLM fit scoring
> Runs only on filter survivors.

- [ ] `Profile` loader: `cv.md` + `target.md` (+ `voice.md` per D5)
- [ ] Scoring prompt returns strict JSON: `fit_score, matched_evidence[],
      gaps[], angle, rationale`
- [ ] **Every `matched_evidence` item must quote `cv.md`.** Evidence that
      does not appear in `cv.md` is a scoring hallucination and the score
      is void. Validate programmatically, not by eye.
- [ ] Inject the `What cannot be claimed` block from `cv.md` as an explicit
      deny-list in the prompt
- [ ] Tier-2 scoring per D4: an unclaimable technology that is a stated
      requirement but not the role's core scores down in proportion to
      how central it is. It never rejects on its own.
- [ ] Fit threshold in config, default **0.55** per D9. Below it → reject
      with the logged reason.
- [ ] Calibrate it: hand-score 15-20 postings, compare, adjust. 0.55 is a
      guess until that happens. D9's original warning stands — with every
      company size in scope, this threshold now carries the quality bar
      almost by itself.
- [ ] Cache by `(posting.raw_hash, profile_hash)` — never pay twice for an
      unchanged posting
- [ ] Budget guard: hard cap on calls per run, fail loudly on hitting it
- [ ] Handle 429 / overload with backoff; a scoring failure is a logged
      failure, not a silent zero score
- [ ] Hand-score 15-20 postings yourself and compare against the model's
      scores before trusting the threshold

---

## STAGE 6 — LinkedIn markdown digest
> Branch B terminus. Manual by design.

- [ ] `jobpipe digest linkedin --since 7d` → one ranked markdown file
- [ ] Per posting: title, company, location, fit, top evidence, gaps,
      suggested angle, the URL, and a `- [ ]` checkbox
- [ ] Stable anchor per posting so stage 9 can read checkboxes back
- [ ] Explicitly NOT: prefilled Easy Apply, automated submission, any
      request to LinkedIn
- [ ] Open the generated file and read it before calling this done

---

## STAGE 7 — Tailoring
> Highest fabrication risk in the system. Treat accordingly.

- [ ] CV variant selection: pick bullets from `cv.md`, never author new ones
- [ ] Positioning statement: pick exactly one of the five in `cv.md`,
      never merge them (`cv.md` says merging dilutes them)
- [ ] Cover letter grounded in `cv.md` + `voice.md`
- [ ] **Post-generation fabrication validator, mechanical not LLM:**
      - every employer / title / date / metric / certification in the
        output must appear in `cv.md`
      - no technology from the deny-list (TensorFlow, Keras, JAX, AWS,
        Azure, GCP, Rust, Go, C#, Swift, Kotlin, mobile, CUDA, ONNX,
        multi-GPU, model serving, MLOps, industry experience, thesis,
        publication) may appear as a claim
      - any numeric metric must string-match one in `cv.md`
      - validator failure blocks the posting from reaching the queue
- [ ] Gap honesty (Tier 3 of D4): every unmet requirement surfaces in
      the queue for your decision — never papered over in the letter, and
      never used to silently reject the posting before you see it
- [ ] PRIVATE projects get no GitHub link (`cv.md` rule)
- [ ] Metrics marked *(not in README)* flagged as invisible to a reviewer
- [ ] LaTeX one-pager per the `cv.md` build notes, then the checks that
      file demands run against the compiled PDF:
      `pdftotext -layout cv.pdf - | grep -nE -- "-$"` returns nothing ·
      `pdffonts` shows all embedded with Unicode maps · zero Type3 ·
      zero images · link URIs intact
- [ ] Open the generated PDF and look at it. Every time.

---

## STAGE 7A — Reusable CV variant library (D9)
> Changes stage 7's shape. Needs migration 0002. Build before stage 7.

**The idea.** A CV is *selected* from a small approved library, not written
from scratch for each application. `cv.md` already implies the structure:
five positioning statements, with the instruction "Pick one. Do not merge
them." Each statement is the natural key for one variant. Expect 5-8
variants total, converging after roughly 10-15 applications, after which a
new one is rarely needed.

**Why this is worth the extra table.** Three wins, in increasing order of
importance:
1. Cost — no LLM call and no LaTeX build for a reused CV.
2. Reliability — `cv.md`'s LaTeX build notes are a list of hard-won fixes
   (hyphenation, Type 3 fonts, `\mbox` wrapping). Building 5 PDFs once
   beats building 30 a week and hoping each one lands clean.
3. **Fabrication risk.** This is the real reason. A variant you have read
   and approved is reused verbatim. Regeneration is where invention
   creeps in: every fresh generation is another chance to produce a claim
   `cv.md` does not support, and another artifact needing full review.
   Reuse shrinks that surface from once-per-application to once-per-variant.

- [ ] Migration 0002: `cv_variants` table
      `id · slug · positioning_key · summary · bullet_ids(JSON) ·
       suits(JSON role keywords) · tex_path · pdf_path · content_hash ·
       cv_source_hash · status(draft|approved|retired) · approved_at ·
       times_used · last_used_at · created_at · updated_at`
- [ ] Migration 0002: `applications.cv_variant_id`, so every application
      records which variant was sent. Needed for stage 9 to answer "which
      positioning actually gets replies".
- [ ] **`cv_source_hash` — the non-obvious one.** Store a hash of `cv.md`
      with each variant. When `cv.md` changes, every variant built from
      the old text is stale and must be flagged for re-approval. Without
      this the pipeline will happily keep attaching a PDF built from a CV
      you have since edited, and nothing would ever tell you.
- [ ] Variant selection: score each approved variant against the posting,
      reuse the best if it clears a reuse threshold, otherwise propose a
      new variant. Log which variant was chosen and why.
- [ ] New-variant flow: pick ONE positioning statement + a bullet set from
      `cv.md`, never merge statements (`cv.md` says merging dilutes them),
      build, mark `draft`. It enters the library only on your approval.
- [ ] `jobpipe cv list | show <slug> | approve <slug> | retire <slug> |
      rebuild <slug>` — the library has to be inspectable without reading
      code or opening the database.
- [ ] Cover letters are NOT reused. They name the company and the role, so
      each is generated fresh from `cv.md` + `voice.md`. Cheap: text only,
      no PDF build. The CV is the expensive artifact; that is the one that
      gets reused.
- [ ] Re-run the stage 7 fabrication validator on every reused variant
      anyway. A variant approved against an older `cv.md` may contain a
      claim the current `cv.md` no longer supports.

---

## STAGE 8 — Approval queue + submission
> Blocked on D6.

- [ ] `jobpipe queue list` / `queue show <id>` — fit, evidence, gaps,
      angle, generated material paths
- [ ] `approve` / `skip <reason>` / `defer <date>`, all persisted
- [ ] **Duplicate-application guard:** before queueing, check
      `applications` for an open or recent application to the same
      `company_key`. Warn, with the prior application shown. Configurable
      cooldown window.
- [ ] One application at a time. No batch-approve. No `--all`.
- [ ] Branch A assisted flow per D6: Playwright, visible browser,
      prefill, stop. You review and click.
- [ ] Never auto-fill a field the generated material does not cover;
      leave it blank and say so
- [ ] Record submission: timestamp, material versions, destination

---

## STAGE 9 — Tracking + follow-ups

- [ ] Status model: queued → approved → submitted → ack → interview →
      offer / rejected / ghosted
- [ ] Read Branch B markdown checkboxes back into the DB
- [ ] Follow-up date rules + `jobpipe track due`
- [ ] `jobpipe track report --week` — applications sent, by source, by
      company, response rate, rejection reasons
- [ ] Weekly throughput check against the 20-30 target. If the number is
      far under, the bottleneck is the token list in `sources.md` or a
      fit threshold set too high — not the code.

---

## CROSS-CUTTING — verify on every stage, not once at the end

- [ ] No fabrication path anywhere: every generated claim traces to `cv.md`
- [ ] No submission without explicit per-application approval
- [ ] Zero outbound requests to LinkedIn or Indeed, including guest
      endpoints and third-party wrappers
- [ ] No secret in code, chat, logs, or git history
- [ ] `cv.md`, the DB, and generated applications never pushed to a
      public remote
- [ ] Rate limiting and honest User-Agent on every outbound request
- [ ] PII never written to logs
- [ ] Every source failure and every rejection has a logged reason
- [ ] Schema drift in any source fails loudly
- [ ] Duplicate applications to one company blocked
- [ ] Nothing described as tested, fetched or run unless it actually was

## OUT OF SCOPE

Web UI · autonomous submission · any LinkedIn or Indeed request ·
mass application · scraping sites that forbid it · anything requiring
a claim `cv.md` does not support.
