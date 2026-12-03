# Test fixtures

## Provenance, stated plainly

`greenhouse_jobs.json` is **hand-written to the documented Greenhouse
board-API response shape. It was not captured from a live endpoint.**
No request has been made to any ATS at the time of writing; the fetchers
are stage 2.

This matters because a hand-written fixture only proves the normalizer
handles the shape we *believe* the API returns. It cannot catch a field
that is named differently in reality, nullable in practice, or absent on
some boards.

## Stage 2 must replace this

When the fetchers land, capture real responses from at least two different
company boards per ATS and commit those instead, keeping one awkward case
(missing location, null department, HTML-heavy content). Delete this note
when the files are genuinely captured.

## Rule for Branch B fixtures

Alert-email fixtures (stage 4) must have personal data scrubbed before
being committed: recipient address, name, and any tracking URL carrying an
account identifier.
