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


def test_rejects_traversal_member_name():
    assert zip_member_safe_name("../escape.mb") is None
    assert zip_member_safe_name("/abs/path.mb") is None
    assert zip_member_safe_name("ok/nested.mb") == "nested.mb"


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
