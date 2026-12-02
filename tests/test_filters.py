"""Unit tests for asset category and payload filename filtering rules.

Purpose:
    Verifies the strict allowlists in `filters.py`: only Weapons, Environment,
    Items, and Vehicles assets (with optional Prop -> Items alias) and only
    case-insensitive `.mb` / `.spp` files (plus `.zip` for inspection) survive
    filtering while Characters, double extensions, and prohibited formats are
    explicitly excluded with reasons.

Connections:
    - Tests `flow_review_downloader.filters` using `flow_review_downloader.models`.
"""

from flow_review_downloader.filters import (
    FilterConfig,
    classify_filename,
    filter_source_files,
    is_allowed_payload_filename,
    resolve_category,
)
from flow_review_downloader.models import AssetRef, SourceFile, SourceKind, VersionRef


# Helper factory creating a minimal SourceFile fixture for filter unit tests.
def _src(filename, category, kind=SourceKind.DIRECT, sid="1"):
    return SourceFile(
        source_id=sid,
        asset=AssetRef(1, "A", "A", category),
        version=VersionRef(1, "v1", "v1"),
        filename=filename,
        kind=kind,
    )


# Verify canonical asset categories and singular/plural aliases map cleanly to the four allowed buckets.
def test_allowed_categories_and_aliases():
    for raw, expected in [
        ("Weapons", "Weapons"),
        ("weapon", "Weapons"),
        ("Environment", "Environment"),
        ("Item", "Items"),
        ("Vehicles", "Vehicles"),
    ]:
        cat, reason = resolve_category(raw)
        assert cat == expected, reason


# Verify Character, NPC, unknown types, and default Prop categories are excluded with descriptive reasons.
def test_character_and_unknown_excluded():
    assert resolve_category("Character")[0] is None
    assert resolve_category("NPC")[0] is None
    assert resolve_category("MysteryType")[0] is None
    cat, reason = resolve_category("Prop")
    assert cat is None
    assert "Props" in (reason or "")


# Verify enabling `treat_props_as_items` maps Prop assets into the allowed Items category.
def test_props_alias_optional():
    cat, _ = resolve_category("Prop", FilterConfig(treat_props_as_items=True))
    assert cat == "Items"


# Verify .mb/.spp (case-insensitive) pass, double extensions fail, prohibited formats are tagged, and .zip is recognized.
def test_extensions():
    assert is_allowed_payload_filename("tank.mb")
    assert is_allowed_payload_filename("tank.MB")
    assert is_allowed_payload_filename("tex.spp")
    assert not is_allowed_payload_filename("example.mb.exe")
    assert not is_allowed_payload_filename("preview.png")
    assert classify_filename("mesh.fbx")[0] == "prohibited"
    assert classify_filename("sculpt.ztl")[0] == "prohibited"
    assert classify_filename("pack.zip")[0] == "zip"


# Verify the end-to-end filter pipeline drops Character .mb files and Weapons .png files with clear exclusion reasons.
def test_filter_pipeline_excludes_character_even_with_mb():
    kept, excl = filter_source_files(
        [
            _src("hero.mb", "Character", sid="c1"),
            _src("sword.mb", "Weapons", sid="w1"),
            _src("shot.png", "Weapons", sid="p1"),
        ]
    )
    assert [k.filename for k in kept] == ["sword.mb"]
    assert any("Character" in (e.reason or "") for e in excl)
    assert any("png" in (e.reason or "").lower() for e in excl)
