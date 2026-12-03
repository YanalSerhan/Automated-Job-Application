"""The individual rule filters. Cheap, deterministic, no LLM, no network.

Every rule returns a verdict AND a reason. A posting that disappears
without a logged reason is a bug, not a filter.

Rules are split by what data they need. A rule marked
``requires_description`` cannot run before the enrich phase, and reports
DEFERRED rather than guessing -- that is what makes the two-phase fetch
work: the free rules run on the list response, and descriptions are
fetched only for what survives.
"""

from __future__ import annotations

import enum
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from jobpipe.filters.experience import MAX_YEARS_ALLOWED, parse_years
from jobpipe.filters.matcher import compile_terms, find_matches, matches_any
from jobpipe.models import Posting, RemoteMode

Patterns = list[Any]


class FilterVerdict(enum.StrEnum):
    PASS = "pass"
    REJECT = "reject"
    DEFERRED = "deferred"


@dataclass(frozen=True)
class FilterResult:
    rule: str
    verdict: FilterVerdict
    reason: str
    evidence: list[str] = field(default_factory=list)

    @property
    def rejected(self) -> bool:
        return self.verdict is FilterVerdict.REJECT


@dataclass
class FilterConfig:
    seniority: Patterns
    entry_level: Patterns
    target_titles: Patterns
    disciplines: dict[str, Patterns]
    israel: Patterns
    remote: Patterns
    remote_restrictions: Patterns
    ambiguous_region: Patterns
    work_authorization: Patterns

    @classmethod
    def load(cls, path: str | Path) -> FilterConfig:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(
                f"filter config not found at {p}. Stage 3 cannot run without it; "
                "it holds every keyword list and must not be hardcoded."
            )
        raw: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))

        def terms(key: str) -> Patterns:
            value = raw.get(key)
            if not isinstance(value, list):
                raise ValueError(f"{p}: '{key}' must be a list of keywords")
            return compile_terms(value)

        groups = raw.get("core_discipline_exclude", {})
        if not isinstance(groups, dict):
            raise ValueError(f"{p}: 'core_discipline_exclude' must be an object")

        return cls(
            seniority=terms("seniority_reject"),
            entry_level=terms("entry_level_signals"),
            target_titles=terms("target_titles"),
            disciplines={name: compile_terms(kw) for name, kw in groups.items()},
            israel=terms("israel_location"),
            remote=terms("remote_signals"),
            remote_restrictions=terms("remote_region_restrictions"),
            ambiguous_region=terms("ambiguous_region"),
            work_authorization=terms("work_authorization_reject"),
        )


class Rule(ABC):
    name: ClassVar[str]
    requires_description: ClassVar[bool] = False

    @abstractmethod
    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult: ...

    def _ok(self, reason: str, evidence: list[str] | None = None) -> FilterResult:
        return FilterResult(self.name, FilterVerdict.PASS, reason, evidence or [])

    def _no(self, reason: str, evidence: list[str] | None = None) -> FilterResult:
        return FilterResult(self.name, FilterVerdict.REJECT, reason, evidence or [])


class SeniorityRule(Rule):
    """Reject Senior/Staff/Principal/Lead/Manager, unless the title also
    carries an entry-level marker (an "Associate Engineer" is not senior)."""

    name = "seniority"

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        entry = find_matches(posting.title, cfg.entry_level)
        if entry:
            return self._ok(f"entry-level title: {entry[0]}", entry)
        hits = find_matches(posting.title, cfg.seniority)
        if hits:
            return self._no(f"title is senior-level: {', '.join(hits)}", hits)
        return self._ok("title carries no seniority marker")


class CoreDisciplineRule(Rule):
    """Tier 1 of the D4 tiering. Matched on the TITLE only.

    The title says what the job IS; a description mentions every technology
    in the building. A backend role listing Kubernetes under "nice to have"
    must survive this rule -- only a role *titled* platform/infra/SRE is
    rejected here.
    """

    name = "core_discipline"

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        for group, patterns in cfg.disciplines.items():
            hits = find_matches(posting.title, patterns)
            if hits:
                return self._no(
                    f"core discipline is outside the profile ({group}): {', '.join(hits)}",
                    hits,
                )
        return self._ok("core discipline is inside the profile")


class TargetTitleRule(Rule):
    """A safety net: the title must look like a software or ML role at all."""

    name = "target_title"

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        hits = find_matches(posting.title, cfg.target_titles)
        if hits:
            return self._ok(f"matches target role: {hits[0]}", hits)
        return self._no(f"title matches no target role: {posting.title!r}")


class LocationRule(Rule):
    """Remote, or hybrid/on-site in Israel.

    Deliberately a whitelist. Blacklisting every non-Israeli location is
    unbounded and fails open on the ones it misses; requiring a positive
    Israel-or-remote signal fails closed and is auditable. An absent
    location passes, because rejecting on missing data is the
    over-filtering mistake.
    """

    name = "location"

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        haystack = " | ".join(filter(None, [posting.location, posting.title]))

        israel = find_matches(haystack, cfg.israel)
        if israel:
            return self._ok(f"in Israel: {israel[0]}", israel)

        remote_hits = find_matches(haystack, cfg.remote)
        if posting.remote is RemoteMode.REMOTE or remote_hits:
            blocked = find_matches(haystack, cfg.remote_restrictions)
            if blocked:
                return self._no(f"remote but restricted away from Israel: {blocked[0]}", blocked)
            return self._ok("remote", remote_hits or ["remote"])

        ambiguous = find_matches(haystack, cfg.ambiguous_region)
        if ambiguous:
            return self._ok(
                f"region is ambiguous, leaving it to the scorer: {ambiguous[0]}", ambiguous
            )

        if not posting.location:
            return self._ok("no location stated; not rejecting on missing data")

        return self._no(f"neither Israel nor remote: {posting.location!r}")


class RemoteRestrictionRule(Rule):
    """A remote posting whose body restricts it to another region.

    Separate from LocationRule because the restriction is almost always in
    the description, not the location field -- "Remote" on a US board
    routinely means US-only.
    """

    name = "remote_restriction"
    requires_description = True

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        if posting.location and matches_any(posting.location, cfg.israel):
            return self._ok("located in Israel; region restriction does not apply")
        hits = find_matches(posting.description, cfg.remote_restrictions)
        if hits:
            return self._no(f"description restricts the region: {hits[0]}", hits)
        return self._ok("no region restriction in the description")


class ExperienceRule(Rule):
    """D3: 0-2 years in scope, judged on the MINIMUM stated."""

    name = "experience_years"
    requires_description = True

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        entry = find_matches(posting.title, cfg.entry_level) or find_matches(
            posting.description, cfg.entry_level
        )
        finding = parse_years(posting.description)

        if entry:
            return self._ok(
                f"entry-level signal: {entry[0]}"
                + (f" (stated minimum {finding.min_years:g}y ignored)" if finding.parsed else ""),
                entry + finding.matches,
            )
        if not finding.parsed:
            return self._ok("no experience requirement found; leaving it to the scorer")
        if finding.min_years is not None and finding.min_years > MAX_YEARS_ALLOWED:
            return self._no(
                f"requires {finding.min_years:g} years (limit {MAX_YEARS_ALLOWED:g})",
                finding.matches,
            )
        return self._ok(f"requires {finding.min_years:g} years, within limit", finding.matches)


class WorkAuthorizationRule(Rule):
    """Unambiguous disqualifiers only.

    Narrow on purpose: no work-authorization status is recorded in cv.md or
    target.md, so this rejects only requirements nobody could satisfy from
    Israel -- a US security clearance, a citizenship requirement, ITAR.
    Visa and relocation questions are left to the scorer and the queue.
    """

    name = "work_authorization"
    requires_description = True

    def check(self, posting: Posting, cfg: FilterConfig) -> FilterResult:
        hits = find_matches(posting.description, cfg.work_authorization)
        if hits:
            return self._no(f"requires clearance or citizenship: {hits[0]}", hits)
        return self._ok("no clearance or citizenship requirement found")


# Cheapest and most decisive first, so the logged reason is the most
# informative one: "Mobile Developer" should read as a discipline
# rejection, not as "title matches no target role".
DEFAULT_RULES: tuple[Rule, ...] = (
    SeniorityRule(),
    CoreDisciplineRule(),
    TargetTitleRule(),
    LocationRule(),
    ExperienceRule(),
    RemoteRestrictionRule(),
    WorkAuthorizationRule(),
)
