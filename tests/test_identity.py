from __future__ import annotations

import pytest

from jobpipe.identity import (
    company_key,
    dedupe_key,
    load_company_aliases,
    normalize_company_name,
    normalize_title,
    posting_id,
    raw_hash,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Acme", "acme"),
        ("Acme Ltd", "acme"),
        ("Acme, Inc.", "acme"),
        ("ACME LLC", "acme"),
        ("Acme GmbH", "acme"),
        ("Acme Israel", "acme"),
        ("Acme Ltd. (Israel)", "acme"),
        ("Procter & Gamble", "procterandgamble"),
        ("Zürich Insurance AG", "zurichinsurance"),
    ],
)
def test_legal_and_geo_suffixes_stripped(raw: str, expected: str) -> None:
    assert normalize_company_name(raw) == expected


def test_dangling_token_guard() -> None:
    """Stripping a trailing geo token must not leave a preposition hanging."""
    assert normalize_company_name("Bank of Israel") == "bankofisrael"


def test_descriptive_words_are_not_stripped() -> None:
    """Stripping 'Systems'/'Software' would merge different employers."""
    assert normalize_company_name("Nortech Systems") != normalize_company_name("Nortech Software")


def test_company_key_empty_rejected() -> None:
    with pytest.raises(ValueError):
        company_key("   ")


def test_alias_matches_raw_and_normalized_forms() -> None:
    assert company_key("Acme Global Holdings", {"acme global holdings": "acme"}) == "acme"
    assert company_key("Acme Ltd", {"acme": "acmegroup"}) == "acmegroup"


def test_load_aliases_missing_file_is_not_an_error(tmp_path) -> None:
    assert load_company_aliases(tmp_path / "nope.json") == {}


def test_load_aliases_reads_table(tmp_path) -> None:
    p = tmp_path / "a.json"
    p.write_text('{"aliases": {"acme ltd": "acme"}}', encoding="utf-8")
    assert load_company_aliases(p) == {"acme ltd": "acme"}


def test_load_aliases_rejects_wrong_shape(tmp_path) -> None:
    p = tmp_path / "a.json"
    p.write_text('{"aliases": ["acme"]}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_company_aliases(p)


def test_dedupe_collapses_company_variants_and_title_spacing() -> None:
    a = dedupe_key(company_key("Acme Ltd"), "Software Engineer")
    b = dedupe_key(company_key("Acme Israel"), "software   engineer")
    assert a == b


def test_dedupe_keeps_parentheticals_distinct() -> None:
    """'Engineer (Backend)' and 'Engineer (Frontend)' are different jobs."""
    assert dedupe_key("acme", "Engineer (Backend)") != dedupe_key("acme", "Engineer (Frontend)")


def test_dedupe_distinguishes_companies() -> None:
    assert dedupe_key("acme", "Software Engineer") != dedupe_key("globex", "Software Engineer")


@pytest.mark.parametrize("bad", ["", "   "])
def test_dedupe_requires_title(bad: str) -> None:
    with pytest.raises(ValueError):
        dedupe_key("acme", bad)


def test_normalize_title_strips_punctuation_not_words() -> None:
    assert (
        normalize_title("Software Engineer, Backend (Remote)") == "software engineer backend remote"
    )


def test_posting_id_is_stable_and_trimmed() -> None:
    assert posting_id("Greenhouse", " 4567890 ") == "greenhouse:4567890"
    assert posting_id("lever", "abc") == posting_id("lever", "abc")


@pytest.mark.parametrize(
    ("source", "native"), [("", "1"), ("greenhouse", ""), ("greenhouse", "  ")]
)
def test_posting_id_requires_both_parts(source: str, native: str) -> None:
    with pytest.raises(ValueError):
        posting_id(source, native)


def test_raw_hash_is_key_order_independent() -> None:
    assert raw_hash({"a": 1, "b": [1, 2]}) == raw_hash({"b": [1, 2], "a": 1})


def test_raw_hash_detects_change() -> None:
    assert raw_hash({"a": 1}) != raw_hash({"a": 2})


# --- location bucket in the dedupe key ---------------------------------
#
# Regression: "Software Engineer" in Tel Aviv and the same title at the
# same company in Austin shared a dedupe_key. Canonical selection then
# kept whichever had the lexically smaller id and silently discarded the
# other -- so an Israeli job could be hidden behind a US one and never
# reach the queue.


def test_same_title_different_country_stays_two_jobs() -> None:
    il = dedupe_key("acme", "Software Engineer", "Tel Aviv, Israel")
    us = dedupe_key("acme", "Software Engineer", "Austin, Texas")
    assert il != us


def test_israel_and_remote_israel_are_one_job() -> None:
    """A job on the company board as 'Tel Aviv' and on an aggregator as
    'Remote - Israel' is one job, and must still dedupe."""
    a = dedupe_key("acme", "Software Engineer", "Tel Aviv, Israel")
    b = dedupe_key("acme", "Software Engineer", "Remote - Israel")
    assert a == b


def test_israeli_cities_share_a_bucket() -> None:
    a = dedupe_key("acme", "Software Engineer", "Haifa, Israel")
    b = dedupe_key("acme", "Software Engineer", "Tel Aviv")
    assert a == b


def test_absent_locations_share_a_bucket() -> None:
    assert dedupe_key("acme", "Software Engineer") == dedupe_key("acme", "Software Engineer", None)


def test_unlocated_remote_is_its_own_bucket() -> None:
    """Accepted split: a bare 'Remote' with no country cannot be proven
    Israel-eligible, so it does not merge with an Israeli posting.
    Splitting costs a second score; merging could cost the job."""
    assert dedupe_key("acme", "Software Engineer", "Remote") != dedupe_key(
        "acme", "Software Engineer", "Tel Aviv, Israel"
    )


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Tel Aviv, Israel", "il"),
        ("Haifa", "il"),
        ("Remote - Israel", "il"),
        ("Yokneam Illit", "il"),
        ("Be'er Sheva", "il"),
        ("Remote", "remote"),
        ("Work from home", "remote"),
        ("Anywhere", "remote"),
        ("Austin, Texas", "other"),
        ("Berlin, Germany", "other"),
        (None, "unknown"),
        ("", "unknown"),
        ("   ", "unknown"),
    ],
)
def test_location_bucket(location: str | None, expected: str) -> None:
    from jobpipe.identity import location_bucket

    assert location_bucket(location) == expected


def test_location_bucket_is_config_independent() -> None:
    """identity.py must not depend on the mutable filter config.

    If dedupe_key read its tokens from filters.json, editing a keyword
    list would silently re-key every posting in the database and
    invalidate every decision that referenced the old key.
    """
    import ast
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "jobpipe" / "identity.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    assert not any(name.startswith("jobpipe.filters") for name in imported), imported
