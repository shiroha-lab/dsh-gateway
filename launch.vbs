' WorkBuddy Gateway Console - silent launcher
' Double-click to start the local console and open its window.
Option Explicit

Dim fso, sh, here, py, cmd, i, cands, local

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
local = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%")

cands = Array( _
  "D:\miniconda\pythonw.exe", _
  "D:\anaconda3\pythonw.exe", _
  local & "\Programs\Python\Python313\pythonw.exe", _
  local & "\Programs\Python\Python312\pythonw.exe", _
  "C:\Python313\pythonw.exe", _
  "C:\Python312\pythonw.exe" _
)

py = ""
For i = 0 To UBound(cands)
  If fso.FileExists(cands(i)) Then
    py = cands(i)
    Exit For
  End If
Next

If py = "" Then
  MsgBox "Python 3.12+ was not found." & vbCrLf & vbCrLf & _
         "Expected one of:" & vbCrLf & Join(cands, vbCrLf), _
         16, "WorkBuddy Gateway Console"
  WScript.Quit 1
End If

If Not fso.FileExists(here & "\app\server.py") Then
  MsgBox "app\server.py is missing under:" & vbCrLf & here, 16, "WorkBuddy Gateway Console"
  WScript.Quit 1
End If

sh.CurrentDirectory = here
cmd = """" & py & """ """ & here & "\app\server.py"" --open"
sh.Run cmd, 0, False
