' FRIDA hidden process launcher.
' Purpose:
'   Start a command with window style 0 so a console program never draws a
'   window. wscript.exe is not a console program, so Install and Uninstall can
'   start powershell.exe without the flash that -WindowStyle Hidden cannot stop.
' Connections:
'   Install.bat, Uninstall.bat, the installed Uninstall.bat, the Start Menu
'   "Uninstall FRIDA" shortcut, Add/Remove Programs, and Uninstall.ps1 when it
'   relaunches itself from %TEMP% all call this through wscript.exe.
' Usage:
'   wscript.exe //B //Nologo run_hidden.vbs program.exe arg1 arg2

Option Explicit

If WScript.Arguments.Count = 0 Then
  WScript.Quit 1
End If

Dim index, piece, command
command = ""
For index = 0 To WScript.Arguments.Count - 1
  piece = WScript.Arguments(index)
  If InStr(piece, " ") > 0 Or InStr(piece, """") > 0 Then
    piece = """" & Replace(piece, """", """""") & """"
  End If
  If Len(command) > 0 Then
    command = command & " "
  End If
  command = command & piece
Next

CreateObject("WScript.Shell").Run command, 0, False
