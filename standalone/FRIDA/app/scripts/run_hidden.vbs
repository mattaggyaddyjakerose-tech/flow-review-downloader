' FRIDA hidden process launcher for shortcuts and Apps & features.
' Purpose:
'   Start the command in WScript.Arguments with window style 0, wait for the
'   exit code, and show a message when PowerShell fails before the script's
'   own dialog can. wscript.exe does not open a console.
' Connections:
'   - Start Menu "Uninstall FRIDA", the UninstallString registry value, and
'     Uninstall.ps1 relaunch this file through wscript.exe.
'   - Arguments are: powershell.exe -NoProfile -ExecutionPolicy Bypass -STA
'     -WindowStyle Hidden -File "C:\path\Uninstall.ps1"
' Usage:
'   wscript.exe //B //Nologo run_hidden.vbs program.exe arg1 arg2

Option Explicit

Dim fso, shell, folder, index, piece, command, exitCode
Dim logName, logPath, shownPath, detail, argText
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)

If WScript.Arguments.Count = 0 Then
  MsgBox "FRIDA launcher needs a command. Script folder: " & folder, 16, "FRIDA"
  WScript.Quit 1
End If

logName = "install_error.log"
command = ""
For index = 0 To WScript.Arguments.Count - 1
  piece = WScript.Arguments(index)
  argText = LCase(piece)
  If InStr(argText, "uninstall.ps1") > 0 Then logName = "uninstall_error.log"
  If Len(command) > 0 Then command = command & " "
  command = command & Quote(piece)
Next

logPath = fso.BuildPath(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%"), "FRIDA\" & logName)
shownPath = logPath & ".shown"
If fso.FileExists(shownPath) Then fso.DeleteFile shownPath, True

exitCode = shell.Run(command, 0, True)
If exitCode <> 0 Then
  If Not fso.FileExists(shownPath) Then
    detail = ReadLog(logPath)
    MsgBox "FRIDA failed (exit " & exitCode & ")." & vbCrLf & vbCrLf & detail & vbCrLf & vbCrLf & "Log: " & logPath, 16, "FRIDA"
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
