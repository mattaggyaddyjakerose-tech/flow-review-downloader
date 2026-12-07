"""Archive downloads are unlimited unless the user set a real size cap.

Purpose:
    The old 2 GiB default must not reject a multi-GB ZIP, and a custom cap
    must fail before any bytes are copied.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from flow_review_downloader.archive_service import (
    ArchiveError,
    ArchiveLimits,
    _CONTENT_RANGE_RE,
    archive_download_block_reason,
    copy_archive_to_staging,
    extract_selected_members,
    list_zip_members,
)
from flow_review_downloader.models import (
    AssetRef,
    DownloadItem,
    DownloadPlan,
    ProjectInfo,
    SourceFile,
    SourceKind,
    VersionRef,
)
from flow_review_downloader.settings import (
    LEGACY_MAX_ARCHIVE_BYTES,
    LEGACY_MAX_DECOMPRESSED_BYTES,
    AppSettings,
    effective_max_decompressed_bytes,
)

MP5 = "MP5_Slasher_Mags_FinalDelivery_01.zip"
MP5_BYTES = 2895984360


def _member() -> SourceFile:
    return SourceFile(
        source_id="mem:1",
        asset=AssetRef(id=1, code="Slasher", name="Slasher", category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename="mag.mb",
        kind=SourceKind.ZIP_MEMBER,
        size_bytes=1024,
        archive_source_id="arch:mp5",
        archive_filename=MP5,
        archive_member_name="mag.mb",
        archive_member_index=0,
    )


def _archive(size: int) -> SourceFile:
    return SourceFile(
        source_id="arch:mp5",
        asset=AssetRef(id=1, code="Slasher", name="Slasher", category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename=MP5,
        kind=SourceKind.UNRESOLVED_ZIP,
        size_bytes=size,
    )


# Defaults and a saved v24 settings file both mean "no size cap".
def test_default_and_legacy_settings_allow_multigig_archives():
    assert AppSettings().max_archive_bytes == 0
    assert ArchiveLimits().max_archive_bytes == 0
    loaded = AppSettings.from_dict({"max_archive_bytes": LEGACY_MAX_ARCHIVE_BYTES})
    assert loaded.max_archive_bytes == 0
    assert archive_download_block_reason(MP5_BYTES, 0, MP5) == ""
    assert archive_download_block_reason(MP5_BYTES, LEGACY_MAX_ARCHIVE_BYTES, MP5) == ""
    assert archive_download_block_reason(MP5_BYTES, None, MP5) == ""
    custom = AppSettings.from_dict({"max_archive_bytes": 1024})
    assert custom.max_archive_bytes == 1024


# Uncompressed size follows the same unlimited policy as the download cap.
def test_uncompressed_limit_is_unlimited_by_default(tmp_path: Path):
    assert AppSettings().max_decompressed_bytes == 0
    assert ArchiveLimits().max_decompressed_bytes == 0
    assert effective_max_decompressed_bytes(0) == 0
    assert effective_max_decompressed_bytes(LEGACY_MAX_ARCHIVE_BYTES) == 0
    assert effective_max_decompressed_bytes(LEGACY_MAX_DECOMPRESSED_BYTES) == 0
    assert effective_max_decompressed_bytes(None) == 0
    loaded = AppSettings.from_dict(
        {
            "max_decompressed_bytes": LEGACY_MAX_DECOMPRESSED_BYTES,
            "max_archive_bytes": LEGACY_MAX_ARCHIVE_BYTES,
        }
    )
    assert loaded.max_decompressed_bytes == 0
    assert AppSettings.from_dict({"max_decompressed_bytes": 4096}).max_decompressed_bytes == 4096

    archive = tmp_path / "wide.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("hero.mb", b"mb-bytes")
    assert list_zip_members(archive, ArchiveLimits(max_decompressed_bytes=0))
    assert list_zip_members(archive, ArchiveLimits(max_decompressed_bytes=LEGACY_MAX_ARCHIVE_BYTES))
    assert list_zip_members(
        archive, ArchiveLimits(max_decompressed_bytes=LEGACY_MAX_DECOMPRESSED_BYTES)
    )
    with pytest.raises(ArchiveError, match="uncompressed size exceeds configured limit"):
        list_zip_members(archive, ArchiveLimits(max_decompressed_bytes=1))


# Content-Range totals above 2 GiB and 4 GiB stay full Python integers.
def test_content_range_keeps_sizes_past_32_bit():
    for total in (2147483649, 4294967296, 5000000000):
        match = _CONTENT_RANGE_RE.match(f"bytes 0-0/{total}")
        assert match is not None
        assert int(match.group(3)) == total


# A known custom cap is rejected before the staging copy starts.
def test_custom_cap_rejects_known_size_before_copy(tmp_path: Path):
    source = tmp_path / "in.zip"
    source.write_bytes(b"not-a-real-zip-but-bytes")
    dest = tmp_path / "staged.zip"
    with pytest.raises(ArchiveError) as raised:
        copy_archive_to_staging(source, dest, 1024, expected_size=MP5_BYTES)
    assert "not started" in str(raised.value)
    assert not dest.exists()
    copy_archive_to_staging(source, dest, 0, expected_size=MP5_BYTES)
    assert dest.read_bytes() == source.read_bytes()


# ZIP64-capable zipfile extraction of a selected member has no 2 GiB gate.
def test_extract_allows_archive_when_the_cap_is_unlimited(tmp_path: Path):
    archive = tmp_path / MP5
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        zf.writestr("mag.mb", b"mesh-bytes")
    dest = tmp_path / "out"
    written = extract_selected_members(
        archive,
        [(0, "mag.mb")],
        dest,
        {0: "mag.mb"},
        limits=ArchiveLimits(max_archive_bytes=0),
    )
    assert written[0][1].read_bytes() == b"mesh-bytes"
    with pytest.raises(ArchiveError) as raised:
        extract_selected_members(
            archive,
            [(0, "mag.mb")],
            tmp_path / "blocked",
            {0: "mag.mb"},
            limits=ArchiveLimits(max_archive_bytes=1),
        )
    assert "not started" in str(raised.value)
    assert not (tmp_path / "blocked").exists()


# The download manager does not call fetch when the known size is over a custom cap.
def test_download_manager_does_not_fetch_an_over_cap_archive(tmp_path: Path):
    from flow_review_downloader.download_manager import DownloadManager

    settings = AppSettings(demo_mode=False, max_archive_bytes=1024, output_root=str(tmp_path))
    member = _member()
    plan = DownloadPlan(
        project=ProjectInfo(id=122, name="Valor"),
        review_date_label="04Dec2026",
        destination_dir=str(tmp_path / "reviews"),
        items=[DownloadItem(source=member, destination_name="mag.mb")],
        archives_needed={"arch:mp5": _archive(MP5_BYTES)},
    )
    calls = []

    def fetch(source, target, emit):
        calls.append(source.filename)
        raise AssertionError("download started")

    summary = DownloadManager(settings, tmp_path).execute(plan, fetch)
    assert calls == []
    assert summary.failed_count == 1
    assert summary.outcomes[0].status.value == "Failed"
    assert "not started" in (summary.outcomes[0].message or "")
