# Automated Job Application Pipeline

A local CLI that finds relevant job postings, scores them against my
profile, drafts tailored application material, and tracks outcomes.
**I approve every submission.** It removes the boring 90%; it is not an
autonomous applicant.

See `specs.md` for the design, `TODO.md` for build state, `target.md` for
what counts as a match.

## Hard rules this code is built around

1. **No fabricated experience.** Every claim in generated material traces
   to `cv.md`. If a requirement is unmet, it is surfaced, not invented.
2. **No submission without explicit per-application approval.** There is
   no batch-submit mode and there will not be one.
3. **No outbound request to LinkedIn or Indeed.** Not the guest search
   endpoint, not a logged-in browser session, not a third-party wrapper.
   LinkedIn postings enter only by parsing alert emails already delivered
   to my own mailbox, and leave only as a markdown file I act on by hand.
4. **Secrets in `.env` only**, gitignored, never printed.
5. **Rate limit every outbound request**, honest User-Agent.

## Status

Built and tested:

| Stage | What | State |
|-------|------|-------|
| 0.5 | Scaffolding, config, redacting logger | done |
| 1 | `Posting` schema, identity keys, normalize, SQLite store | done |
| 2 | Greenhouse / Lever / Ashby fetchers | normalizer only; no HTTP yet |
| 3 | Rule-based filters (free, no LLM, no network) | done |
| 4-9 | mailbox, LLM scoring, digest, tailoring, queue, tracking | not built |

Every unbuilt stage exists as a CLI subcommand that exits `2` with the
reason and its `TODO.md` item, so nothing looks like a silent success.

## Install

```bash
python -m venv .venv && .venv\Scripts\activate    # Windows
pip install -e ".[dev]"
copy .env.example .env                            # then fill it in
```

Requires Python 3.11+.

## Use

```bash
jobpipe --help                      # every stage
jobpipe store init                  # create / migrate the database
jobpipe normalize sources           # which sources have a normalizer
jobpipe normalize file postings.json --source greenhouse --token acme
jobpipe store stats                 # counts per source, per status
jobpipe store canonical             # one posting per distinct job
jobpipe store duplicates            # the same job seen via two sources
jobpipe store show <posting_id>     # one posting + its score history
jobpipe store runs                  # per-source fetch outcomes

jobpipe score filter                # apply the cheap rules; records a decision
jobpipe score filter --dry-run      # evaluate without recording
jobpipe score explain <posting_id>  # every rule's verdict for one posting
jobpipe score stats                 # rejection distribution + calibration warnings
```

## Two things worth knowing about the data model

**Three identity keys, three jobs.** `id` is `{source}:{native_id}` and is
stable across re-runs, so a re-fetch updates rather than duplicates.
`dedupe_key` is company + title + a coarse location bucket, so one job
reachable from a company board *and* an aggregator is recognised as one
job, while a same-titled role in another country stays a separate job --
which it is. `raw_hash` is the payload's content hash, so an unchanged
posting is not re-scored and paid for twice.

The location bucket exists because without it "Software Engineer" in Tel
Aviv and the same title at the same company in Austin shared a key, and
canonical selection kept whichever had the smaller id. An Israeli job
could be hidden behind a US one and never reach the queue. The bucket's
tokens live in `identity.py`, deliberately *not* in `config/filters.json`:
an identity key must not change when someone edits a keyword list.

**Score the canonical list, not every row.** `store canonical` returns one
posting per `dedupe_key`, preferring a company's own ATS over an aggregator
over an alert email. Stage 5 must consume that, not `iter_postings`, or the
same job gets scored once per source and queued more than once.

## `cv.md` is gitignored on purpose

`cv.md` carries a phone number and an email address, and this repo has a
GitHub remote. `.gitignore` excludes `cv.md`, `voice.md`, the database, and
everything under `applications/` and `out/`.

Consequence: a fresh clone has no `cv.md`, and the profile stage will fail
until you put it there. That is the intended trade. If you want the CV
versioned, move the whole project to a **private** repo and remove that
line deliberately rather than by accident.

## The filters are tuned to let too much through, not too little

Stage 3 rejects only on what a title, location or stated years make
certain. Everything softer is left to the fit scorer and surfaced as a gap
in the queue, so the decision to apply stays yours (see `target.md`'s
three-tier note).

Two consequences worth knowing. The core-discipline rule matches on the
**title only** -- a backend role listing Kubernetes under "nice to have"
survives; only a role *titled* platform/infra/SRE is rejected. And a
missing location, a missing experience statement or an ambiguous region
all pass rather than reject, because rejecting on absent data is the
failure mode that quietly empties a funnel.

Run `jobpipe score stats` after a real fetch. It warns when the
core-discipline list is rejecting more than a quarter of decided postings,
or when the pass rate falls under 5%. An over-strict filter looks exactly
like a working one.

## Logs never carry personal data

`jobpipe/redact.py` scrubs emails, phone numbers, API keys, bearer tokens
and credentialed URLs from every log line, including exception tracebacks.
It contains no personal data itself: exact strings to scrub come from
`JOBPIPE_REDACT_EXTRA` in `.env`. Put your name and phone number there.

## Develop

```bash
pytest -q                      # 317 tests
pytest --cov=jobpipe           # 95% coverage
ruff check . && ruff format .
mypy jobpipe                   # strict, clean
```
