"""v24 Preview tidy-ups: action column, search hint, Downloads totals, and sort icons.

Purpose:
    Proves the upcoming interface changes without a live Flow site: one Open
    review folder button under FETCH!, a Search hint that is not a filter,
    the bold DOWNLOADS heading and summed byte readout, the bold FRIDA header,
    and left-side column sort indicators.
"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk

from flow_review_downloader.models import (
    AssetRef,
    DownloadItem,
    DownloadPlan,
    DownloadSummary,
    ItemOutcome,
    PreviewResult,
    ProjectInfo,
    ReviewerInfo,
    SourceFile,
    SourceKind,
    TransferStatus,
    VersionRef,
)
from flow_review_downloader.ui import (
    DOWNLOADS_HEADING,
    SEARCH_PLACEHOLDER,
    SEARCH_PLACEHOLDER_FG,
    _fmt_size,
    _heading_layout_image_left,
)


def _source(asset: str, filename: str, source_id: str, size: int, kind: SourceKind = SourceKind.DIRECT) -> SourceFile:
    return SourceFile(
        source_id=source_id,
        asset=AssetRef(id=1, code=asset, name=asset, category="Weapons"),
        version=VersionRef(id=2, code="v001", name="v001", task_name="Model"),
        filename=filename,
        kind=kind,
        size_bytes=size,
    )


def _right(widget: tk.Misc) -> int:
    return widget.winfo_rootx() + widget.winfo_width()


def _image_name(value) -> str:
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else ""
    return str(value)


def _image_sides(layout) -> list[str]:
    found: list[str] = []

    def walk(items) -> None:
        for name, opts in items:
            if "image" in str(name).lower():
                found.append(str(opts.get("side")))
            children = opts.get("children") or []
            if children:
                walk(children)

    walk(layout)
    return found


def _open_preview(tmp_path: Path):
    from flow_review_downloader.ui import AppController

    root = tk.Tk()
    app = AppController(root, tmp_path)
    root.update()
    try:
        root.after_cancel(app._startup_after)
    except tk.TclError:
        pass
    app._show_view("preview")
    root.update()
    return root, app


def _label_texts(widget: tk.Misc) -> list[str]:
    texts: list[str] = []

    def walk(node: tk.Misc) -> None:
        if node.winfo_class() in ("TLabel", "Label"):
            try:
                texts.append(str(node.cget("text")))
            except tk.TclError:
                pass
        for child in node.winfo_children():
            walk(child)

    walk(widget)
    return texts


# Settings, FETCH!, and Open review folder share one width and the Treeview's right edge.
def test_open_review_folder_matches_fetch_and_tree(tmp_path: Path):
    root, app = _open_preview(tmp_path)
    try:
        app._align_preview_right_edges()
        root.update_idletasks()
        buttons = (app.nav_settings, app.fetch_btn, app.open_folder_btn)
        rights = [_right(button) for button in buttons]
        lefts = [button.winfo_rootx() for button in buttons]
        widths = [button.winfo_width() for button in buttons]
        assert max(rights) - min(rights) <= 4
        assert max(lefts) - min(lefts) <= 4
        assert max(widths) - min(widths) <= 4
        tree_right = _right(app.tree)
        scroll_right = _right(app.tree_scroll)
        for right in rights:
            assert abs(right - tree_right) <= 6
            assert right <= scroll_right + 2
        assert app.open_folder_btn.winfo_rooty() > app.fetch_btn.winfo_rooty()
        assert str(app.fetch_btn.master) == str(app.action_stack)
        assert str(app.open_folder_btn.master) == str(app.action_stack)
        mapped = []

        def walk(node: tk.Misc) -> None:
            if (node.winfo_class() in ("TButton", "Button") or getattr(node, "_frida_button", False)) and node.winfo_ismapped():
                mapped.append(str(node.cget("text")))
            for child in node.winfo_children():
                walk(child)

        walk(app.root)
        assert mapped.count("Open review folder") == 1
        assert not hasattr(app.downloads, "_open_btn")
        assert str(app.open_folder_btn.cget("state")) == "disabled"

        summary = DownloadSummary(
            project=ProjectInfo(id=1, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path / "Fetch_04Dec2026"),
            selected_count=1,
            outcomes=[],
        )
        app.downloads.finished(summary)
        root.update()
        assert str(app.open_folder_btn.cget("state")) == "normal"
        assert mapped  # the earlier walk still saw the single button
        walk_after = []

        def walk2(node: tk.Misc) -> None:
            if (node.winfo_class() in ("TButton", "Button") or getattr(node, "_frida_button", False)) and node.winfo_ismapped():
                if str(node.cget("text")) == "Open review folder":
                    walk_after.append(node)
            for child in node.winfo_children():
                walk2(child)

        walk2(app.root)
        assert walk_after == [app.open_folder_btn]
    finally:
        root.destroy()


# Inspect ZIP uses the same right edge as the Preview Treeview.
def test_inspect_zip_aligns_with_tree(tmp_path: Path):
    root, app = _open_preview(tmp_path)
    root.geometry("960x640")
    try:
        src = _source("Prop", "pack.zip", "zip:1", 1024, kind=SourceKind.UNRESOLVED_ZIP)
        app.preview = PreviewResult(
            project=ProjectInfo(id=1, name="Valor"),
            reviewer=ReviewerInfo(id=2, name="Alex"),
            review_date_label="04Dec2026",
            destination=str(tmp_path),
            unresolved_archives=[src],
        )
        app._rebuild_extras()
        root.update()
        app._align_preview_right_edges()
        root.update_idletasks()
        assert len(app._inspect_buttons) == 1
        assert abs(_right(app._inspect_buttons[0]) - _right(app.tree)) <= 6
        assert _right(app._inspect_buttons[0]) <= _right(app.tree_scroll) + 2
        assert app._extras_frame.winfo_rooty() > app.downloads_frame.winfo_rooty()
        box = app._extras_frame.winfo_children()[0]
        assert str(box.cget("style")) == "Downloads.TLabelframe"
        font = str(ttk.Style(root).lookup("Downloads.TLabelframe.Label", "font")).lower()
        assert "bold" in font
        button = app._inspect_buttons[0]
        assert button.winfo_ismapped()
        assert button.winfo_viewable()
        assert button.winfo_height() > 10
        window_bottom = root.winfo_rooty() + root.winfo_height()
        assert button.winfo_rooty() + button.winfo_height() <= window_bottom
        assert app._extras_frame.winfo_height() > 20
    finally:
        root.destroy()


# Inspect ZIP lists members, and a failed click always leaves a visible error.
def test_inspect_zip_lists_members_or_shows_an_error(tmp_path: Path, monkeypatch):
    import zipfile
    from tkinter import messagebox

    import flow_review_downloader.ui as ui_mod

    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("hero.mb", b"mb")

    class _Immediate:
        def __init__(self, target=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    class _Client:
        def download_attachment_to(self, source, dest, progress=None, cancel_check=None):
            dest.write_bytes(archive.read_bytes())
            return dest

    class _Broken:
        def download_attachment_to(self, source, dest, progress=None, cancel_check=None):
            raise RuntimeError(
                "Source is a local-only file link not accessible from this PC: file:///Z:/pack.zip"
            )

    errors: list[str] = []
    monkeypatch.setattr(ui_mod.threading, "Thread", _Immediate)
    monkeypatch.setattr(
        messagebox,
        "showerror",
        lambda title, message, **kwargs: errors.append(message),
    )
    monkeypatch.setattr(messagebox, "showinfo", lambda *args, **kwargs: None)

    root, app = _open_preview(tmp_path)
    try:
        src = _source("Prop", "pack.zip", "zip:1", 1024, kind=SourceKind.UNRESOLVED_ZIP)
        app.preview = PreviewResult(
            project=ProjectInfo(id=1, name="Valor"),
            reviewer=ReviewerInfo(id=2, name="Alex"),
            review_date_label="04Dec2026",
            destination=str(tmp_path),
            unresolved_archives=[src],
        )
        app.settings.max_decompressed_bytes = 8 * 1024 * 1024 * 1024
        app.client = _Client()
        app._inspect_zip(src)
        root.update()
        assert any(row.filename == "hero.mb" for row in app._rows)
        assert "Found 1 eligible" in app.status_var.get()
        assert errors == []

        missing = _source("Prop", "studio.zip", "zip:2", 1024, kind=SourceKind.UNRESOLVED_ZIP)
        app.client = _Broken()
        app._inspect_zip(missing)
        root.update()
        assert errors
        assert "not accessible" in errors[-1]
        assert app.status_var.get().startswith("Inspect failed:")

        app.client = None
        app._inspect_zip(missing)
        root.update()
        assert "Sign in to Flow" in errors[-1]
        assert "Inspect failed" in app.status_var.get()
    finally:
        root.destroy()


# The Search hint is visible, clears on focus, returns on blur, and does not filter.
def test_search_placeholder_is_not_a_filter(tmp_path: Path):
    root, app = _open_preview(tmp_path)
    try:
        rifle = _source("Rifle", "rifle.mb", "a", 10)
        hero = _source("Hero", "hero.spp", "b", 12)
        app._rows = [rifle, hero]
        app.selected = {rifle.source_id: True, hero.source_id: True}
        app._rebuild_tree()
        root.update()

        assert app.search_entry.get() == SEARCH_PLACEHOLDER
        assert app._search_placeholder is True
        assert app._search_query() == ""
        style = ttk.Style(root)
        assert style.lookup("SearchPlaceholder.TEntry", "foreground").lower() == SEARCH_PLACEHOLDER_FG.lower()
        assert list(app.tree.get_children()) == ["a", "b"]

        app._set_all(False)
        assert app.selected == {"a": False, "b": False}
        app._set_all(True)
        assert app.selected == {"a": True, "b": True}

        app.search_entry.focus_set()
        app.search_entry.event_generate("<FocusIn>")
        root.update()
        assert app._search_placeholder is False
        assert app.search_entry.get() == ""
        assert app._search_query() == ""
        app.search_entry.event_generate("<KeyPress-q>")
        root.update()
        assert app._search_placeholder is False
        assert app._search_query() == "q"
        assert list(app.tree.get_children()) == []
        app.search_var.set("")
        root.update()
        assert app._search_query() == ""
        assert list(app.tree.get_children()) == ["a", "b"]
        assert app.search_entry.cget("style") == "SearchActive.TEntry"
        assert list(app.tree.get_children()) == ["a", "b"]

        app.search_var.set("rifle")
        root.update()
        assert app._search_query() == "rifle"
        assert list(app.tree.get_children()) == ["a"]

        app.search_var.set("")
        app.search_entry.event_generate("<FocusOut>")
        root.update()
        assert app._search_placeholder is True
        assert app.search_entry.get() == SEARCH_PLACEHOLDER
        assert app._search_query() == ""
        assert list(app.tree.get_children()) == ["a", "b"]
        assert style.lookup("SearchPlaceholder.TEntry", "foreground").lower() == SEARCH_PLACEHOLDER_FG.lower()
    finally:
        root.destroy()


# DOWNLOADS is bold, the total bar matches the file bars, and bytes sum every file.
def test_downloads_heading_alignment_and_byte_sum(tmp_path: Path):
    size_a = int(28.6 * 1024 * 1024)
    size_b = int(2.95 * 1024 * 1024 * 1024)
    root = tk.Tk()
    root.geometry("900x420")
    try:
        from flow_review_downloader.ui import EmbeddedDownloadsPanel

        panel = EmbeddedDownloadsPanel(root)
        panel.pack(fill=tk.BOTH, expand=True)
        src_a = _source("Ritual", "ritual.mb", "file:a", size_a)
        src_b = _source("Slasher", "slasher.spp", "file:b", size_b)
        plan = DownloadPlan(
            project=ProjectInfo(id=122, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path),
            items=[
                DownloadItem(source=src_a, destination_name=src_a.filename),
                DownloadItem(source=src_b, destination_name=src_b.filename),
            ],
        )
        panel.begin(None, plan)
        root.update()
        done_a = size_a // 2
        done_b = size_b // 5
        panel.on_progress(src_a.filename, TransferStatus.DOWNLOADING, done_a, size_a, "")
        panel.on_progress(src_b.filename, TransferStatus.DOWNLOADING, done_b, size_b, "")
        root.update()
        done = done_a + done_b
        total = size_a + size_b
        pct = int(round(100 * done / total))
        assert panel.total_progress_var.get() == (
            f"Downloading  {_fmt_size(done)} / {_fmt_size(total)} ({pct}%)"
        )
        assert panel.total_progress_var.get() != (
            f"Downloading  {_fmt_size(done_a)} / {_fmt_size(size_a)} ({int(round(100 * done_a / size_a))}%)"
        )

        summary = DownloadSummary(
            project=ProjectInfo(id=122, name="Valor"),
            review_date_label="04Dec2026",
            destination_dir=str(tmp_path),
            selected_count=2,
            outcomes=[
                ItemOutcome("file:a", src_a.filename, str(tmp_path / src_a.filename), TransferStatus.COMPLETE, size_a),
                ItemOutcome("file:b", src_b.filename, str(tmp_path / src_b.filename), TransferStatus.COMPLETE, size_b),
            ],
        )
        panel.finished(summary)
        root.update()
        panel._align_total_bar()
        root.update_idletasks()
        combined = _fmt_size(size_a + size_b)
        assert combined.endswith("GB")
        assert combined != _fmt_size(size_a)
        assert panel.total_progress_var.get() == f"Complete ({combined})"
        assert panel._file_rows[0].status_var.get() == f"Complete ({_fmt_size(size_a)})"
        assert panel._file_rows[1].status_var.get() == f"Complete ({_fmt_size(size_b)})"

        total_bar = panel.pb
        for row in panel._file_rows:
            assert abs(total_bar.winfo_rootx() - row.pb.winfo_rootx()) <= 2
            assert abs(_right(total_bar) - _right(row.pb)) <= 2
            assert abs(_right(panel.total_progress_lbl) - _right(row.status_lbl)) <= 4
    finally:
        root.destroy()

    root, app = _open_preview(tmp_path)
    try:
        assert app.downloads_frame.cget("text") == DOWNLOADS_HEADING
        font = ttk.Style(root).lookup("Downloads.TLabelframe.Label", "font")
        assert "bold" in str(font).lower()
    finally:
        root.destroy()


# The sort hint is gone. Every heading has a left-side icon that follows the click.
def test_column_sort_indicators_replace_the_hint(tmp_path: Path):
    root, app = _open_preview(tmp_path)
    try:
        assert "Click a column header to sort" not in _label_texts(app.root)
        sides = _image_sides(ttk.Style(root).layout(f"{app._tree_style}.Heading"))
        assert sides
        assert set(sides) == {"left"}
        columns = list(app.tree["columns"])
        assert app._sort_col == "age"
        assert app._sort_asc is False
        for col in columns:
            info = app.tree.heading(col)
            assert info["text"] == app._headings[col]
            assert info["image"]
            assert not str(info["text"]).endswith(" v")
            assert "^" not in str(info["text"])
            if col == "age":
                assert _image_name(info["image"]) == str(app._sort_icons["desc"])
            else:
                assert _image_name(info["image"]) == str(app._sort_icons["none"])

        root.tk.call(app.tree.heading("age")["command"])
        assert app._sort_asc is True
        assert _image_name(app.tree.heading("age")["image"]) == str(app._sort_icons["asc"])
        assert app.tree.heading("age")["text"] == "Age"

        root.tk.call(app.tree.heading("filename")["command"])
        assert app._sort_col == "filename"
        assert app._sort_asc is True
        assert _image_name(app.tree.heading("filename")["image"]) == str(app._sort_icons["asc"])
        assert _image_name(app.tree.heading("age")["image"]) == str(app._sort_icons["none"])
        root.tk.call(app.tree.heading("filename")["command"])
        assert app._sort_asc is False
        assert _image_name(app.tree.heading("filename")["image"]) == str(app._sort_icons["desc"])
    finally:
        root.destroy()


# Heading layout rewrite keeps the image element and moves it to the left.
def test_heading_layout_pins_image_left():
    layout = [
        (
            "Treeheading.border",
            {
                "sticky": "nswe",
                "children": [
                    (
                        "Treeheading.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                ("Treeheading.image", {"side": "right", "sticky": ""}),
                                ("Treeheading.text", {"sticky": "we"}),
                            ],
                        },
                    )
                ],
            },
        )
    ]
    rewritten = _heading_layout_image_left(layout)
    assert _image_sides(rewritten) == ["left"]
    assert rewritten[0][0] == "Treeheading.border"
