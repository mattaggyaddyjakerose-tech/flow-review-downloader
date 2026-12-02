"""Unit tests for FRIDA branding/assets, FETCH audio playback, legacy migration, and cross-drive moves.

Purpose:
    Verifies the v17 FRIDA upgrade and cross-drive download fix:
    - FRIDA branding constants (`APP_NAME`, `APP_FULL_NAME`, `APP_USER_MODEL_ID`)
      and valid bundled icon/audio assets (`FRIDA.ico`, `FRIDA.png`,
      `FRIDA_FETCH.wav`).
    - Non-blocking Windows `winsound.PlaySound(..., SND_FILENAME | SND_ASYNC)`
      playback and silent error handling in `ui.play_fetch_sound()`.
    - Non-destructive settings/profile migration and OS keyring fallback from
      legacy `FlowReviewDownloader` to `FRIDA`.
    - Cross-drive `paths.atomic_replace()` fallback on both POSIX `errno.EXDEV`
      and Windows `WinError 17`, plus end-to-end `DownloadManager.execute()`
      succeeding on attempt 1 with zero re-download retries.

Connections:
    - Tests `flow_review_downloader.__init__`, `settings.py`, `paths.py`,
      `download_manager.py`, and `ui.py`.
"""

from __future__ import annotations

import errno
import os
import struct
import sys
import types
from pathlib import Path

import pytest

from flow_review_downloader import (
    APP_DATA_DIRNAME,
    APP_FULL_NAME,
    APP_NAME,
    LEGACY_APP_DATA_DIRNAME,
)
from flow_review_downloader.download_manager import DownloadManager
from flow_review_downloader.models import (
    AssetRef,
    ProjectInfo,
    SourceFile,
    SourceKind,
    TransferStatus,
    VersionRef,
)
from flow_review_downloader.paths import atomic_replace
from flow_review_downloader.settings import (
    KEYRING_SERVICE,
    LEGACY_KEYRING_SERVICE,
    AppSettings,
    _migrate_legacy_app_data,
    delete_secret,
    load_secret,
    save_settings,
)
from flow_review_downloader.ui import (
    APP_USER_MODEL_ID,
    fetch_sound_path,
    icon_path,
    icon_png_path,
    play_fetch_sound,
)


# Verify FRIDA branding identifiers and acronym expansion are properly configured.
def test_frida_branding_constants():
    assert APP_NAME == "FRIDA"
    assert "Flow Review Item Download Assistant" in APP_FULL_NAME
    assert APP_DATA_DIRNAME == "FRIDA"
    assert LEGACY_APP_DATA_DIRNAME == "FlowReviewDownloader"
    assert KEYRING_SERVICE == "FRIDA"
    assert LEGACY_KEYRING_SERVICE == "FlowReviewDownloader"
    assert APP_USER_MODEL_ID == "Autodesk.FRIDA.1.0"


# Verify bundled FRIDA.ico (multi-size PNG frames), FRIDA.png, and FRIDA_FETCH.wav assets exist and are valid.
def test_frida_bundled_assets_are_valid():
    ico = icon_path()
    png = icon_png_path()
    wav = fetch_sound_path()
    assert ico.is_file()
    assert png.is_file()
    assert wav.is_file()

    # Validate multi-size ICO header and embedded PNG frames (16..256 px).
    raw_ico = ico.read_bytes()
    reserved, ico_type, count = struct.unpack_from("<HHH", raw_ico, 0)
    assert reserved == 0 and ico_type == 1 and count >= 5
    sizes = set()
    for i in range(count):
        w, h, _pal, _res, _planes, _bpp, size, off = struct.unpack_from(
            "<BBBBHHII", raw_ico, 6 + i * 16
        )
        sizes.add((w or 256, h or 256))
        assert raw_ico[off : off + 8] == b"\x89PNG\r\n\x1a\n"
    assert {(16, 16), (32, 32), (48, 48), (256, 256)}.issubset(sizes)

    # Validate PNG and WAV magic headers.
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    raw_wav = wav.read_bytes()
    assert raw_wav[:4] == b"RIFF" and raw_wav[8:12] == b"WAVE"


# Verify play_fetch_sound uses non-blocking winsound.PlaySound on Windows and swallows audio errors cleanly.
def test_play_fetch_sound_windows_async_and_error_safe(monkeypatch, tmp_path: Path):
    calls: list[tuple[str, int]] = []
    fake_winsound = types.ModuleType("winsound")
    fake_winsound.SND_FILENAME = 0x20000  # type: ignore[attr-defined]
    fake_winsound.SND_ASYNC = 0x1  # type: ignore[attr-defined]

    def _ok_play(path: str, flags: int) -> None:
        calls.append((path, flags))

    fake_winsound.PlaySound = _ok_play  # type: ignore[attr-defined]
    monkeypatch.setattr("flow_review_downloader.ui.sys.platform", "win32")
    monkeypatch.setitem(sys.modules, "winsound", fake_winsound)

    assert play_fetch_sound() is True
    assert len(calls) == 1
    assert calls[0][0].endswith("FRIDA_FETCH.wav")
    assert calls[0][1] == (0x20000 | 0x1)

    # Audio device failure must never raise or interrupt fetching.
    def _broken_play(_path: str, _flags: int) -> None:
        raise RuntimeError("No audio device available")

    fake_winsound.PlaySound = _broken_play  # type: ignore[attr-defined]
    assert play_fetch_sound() is False

    # Missing file must also return False without raising.
    assert play_fetch_sound(tmp_path / "missing.wav") is False


# Verify legacy FlowReviewDownloader settings/profile migrate once without clobbering existing FRIDA settings.
def test_legacy_settings_migration(tmp_path: Path):
    legacy_dir = tmp_path / "FlowReviewDownloader"
    frida_dir = tmp_path / "FRIDA"
    legacy_dir.mkdir()
    (legacy_dir / "auth_browser_profile").mkdir()
    (legacy_dir / "auth_browser_profile" / "marker.txt").write_text("ok", encoding="utf-8")

    legacy_cfg = AppSettings(
        demo_mode=False,
        site_url="https://studio.shotgrid.autodesk.com",
        output_root=r"D:\__REVIEW",
        project_id=122,
        project_name="Project Valor",
    )
    save_settings(legacy_cfg, legacy_dir)

    assert _migrate_legacy_app_data(frida_dir, source_dir=legacy_dir) is True
    assert (frida_dir / "settings.json").is_file()
    assert (frida_dir / "auth_browser_profile" / "marker.txt").read_text(encoding="utf-8") == "ok"

    # Re-running migration must not overwrite newer FRIDA settings.
    newer_cfg = AppSettings(demo_mode=False, project_name="Updated Project")
    save_settings(newer_cfg, frida_dir)
    assert _migrate_legacy_app_data(frida_dir, source_dir=legacy_dir) is False
    assert "Updated Project" in (frida_dir / "settings.json").read_text(encoding="utf-8")


# Verify load_secret transparently reads + mirrors legacy keyring entries and delete_secret cleans both namespaces.
def test_legacy_keyring_fallback_and_cleanup(monkeypatch, tmp_path: Path):
    vault: dict[tuple[str, str], str] = {
        (LEGACY_KEYRING_SERVICE, "session_token::https://studio.shotgrid.autodesk.com"): "tok_legacy_123"
    }

    fake_keyring = types.ModuleType("keyring")
    fake_errors = types.SimpleNamespace(PasswordDeleteError=KeyError)
    fake_keyring.errors = fake_errors  # type: ignore[attr-defined]
    fake_keyring.get_password = lambda svc, k: vault.get((svc, k))  # type: ignore[attr-defined]
    fake_keyring.set_password = lambda svc, k, v: vault.__setitem__((svc, k), v)  # type: ignore[attr-defined]

    def _del(svc: str, k: str) -> None:
        if (svc, k) not in vault:
            raise KeyError(k)
        del vault[(svc, k)]

    fake_keyring.delete_password = _del  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setattr("flow_review_downloader.settings.default_app_data_dir", lambda: tmp_path / "FRIDA")
    monkeypatch.setattr(
        "flow_review_downloader.settings.legacy_app_data_dir",
        lambda: tmp_path / "FlowReviewDownloader",
    )

    key = "session_token::https://studio.shotgrid.autodesk.com"
    assert load_secret(key) == "tok_legacy_123"
    # Secret should now be mirrored into the FRIDA keyring namespace too.
    assert vault[(KEYRING_SERVICE, key)] == "tok_legacy_123"

    # Sign out (delete_secret) must remove from both FRIDA and legacy namespaces.
    delete_secret(key)
    assert (KEYRING_SERVICE, key) not in vault
    assert (LEGACY_KEYRING_SERVICE, key) not in vault
    assert load_secret(key) is None


# Verify atomic_replace falls back cleanly on both POSIX errno.EXDEV and Windows WinError 17 with no leftover temp files.
@pytest.mark.parametrize("error_kind", ["exdev", "winerror17"])
def test_atomic_replace_cross_drive_fallback(monkeypatch, tmp_path: Path, error_kind: str):
    src_dir = tmp_path / "c_staging"
    dst_dir = tmp_path / "d_review"
    src_dir.mkdir()
    dst_dir.mkdir()

    src_file = src_dir / "pf_13513.partial"
    payload = b"MAYA_BINARY_PAYLOAD_" * 4096
    src_file.write_bytes(payload)
    dest_file = dst_dir / "AKM_Ritual_Lowpoly_01.mb"

    real_replace = os.replace

    # Simulate cross-drive failure when source and target live in different directories.
    def _cross_drive_replace(s: str, d: str) -> None:
        if Path(s).parent.resolve() != Path(d).parent.resolve():
            if error_kind == "exdev":
                raise OSError(errno.EXDEV, "Invalid cross-device link", s, None, d)
            err = OSError("The system cannot move the file to a different disk drive")
            err.winerror = 17  # type: ignore[attr-defined]
            raise err
        real_replace(s, d)

    monkeypatch.setattr("flow_review_downloader.paths.os.replace", _cross_drive_replace)

    atomic_replace(src_file, dest_file)

    assert dest_file.is_file()
    assert dest_file.read_bytes() == payload
    assert not src_file.exists()
    # Ensure no hidden .partial temp files remain in the destination directory.
    assert [p.name for p in dst_dir.iterdir()] == ["AKM_Ritual_Lowpoly_01.mb"]


# Verify DownloadManager succeeds on attempt 1 with zero retries when staging and destination simulate different drives.
def test_download_manager_cross_drive_succeeds_without_retries(monkeypatch, tmp_path: Path):
    app_data = tmp_path / "c_appdata"
    review_dir = tmp_path / "d_review" / "Review_02Dec2026"
    payload = b"SUBSTANCE_PAINTER_DATA_" * 2048

    src = SourceFile(
        source_id="pf:13513",
        kind=SourceKind.DIRECT,
        filename="AKM_Ritual_Lowpoly_01.mb",
        asset=AssetRef(id=10, code="AKM_Ritual", name="AKM Ritual", category="Weapons"),
        version=VersionRef(id=20, code="v001", name="v001", task_name="Model"),
        size_bytes=len(payload),
    )

    real_replace = os.replace

    def _win17_cross_drive_replace(s: str, d: str) -> None:
        if Path(s).parent.resolve() != Path(d).parent.resolve():
            err = OSError("[WinError 17] The system cannot move the file to a different disk drive")
            err.winerror = 17  # type: ignore[attr-defined]
            raise err
        real_replace(s, d)

    monkeypatch.setattr("flow_review_downloader.paths.os.replace", _win17_cross_drive_replace)

    fetch_calls = 0

    def _fetch(_source: SourceFile, dest: Path, _progress) -> Path:
        nonlocal fetch_calls
        fetch_calls += 1
        dest.write_bytes(payload)
        return dest

    mgr = DownloadManager(AppSettings(output_root=str(tmp_path / "d_review")), app_data_dir=app_data)
    plan = mgr.build_plan(
        ProjectInfo(id=122, name="Project Valor"),
        "02Dec2026",
        review_dir,
        [src],
    )
    summary = mgr.execute(plan, fetch_bytes=_fetch)

    assert fetch_calls == 1, f"Expected 1 fetch attempt with zero retries, got {fetch_calls}"
    assert summary.success_count == 1
    assert summary.failed_count == 0
    assert summary.outcomes[0].status == TransferStatus.COMPLETE
    final_path = review_dir / "AKM_Ritual_Lowpoly_01.mb"
    assert final_path.is_file()
    assert final_path.read_bytes() == payload
    assert [p.name for p in review_dir.iterdir()] == ["AKM_Ritual_Lowpoly_01.mb"]
