' FRIDA uninstaller. Double-click this file. wscript.exe is not a console program.
' Purpose:
'   Start Uninstall.ps1 with no console window, wait for it, and show a message
'   if PowerShell fails before the script can show its own error dialog.
' Connections:
'   - Reads app\scripts\Uninstall.ps1 next to this file.
'   - Uninstall.ps1 writes %LOCALAPPDATA%\FRIDA\uninstall_error.log and
'     uninstall_error.log.shown when it has already shown the error.

Option Explicit

Dim fso, shell, folder, ps1, psExe, command, exitCode, logPath, shownPath, detail
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
ps1 = fso.BuildPath(folder, "app\scripts\Uninstall.ps1")

If Not fso.FileExists(ps1) Then
  MsgBox "FRIDA is not extracted yet. Right-click the ZIP, open Properties, check Unblock, click OK, then Extract All before running Uninstall.", 16, "FRIDA"
  WScript.Quit 1
End If

psExe = fso.BuildPath(fso.BuildPath(shell.ExpandEnvironmentStrings("%SystemRoot%"), "System32\WindowsPowerShell\v1.0"), "powershell.exe")
logPath = fso.BuildPath(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%"), "FRIDA\uninstall_error.log")
shownPath = logPath & ".shown"
If fso.FileExists(shownPath) Then fso.DeleteFile shownPath, True

command = Quote(psExe) & " -NoProfile -ExecutionPolicy Bypass -STA -WindowStyle Hidden -File " & Quote(ps1)
exitCode = shell.Run(command, 0, True)
If exitCode <> 0 Then
  If Not fso.FileExists(shownPath) Then
    detail = ReadLog(logPath)
    MsgBox "FRIDA uninstall failed (exit " & exitCode & ")." & vbCrLf & vbCrLf & detail & vbCrLf & vbCrLf & "Log: " & logPath, 16, "FRIDA"
  End If
End If
WScript.Quit exitCode

Function Quote(text)
  Quote = """" & Replace(text, """", """""") & """"
End Function

Function ReadLog(path)
  Dim stream, text
  ReadLog = ""
  If Not fso.FileExists(path) Then Exit Function
  Set stream = fso.OpenTextFile(path, 1)
  text = stream.ReadAll
  stream.Close
  If Len(text) > 1200 Then text = Right(text, 1200)
  ReadLog = text
End Function
