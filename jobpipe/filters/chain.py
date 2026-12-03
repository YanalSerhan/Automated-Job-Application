"""Runs the rule filters in order and records a terminal decision.

Deferral is the mechanism behind the two-phase fetch. A rule needing a
description, run before enrichment, reports DEFERRED instead of guessing.
The chain's overall verdict is then DEFERRED, no decision row is written,
and the posting stays eligible for enrichment. Nothing is silently passed
or silently dropped on data we have not fetched yet.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from jobpipe.filters.rules import (
    DEFAULT_RULES,
    FilterConfig,
    FilterResult,
    FilterVerdict,
    Rule,
)
from jobpipe.logging_setup import get_logger
from jobpipe.models import Posting

log = get_logger("filters")


@dataclass(frozen=True)
class ChainOutcome:
    posting_id: str
    verdict: FilterVerdict
    reason: str
    rejected_by: str | None = None
    results: list[FilterResult] = field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        """True when a decision was reached on the data available."""
        return self.verdict in (FilterVerdict.PASS, FilterVerdict.REJECT)

    @property
    def deferred_rules(self) -> list[str]:
        return [r.rule for r in self.results if r.verdict is FilterVerdict.DEFERRED]


class FilterChain:
    def __init__(self, config: FilterConfig, rules: Sequence[Rule] | None = None) -> None:
        self.config = config
        self.rules: tuple[Rule, ...] = tuple(rules if rules is not None else DEFAULT_RULES)

    def run(self, posting: Posting, *, stop_early: bool = True) -> ChainOutcome:
        """Evaluate one posting.

        stop_early=True stops at the first rejection, which is what a real
        run wants. --explain passes False to show the whole chain.
        """
        has_description = bool(posting.description and posting.description.strip())
        results: list[FilterResult] = []
        rejected_by: str | None = None
        reject_reason = ""

        for rule in self.rules:
            if rule.requires_description and not has_description:
                results.append(
                    FilterResult(
                        rule.name,
                        FilterVerdict.DEFERRED,
                        "needs the full description; waiting on enrichment",
                    )
                )
                continue

            result = rule.check(posting, self.config)
            results.append(result)
            if result.rejected and rejected_by is None:
                rejected_by, reject_reason = result.rule, result.reason
                if stop_early:
                    break

        if rejected_by is not None:
            log.info(
                "filter reject",
                extra={"posting_id": posting.id, "rule": rejected_by, "reason": reject_reason},
            )
            return ChainOutcome(
                posting.id, FilterVerdict.REJECT, reject_reason, rejected_by, results
            )

        deferred = [r for r in results if r.verdict is FilterVerdict.DEFERRED]
        if deferred:
            return ChainOutcome(
                posting.id,
                FilterVerdict.DEFERRED,
                f"passed every cheap rule; {len(deferred)} rule(s) await the description",
                None,
                results,
            )

        return ChainOutcome(posting.id, FilterVerdict.PASS, "passed every rule", None, results)

    def run_many(
        self, postings: Iterable[Posting], *, stop_early: bool = True
    ) -> list[ChainOutcome]:
        return [self.run(p, stop_early=stop_early) for p in postings]
