"""Stop and pause a running FETCH without closing FRIDA.

Purpose:
    A wrong selection must be interruptible. Stop drops an unfinished file,
    keeps files that already landed, and turns FETCH back on. Pause holds the
    transfer between chunks until Resume or Stop.
"""

from __future__ import annotations

import threading
import time
import tkinter as tk
import zipfile
from pathlib import Path

from flow_review_downloader.archive_service import ExtractionCancelled, extract_selected_members, list_zip_members
from flow_review_downloader.download_manager import DownloadCancelled, DownloadManager
from flow_review_downloader.models import (
    AssetRef,
    PreviewResult,
    ProjectInfo,
    ReviewerInfo,
    SourceFile,
    SourceKind,
    TransferStatus,
    VersionRef,
)
from flow_review_downloader.settings import AppSettings


def _file(filename: str, source_id: str, size: int, **extra) -> SourceFile:
    return SourceFile(
        source_id=source_id,
        asset=AssetRef(id=1, code="Ritual", name="Ritual", category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename=filename,
        kind=extra.pop("kind", SourceKind.DIRECT),
        size_bytes=size,
        **extra,
    )


def _settings(app_data: Path) -> AppSettings:
    settings = AppSettings()
    settings.transfer_concurrency = 1
    return settings


# The first file stays. The file that was still streaming is deleted, not left short.
def test_stop_keeps_finished_file_and_drops_partial(tmp_path: Path):
    dest = tmp_path / "Fetch_04Dec2026"
    app_data = tmp_path / "appdata"
    mgr = DownloadManager(_settings(app_data), app_data)
    first = _file("kept.mb", "file:a", len(b"kept-bytes"))
    second = _file("dropped.spp", "file:b", len(b"dropped-bytes"))
    plan = mgr.build_plan(
        ProjectInfo(id=122, name="Valor"),
        "04Dec2026",
        dest,
        [first, second],
    )
    started = threading.Event()

    def fetch(source: SourceFile, path: Path, progress) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if source.source_id == "file:a":
            path.write_bytes(b"kept-bytes")
            return path
        path.write_bytes(b"nope")
        started.set()
        for _ in range(400):
            if mgr.cancel_requested():
                raise DownloadCancelled()
            time.sleep(0.01)
        path.write_bytes(b"dropped-bytes")
        return path

    holder: list = []

    def run() -> None:
        holder.append(mgr.execute(plan, fetch))

    worker = threading.Thread(target=run)
    worker.start()
    assert started.wait(2)
    mgr.request_cancel()
    worker.join(5)
    assert not worker.is_alive()
    summary = holder[0]
    by_id = {item.source_id: item for item in summary.outcomes}
    assert by_id["file:a"].status == TransferStatus.COMPLETE
    assert by_id["file:b"].status == TransferStatus.CANCELLED
    assert (dest / "kept.mb").read_bytes() == b"kept-bytes"
    assert not (dest / "dropped.spp").exists()
    assert list(dest.rglob("*.partial")) == []
    assert list(app_data.rglob("*.partial")) == []


# Pause blocks the next chunk until Resume. Stop is not required.
def test_pause_holds_transfer_until_resume(tmp_path: Path):
    dest = tmp_path / "Fetch_04Dec2026"
    app_data = tmp_path / "appdata"
    mgr = DownloadManager(_settings(app_data), app_data)
    src = _file("paused.mb", "file:a", len(b"paused-bytes"))
    plan = mgr.build_plan(ProjectInfo(id=122, name="Valor"), "04Dec2026", dest, [src])
    entered = threading.Event()
    release = threading.Event()

    def fetch(source: SourceFile, path: Path, progress) -> Path:
        entered.set()
        while not release.is_set():
            time.sleep(0.01)
        if mgr.cancelled():
            raise DownloadCancelled()
        path.write_bytes(b"paused-bytes")
        return path

    holder: list = []
    worker = threading.Thread(target=lambda: holder.append(mgr.execute(plan, fetch)))
    worker.start()
    assert entered.wait(2)
    mgr.pause()
    release.set()
    time.sleep(0.2)
    assert worker.is_alive()
    assert not (dest / "paused.mb").exists()
    mgr.resume()
    worker.join(5)
    assert not worker.is_alive()
    assert holder[0].outcomes[0].status == TransferStatus.COMPLETE
    assert (dest / "paused.mb").read_bytes() == b"paused-bytes"


# A member already extracted stays. The member in progress does not become a short file.
def test_stop_during_extract_keeps_finished_member(tmp_path: Path):
    zpath = tmp_path / "pkg.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("a.mb", b"AAA")
        zf.writestr("b.spp", b"BBB-partial")
    members = list_zip_members(zpath)
    by_name = {member.basename: member for member in members}
    dest = tmp_path / "out"
    seen = {"b": False}

    def cancel() -> bool:
        return seen["b"]

    def progress(name: str, _done: int, _total: int) -> None:
        if name == "b.spp":
            seen["b"] = True

    try:
        extract_selected_members(
            zpath,
            [(by_name["a.mb"].index, "a.mb"), (by_name["b.spp"].index, "b.spp")],
            dest,
            {by_name["a.mb"].index: "a.mb", by_name["b.spp"].index: "b.spp"},
            cancel_check=cancel,
            progress=progress,
        )
        raise AssertionError("expected ExtractionCancelled")
    except ExtractionCancelled as exc:
        assert [path.name for _idx, path in exc.written] == ["a.mb"]
    assert (dest / "a.mb").read_bytes() == b"AAA"
    assert not (dest / "b.spp").exists()
    assert list(dest.glob("*.partial")) == []
    assert list(dest.glob(".*.partial")) == []


# Stop under FETCH does not close the window, and FETCH can run again afterward.
def test_stop_button_stays_in_app_and_reenables_fetch(tmp_path: Path):
    from flow_review_downloader.ui import AppController

    root = tk.Tk()
    try:
        app = AppController(root, tmp_path)
        root.update()
        try:
            root.after_cancel(app._startup_after)
        except tk.TclError:
            pass
        app._show_view("preview")
        root.update()
        assert not app.stop_btn.winfo_ismapped()

        dest = tmp_path / "Fetch_04Dec2026"
        src = _file("ritual.mb", "file:a", 8)
        project = ProjectInfo(id=122, name="Valor")
        app.project = project
        app.preview = PreviewResult(
            project=project,
            reviewer=ReviewerInfo(id=1, name="Alex Reviewer"),
            review_date_label="04Dec2026",
            destination=str(dest),
            files=[src],
        )
        app._rows = [src]
        app.selected = {src.source_id: True}
        app._apply_fetch_style()
        root.update()
        assert str(app.fetch_btn.cget("state")) == "normal"

        started = threading.Event()

        def slow(source, path, progress=None, cancel_check=None):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"short")
            started.set()
            for _ in range(400):
                if cancel_check and cancel_check():
                    path.unlink(missing_ok=True)
                    raise DownloadCancelled()
                time.sleep(0.01)
            path.write_bytes(b"12345678")
            return path

        app.client.download_attachment_to = slow

        def begin() -> None:
            app._download()

            def click_stop() -> None:
                if not started.is_set():
                    root.after(30, click_stop)
                    return
                assert root.winfo_exists()
                assert app.stop_btn.winfo_ismapped()
                assert str(app.stop_btn.cget("text")) == "Stop"
                assert str(app.fetch_btn.cget("state")) == "disabled"
                assert str(app.downloads._cancel_btn.cget("text")) == "Stop"
                assert app.downloads._pause_btn.winfo_ismapped()
                assert str(app.downloads._pause_btn.cget("text")) == "Pause"
                app.stop_btn.invoke()

            def wait_done() -> None:
                if app._busy_download:
                    root.after(50, wait_done)
                    return
                root.quit()

            root.after(30, click_stop)
            root.after(50, wait_done)

        root.after(0, begin)
        root.after(8000, root.quit)
        root.mainloop()
        assert not app._busy_download
        assert root.winfo_exists()
        assert not app.stop_btn.winfo_ismapped()
        assert str(app.fetch_btn.cget("state")) == "normal"
        assert str(app.fetch_btn.cget("text")) == "FETCH!"
        assert "Stopped" in app.status_var.get()
        assert not (dest / "ritual.mb").exists()
        assert list(dest.rglob("*.partial")) == []
    finally:
        root.destroy()
