"""Stage 3 rule filters.

The fixture drives every rule in both directions. Over-filtering is the
failure mode that matters here -- a rule that is too broad produces a tidy,
confident, empty funnel -- so the pass cases are as important as the
rejections, and several exist specifically to pin down behaviour that a
careless keyword list would get wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobpipe.filters import (
    FilterChain,
    FilterConfig,
    FilterVerdict,
    MAX_YEARS_ALLOWED,
    parse_years,
)
from jobpipe.filters.matcher import compile_term, compile_terms, find_matches
from jobpipe.filters.rules import (
    CoreDisciplineRule,
    ExperienceRule,
    LocationRule,
    SeniorityRule,
)
from jobpipe.models import Posting, RemoteMode, Source

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "filters.json"
FIXTURE = Path(__file__).parent / "fixtures" / "filter_postings.json"


@pytest.fixture(scope="module")
def cfg() -> FilterConfig:
    return FilterConfig.load(CONFIG_PATH)


@pytest.fixture(scope="module")
def chain(cfg: FilterConfig) -> FilterChain:
    return FilterChain(cfg)


def build(
    title: str,
    location: str | None = None,
    description: str | None = None,
    remote: str = "unknown",
    native_id: str = "1",
) -> Posting:
    return Posting.build(
        source=Source.GREENHOUSE,
        native_id=native_id,
        title=title,
        company="Example Corp",
        url=f"https://boards.greenhouse.io/example/jobs/{native_id}",
        location=location,
        description=description,
        remote=RemoteMode(remote),
    )


def fixture_cases() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["postings"]


# --- the fixture, case by case ----------------------------------------


@pytest.mark.parametrize("case", fixture_cases(), ids=lambda c: c["case"])
def test_fixture_cases(chain: FilterChain, case: dict) -> None:
    posting = build(case["title"], case["location"], case["description"], case["remote"])
    outcome = chain.run(posting)
    assert outcome.verdict.value == case["expect"], (
        f"{case['case']}: expected {case['expect']}, got {outcome.verdict.value} "
        f"({outcome.rejected_by}: {outcome.reason})"
    )
    if case["expect_rule"] is not None:
        assert outcome.rejected_by == case["expect_rule"], (
            f"{case['case']}: rejected by {outcome.rejected_by}, expected {case['expect_rule']}"
        )


def test_every_rejection_carries_a_reason(chain: FilterChain) -> None:
    """A posting that vanishes without a logged reason is a bug."""
    for case in fixture_cases():
        posting = build(case["title"], case["location"], case["description"], case["remote"])
        outcome = chain.run(posting)
        assert outcome.reason.strip()
        for result in outcome.results:
            assert result.reason.strip(), f"{result.rule} returned no reason"


# --- the pass cases that a careless list would break -------------------


def test_nice_to_have_infra_does_not_reject(chain: FilterChain) -> None:
    """Tier 1 keys on the title. A backend role mentioning Kubernetes,
    AWS and Terraform in the body must survive stage 3."""
    posting = build(
        "Backend Engineer",
        "Tel Aviv, Israel",
        "Python and PostgreSQL. Nice to have: Kubernetes, AWS, Terraform. 1-2 years.",
        "hybrid",
    )
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_systems_engineer_is_not_excluded(chain: FilterChain) -> None:
    """The profile is strong at the OS boundary. 'Systems Engineer' must not
    be caught by the sysadmin keywords."""
    posting = build("Systems Engineer", "Haifa, Israel", "C++20, Linux internals.", "onsite")
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_software_verification_engineer_is_not_excluded(chain: FilterChain) -> None:
    """cv.md's strongest evidence is verification infrastructure, and
    voice.md contains a verification-engineer letter. Only *hardware*
    verification markers (RTL, SystemVerilog, UVM) may reject."""
    posting = build(
        "Verification Engineer",
        "Haifa, Israel",
        "Build test harnesses, fuzzing and fault injection for a storage engine. 2 years.",
        "onsite",
    )
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_entry_level_beats_a_stated_years_figure(chain: FilterChain) -> None:
    posting = build(
        "Software Engineer - New Grad",
        "Tel Aviv, Israel",
        "Graduate track. Elsewhere we say 3+ years but this role is for new graduates.",
        "onsite",
    )
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_missing_location_does_not_reject(chain: FilterChain) -> None:
    """Rejecting on absent data is the over-filtering mistake."""
    posting = build("Software Engineer", None, "Python backend. 1 year.", "unknown")
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_two_years_exactly_is_in_scope(chain: FilterChain) -> None:
    posting = build("Software Engineer", "Tel Aviv, Israel", "2+ years of Python.", "hybrid")
    assert chain.run(posting).verdict is FilterVerdict.PASS


def test_three_years_is_out_of_scope(chain: FilterChain) -> None:
    posting = build("Software Engineer", "Tel Aviv, Israel", "3+ years of Python.", "hybrid")
    outcome = chain.run(posting)
    assert outcome.verdict is FilterVerdict.REJECT
    assert outcome.rejected_by == "experience_years"


# --- deferral and the two-phase fetch ----------------------------------


def test_missing_description_defers_rather_than_guessing(chain: FilterChain) -> None:
    posting = build("Software Engineer", "Tel Aviv, Israel", None, "hybrid")
    outcome = chain.run(posting)
    assert outcome.verdict is FilterVerdict.DEFERRED
    assert not outcome.is_terminal
    assert set(outcome.deferred_rules) == {
        "experience_years",
        "remote_restriction",
        "work_authorization",
    }


def test_title_rules_still_reject_without_a_description(chain: FilterChain) -> None:
    """The whole point of phase one: reject on the title for free, before
    paying for a description fetch."""
    outcome = chain.run(build("Senior Software Engineer", "Tel Aviv, Israel", None))
    assert outcome.verdict is FilterVerdict.REJECT
    assert outcome.rejected_by == "seniority"


def test_blank_description_is_treated_as_absent(chain: FilterChain) -> None:
    outcome = chain.run(build("Software Engineer", "Tel Aviv, Israel", "   ", "hybrid"))
    assert outcome.verdict is FilterVerdict.DEFERRED


# --- chain mechanics ---------------------------------------------------


def test_stop_early_halts_at_the_first_rejection(chain: FilterChain) -> None:
    outcome = chain.run(build("Senior iOS Developer", "Austin, Texas", "5+ years"), stop_early=True)
    assert outcome.rejected_by == "seniority"
    assert len(outcome.results) == 1


def test_explain_mode_evaluates_every_rule(chain: FilterChain) -> None:
    outcome = chain.run(
        build("Senior iOS Developer", "Austin, Texas", "5+ years"), stop_early=False
    )
    assert len(outcome.results) == 7
    rejected = {r.rule for r in outcome.results if r.rejected}
    assert {"seniority", "core_discipline", "location", "experience_years"} <= rejected
    assert outcome.rejected_by == "seniority"  # first, most informative


def test_rule_order_puts_discipline_before_title_match(chain: FilterChain) -> None:
    """'Mobile Developer' should read as a discipline rejection, not as
    'title matches no target role'."""
    outcome = chain.run(build("Mobile Developer", "Tel Aviv, Israel", "Swift."))
    assert outcome.rejected_by == "core_discipline"


def test_config_missing_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="filter config not found"):
        FilterConfig.load(tmp_path / "nope.json")


def test_config_rejects_wrong_shape(tmp_path: Path) -> None:
    bad = tmp_path / "filters.json"
    bad.write_text('{"seniority_reject": "senior"}', encoding="utf-8")
    with pytest.raises(ValueError, match="must be a list"):
        FilterConfig.load(bad)


# --- individual rules in isolation -------------------------------------


def test_seniority_rule_allows_associate(cfg: FilterConfig) -> None:
    result = SeniorityRule().check(build("Associate Software Engineer"), cfg)
    assert result.verdict is FilterVerdict.PASS


def test_core_discipline_names_the_group(cfg: FilterConfig) -> None:
    result = CoreDisciplineRule().check(build("Android Engineer"), cfg)
    assert result.rejected
    assert "mobile" in result.reason
    assert result.evidence


def test_location_rule_accepts_many_israeli_cities(cfg: FilterConfig) -> None:
    rule = LocationRule()
    for city in ["Tel Aviv", "Haifa", "Herzliya", "Yokneam", "Be'er Sheva", "Ramat Gan"]:
        result = rule.check(build("Software Engineer", f"{city}, Israel"), cfg)
        assert result.verdict is FilterVerdict.PASS, city


def test_experience_rule_reports_what_it_matched(cfg: FilterConfig) -> None:
    result = ExperienceRule().check(
        build("Software Engineer", "Tel Aviv", "We need a minimum 6 years of experience."), cfg
    )
    assert result.rejected
    assert "6 years" in result.reason
    assert any("6 years" in e for e in result.evidence)


# --- years parsing -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2+ years of experience", 2.0),
        ("3-5 years of industry experience", 3.0),
        ("3 – 5 years", 3.0),
        ("3 to 5 years", 3.0),
        ("minimum 3 years", 3.0),
        ("min. 2 years", 2.0),
        ("at least 2 years", 2.0),
        ("two years of professional experience", 2.0),
        ("24 months of hands-on work", 2.0),
        ("18 months experience", 1.5),
        ("0-2 years", 0.0),
        ("5 yrs+ required", 5.0),
        ("3+ years. Also 2+ years with Python.", 2.0),
        ("No experience required", None),
        ("Join our team of 200 engineers", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_years(text: str | None, expected: float | None) -> None:
    assert parse_years(text).min_years == expected


@pytest.mark.parametrize(
    "text",
    ["Founded 30 years ago", "We are a 12 years old company", "The company is 40 years old"],
)
def test_durations_are_not_requirements(text: str) -> None:
    """A company's age is not an experience requirement."""
    assert parse_years(text).min_years is None


def test_minimum_is_taken_across_several_statements() -> None:
    finding = parse_years("Requires 5+ years. For juniors, 1+ years may suffice.")
    assert finding.min_years == 1.0
    assert len(finding.matches) >= 2


def test_unparseable_is_within_limit() -> None:
    """Absent data must not reject."""
    assert parse_years(None).within_limit
    assert parse_years("no numbers here").within_limit


def test_limit_boundary() -> None:
    assert parse_years(f"{MAX_YEARS_ALLOWED:g}+ years").within_limit
    assert not parse_years("3+ years").within_limit


# --- the matcher collision guards --------------------------------------


@pytest.mark.parametrize(
    ("term", "should_match", "must_not_match"),
    [
        (
            "c",
            ["C Developer", "Embedded C Engineer"],
            ["C++ Engineer", "C# Developer", "CTO", ".NET/C# dev"],
        ),
        (
            "r",
            ["R Programmer", "Statistician (R)"],
            ["R&D Engineer", "React Developer", "RTL Designer", "HR Manager"],
        ),
        (
            "go",
            ["Go Backend Engineer", "Go/Python dev"],
            ["Google Cloud Engineer", "MongoDB Admin", "Golang Engineer"],
        ),
        ("golang", ["Golang Engineer"], ["Go Backend Engineer"]),
        ("c++", ["C++ Engineer"], ["C# Developer", "C Developer"]),
        ("c#", ["C# Developer"], ["C++ Engineer", "C Developer"]),
        (
            ".net",
            [".NET Developer", "ASP.NET engineer"],
            ["Network Engineer", "Netanya office", "subnet.network"],
        ),
        ("lead", ["Team Lead", "Tech Lead"], ["Leading Engineer", "Leadership"]),
        ("sre", ["SRE Engineer"], ["Sresearch"]),
        ("tel aviv", ["Tel Aviv, Israel", "Tel-Aviv", "Tel  Aviv"], ["Aviv Street"]),
        ("uvm", ["UVM Verification Engineer"], ["Verification Engineer"]),
    ],
)
def test_matcher_boundaries(term: str, should_match: list[str], must_not_match: list[str]) -> None:
    pattern = compile_term(term)
    for text in should_match:
        assert pattern.search(text), f"{term!r} should match {text!r}"
    for text in must_not_match:
        assert not pattern.search(text), f"{term!r} must NOT match {text!r}"


def test_compile_term_rejects_empty() -> None:
    with pytest.raises(ValueError):
        compile_term("   ")


def test_find_matches_deduplicates_and_limits() -> None:
    patterns = compile_terms(["python", "sql"])
    found = find_matches("Python, SQL, python again, sql again", patterns)
    assert len(found) == 2


def test_find_matches_preserves_source_casing() -> None:
    assert find_matches("We use PYTHON here", compile_terms(["python"])) == ["PYTHON"]


def test_find_matches_on_empty_text() -> None:
    assert find_matches(None, compile_terms(["python"])) == []
