from datetime import date

from flow_review_downloader.paths import (
    disambiguate_filename,
    format_review_date,
    parse_review_date_label,
    review_folder_name,
    sanitize_filename,
)


def test_date_format_zero_padded_and_english_months():
    assert format_review_date(date(2026, 12, 1)) == "01Dec2026"
    assert format_review_date(date(2026, 12, 12)) == "12Dec2026"
    assert review_folder_name(date(2026, 12, 1)) == "Review_01Dec2026"
    assert review_folder_name(date(2026, 12, 12)) == "Review_12Dec2026"
    assert "-" not in format_review_date(date(2026, 1, 5))
    assert " " not in format_review_date(date(2026, 1, 5))
    assert "/" not in format_review_date(date(2026, 1, 5))


def test_parse_roundtrip():
    label = format_review_date(date(2026, 3, 9))
    assert parse_review_date_label(label) == date(2026, 3, 9)


def test_sanitize_and_collision():
    assert sanitize_filename("tank_A.mb") == "tank_A.mb"
    assert ":" not in sanitize_filename("bad:name.mb")
    reserved = {"tank_A.mb"}
    alt = disambiguate_filename("tank_A.mb", "att:1", "Tank_A", "v012", reserved)
    assert alt.casefold() != "tank_a.mb"
    assert alt.lower().endswith(".mb")
