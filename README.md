# Flow Review Downloader

Windows desktop utility for external art reviewers. It opens Autodesk Flow Production Tracking Create (when installed), discovers the work assigned to you for a selected review day, lets you confirm which Maya Binary (`.mb`) and Substance 3D Painter (`.spp`) files to retrieve, and downloads only the checked payloads into a dated review folder.

## Standalone install (no GitHub)

For studio machines, use the packaged folder — no developer tools required:

1. Copy `standalone/FlowReviewDownloader/` to the PC (or unzip `FlowReviewDownloader-standalone.zip`).
2. Double-click **`Install.bat`**.
3. Launch from the Desktop / Start Menu shortcut **Flow Review Downloader**.

The installer places the program under `%LOCALAPPDATA%\Programs\FlowReviewDownloader`, creates shortcuts with the supplied icon, and starts in **Demo mode** so you can try it immediately. Uninstall with `Uninstall.bat`.

**Demo mode works immediately with no Flow account.** Live mode requires studio-approved ShotGrid / Flow API credentials and a verified review-queue field mapping.

## What it does / does not do

- Retrieves only assets in **Weapons, Environment, Items, Vehicles**
- Writes only **`.mb` / `.spp`** into the review folder (ZIPs are temporary transport only)
- Never downloads payloads until you confirm the preview selection
- Operates **read-only** against Flow (no status changes, notes, approvals, or Perforce submits)
- Does not open Maya or Painter automatically

## Review folder naming

Folders are named `Review_<DDMonYYYY>` using fixed English month abbreviations and a zero-padded day:

| Review date       | Folder name         |
|-------------------|---------------------|
| 1 December 2026   | `Review_01Dec2026`  |
| 12 December 2026  | `Review_12Dec2026`  |

No spaces, slashes, or dashes in the date token. Generated collision suffixes use underscores. Original artist filenames are preserved when safe.

Settings, logs, manifests, and temporary archives live under `%LOCALAPPDATA%\FlowReviewDownloader\` — never inside the review folder.

## Requirements

- Windows 10/11 (primary target)
- Python **3.11+** (setup can install 3.12 via winget with your consent)
- Optional: Autodesk Flow Production Tracking Create installed locally
- Live mode: Flow site URL, script user + API key (stored in OS credential store), reviewer HumanUser id, and confirmed queue field mapping

## Install (Windows)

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

Desktop shortcut: **Flow Review Downloader.lnk** → `launch.bat`, icon `assets\Review_Downloader.ico`.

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

1. Leave **Demo mode** enabled to explore the UI with sample Weapons / Environment / Items / Vehicles.
2. Choose an **output root** (parent of `Review_<date>` folders).
3. For live use: uncheck **Demo mode**, enter your Flow site URL, click **Sign in with Autodesk ID…** to authenticate in your browser (session token is stored in Windows Credential Manager — no manual login, email, or Personal Access Token required), then click **Save** and pick your **Project**. Studio admins can optionally switch Authentication to **Script API Key (Admin)**.

### Daily workflow

1. Confirm **Project** (remembered across restarts).
2. Set review date (default today) and destination.
3. **Start** — launches Create if possible, then opens a **preview** (no payload download yet).
4. Uncheck anything you do not want; use **Inspect ZIP** only when you consent to transfer an unresolved archive for listing.
5. **Download selected** — streams to staging, extracts only checked `.mb`/`.spp` members, writes into `Review_<date>`.

## Configuration notes (live)

Field names in `config.example.json` / Settings → Queue are **candidates**, not facts about your studio. Use **Diagnostics** (schema read) and confirm against a known Create example before relying on live scans. If the due-date field is unset, live mode **refuses** broad undated queries.

Character categories and unknown types are always excluded. `Prop`/`Props` are excluded unless you explicitly enable “Treat Prop/Props as Items” after studio confirmation.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Automated coverage includes date naming, category/extension filters, ZIP safety, mock queue boundaries, partial selection downloads, and already-present detection. Live Flow integration is not claimed tested without studio credentials.

## Assumptions and unknowns

| Topic | Status |
|-------|--------|
| Mock adapter + full download UX | Implemented |
| `shotgun_api3` live client shell + schema diagnostics | Implemented |
| Exact studio queue entity/fields/statuses | **Configurable — must be verified** |
| Attachment / PublishedFile linkage on live Versions | **Site-specific — extend after schema review** |
| Create launch paths | Common Autodesk paths + Settings override |
| Autodesk ID browser sign-in | Implemented (Flow App Session Launcher + Edge/Chrome `/auth/renew` fallback) |

## Project layout

See package modules under `flow_review_downloader/` (`models`, `filters`, `paths`, `archive_service`, `download_manager`, `flow_client`, `mock_flow_client`, `review_query`, `settings`, `ui`, `main`).

## Troubleshooting

| Symptom | What to try |
|---------|-------------|
| Shortcut / window has no icon | Ensure `assets\Review_Downloader.ico` exists; re-run `create_shortcut.ps1` |
| `Virtual environment not found` | Run `setup.ps1` |
| Create will not launch | Set executable path in Settings; API scan can continue |
| Empty live preview | Run Diagnostics; confirm project, reviewer id, statuses, due-date field |
| Auth errors | Re-enter script API key in Settings (never stored in `settings.json`) |

## License / data

Do not commit studio URLs with secrets, API keys, production assets, or review manifests. `.gitignore` excludes settings, logs, staging, and local review output.
