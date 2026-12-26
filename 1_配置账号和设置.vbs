Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = "pythonw"
localAppData = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")
If fso.FolderExists(localAppData & "\Programs\Python") Then
    For Each subFolder In fso.GetFolder(localAppData & "\Programs\Python").SubFolders
        candidate = subFolder.Path & "\pythonw.exe"
        If fso.FileExists(candidate) Then
            pyw = candidate
        End If
    Next
End If
shell.CurrentDirectory = baseDir
shell.Run """" & pyw & """ """ & baseDir & "\leigod_guard.py"" --settings", 0, False
