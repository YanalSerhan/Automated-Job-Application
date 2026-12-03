"""SQLite store. State lives here, never in memory between stages."""

from __future__ import annotations

import enum
import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jobpipe.logging_setup import get_logger
from jobpipe.models import (
    SOURCE_PREFERENCE,
    Posting,
    RemoteMode,
    Salary,
    SalaryPeriod,
    Source,
    utcnow,
)

log = get_logger("store")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class StoreError(RuntimeError):
    pass


class UpsertStatus(enum.StrEnum):
    NEW = "new"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


@dataclass(frozen=True)
class UpsertResult:
    posting_id: str
    status: UpsertStatus
    content_changed: bool


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.isoformat()


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _split_sql(script: str) -> list[str]:
    """Split a migration into complete statements.

    Uses sqlite3.complete_statement so quoted semicolons and trigger bodies
    do not split a statement in half.
    """
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            text = buffer.strip()
            if text:
                statements.append(text)
            buffer = ""
    if buffer.strip():
        raise StoreError(f"migration ends with an incomplete statement: {buffer.strip()[:80]!r}")
    return statements


class Store:
    """Owns the database connection and every write to it."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None

    # ---- connection -------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        if self.path.parent and str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        self._conn = conn
        return conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run a batch atomically.

        The connection is in autocommit mode, so without this every upsert
        in a fetch commits on its own and an interrupted run leaves a
        half-written batch that looks like a successful smaller one.
        """
        conn = self.connect()
        conn.execute("BEGIN")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def __enter__(self) -> Store:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- migrations -------------------------------------------------

    def migrate(self, migrations_dir: Path | None = None) -> list[int]:
        """Apply pending migrations in order, each in its own transaction."""
        conn = self.connect()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        applied = {row["version"] for row in conn.execute("SELECT version FROM schema_migrations")}
        directory = migrations_dir or MIGRATIONS_DIR
        files = sorted(directory.glob("*.sql"))
        if not files:
            raise StoreError(f"no migrations found in {directory}")

        newly: list[int] = []
        for path in files:
            try:
                version = int(path.name.split("_", 1)[0])
            except ValueError as exc:
                raise StoreError(f"migration {path.name} must start with a version number") from exc
            if version in applied:
                continue
            statements = _split_sql(path.read_text(encoding="utf-8"))
            conn.execute("BEGIN")
            try:
                for statement in statements:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (version, path.name, _iso(utcnow())),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                log.error("migration failed, rolled back", extra={"migration": path.name})
                raise
            newly.append(version)
            log.info("migration applied", extra={"migration": path.name, "version": version})
        return newly

    def schema_version(self) -> int:
        """Highest applied migration, or 0 for an uninitialised database."""
        conn = self.connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations"
            ).fetchone()
        except sqlite3.OperationalError:
            return 0  # schema_migrations does not exist yet
        return int(row["v"])

    # ---- postings ---------------------------------------------------

    def upsert_posting(self, posting: Posting) -> UpsertResult:
        """Insert or update by id.

        Posting fields are refreshed; ``first_seen_at`` is preserved; the
        applications table is never touched. An unchanged payload bumps only
        ``last_seen_at`` and ``times_seen`` so the scorer is not re-run.
        """
        conn = self.connect()
        existing = conn.execute(
            "SELECT raw_hash, first_seen_at, times_seen FROM postings WHERE id = ?",
            (posting.id,),
        ).fetchone()
        now = _iso(posting.last_seen_at)

        if existing is None:
            conn.execute(
                """
                INSERT INTO postings (
                    id, source, source_native_id, dedupe_key, title, company, company_key,
                    location, remote, url, description, posted_at,
                    salary_min, salary_max, salary_currency, salary_period, salary_raw,
                    raw_hash, raw_payload, source_token,
                    first_seen_at, last_seen_at, content_changed_at, times_seen
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
                """,
                (*self._posting_params(posting), _iso(posting.first_seen_at), now, None),
            )
            log.info("posting new", extra={"posting_id": posting.id, "company": posting.company})
            return UpsertResult(posting.id, UpsertStatus.NEW, content_changed=True)

        unchanged = existing["raw_hash"] == posting.raw_hash
        if unchanged:
            conn.execute(
                "UPDATE postings SET last_seen_at = ?, times_seen = times_seen + 1 WHERE id = ?",
                (now, posting.id),
            )
            return UpsertResult(posting.id, UpsertStatus.UNCHANGED, content_changed=False)

        conn.execute(
            """
            UPDATE postings SET
                source = ?, source_native_id = ?, dedupe_key = ?, title = ?, company = ?,
                company_key = ?, location = ?, remote = ?, url = ?, description = ?,
                posted_at = ?, salary_min = ?, salary_max = ?, salary_currency = ?,
                salary_period = ?, salary_raw = ?, raw_hash = ?, raw_payload = ?,
                source_token = ?, last_seen_at = ?, content_changed_at = ?,
                times_seen = times_seen + 1
            WHERE id = ?
            """,
            (*self._posting_params(posting)[1:], now, now, posting.id),
        )
        log.info("posting content changed", extra={"posting_id": posting.id})
        return UpsertResult(posting.id, UpsertStatus.UPDATED, content_changed=True)

    @staticmethod
    def _posting_params(p: Posting) -> tuple[Any, ...]:
        s = p.salary
        return (
            p.id,
            p.source.value,
            p.source_native_id,
            p.dedupe_key,
            p.title,
            p.company,
            p.company_key,
            p.location,
            p.remote.value,
            p.url,
            p.description,
            _iso(p.posted_at),
            s.min_amount if s else None,
            s.max_amount if s else None,
            s.currency if s else None,
            s.period.value if s else None,
            s.raw if s else None,
            p.raw_hash,
            json.dumps(p.raw_payload, sort_keys=True, default=str),
            p.source_token,
        )

    @staticmethod
    def _row_to_posting(row: sqlite3.Row) -> Posting:
        salary = None
        if row["salary_min"] is not None or row["salary_max"] is not None or row["salary_raw"]:
            salary = Salary(
                min_amount=row["salary_min"],
                max_amount=row["salary_max"],
                currency=row["salary_currency"],
                period=SalaryPeriod(row["salary_period"] or "unknown"),
                raw=row["salary_raw"],
            )
        return Posting(
            id=row["id"],
            source=Source(row["source"]),
            source_native_id=row["source_native_id"],
            dedupe_key=row["dedupe_key"],
            title=row["title"],
            company=row["company"],
            company_key=row["company_key"],
            location=row["location"],
            remote=RemoteMode(row["remote"]),
            url=row["url"],
            description=row["description"],
            posted_at=_parse_dt(row["posted_at"]),
            salary=salary,
            raw_hash=row["raw_hash"],
            raw_payload=json.loads(row["raw_payload"] or "{}"),
            source_token=row["source_token"],
            first_seen_at=_parse_dt(row["first_seen_at"]) or utcnow(),
            last_seen_at=_parse_dt(row["last_seen_at"]) or utcnow(),
        )

    def get_posting(self, posting_id: str) -> Posting | None:
        row = (
            self.connect().execute("SELECT * FROM postings WHERE id = ?", (posting_id,)).fetchone()
        )
        return self._row_to_posting(row) if row else None

    def iter_postings(
        self,
        *,
        source: Source | None = None,
        company_key: str | None = None,
        limit: int | None = None,
    ) -> Iterator[Posting]:
        sql = "SELECT * FROM postings"
        clauses: list[str] = []
        params: list[Any] = []
        if source is not None:
            clauses.append("source = ?")
            params.append(source.value)
        if company_key is not None:
            clauses.append("company_key = ?")
            params.append(company_key)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY COALESCE(posted_at, first_seen_at) DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        for row in self.connect().execute(sql, params):
            yield self._row_to_posting(row)

    def count_postings(self) -> int:
        return int(self.connect().execute("SELECT COUNT(*) AS c FROM postings").fetchone()["c"])

    def duplicate_groups(self) -> list[dict[str, Any]]:
        """Postings sharing a dedupe_key: the same job seen via two sources."""
        rows = (
            self.connect()
            .execute(
                """
            SELECT dedupe_key, COUNT(*) AS n,
                   GROUP_CONCAT(id, ' | ')     AS posting_ids,
                   GROUP_CONCAT(source, ',')   AS sources,
                   MIN(company)                AS company,
                   MIN(title)                  AS title
            FROM postings GROUP BY dedupe_key HAVING n > 1 ORDER BY n DESC
            """
            )
            .fetchall()
        )
        return [dict(r) for r in rows]

    @staticmethod
    def _canonical_cte() -> str:
        """CTE ranking postings within each dedupe_key by source preference.

        The CASE arms are built from the Source enum and the preference
        table, never from caller input, so this interpolation is safe.
        """
        cases = " ".join(
            f"WHEN '{source.value}' THEN {rank}" for source, rank in SOURCE_PREFERENCE.items()
        )
        return f"""
            WITH ranked AS (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY dedupe_key
                    ORDER BY CASE source {cases} ELSE 99 END,
                             COALESCE(posted_at, first_seen_at) DESC,
                             id
                ) AS rn
                FROM postings
            )
        """

    def canonical_postings(self, *, limit: int | None = None) -> list[Posting]:
        """One posting per dedupe_key: the same job seen twice, scored once.

        Without this, stage 5 scores a job once per source it arrived from
        and stage 8 queues each of them, which is how two applications reach
        one employer for one opening. Preference order is SOURCE_PREFERENCE:
        a company's own ATS beats an aggregator, which beats an alert email.
        """
        sql = f"""
            {self._canonical_cte()}
            SELECT * FROM ranked WHERE rn = 1
            ORDER BY COALESCE(posted_at, first_seen_at) DESC
        """
        if limit is not None:
            sql += " LIMIT ?"
            rows = self.connect().execute(sql, (limit,)).fetchall()
        else:
            rows = self.connect().execute(sql).fetchall()
        return [self._row_to_posting(r) for r in rows]

    def dedupe_group(self, dedupe_key: str) -> list[Posting]:
        """Every posting sharing a dedupe_key, best source first."""
        return sorted(
            (
                self._row_to_posting(r)
                for r in self.connect().execute(
                    "SELECT * FROM postings WHERE dedupe_key = ?", (dedupe_key,)
                )
            ),
            key=lambda p: (SOURCE_PREFERENCE.get(p.source, 99), p.id),
        )

    def postings_awaiting_filter(self, *, limit: int | None = None) -> list[Posting]:
        """Canonical postings with no current filter decision.

        A decision is current only if it was recorded against the posting's
        present raw_hash. An edited posting therefore re-filters
        automatically, instead of keeping a verdict reached on old text.
        """
        sql = f"""
            {self._canonical_cte()}
            SELECT * FROM ranked
             WHERE rn = 1
               AND NOT EXISTS (
                   SELECT 1 FROM scores s
                    WHERE s.posting_id = ranked.id
                      AND s.kind = 'filter'
                      AND s.raw_hash_at_score = ranked.raw_hash
               )
             ORDER BY COALESCE(posted_at, first_seen_at) DESC
        """
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [self._row_to_posting(r) for r in self.connect().execute(sql, params)]

    def postings_passing_filter(self, *, limit: int | None = None) -> list[Posting]:
        """Filter survivors: what the enrich and scoring stages consume."""
        sql = f"""
            {self._canonical_cte()}
            SELECT * FROM ranked
             WHERE rn = 1
               AND EXISTS (
                   SELECT 1 FROM scores s
                    WHERE s.posting_id = ranked.id
                      AND s.kind = 'filter'
                      AND s.verdict = 'pass'
                      AND s.raw_hash_at_score = ranked.raw_hash
               )
             ORDER BY COALESCE(posted_at, first_seen_at) DESC
        """
        params: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [self._row_to_posting(r) for r in self.connect().execute(sql, params)]

    def filter_stats(self) -> dict[str, Any]:
        """Rejection distribution, for calibrating the keyword lists.

        Over-filtering is invisible without this: a rule that is too broad
        produces a tidy, confident, empty funnel.
        """
        conn = self.connect()
        decided = int(
            conn.execute(
                "SELECT COUNT(DISTINCT posting_id) FROM scores WHERE kind = 'filter'"
            ).fetchone()[0]
        )
        by_rule = [
            dict(r)
            for r in conn.execute(
                """
                SELECT rule, COUNT(*) AS n FROM scores
                 WHERE kind = 'filter' AND verdict = 'reject'
                 GROUP BY rule ORDER BY n DESC
                """
            )
        ]
        passed = int(
            conn.execute(
                "SELECT COUNT(DISTINCT posting_id) FROM scores"
                " WHERE kind = 'filter' AND verdict = 'pass'"
            ).fetchone()[0]
        )
        rejected = sum(int(r["n"]) for r in by_rule)
        for row in by_rule:
            row["share"] = (int(row["n"]) / decided) if decided else 0.0
        return {
            "decided": decided,
            "passed": passed,
            "rejected": rejected,
            "pass_rate": (passed / decided) if decided else 0.0,
            "by_rule": by_rule,
        }

    # ---- scores -----------------------------------------------------

    def record_score(
        self,
        *,
        posting_id: str,
        kind: str,
        verdict: str,
        reason: str,
        score: float | None = None,
        rule: str | None = None,
        detail: dict[str, Any] | None = None,
        profile_hash: str | None = None,
        raw_hash_at_score: str | None = None,
        model: str | None = None,
    ) -> int:
        if not reason.strip():
            raise StoreError("a score or rejection must carry a reason")
        cur = self.connect().execute(
            """
            INSERT INTO scores (posting_id, kind, verdict, score, rule, reason, detail,
                                profile_hash, raw_hash_at_score, model, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                posting_id,
                kind,
                verdict,
                score,
                rule,
                reason,
                json.dumps(detail, default=str) if detail else None,
                profile_hash,
                raw_hash_at_score,
                model,
                _iso(utcnow()),
            ),
        )
        return int(cur.lastrowid or 0)

    def scores_for(self, posting_id: str, *, kind: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM scores WHERE posting_id = ?"
        params: list[Any] = [posting_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC"
        return [dict(r) for r in self.connect().execute(sql, params)]

    # ---- applications (append-only history) --------------------------

    def record_application(
        self,
        *,
        posting_id: str,
        company_key: str,
        company: str,
        title: str,
        status: str,
        url: str | None = None,
        **fields: Any,
    ) -> int:
        now = _iso(utcnow())
        cur = self.connect().execute(
            """
            INSERT INTO applications (posting_id, company_key, company, title, url, status,
                                      approved_at, submitted_at, material_dir, cv_path,
                                      letter_path, destination, notes, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                posting_id,
                company_key,
                company,
                title,
                url,
                status,
                fields.get("approved_at"),
                fields.get("submitted_at"),
                fields.get("material_dir"),
                fields.get("cv_path"),
                fields.get("letter_path"),
                fields.get("destination"),
                fields.get("notes"),
                now,
                now,
            ),
        )
        return int(cur.lastrowid or 0)

    def applications_for_company(self, company_key: str) -> list[dict[str, Any]]:
        """Backing query for the duplicate-application guard (stage 8)."""
        rows = (
            self.connect()
            .execute(
                "SELECT * FROM applications WHERE company_key = ? ORDER BY created_at DESC",
                (company_key,),
            )
            .fetchall()
        )
        return [dict(r) for r in rows]

    # ---- events and source runs --------------------------------------

    def record_event(
        self, *, entity_type: str, entity_id: str, event: str, payload: dict[str, Any] | None = None
    ) -> int:
        cur = self.connect().execute(
            "INSERT INTO events (entity_type, entity_id, event, payload, created_at)"
            " VALUES (?,?,?,?,?)",
            (
                entity_type,
                entity_id,
                event,
                json.dumps(payload, default=str) if payload else None,
                _iso(utcnow()),
            ),
        )
        return int(cur.lastrowid or 0)

    @staticmethod
    def new_run_id() -> str:
        return uuid.uuid4().hex[:12]

    def start_source_run(self, *, run_id: str, source: str, source_token: str | None = None) -> int:
        cur = self.connect().execute(
            "INSERT INTO source_runs (run_id, source, source_token, started_at, status)"
            " VALUES (?,?,?,?, 'running')",
            (run_id, source, source_token, _iso(utcnow())),
        )
        return int(cur.lastrowid or 0)

    def finish_source_run(
        self,
        run_row_id: int,
        *,
        status: str,
        records_fetched: int = 0,
        new: int = 0,
        updated: int = 0,
        unchanged: int = 0,
        error_kind: str | None = None,
        error_message: str | None = None,
    ) -> None:
        if status not in ("ok", "failed"):
            raise StoreError(f"invalid source run status {status!r}")
        self.connect().execute(
            """
            UPDATE source_runs SET finished_at = ?, status = ?, records_fetched = ?,
                   postings_new = ?, postings_updated = ?, postings_unchanged = ?,
                   error_kind = ?, error_message = ?
            WHERE id = ?
            """,
            (
                _iso(utcnow()),
                status,
                records_fetched,
                new,
                updated,
                unchanged,
                error_kind,
                error_message,
                run_row_id,
            ),
        )

    def reap_stale_runs(self, *, max_age_minutes: int = 180) -> int:
        """Close out runs still marked 'running' from an interrupted process.

        A crashed run leaves status='running' forever, which is
        indistinguishable from a run still in flight. Silence like that is
        the opposite of failing loudly, so a new run reaps the old ones.
        """
        cutoff = _iso(utcnow() - timedelta(minutes=max_age_minutes))
        cur = self.connect().execute(
            """
            UPDATE source_runs
               SET status = 'failed', finished_at = ?, error_kind = 'interrupted',
                   error_message = 'run did not finish; process exited before reporting'
             WHERE status = 'running' AND started_at < ?
            """,
            (_iso(utcnow()), cutoff),
        )
        reaped = int(cur.rowcount or 0)
        if reaped:
            log.warning("reaped interrupted source runs", extra={"count": reaped})
        return reaped

    def running_source_runs(self) -> list[dict[str, Any]]:
        rows = (
            self.connect()
            .execute("SELECT * FROM source_runs WHERE status = 'running' ORDER BY id DESC")
            .fetchall()
        )
        return [dict(r) for r in rows]

    def recent_source_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = (
            self.connect()
            .execute("SELECT * FROM source_runs ORDER BY id DESC LIMIT ?", (limit,))
            .fetchall()
        )
        return [dict(r) for r in rows]

    # ---- reporting ---------------------------------------------------

    def stats(self) -> dict[str, Any]:
        conn = self.connect()

        def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(r) for r in conn.execute(sql)]

        def scalar(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])

        return {
            "schema_version": self.schema_version(),
            "db_path": str(self.path),
            "postings_total": scalar("SELECT COUNT(*) FROM postings"),
            "postings_by_source": rows(
                "SELECT source, COUNT(*) AS n FROM postings GROUP BY source ORDER BY n DESC"
            ),
            "postings_by_remote": rows(
                "SELECT remote, COUNT(*) AS n FROM postings GROUP BY remote ORDER BY n DESC"
            ),
            "distinct_companies": scalar("SELECT COUNT(DISTINCT company_key) FROM postings"),
            "distinct_dedupe_keys": scalar("SELECT COUNT(DISTINCT dedupe_key) FROM postings"),
            "duplicate_groups": len(self.duplicate_groups()),
            "scores_by_kind": rows(
                "SELECT kind, verdict, COUNT(*) AS n FROM scores GROUP BY kind, verdict"
            ),
            "applications_by_status": rows(
                "SELECT status, COUNT(*) AS n FROM applications GROUP BY status ORDER BY n DESC"
            ),
            "applications_total": scalar("SELECT COUNT(*) FROM applications"),
            "source_runs_total": scalar("SELECT COUNT(*) FROM source_runs"),
            "source_runs_failed": scalar(
                "SELECT COUNT(*) FROM source_runs WHERE status = 'failed'"
            ),
            "source_runs_running": scalar(
                "SELECT COUNT(*) FROM source_runs WHERE status = 'running'"
            ),
            "canonical_postings": scalar("SELECT COUNT(DISTINCT dedupe_key) FROM postings"),
        }
