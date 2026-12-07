"""The DOWNLOADS total bar follows live transfer bytes, including ZIP archives.

Purpose:
    Direct files move the total on every chunk. A ZIP is counted once, using
    the bytes streamed so far, not the extracted member sizes.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

from flow_review_downloader.download_manager import DownloadManager
from flow_review_downloader.models import (
    AssetRef,
    DownloadItem,
    DownloadPlan,
    DownloadSummary,
    ItemOutcome,
    ProjectInfo,
    SourceFile,
    SourceKind,
    TransferStatus,
    VersionRef,
)
from flow_review_downloader.settings import AppSettings
from flow_review_downloader.ui import EmbeddedDownloadsPanel, _fmt_size

MB = 1024 * 1024
GB = 1024 * 1024 * 1024


def _file(asset: str, filename: str, source_id: str, size: int | None, **extra) -> SourceFile:
    return SourceFile(
        source_id=source_id,
        asset=AssetRef(id=1, code=asset, name=asset, category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename=filename,
        kind=extra.pop("kind", SourceKind.DIRECT),
        size_bytes=size,
        **extra,
    )


def _plan(tmp_path: Path, items, archives) -> DownloadPlan:
    return DownloadPlan(
        project=ProjectInfo(id=122, name="Valor"),
        review_date_label="04Dec2026",
        destination_dir=str(tmp_path),
        items=[DownloadItem(source=src, destination_name=src.filename) for src in items],
        archives_needed=archives,
    )


def _panel(root: tk.Tk) -> EmbeddedDownloadsPanel:
    panel = EmbeddedDownloadsPanel(root)
    panel.pack(fill=tk.BOTH, expand=True)
    return panel


# A direct file moves the total bar on each chunk, before the file completes.
def test_direct_download_total_advances_on_every_chunk(tmp_path: Path):
    size = 16 * MB
    root = tk.Tk()
    root.geometry("900x420")
    try:
        panel = _panel(root)
        src = _file("Ritual", "ritual.mb", "file:a", size)
        panel.begin(None, _plan(tmp_path, [src], {}))
        root.update()

        panel.on_progress(src.filename, TransferStatus.DOWNLOADING, 2 * MB, size, "")
        root.update()
        first = int(panel.pb["value"])
        first_text = panel.total_progress_var.get()
        assert first > 0
        assert "Downloading" in first_text
        assert _fmt_size(2 * MB) in first_text
        assert _fmt_size(size) in first_text

        panel.on_progress(src.filename, TransferStatus.DOWNLOADING, 8 * MB, size, "")
        root.update()
        second = int(panel.pb["value"])
        assert second > first
        assert panel._file_rows[0].status == TransferStatus.DOWNLOADING
        assert "Complete" not in panel.total_progress_var.get()
    finally:
        root.destroy()


# Streaming ZIP bytes move the total. Members of the same ZIP are not added twice.
def test_archive_stream_moves_the_total_without_double_counting(tmp_path: Path):
    ritual_name = "R700_Ritual_Mags_FinalDelivery_01.zip"
    mp5_name = "MP5_Slasher_Mags_FinalDelivery_01.zip"
    ritual_total = 547 * MB + int(0.2 * MB)
    mp5_total = int(2.70 * GB)
    mp5_done = 863 * MB
    assert _fmt_size(mp5_total) == "2.70 GB"
    assert _fmt_size(mp5_done) == "863.0 MB"

    member_a = _file(
        "Ritual",
        "mag_a.mb",
        "mem:a",
        int(2.8 * MB),
        kind=SourceKind.ZIP_MEMBER,
        archive_filename=ritual_name,
        archive_source_id="arch:ritual",
    )
    member_b = _file(
        "Slasher",
        "mag_b.mb",
        "mem:b",
        6 * MB,
        kind=SourceKind.ZIP_MEMBER,
        archive_filename=mp5_name,
        archive_source_id="arch:mp5",
    )
    member_c = _file(
        "Slasher",
        "mag_c.mb",
        "mem:c",
        int(7.2 * MB),
        kind=SourceKind.ZIP_MEMBER,
        archive_filename=mp5_name,
        archive_source_id="arch:mp5",
    )
    payload = int(member_a.size_bytes or 0) + int(member_b.size_bytes or 0) + int(member_c.size_bytes or 0)
    ritual = _file("Ritual", ritual_name, "arch:ritual", ritual_total, kind=SourceKind.UNRESOLVED_ZIP)
    mp5 = _file("Slasher", mp5_name, "arch:mp5", mp5_total, kind=SourceKind.UNRESOLVED_ZIP)
    direct = _file("Hero", "hero.mb", "file:direct", 10 * MB)

    root = tk.Tk()
    root.geometry("900x640")
    try:
        panel = _panel(root)
        panel.begin(
            None,
            _plan(tmp_path, [member_b, member_c], {"arch:mp5": mp5}),
        )
        root.update()
        panel.on_progress(mp5_name, TransferStatus.DOWNLOADING, mp5_done, mp5_total, "")
        root.update()
        streaming = panel.total_progress_var.get()
        stream_pct = int(round(100 * mp5_done / mp5_total))
        assert streaming == f"Downloading  863.0 MB / 2.70 GB ({stream_pct}%)"
        assert int(panel.pb["value"]) == stream_pct
        assert _fmt_size(payload) not in streaming

        panel.begin(
            None,
            _plan(
                tmp_path,
                [member_a, member_b, member_c],
                {"arch:ritual": ritual, "arch:mp5": mp5},
            ),
        )
        root.update()
        panel.on_progress(ritual_name, TransferStatus.COMPLETE, ritual_total, ritual_total, "")
        panel.on_progress(mp5_name, TransferStatus.DOWNLOADING, mp5_done, mp5_total, "")
        panel.on_progress(member_a.filename, TransferStatus.COMPLETE, int(member_a.size_bytes or 0), member_a.size_bytes, "")
        root.update()

        done = ritual_total + mp5_done
        total = ritual_total + mp5_total
        pct = int(round(100 * done / total))
        text = panel.total_progress_var.get()
        assert text == f"Downloading  {_fmt_size(done)} / {_fmt_size(total)} ({pct}%)"
        assert _fmt_size(payload) not in text
        assert panel._file_byte_totals()[1] == total
        frozen = int(panel.pb["value"])
        assert frozen == pct
        assert frozen < 100

        further = mp5_done + 200 * MB
        panel.on_progress(mp5_name, TransferStatus.DOWNLOADING, further, mp5_total, "")
        root.update()
        assert int(panel.pb["value"]) > frozen

        # A direct file in the same batch adds its own bytes and does not absorb the ZIP.
        panel.begin(
            None,
            _plan(
                tmp_path,
                [member_b, member_c, direct],
                {"arch:mp5": mp5},
            ),
        )
        root.update()
        panel.on_progress(mp5_name, TransferStatus.DOWNLOADING, mp5_done, mp5_total, "")
        panel.on_progress(direct.filename, TransferStatus.DOWNLOADING, 4 * MB, 10 * MB, "")
        root.update()
        mixed_done = mp5_done + 4 * MB
        mixed_total = mp5_total + 10 * MB
        mixed_pct = int(round(100 * mixed_done / mixed_total))
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(mixed_done)} / {_fmt_size(mixed_total)} ({mixed_pct}%)"
        )
        assert panel._file_byte_totals()[1] == mixed_total

        panel.on_progress(mp5_name, TransferStatus.COMPLETE, mp5_total, mp5_total, "")
        panel.on_progress(member_b.filename, TransferStatus.COMPLETE, int(member_b.size_bytes or 0), member_b.size_bytes, "")
        panel.on_progress(member_c.filename, TransferStatus.COMPLETE, int(member_c.size_bytes or 0), member_c.size_bytes, "")
        panel.on_progress(direct.filename, TransferStatus.COMPLETE, 10 * MB, 10 * MB, "")
        summary = DownloadSummary(
            project=ProjectInfo(id=122, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path),
            selected_count=3,
            outcomes=[
                ItemOutcome("mem:b", member_b.filename, str(tmp_path / member_b.filename), TransferStatus.COMPLETE, int(member_b.size_bytes or 0)),
                ItemOutcome("mem:c", member_c.filename, str(tmp_path / member_c.filename), TransferStatus.COMPLETE, int(member_c.size_bytes or 0)),
                ItemOutcome("file:direct", direct.filename, str(tmp_path / direct.filename), TransferStatus.COMPLETE, 10 * MB),
            ],
        )
        panel.finished(summary)
        root.update()
        assert int(panel.pb["value"]) == 100
        assert panel.total_progress_var.get() == f"Complete ({_fmt_size(mp5_total + 10 * MB)})"
    finally:
        root.destroy()


# A failed batch must not leave the total line saying Downloading in blue.
def test_finished_with_errors_replaces_the_downloading_readout(tmp_path: Path):
    root = tk.Tk()
    root.geometry("900x420")
    try:
        panel = _panel(root)
        ok = _file("Ritual", "ok.mb", "file:ok", 2 * MB + int(0.8 * MB))
        bad = _file("Slasher", "bad.mb", "file:bad", 5 * MB + int(0.6 * MB))
        panel.begin(None, _plan(tmp_path, [ok, bad], {}))
        root.update()
        panel.on_progress(ok.filename, TransferStatus.COMPLETE, int(ok.size_bytes or 0), ok.size_bytes, "")
        root.update()
        assert "Downloading" in panel.total_progress_var.get()
        summary = DownloadSummary(
            project=ProjectInfo(id=122, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path),
            selected_count=2,
            outcomes=[
                ItemOutcome("file:ok", ok.filename, str(tmp_path / ok.filename), TransferStatus.COMPLETE, int(ok.size_bytes or 0)),
                ItemOutcome("file:bad", bad.filename, None, TransferStatus.FAILED, 0, "Archive size 2895984360 exceeds limit 2147483648"),
            ],
        )
        panel.finished(summary)
        root.update()
        text = panel.total_progress_var.get()
        assert text.startswith("Finished with errors")
        assert "Downloading" not in text
        assert str(panel.total_progress_lbl.cget("foreground")).lower() != "#1d4ed8"
        assert panel.current_var.get() == "Finished with errors"

        panel.begin(None, _plan(tmp_path, [ok], {}))
        root.update()
        panel.on_progress(ok.filename, TransferStatus.DOWNLOADING, MB, int(ok.size_bytes or 0), "")
        root.update()
        cancelled = DownloadSummary(
            project=ProjectInfo(id=122, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path),
            selected_count=1,
            outcomes=[
                ItemOutcome("file:ok", ok.filename, None, TransferStatus.CANCELLED, 0, "Cancelled"),
            ],
        )
        panel.finished(cancelled)
        root.update()
        assert panel.total_progress_var.get().startswith("Cancelled")
        assert "Downloading" not in panel.total_progress_var.get()
    finally:
        root.destroy()


# The total bar fills as soon as any archive size is known, not when the last one arrives.
def test_total_bar_advances_before_the_last_archive_size_is_known(tmp_path: Path):
    first_name = "Archive_One.zip"
    second_name = "Archive_Two.zip"
    third_name = "Archive_Three.zip"
    first_total = 547 * MB + int(0.2 * MB)
    second_total = int(2.70 * GB)
    third_total = int(3.69 * GB)
    second_done = 245 * MB
    assert _fmt_size(first_total) == "547.2 MB"
    assert _fmt_size(second_done) == "245.0 MB"
    assert _fmt_size(second_total) == "2.70 GB"
    assert _fmt_size(third_total) == "3.69 GB"

    def member(name: str, archive: str, source_id: str) -> SourceFile:
        return _file(
            "Weapon",
            name,
            source_id,
            2 * MB,
            kind=SourceKind.ZIP_MEMBER,
            archive_filename=archive,
            archive_source_id=source_id,
        )

    first = _file("Weapon", first_name, "arch:1", None, kind=SourceKind.UNRESOLVED_ZIP)
    second = _file("Weapon", second_name, "arch:2", None, kind=SourceKind.UNRESOLVED_ZIP)
    third = _file("Weapon", third_name, "arch:3", None, kind=SourceKind.UNRESOLVED_ZIP)
    files = [
        member("one.mb", first_name, "mem:1"),
        member("two.mb", second_name, "mem:2"),
        member("three.mb", third_name, "mem:3"),
    ]

    root = tk.Tk()
    root.geometry("900x640")
    try:
        panel = _panel(root)
        panel.begin(
            None,
            _plan(
                tmp_path,
                files,
                {"arch:1": first, "arch:2": second, "arch:3": third},
            ),
        )
        root.update()
        assert int(panel.pb["value"]) == 0

        panel.on_progress(second_name, TransferStatus.DOWNLOADING, second_done, second_total, "")
        root.update()
        early_done = second_done
        early_total = second_total
        early_pct = int(round(100 * early_done / early_total))
        assert early_pct > 0
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(early_done)} / {_fmt_size(early_total)} ({early_pct}%)"
        )
        assert int(panel.pb["value"]) == early_pct
        assert panel.total_progress_var.get() != f"Downloading  ({_fmt_size(early_done)})"

        panel.on_progress(first_name, TransferStatus.COMPLETE, first_total, first_total, "")
        root.update()
        mid_done = first_total + second_done
        mid_total = first_total + second_total
        mid_pct = int(round(100 * mid_done / mid_total))
        assert _fmt_size(mid_done) == "792.2 MB"
        assert mid_pct > 0
        assert panel._file_byte_totals()[2] is False
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(mid_done)} / {_fmt_size(mid_total)} ({mid_pct}%)"
        )
        assert int(panel.pb["value"]) == mid_pct
        assert "/" in panel.total_progress_var.get()

        further = second_done + 100 * MB
        panel.on_progress(second_name, TransferStatus.DOWNLOADING, further, second_total, "")
        root.update()
        grown_done = first_total + further
        grown_pct = int(round(100 * grown_done / mid_total))
        assert int(panel.pb["value"]) == grown_pct
        assert grown_pct > mid_pct

        third_done = int(1.70 * GB)
        assert _fmt_size(third_done) == "1.70 GB"
        panel.on_progress(second_name, TransferStatus.COMPLETE, second_total, second_total, "")
        panel.on_progress(third_name, TransferStatus.DOWNLOADING, third_done, third_total, "")
        root.update()
        final_done = first_total + second_total + third_done
        final_total = first_total + second_total + third_total
        final_pct = int(round(100 * final_done / final_total))
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(final_done)} / {_fmt_size(final_total)} ({final_pct}%)"
        )
        assert int(panel.pb["value"]) == final_pct
        assert panel._file_byte_totals()[2] is True
        assert _fmt_size(2 * MB * 3) not in panel.total_progress_var.get()
    finally:
        root.destroy()


# Queued archives with a known size stay in the total before they start.
def test_queued_archive_size_keeps_the_total_from_matching_the_first_file(tmp_path: Path):
    first_name = "R700_Ritual_Mags_FinalDelivery_01.zip"
    second_name = "MP5_Slasher_Mags_FinalDelivery_01.zip"
    first_total = 547 * MB + int(0.2 * MB)
    second_total = int(2.70 * GB)
    first_done = 475 * MB
    assert _fmt_size(first_total) == "547.2 MB"
    assert _fmt_size(first_done) == "475.0 MB"

    first_member = _file(
        "RitualR700",
        "R700_Mags_Ritual_Lowbake.mb",
        "mem:r700",
        int(2.8 * MB),
        kind=SourceKind.ZIP_MEMBER,
        archive_source_id="arch:r700",
        archive_filename=first_name,
        archive_size_bytes=first_total,
    )
    second_member = _file(
        "SlasherMP5",
        "MP5_Mags_Slasher_Lowpoly.mb",
        "mem:mp5",
        int(5.6 * MB),
        kind=SourceKind.ZIP_MEMBER,
        archive_source_id="arch:mp5",
        archive_filename=second_name,
        archive_size_bytes=second_total,
    )
    mgr = DownloadManager(AppSettings(output_root=str(tmp_path)), tmp_path / "app")
    plan = mgr.build_plan(
        ProjectInfo(id=122, name="Valor"),
        "04Dec2026",
        tmp_path,
        [first_member, second_member],
    )
    assert plan.archives_needed["arch:r700"].size_bytes == first_total
    assert plan.archives_needed["arch:mp5"].size_bytes == second_total

    root = tk.Tk()
    root.geometry("900x640")
    try:
        panel = _panel(root)
        panel.begin(mgr, plan)
        root.update()
        batch = first_total + second_total
        assert panel._file_byte_totals() == (0, batch, True)
        assert int(panel.pb["value"]) == 0

        panel.on_progress(first_name, TransferStatus.DOWNLOADING, first_done, first_total, "")
        root.update()
        first_only = int(round(100 * first_done / first_total))
        combined = int(round(100 * first_done / batch))
        assert first_only == 87
        assert combined != first_only
        assert combined < first_only
        assert panel._file_byte_totals() == (first_done, batch, True)
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(first_done)} / {_fmt_size(batch)} ({combined}%)"
        )
        assert int(panel.pb["value"]) == combined
        assert f"/ {_fmt_size(first_total)} (" not in panel.total_progress_var.get()
        queued = [row for row in panel._archive_rows if row.archive_name == second_name]
        assert queued and queued[0].status == TransferStatus.PENDING
        assert queued[0].bytes_total == second_total

        before = int(panel.pb["value"])
        panel.on_progress(second_name, TransferStatus.DOWNLOADING, 0, second_total, "")
        root.update()
        assert int(panel.pb["value"]) >= before
        assert panel._file_byte_totals() == (first_done, batch, True)

        # Extraction reports 0 bytes. That must not rewind the first archive.
        panel.on_progress(first_name, TransferStatus.EXTRACTING, 0, None, "Extracting")
        root.update()
        assert panel._file_byte_totals()[0] == first_done
        assert int(panel.pb["value"]) >= before

        panel.on_progress(first_name, TransferStatus.COMPLETE, first_total, first_total, "")
        root.update()
        finished_done = first_total
        finished_pct = int(round(100 * finished_done / batch))
        assert finished_pct != 100
        assert finished_pct > combined
        assert int(panel.pb["value"]) == finished_pct
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(finished_done)} / {_fmt_size(batch)} ({finished_pct}%)"
        )
    finally:
        root.destroy()
