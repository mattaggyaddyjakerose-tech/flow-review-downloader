# Standalone Windows package — FRIDA (Flow Review Item Download Assistant)

This folder is the deliverable you copy to a Windows PC.

**What is FRIDA?**
**FRIDA** stands for **Flow Review Item Download Assistant** — a desktop helper for downloading daily Autodesk Flow review files (`.mb` and `.spp`) into dated `Fetch_<DDMonYYYY>` folders.

**End-user steps**

1. If the package arrived as a ZIP, right-click it, choose **Properties**, click **Unblock**, then **Extract All**. Do not run Install from inside the ZIP.
2. Open `FRIDA\`. You should see `app\`, `_ReadMeFirst.txt`, `FRIDA_devlog.txt`, `Install.bat`, and `Uninstall.bat`.
3. Double-click **`Install.bat`**. The FRIDA window asks **Install FRIDA**. **YES** continues and **NO** exits. Choose the folder, then watch the progress bar. No console window stays open.
4. Use the **FRIDA** Desktop / Start Menu shortcut. A new install opens the first-run wizard before Preview.

No GitHub account, no Cursor, no command line.

The installer places the program under `%LOCALAPPDATA%\Programs\FRIDA` (or the folder you pick), automatically migrates any existing settings from earlier `FlowReviewDownloader` installs into `%LOCALAPPDATA%\FRIDA`, removes legacy `Flow Review Downloader.lnk` shortcuts, and creates **FRIDA** Desktop and Start Menu shortcuts with `assets\FRIDA.ico`. It also adds an **Uninstall FRIDA** Start Menu shortcut and an Apps & features uninstall entry. Both uninstall launches go through a hidden script so PowerShell does not flash a window.

`Uninstall.bat` does not leave a console window open. If FRIDA is running it asks before closing the app. Settings and logs under `%LOCALAPPDATA%\FRIDA` stay put.

To pin a specific Python, copy `app\setup.ini.example` to `app\setup.ini` and set `python_exe` before running Install. An older `PythonPath.txt` next to `Install.bat` is still accepted.
