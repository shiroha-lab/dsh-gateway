' Create (or refresh) the desktop shortcut for the WorkBuddy Gateway Console.
' Run once: double-click this file, or cscript //nologo install-shortcut.vbs
Option Explicit

Dim fso, sh, here, desktop, icon, target, names, i, made, lnkPath, lnk

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")

here = fso.GetParentFolderName(WScript.ScriptFullName)
target = here & "\launch.vbs"
icon = here & "\app\assets\icon.ico"

If Not fso.FileExists(target) Then
  WScript.Echo "launch.vbs not found next to this script: " & here
  WScript.Quit 1
End If

desktop = sh.SpecialFolders("Desktop")

' 桌面一份，项目目录一份，方便从任意位置启动
names = Array(desktop & "\WorkBuddy 网关.lnk", here & "\WorkBuddy 网关.lnk")

made = 0
For i = 0 To UBound(names)
  lnkPath = names(i)
  Set lnk = sh.CreateShortcut(lnkPath)
  lnk.TargetPath = target
  lnk.WorkingDirectory = here
  If fso.FileExists(icon) Then
    lnk.IconLocation = icon & ",0"
  End If
  lnk.Description = "WorkBuddy 网关控制台 —— 查额度、配模型思考强度与上下文"
  lnk.WindowStyle = 1
  lnk.Save
  If fso.FileExists(lnkPath) Then
    made = made + 1
    WScript.Echo "OK   " & lnkPath
  Else
    WScript.Echo "FAIL " & lnkPath
  End If
Next

WScript.Echo ""
WScript.Echo made & " shortcut(s) ready."
