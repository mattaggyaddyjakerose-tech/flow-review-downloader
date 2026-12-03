# FRIDA — Flow Review Item Download Assistant

**FRIDA** (**Flow Review Item Download Assistant**) is a Windows desktop utility for art reviewers. It connects directly (read-only) to Autodesk Flow Production Tracking, discovers the review items assigned to you, previews the eligible Maya Binary (`.mb`) and Substance 3D Painter (`.spp`) files (including auto-peeked `.zip` contents), and fetches checked payloads into a flat dated review folder with one click.

## Standalone install (no GitHub)

For studio machines, use the packaged folder — no developer tools required:

1. Copy `standalone/FRIDA/` to the PC (or unzip `FRIDA-standalone-v20.zip`). Right-click the ZIP, choose **Properties**, and **Unblock** it, then **Extract All** before installing. The extracted folder contains `app\`, `_ReadMeFirst.txt`, `FRIDA_devlog.txt`, `Install.bat`, and `Uninstall.bat`.
2. Double-click **`Install.bat`**. If auto-detect cannot find Python, copy `app\setup.ini.example` to `app\setup.ini` and set `python_exe`.
3. Launch from the Desktop / Start Menu shortcut **FRIDA**.

The installer places the program under `%LOCALAPPDATA%\Programs\FRIDA` (the `scripts` folder and `setup.ini` stay in the extracted package), creates Desktop and Start Menu shortcuts using the bundled **`assets\FRIDA.ico`** icon, and automatically migrates any existing settings and credentials from earlier `FlowReviewDownloader` installs so you do not have to reconfigure or sign in again. Fresh installs start in **Demo mode** so you can try FRIDA immediately. Uninstall with `Uninstall.bat`. The console stays hidden. If FRIDA is open, the uninstaller asks before it closes the app and removes the program files. Settings under `%LOCALAPPDATA%\FRIDA` are kept.

**Demo mode works immediately with no Flow account.** Live mode connects to your Autodesk Flow site via Autodesk ID browser sign-in (or an optional studio Script API key).

## What FRIDA does / does not do

- Retrieves only assets in **Weapons, Environment, Items, Vehicles**
- Writes only **`.mb` / `.spp`** into the review folder (ZIPs are temporary transport only)
- Never downloads payloads until you press **`FETCH!`** in the Preview pane
- Operates **read-only** against Flow (no status changes, notes, approvals, or Perforce submits)
- Does not launch Flow Create, Maya, or Painter automatically
- Safely promotes staged downloads across drives (e.g., staging on `C:\` to review folders on `D:\` or network drives) without partial target files

## Review folder naming

Folders are named `Fetch_<DDMonYYYY>` using fixed English month abbreviations and a zero-padded day:

| Review date       | Folder name         |
|-------------------|---------------------|
| 1 December 2026   | `Fetch_01Dec2026`   |
| 12 December 2026  | `Fetch_12Dec2026`   |

No spaces, slashes, or dashes in the date token. Generated collision suffixes use underscores. Original artist filenames are preserved when safe.

Settings, logs, manifests, and temporary staging files live under `%LOCALAPPDATA%\FRIDA\` — never inside the review folder. Existing configurations under `%LOCALAPPDATA%\FlowReviewDownloader\` and Windows Credential Manager entries under `FlowReviewDownloader` are transparently migrated on upgrade.

## Requirements

- Windows 10/11 (primary target)
- Python **3.11+** (3.12 / 3.13 / 3.14 supported; `setup.ps1` can install 3.12 via winget with your consent)
- Live mode: Flow site URL and Autodesk ID sign-in (session token stored in OS credential store), or studio Script API key

## Developer install (Windows)

```powershell
cd <this-repo>
Set-ExecutionPolicy -Scope Process Bypass
.\setup.ps1
.\create_shortcut.ps1
```

`setup.ps1` creates `.venv`, installs pinned packages from `requirements.txt`, and verifies Tkinter + `shotgun_api3`.

Manual fallback:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\create_shortcut.ps1
```

Desktop shortcut: **FRIDA.lnk** -> `launch.bat`, icon `assets\FRIDA.ico`.

## Run

```powershell
# Demo / mock (no network, no Flow account)
.\launch.bat --demo

# Or:
.\.venv\Scripts\python.exe -m flow_review_downloader --demo

# Live (after Settings configured)
.\launch.bat

# Read-only diagnostics
.\launch.bat --diagnose
```

### First-run settings

1. Leave **Demo mode** enabled to explore FRIDA with sample Weapons / Environment / Items / Vehicles.
2. Choose an **output root** (parent of `Fetch_<date>` folders, on any local or mounted drive).
3. For live use: uncheck **Demo mode**, enter your Flow site URL, click **Sign in with Autodesk ID…** to authenticate in your browser (session token is stored in Windows Credential Manager — no manual login, email, or Personal Access Token required), then click **Save** and pick your **Project**. Studio admins can optionally switch Authentication to **Script API Key (Admin)**.

### Daily workflow

1. When Project, Reviewer, and the destination folder are already set, FRIDA opens centered on the primary work area, goes straight to **Preview**, and scans. The window stays visible under a tint, and a **Searching** card shows live status until the scan finishes. Cancel stops it.
2. A first run, or a live sign-in that still needs a site, project, or reviewer, opens **Settings** in that same window. **Preview** in the header returns to the table, and **Save & Preview** saves then returns. Settings has three sections: Settings, Exclusions & Diagnostics, and Diagnostics.
3. Preview lists every pending review that still needs a response. Files already sitting at their planned destination start unchecked. Newly arrived files stay checked.
4. Sort, filter, or change Retrieve. Use **Inspect ZIP…** only if a remote server does not support automatic HTTP Range ZIP peeking.
5. **`FETCH!`** plays `assets\FRIDA_FETCH.wav` and fills the **Downloads** pane under the table: overall progress, one row per file, inline errors, Cancel, and Open review folder. Checking a file that is already on disk and fetching again replaces that file.

## Configuration notes (live)

Field names in `config.example.json` / Settings -> Queue are **candidates**, not facts about your studio. Use **Diagnostics** (schema read) and confirm against a known Flow Create example before relying on live scans.

Character categories and unknown types are always excluded. `Prop`/`Props` are excluded unless you explicitly enable "Treat Prop/Props as Items" after studio confirmation.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Automated coverage includes date naming, cross-drive safe atomic file moves (`WinError 17` / `EXDEV`), category/extension filters, ZIP safety and remote HTTP Range peeking, Autodesk ID auth flows, FRIDA branding/icon/FETCH audio playback, legacy settings/keyring migration, mock queue boundaries, partial selection downloads, and already-present detection.

## Project layout

- `flow_review_downloader/`: Application package (`models`, `filters`, `paths`, `archive_service`, `download_manager`, `flow_client`, `mock_flow_client`, `review_query`, `settings`, `autodesk_auth`, `ui`, `main`).
- `assets/`: Multi-size Windows icon (`FRIDA.ico`), 256x256 PNG icon (`FRIDA.png`), and FETCH audio cue (`FRIDA_FETCH.wav` + source `FRIDA_FETCH.m4a`).
- `standalone/FRIDA/`: Ready-to-zip Windows one-click installer package.
- `FRIDA_devlog.txt`: Mandatory commenting standards, complete architectural recreation blueprint, and chronological version history. The same file is copied into `standalone/FRIDA/`.

## Troubleshooting

| Symptom | What to try |
|---------|-------------|
| Shortcut / window has no icon | Ensure `assets\FRIDA.ico` and `assets\FRIDA.png` exist; re-run `create_shortcut.ps1` or `Install.bat` |
| `Virtual environment not found` | Run `setup.ps1` (repo checkout) or `Install.bat` (standalone) |
| Empty live preview | Run Diagnostics from Settings; confirm project, reviewer id, and statuses |
| Auth errors | Re-authenticate via **Sign in with Autodesk ID…** (or re-enter Script API key in Settings) |

## License / data

Do not commit studio URLs with secrets, API keys, production assets, or review manifests. `.gitignore` excludes settings, logs, staging, and local review output.
