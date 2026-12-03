"""raw record -> Posting.

Two rules drive this module:

1. One bad record never aborts a run. ``normalize_many`` collects failures
   and returns them alongside the successes, so a single malformed posting
   cannot cost you a whole fetch.

2. A source that silently changes its schema must fail loudly.
   ``require_fields`` raises rather than letting a renamed field normalize
   into None and quietly produce zero usable postings.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from jobpipe.identity import raw_hash as build_raw_hash
from jobpipe.logging_setup import get_logger
from jobpipe.models import Posting, RawRecord, RemoteMode, Source
from jobpipe.redact import Redactor

log = get_logger("normalize")


class NormalizeError(RuntimeError):
    """A record could not be turned into a Posting."""


class SourceSchemaError(NormalizeError):
    """A source's payload is missing fields we depend on: it changed shape."""


@dataclass
class NormalizeContext:
    company_aliases: dict[str, str] = field(default_factory=dict)
    default_company: str | None = None
    payload_redactor: Redactor | None = None
    """Scrubs the payload before it is STORED (stage 4 needs this).

    Branch B payloads are raw alert-email content: they carry the recipient
    address, the recipient name, and tracking URLs with account identifiers.
    Redacting logs is not enough, because the payload is persisted in
    postings.raw_payload and printed by `jobpipe store show --raw`.

    The normalizer still reads the ORIGINAL payload -- redacting first could
    destroy a field it depends on. Only the stored copy is scrubbed, and the
    raw_hash is recomputed over it so change detection stays deterministic.
    """


@dataclass(frozen=True)
class NormalizeFailure:
    source: Source
    native_id: str | None
    error: str
    payload_keys: list[str]


Normalizer = Callable[[RawRecord, NormalizeContext], Posting]
_REGISTRY: dict[Source, Normalizer] = {}


def register(source: Source) -> Callable[[Normalizer], Normalizer]:
    def decorator(fn: Normalizer) -> Normalizer:
        if source in _REGISTRY:
            raise RuntimeError(f"a normalizer for {source.value} is already registered")
        _REGISTRY[source] = fn
        return fn

    return decorator


def registered_sources() -> list[Source]:
    return sorted(_REGISTRY, key=lambda s: s.value)


def require_fields(payload: Mapping[str, Any], fields_: Sequence[str], *, source: Source) -> None:
    """Assert the payload still has the keys the normalizer reads.

    Called by every source adapter. A source renaming ``absolute_url`` to
    ``url`` should break the build, not silently empty the pipeline.
    """
    missing = [f for f in fields_ if f not in payload]
    if missing:
        raise SourceSchemaError(
            f"{source.value}: payload is missing expected field(s) {missing}. "
            f"The source schema may have changed. Present keys: {sorted(payload)[:20]}"
        )


def parse_remote(*texts: str | None) -> RemoteMode:
    """Coarse remote classification. Stage 3 does real eligibility checks."""
    blob = " ".join(t.lower() for t in texts if t)
    if not blob:
        return RemoteMode.UNKNOWN
    if "hybrid" in blob:
        return RemoteMode.HYBRID
    if "remote" in blob or "work from home" in blob or "wfh" in blob:
        return RemoteMode.REMOTE
    if "on-site" in blob or "onsite" in blob or "in office" in blob or "in-office" in blob:
        return RemoteMode.ONSITE
    return RemoteMode.UNKNOWN


def parse_datetime(value: Any) -> datetime | None:
    """Parse the date shapes job APIs actually emit. Unparseable -> None."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        # Lever uses epoch milliseconds; plain seconds also appear.
        seconds = float(value) / 1000.0 if float(value) > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%a, %d %b %Y %H:%M:%S %z"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            log.warning("unparseable date", extra={"value": text[:60]})
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def redact_payload(value: Any, redactor: Redactor) -> Any:
    """Recursively scrub strings inside a payload, preserving its shape."""
    if isinstance(value, str):
        return redactor(value)
    if isinstance(value, dict):
        return {k: redact_payload(v, redactor) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_payload(v, redactor) for v in value]
    return value


def normalize(record: RawRecord, ctx: NormalizeContext | None = None) -> Posting:
    """Normalize one record. Raises NormalizeError on anything unusable."""
    context = ctx or NormalizeContext()
    normalizer = _REGISTRY.get(record.source)
    if normalizer is None:
        raise NormalizeError(
            f"no normalizer registered for source {record.source.value!r}. "
            f"Registered: {[s.value for s in registered_sources()]}"
        )
    posting = normalizer(record, context)
    if context.payload_redactor is not None:
        scrubbed = redact_payload(posting.raw_payload, context.payload_redactor)
        posting = posting.model_copy(
            update={"raw_payload": scrubbed, "raw_hash": build_raw_hash(scrubbed)}
        )
    return posting


def normalize_many(
    records: Iterable[RawRecord], ctx: NormalizeContext | None = None
) -> tuple[list[Posting], list[NormalizeFailure]]:
    """Normalize a batch. Collects failures instead of aborting."""
    postings: list[Posting] = []
    failures: list[NormalizeFailure] = []
    for record in records:
        try:
            postings.append(normalize(record, ctx))
        except Exception as exc:
            failure = NormalizeFailure(
                source=record.source,
                native_id=record.native_id,
                error=f"{type(exc).__name__}: {exc}",
                payload_keys=sorted(record.payload)[:20],
            )
            failures.append(failure)
            log.error(
                "normalize failed",
                extra={
                    "source": record.source.value,
                    "native_id": record.native_id,
                    "error": failure.error[:300],
                },
            )
    if failures:
        log.warning(
            "normalize completed with failures",
            extra={"ok": len(postings), "failed": len(failures)},
        )
    return postings, failures
