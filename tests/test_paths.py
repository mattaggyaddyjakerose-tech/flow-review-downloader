"""Unit tests for DDMonYYYY review date formatting and Windows-safe filename helpers.

Purpose:
    Verifies locale-independent `DDMonYYYY` date formatting/parsing, flat
    `Review_<DDMonYYYY>` folder naming, Windows filename sanitization, and
    deterministic filename collision disambiguation.

Connections:
    - Tests `flow_review_downloader.paths`.
"""

from datetime import date

from flow_review_downloader.paths import (
    disambiguate_filename,
    format_review_date,
    parse_review_date_label,
    review_folder_name,
    sanitize_filename,
)


# Verify zero-padded day + fixed English month abbreviations produce `Review_DDMonYYYY` with no separators.
def test_date_format_zero_padded_and_english_months():
    assert format_review_date(date(2026, 12, 1)) == "01Dec2026"
    assert format_review_date(date(2026, 12, 12)) == "12Dec2026"
    assert review_folder_name(date(2026, 12, 1)) == "Review_01Dec2026"
    assert review_folder_name(date(2026, 12, 12)) == "Review_12Dec2026"
    assert "-" not in format_review_date(date(2026, 1, 5))
    assert " " not in format_review_date(date(2026, 1, 5))
    assert "/" not in format_review_date(date(2026, 1, 5))


# Verify formatting then parsing a review date label round-trips to the original Python date.
def test_parse_roundtrip():
    label = format_review_date(date(2026, 3, 9))
    assert parse_review_date_label(label) == date(2026, 3, 9)


# Verify illegal Windows characters are stripped and colliding filenames receive a unique suffix preserving .mb.
def test_sanitize_and_collision():
    assert sanitize_filename("tank_A.mb") == "tank_A.mb"
    assert ":" not in sanitize_filename("bad:name.mb")
    reserved = {"tank_A.mb"}
    alt = disambiguate_filename("tank_A.mb", "att:1", "Tank_A", "v012", reserved)
    assert alt.casefold() != "tank_a.mb"
    assert alt.lower().endswith(".mb")
