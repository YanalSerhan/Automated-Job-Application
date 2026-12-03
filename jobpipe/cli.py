"""jobpipe CLI. Every pipeline stage is a subcommand.

Stages that are not built yet exit non-zero with the reason and the TODO.md
item, rather than printing nothing and looking like success.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click

# Importing the source package is what registers the normalizers. Without
# this the CLI runs with an empty registry and every record fails to
# normalize -- which the test suite hid, because conftest.py imports it.
import jobpipe.sources  # noqa: F401  (side-effect import, must follow the above)
from jobpipe import __version__
from jobpipe.config import ConfigError, Settings
from jobpipe.filters import FilterChain, FilterConfig, FilterVerdict
from jobpipe.identity import load_company_aliases
from jobpipe.logging_setup import get_logger, setup_logging
from jobpipe.models import RawRecord, Source
from jobpipe.normalize import (
    NormalizeContext,
    normalize_many,
    redact_payload,
    registered_sources,
)
from jobpipe.redact import Redactor
from jobpipe.store import Store, UpsertStatus

log = get_logger("cli")

NOT_BUILT_EXIT = 2


class Ctx:
    def __init__(self, settings: Settings, aliases_path: Path, filters_path: Path) -> None:
        self.settings = settings
        self.aliases_path = aliases_path
        self.filters_path = filters_path

    def filter_chain(self) -> FilterChain:
        return FilterChain(FilterConfig.load(self.filters_path))

    def store(self) -> Store:
        return Store(self.settings.db_path)

    def redactor(self) -> Redactor:
        return Redactor(self.settings.redact_extra)

    def normalize_context(self, *, scrub_payloads: bool = False) -> NormalizeContext:
        return NormalizeContext(
            company_aliases=load_company_aliases(self.aliases_path),
            payload_redactor=self.redactor() if scrub_payloads else None,
        )


def _not_built(stage: str, todo_item: str) -> None:
    click.secho(f"stage not built yet: {stage}", fg="yellow", bold=True, err=True)
    click.secho(f"  see TODO.md -> {todo_item}", fg="yellow", err=True)
    sys.exit(NOT_BUILT_EXIT)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="jobpipe")
@click.option(
    "--db", type=click.Path(path_type=Path), default=None, help="SQLite path (overrides env)."
)
@click.option("--log-level", default=None, help="DEBUG, INFO, WARNING, ERROR.")
@click.option(
    "--log-file", type=click.Path(path_type=Path), default=None, help="Append JSONL logs here."
)
@click.option(
    "--aliases",
    type=click.Path(path_type=Path),
    default=Path("config/company_aliases.json"),
    show_default=True,
    help="Company alias table.",
)
@click.option(
    "--filters",
    "filters_path",
    type=click.Path(path_type=Path),
    default=Path("config/filters.json"),
    show_default=True,
    help="Rule-filter keyword lists.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    db: Path | None,
    log_level: str | None,
    log_file: Path | None,
    aliases: Path,
    filters_path: Path,
) -> None:
    """Personal job application pipeline. You approve every submission."""
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if db is not None:
        settings.db_path = db
    if log_level is not None:
        settings.log_level = log_level.upper()
    setup_logging(level=settings.log_level, redact_extra=settings.redact_extra, log_file=log_file)
    ctx.obj = Ctx(settings, aliases, filters_path)


# --------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------


@cli.group()
def store() -> None:
    """Database: migrate and inspect."""


@store.command("init")
@click.pass_obj
def store_init(obj: Ctx) -> None:
    """Create or migrate the database."""
    with obj.store() as s:
        applied = s.migrate()
        click.echo(f"db: {s.path}")
        click.echo(f"schema version: {s.schema_version()}")
        click.echo(f"migrations applied now: {applied or 'none (already current)'}")


@store.command("stats")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
@click.pass_obj
def store_stats(obj: Ctx, as_json: bool) -> None:
    """Row counts per table, per source, per status."""
    with obj.store() as s:
        if s.schema_version() == 0:
            raise click.ClickException("database not initialised. Run: jobpipe store init")
        data = s.stats()
    if as_json:
        click.echo(json.dumps(data, indent=2, default=str))
        return
    click.echo(f"db                  {data['db_path']}  (schema v{data['schema_version']})")
    click.echo(f"postings            {data['postings_total']}")
    click.echo(f"distinct companies  {data['distinct_companies']}")
    click.echo(
        f"distinct jobs       {data['distinct_dedupe_keys']}  "
        f"({data['duplicate_groups']} cross-source duplicate groups)"
    )
    click.echo(f"applications        {data['applications_total']}")
    click.echo(
        f"source runs         {data['source_runs_total']} "
        f"({data['source_runs_failed']} failed, {data['source_runs_running']} running)"
    )
    for label, key in (("by source", "postings_by_source"), ("by remote", "postings_by_remote")):
        if data[key]:
            click.echo(f"\n{label}:")
            for row in data[key]:
                name = row.get("source") or row.get("remote")
                click.echo(f"  {name:<20} {row['n']}")
    if data["scores_by_kind"]:
        click.echo("\nscores:")
        for row in data["scores_by_kind"]:
            click.echo(f"  {row['kind']:<8} {row['verdict']:<8} {row['n']}")
    if data["applications_by_status"]:
        click.echo("\napplications:")
        for row in data["applications_by_status"]:
            click.echo(f"  {row['status']:<20} {row['n']}")


@store.command("show")
@click.argument("posting_id")
@click.option("--raw", is_flag=True, help="Include the stored raw payload.")
@click.pass_obj
def store_show(obj: Ctx, posting_id: str, raw: bool) -> None:
    """Print one posting and its score history."""
    with obj.store() as s:
        posting = s.get_posting(posting_id)
        if posting is None:
            raise click.ClickException(f"no posting with id {posting_id!r}")
        payload: dict[str, Any] = posting.model_dump(mode="json")
        if raw:
            # The stored payload can hold personal data (alert-email bodies
            # especially). Scrub on the way to the terminal.
            payload["raw_payload"] = redact_payload(payload.get("raw_payload"), obj.redactor())
        else:
            payload.pop("raw_payload", None)
        payload["scores"] = s.scores_for(posting_id)
    click.echo(json.dumps(payload, indent=2, default=str))


@store.command("duplicates")
@click.pass_obj
def store_duplicates(obj: Ctx) -> None:
    """Postings sharing a dedupe_key: the same job seen through two sources."""
    with obj.store() as s:
        groups = s.duplicate_groups()
    if not groups:
        click.echo("no duplicate groups")
        return
    for g in groups:
        click.echo(f"{g['n']}x  {g['company']} -- {g['title']}  [{g['sources']}]")
        click.echo(f"      {g['posting_ids']}")


@store.command("runs")
@click.option("--limit", default=20, show_default=True)
@click.pass_obj
def store_runs(obj: Ctx, limit: int) -> None:
    """Recent per-source fetch outcomes."""
    with obj.store() as s:
        runs = s.recent_source_runs(limit)
    if not runs:
        click.echo("no source runs recorded")
        return
    for r in runs:
        marker = "FAIL" if r["status"] == "failed" else r["status"]
        click.echo(
            f"{r['started_at']}  {marker:<8} {r['source']:<16} "
            f"fetched={r['records_fetched']} new={r['postings_new']} "
            f"upd={r['postings_updated']} same={r['postings_unchanged']}"
        )
        if r["error_message"]:
            click.echo(f"    {r['error_kind']}: {r['error_message'][:200]}")


# --------------------------------------------------------------------------
# normalize
# --------------------------------------------------------------------------


@cli.group()
def normalize() -> None:
    """Turn raw source records into Postings."""


@normalize.command("sources")
def normalize_sources() -> None:
    """List sources that have a registered normalizer."""
    done = {s.value for s in registered_sources()}
    for source in Source:
        mark = "yes" if source.value in done else "no "
        branch = "B (manual)" if source.is_manual_branch else "A (assisted)"
        click.echo(f"  {mark}  {source.value:<16} branch {branch}")


@normalize.command("file")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--source", "source_name", required=True, type=click.Choice([s.value for s in Source])
)
@click.option("--token", default=None, help="Board token the records came from.")
@click.option("--dry-run", is_flag=True, help="Normalize and report, write nothing.")
@click.option(
    "--scrub-payloads",
    is_flag=True,
    help="Redact personal data from stored payloads (automatic for mailbox sources).",
)
@click.pass_obj
def normalize_file(
    obj: Ctx,
    path: Path,
    source_name: str,
    token: str | None,
    dry_run: bool,
    scrub_payloads: bool,
) -> None:
    """Normalize a JSON file of raw records and upsert them.

    Accepts a JSON list, or an object with a 'jobs'/'results'/'data' list.
    Each record needs an 'id' field, or pass records already keyed.
    """
    source = Source(source_name)
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        for key in ("jobs", "results", "data", "postings"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise click.ClickException(
            f"{path}: expected a JSON list of records, or an object containing one"
        )

    records: list[RawRecord] = []
    for item in data:
        if not isinstance(item, dict):
            raise click.ClickException(f"{path}: records must be JSON objects")
        native = item.get("id") or item.get("jobId") or item.get("slug") or item.get("url")
        if native is None:
            raise click.ClickException(f"{path}: a record has no id/jobId/slug/url to key on")
        records.append(
            RawRecord(source=source, native_id=str(native), payload=item, source_token=token)
        )

    scrub = scrub_payloads or source.is_manual_branch
    postings, failures = normalize_many(records, obj.normalize_context(scrub_payloads=scrub))
    click.echo(f"records={len(records)} normalized={len(postings)} failed={len(failures)}")
    for f in failures:
        click.secho(f"  FAILED {f.native_id}: {f.error}", fg="red", err=True)

    if dry_run:
        for p in postings[:10]:
            click.echo(f"  {p.id}  {p.company} -- {p.title}  [{p.remote.value}]")
        click.echo("dry run: nothing written")
        if failures:
            sys.exit(1)
        return

    counts = {UpsertStatus.NEW: 0, UpsertStatus.UPDATED: 0, UpsertStatus.UNCHANGED: 0}
    with obj.store() as s:
        if s.schema_version() == 0:
            raise click.ClickException("database not initialised. Run: jobpipe store init")
        reaped = s.reap_stale_runs()
        if reaped:
            click.secho(
                f"closed {reaped} interrupted run(s) from a previous process", fg="yellow", err=True
            )
        run_row = s.start_source_run(run_id=s.new_run_id(), source=source.value, source_token=token)
        try:
            # One transaction: an interrupted batch rolls back rather than
            # leaving a half-written fetch that looks like a smaller one.
            with s.transaction():
                for p in postings:
                    counts[s.upsert_posting(p).status] += 1
        except BaseException as exc:
            s.finish_source_run(
                run_row,
                status="failed",
                records_fetched=len(records),
                error_kind=type(exc).__name__,
                error_message=str(exc)[:500],
            )
            raise
        s.finish_source_run(
            run_row,
            status="failed" if failures else "ok",
            records_fetched=len(records),
            new=counts[UpsertStatus.NEW],
            updated=counts[UpsertStatus.UPDATED],
            unchanged=counts[UpsertStatus.UNCHANGED],
            error_kind="normalize" if failures else None,
            error_message=f"{len(failures)} record(s) failed to normalize" if failures else None,
        )
    click.echo(
        f"new={counts[UpsertStatus.NEW]} updated={counts[UpsertStatus.UPDATED]} "
        f"unchanged={counts[UpsertStatus.UNCHANGED]}"
    )
    if failures:
        sys.exit(1)


@store.command("canonical")
@click.option("--limit", default=20, show_default=True)
@click.pass_obj
def store_canonical(obj: Ctx, limit: int) -> None:
    """One posting per distinct job: what the scorer should consume.

    Stage 5 must score this list, not every posting row, or the same job
    gets scored once per source and queued more than once.
    """
    with obj.store() as s:
        postings = s.canonical_postings(limit=limit)
        total = s.count_postings()
    click.echo(f"{len(postings)} shown / {total} posting rows collapse to distinct jobs")
    for p in postings:
        click.echo(f"  {p.id:<26} {p.company:<24} {p.title}")


# --------------------------------------------------------------------------
# stages not built yet -- each fails loudly
# --------------------------------------------------------------------------


@cli.command("profile")
def profile_cmd() -> None:
    """Load cv.md / target.md into a typed Profile. [stage 5 prerequisite]"""
    _not_built("profile", "STAGE 5 -- Profile loader")


@cli.group()
def sources() -> None:
    """Fetch from permitted sources. [stage 2]"""


@sources.command("fetch")
@click.option("--source", "source_name", default=None)
def sources_fetch(source_name: str | None) -> None:
    """Fetch postings from Greenhouse / Lever / Ashby. [stage 2]"""
    _not_built("sources fetch", "STAGE 2 -- Greenhouse + Lever + Ashby fetchers")


@sources.command("mailbox")
def sources_mailbox() -> None:
    """Read LinkedIn alert emails from your own mailbox. [stage 4]"""
    _not_built("sources mailbox", "STAGE 4 -- IMAP reader + alert-email parser")


@cli.group()
def score() -> None:
    """Filter and score postings."""


@score.command("filter")
@click.option("--limit", type=int, default=None, help="Only evaluate this many postings.")
@click.option("--dry-run", is_flag=True, help="Evaluate and report, record nothing.")
@click.pass_obj
def score_filter(obj: Ctx, limit: int | None, dry_run: bool) -> None:
    """Cheap rule-based rejection, before any description fetch or LLM call.

    Runs on canonical postings only (one per distinct job). A posting whose
    text has changed since its last decision is re-evaluated automatically.
    """
    chain = obj.filter_chain()
    with obj.store() as s:
        if s.schema_version() == 0:
            raise click.ClickException("database not initialised. Run: jobpipe store init")
        postings = s.postings_awaiting_filter(limit=limit)
        if not postings:
            click.echo("nothing awaiting a filter decision")
            return

        counts = {FilterVerdict.PASS: 0, FilterVerdict.REJECT: 0, FilterVerdict.DEFERRED: 0}
        by_rule: dict[str, int] = {}
        for posting in postings:
            outcome = chain.run(posting)
            counts[outcome.verdict] += 1
            if outcome.rejected_by:
                by_rule[outcome.rejected_by] = by_rule.get(outcome.rejected_by, 0) + 1
            # Deferred verdicts are deliberately NOT recorded: no decision
            # was reached, so the posting stays eligible for enrichment.
            if dry_run or not outcome.is_terminal:
                continue
            s.record_score(
                posting_id=posting.id,
                kind="filter",
                verdict=outcome.verdict.value,
                reason=outcome.reason,
                rule=outcome.rejected_by or "all",
                detail={"results": [r.rule + ":" + r.verdict.value for r in outcome.results]},
                raw_hash_at_score=posting.raw_hash,
            )

    click.echo(
        f"evaluated={len(postings)} pass={counts[FilterVerdict.PASS]} "
        f"reject={counts[FilterVerdict.REJECT]} "
        f"awaiting-description={counts[FilterVerdict.DEFERRED]}"
    )
    for rule, n in sorted(by_rule.items(), key=lambda kv: -kv[1]):
        click.echo(f"  rejected by {rule:<20} {n}")
    if dry_run:
        click.echo("dry run: nothing recorded")


@score.command("explain")
@click.argument("posting_id")
@click.pass_obj
def score_explain(obj: Ctx, posting_id: str) -> None:
    """Show every rule's verdict for one posting. Records nothing."""
    chain = obj.filter_chain()
    with obj.store() as s:
        posting = s.get_posting(posting_id)
        if posting is None:
            raise click.ClickException(f"no posting with id {posting_id!r}")
        outcome = chain.run(posting, stop_early=False)

    click.echo(f"{posting.company} -- {posting.title}")
    click.echo(f"  location: {posting.location or '(none)'}   remote: {posting.remote.value}")
    click.echo(f"  description: {'present' if posting.description else 'NOT FETCHED'}")
    click.echo("")
    marks = {
        FilterVerdict.PASS: "pass",
        FilterVerdict.REJECT: "REJECT",
        FilterVerdict.DEFERRED: "wait",
    }
    for result in outcome.results:
        colour = {"pass": "green", "REJECT": "red", "wait": "yellow"}[marks[result.verdict]]
        click.secho(f"  {marks[result.verdict]:<7}", fg=colour, nl=False)
        click.echo(f"{result.rule:<20} {result.reason}")
        if result.evidence:
            click.echo(f"          matched: {', '.join(result.evidence[:5])}")
    click.echo("")
    click.echo(
        f"  verdict: {outcome.verdict.value}"
        + (f" ({outcome.rejected_by})" if outcome.rejected_by else "")
    )


@score.command("stats")
@click.option("--json", "as_json", is_flag=True)
@click.pass_obj
def score_stats(obj: Ctx, as_json: bool) -> None:
    """Rejection distribution, for calibrating the keyword lists."""
    with obj.store() as s:
        data = s.filter_stats()
    if as_json:
        click.echo(json.dumps(data, indent=2))
        return
    if not data["decided"]:
        click.echo("no filter decisions recorded yet")
        return
    click.echo(f"decided   {data['decided']}")
    click.echo(f"passed    {data['passed']}  ({data['pass_rate']:.0%})")
    click.echo(f"rejected  {data['rejected']}")
    click.echo("")
    for row in data["by_rule"]:
        click.echo(f"  {row['rule']:<22} {row['n']:>5}  {row['share']:.0%}")
    click.echo("")
    for row in data["by_rule"]:
        if row["rule"] == "core_discipline" and row["share"] > 0.25:
            click.secho(
                f"  core_discipline is rejecting {row['share']:.0%} of decided postings. "
                "Tier 1 of the D4 tiering is probably too broad -- trim "
                "config/filters.json rather than living with it.",
                fg="yellow",
            )
    if data["pass_rate"] < 0.05:
        click.secho(
            "  pass rate is under 5%. Check the reject reasons by hand before "
            "trusting this; an over-strict filter looks exactly like a working one.",
            fg="yellow",
        )


@score.command("fit")
def score_fit() -> None:
    """LLM fit score on filter survivors. [stage 5]"""
    _not_built("score fit", "STAGE 5 -- LLM fit scoring")


@cli.group()
def digest() -> None:
    """Manual-branch output. [stage 6]"""


@digest.command("linkedin")
def digest_linkedin() -> None:
    """Ranked markdown file you act on by hand. [stage 6]"""
    _not_built("digest linkedin", "STAGE 6 -- LinkedIn markdown digest")


@cli.command("tailor")
def tailor_cmd() -> None:
    """CV variant + cover letter, grounded strictly in cv.md. [stage 7]"""
    _not_built("tailor", "STAGE 7 -- Tailoring")


@cli.group()
def queue() -> None:
    """Review and approve, one application at a time. [stage 8]"""


@queue.command("list")
def queue_list() -> None:
    """Show what is awaiting your decision. [stage 8]"""
    _not_built("queue list", "STAGE 8 -- Approval queue")


@queue.command("submit")
def queue_submit() -> None:
    """Assisted submission after your explicit approval. [stage 8]"""
    _not_built("queue submit", "STAGE 8 -- Approval queue + submission")


@cli.group()
def track() -> None:
    """Outcomes and follow-ups. [stage 9]"""


@track.command("due")
def track_due() -> None:
    """Follow-ups due now. [stage 9]"""
    _not_built("track due", "STAGE 9 -- Tracking + follow-ups")


@track.command("report")
def track_report() -> None:
    """Weekly throughput and response rates. [stage 9]"""
    _not_built("track report", "STAGE 9 -- Tracking + follow-ups")


if __name__ == "__main__":
    cli()
