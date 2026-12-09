FRIDA - Flow Review Item Download Assistant (v36 / app 1.0.26)
=============================================================

FRIDA stands for Flow Review Item Download Assistant.
It connects to Autodesk Flow Production Tracking, previews your review
deliverables (checked file types; .mb and .spp start checked), and fetches selected files into dated
Fetch_<DDMonYYYY> folders with one click.

Extract the ZIP first
---------------------
Windows will not run FRIDA correctly from inside the ZIP.

1. If the ZIP was downloaded from the internet, unblock it before extracting:
   Right-click the ZIP -> Properties -> check Unblock -> OK.
2. Right-click the ZIP -> Extract All, and extract the whole FRIDA folder.
3. Open the extracted FRIDA folder. You should see:
   app, _ReadMeFirst.txt, FRIDA_devlog.txt, Install, Uninstall.
4. Double-click Install.vbs. Do not double-click files that are
   still inside the compressed ZIP.

Install and launch
------------------
1. Double-click Install.vbs. A FRIDA window opens. No console window stays open.
   YES continues. NO closes the window without installing.
2. Choose a folder (the usual place is already filled in), then Install.
   A progress bar shows each step: Python, files, virtual environment,
   dependencies, shortcuts, and the uninstaller.
3. When setup finishes, FRIDA opens. A new install walks through first-run
   setup (Flow or Demo mode, categories, file types, project, user, and
   destination). An existing configured install keeps its settings.
4. Launch later from the Desktop or Start Menu shortcut named FRIDA.

Connecting to live Autodesk Flow (Autodesk ID Sign-In)
------------------------------------------------------
1. Open Settings and uncheck "Demo mode".
2. Enter your Flow site URL (e.g. https://yourstudio.shotgrid.autodesk.com).
3. Click "Sign in with Autodesk ID..." and approve the login in your browser.
   No manual login, email, password, or Personal Access Token is required.
4. Click Save & Preview.
5. Your Autodesk Flow user is matched automatically (or click Reviewer...
   to pick another reviewer), then click Project... to pick your Flow project.

Fetching review files
---------------------
1. Preview lists every pending review that still needs a response.
2. Files already in that day's review folder start unchecked.
   Re-check Retrieve and press FETCH if you need to replace a bad copy.
3. FETCH plays the FRIDA audio cue and shows progress in the Downloads
   pane at the bottom of the same window. There is no extra confirmation
   and no separate download window.

Optional Python override
------------------------
If Install cannot find Python, the same window offers two ways forward.
Browse to python.exe when Python 3.11 or newer is already installed.
Or click Download Python and run the full Windows installer from
python.org (choose Install Now, or leave tcl/tk and IDLE checked).
Do not use the embeddable package. It cannot open windows.
When that installer finishes, click Try again. You do not need to close
the FRIDA installer. You can also copy app\setup.ini.example to
app\setup.ini and set python_exe to the full path of python.exe.
A legacy PythonPath.txt next to Install is still accepted.

(Studio admins who prefer a headless Script API key can switch the
Authentication radio button in Settings to "Script API Key (Admin)".)
