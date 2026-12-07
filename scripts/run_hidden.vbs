Set fso = CreateObject("Scripting.FileSystemObject")
Set WshShell = CreateObject("WScript.Shell")
RepoDir = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
WshShell.CurrentDirectory = RepoDir
WshShell.Run "pythonw.exe """ & RepoDir & "\bridge.py""", 0, False
WshShell.Run "pythonw.exe """ & RepoDir & "\dashboard_server.py""", 0, False
