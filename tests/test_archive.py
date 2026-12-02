"""Unit tests for local ZIP inspection, traversal blocking, and selective extraction.

Purpose:
    Verifies that `archive_service.py` and `filters.py` only surface eligible
    `.mb`/`.spp` members, reject path-traversal entries, extract strictly the
    selected members without leaving `.zip` files in the review folder, and
    abort if a ZIP member's identity changes between preview and extraction.

Connections:
    - Tests `flow_review_downloader.archive_service` and
      `flow_review_downloader.filters.zip_member_safe_name`.
"""

import zipfile
from pathlib import Path

import pytest

from flow_review_downloader.archive_service import (
    ArchiveError,
    eligible_payload_members,
    extract_selected_members,
    list_zip_members,
)
from flow_review_downloader.filters import zip_member_safe_name


# Verify a mixed ZIP archive yields only .mb and .spp members when filtered for eligible payloads.
def test_mixed_zip_only_eligible_members(tmp_path: Path):
    zpath = tmp_path / "mixed.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("model.mb", b"MB")
        zf.writestr("tex.spp", b"SPP")
        zf.writestr("preview.png", b"PNG")
        zf.writestr("mesh.fbx", b"FBX")
        zf.writestr("sculpt.ztl", b"ZTL")
    members = list_zip_members(zpath)
    eligible = eligible_payload_members(members)
    names = sorted(m.basename for m in eligible)
    assert names == ["model.mb", "tex.spp"]


# Verify parent-traversal and absolute paths inside ZIP archives are rejected while normal nested paths pass.
def test_rejects_traversal_member_name():
    assert zip_member_safe_name("../escape.mb") is None
    assert zip_member_safe_name("/abs/path.mb") is None
    assert zip_member_safe_name("ok/nested.mb") == "nested.mb"


# Verify selective extraction writes only the checked member into the review folder and leaves no .zip behind.
def test_selective_extract_and_no_leftover_zip(tmp_path: Path):
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("a.mb", b"AAA")
        zf.writestr("b.spp", b"BBB")
        zf.writestr("c.png", b"CCC")
    members = eligible_payload_members(list_zip_members(zpath))
    # Only extract a.mb
    a = next(m for m in members if m.basename == "a.mb")
    dest = tmp_path / "Review_01Dec2026"
    written = extract_selected_members(
        zpath,
        [(a.index, a.name)],
        dest,
        {a.index: "a.mb"},
    )
    assert len(written) == 1
    assert (dest / "a.mb").read_bytes() == b"AAA"
    assert not (dest / "b.spp").exists()
    assert not (dest / "c.png").exists()
    assert not list(dest.glob("*.zip"))


# Verify a manually re-checked member replaces the file already in the review folder.
def test_extract_overwrites_existing_member_when_requested(tmp_path: Path):
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("a.mb", b"NEW-BYTES")
    dest = tmp_path / "Review_01Dec2026"
    dest.mkdir()
    (dest / "a.mb").write_bytes(b"OLD-CORRUPT")
    written = extract_selected_members(
        zpath,
        [(0, "a.mb")],
        dest,
        {0: "a.mb"},
        overwrite=True,
    )
    assert written[0][1].read_bytes() == b"NEW-BYTES"
    with pytest.raises(ArchiveError, match="overwrite"):
        extract_selected_members(zpath, [(0, "a.mb")], dest, {0: "a.mb"}, overwrite=False)


# Verify extraction raises ArchiveError if a ZIP member's name at the given index no longer matches preview.
def test_member_identity_mismatch_rejected(tmp_path: Path):
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("a.mb", b"AAA")
    with pytest.raises(ArchiveError, match="changed"):
        extract_selected_members(
            zpath,
            [(0, "wrong.mb")],
            tmp_path / "out",
            {0: "a.mb"},
        )
