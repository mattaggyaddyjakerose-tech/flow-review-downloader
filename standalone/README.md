# Standalone Windows package — FRIDA (Flow Review Item Download Assistant)

This folder is the deliverable you copy to a Windows PC.

**What is FRIDA?**
**FRIDA** stands for **Flow Review Item Download Assistant** — a desktop helper for downloading daily Autodesk Flow review files (`.mb` and `.spp`) into dated `Review_<DDMonYYYY>` folders.

**End-user steps**

1. Copy `FRIDA/` to the PC (USB, shared drive, zip — anything).
2. Double-click **`Install.bat`**.
3. Use the **FRIDA** Desktop / Start Menu shortcut.

No GitHub account, no Cursor, no command line.

The installer places the program under `%LOCALAPPDATA%\Programs\FRIDA`, automatically migrates any existing settings from earlier `FlowReviewDownloader` installs into `%LOCALAPPDATA%\FRIDA`, removes legacy `Flow Review Downloader.lnk` shortcuts, and creates **FRIDA** Desktop and Start Menu shortcuts with `assets\FRIDA.ico`.
