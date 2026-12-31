# Makes or updates the TripSorter icon on the desktop. Used by setup.ps1 and by the button in the app.
# The app hands this text to PowerShell on a command line: plain ASCII, and no double quotes anywhere.
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }
try {
    $root = $env:TRIPSORTER_ROOT
    if (-not $root) { $root = Split-Path -Parent $PSScriptRoot }
    $exe = Join-Path $root '.venv\Scripts\pythonw.exe'
    $icon = Join-Path $root 'app\tripsorter.ico'
    $arguments = '-X utf8 {0}{1}{0}' -f [char]34, (Join-Path $root 'app\launcher.py')
    if (-not (Test-Path -LiteralPath $exe)) { throw 'pythonw.exe is missing. Run 1 - Install again.' }
    $desktop = [Environment]::GetFolderPath('Desktop')
    $link = Join-Path $desktop 'TripSorter.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $good = $false
    try {
        $s = $shell.CreateShortcut($link)
        $s.TargetPath = $exe
        $s.Arguments = $arguments
        $s.WorkingDirectory = $root
        $s.IconLocation = $icon + ',0'
        $s.Description = 'Sort trip photos and videos by who is in them'
        $s.WindowStyle = 1
        $s.Save()
        $s = $shell.CreateShortcut($link)
        $good = ($s.TargetPath -eq $exe) -and ($s.Arguments -eq $arguments) -and ($s.WorkingDirectory -eq $root)
    } catch { }
    if (-not $good) {
        # WScript.Shell cannot store letters outside the Windows language. Make a plain shortcut in a plain folder,
        # move it to the desktop, and let Explorer's own shortcut object fill in the real paths.
        $plain = Join-Path $env:ProgramData ('TripSorter-' + [Guid]::NewGuid().ToString('N') + '.lnk')
        $s = $shell.CreateShortcut($plain)
        $s.TargetPath = Join-Path $env:SystemRoot 'explorer.exe'
        $s.Save()
        Move-Item -LiteralPath $plain -Destination $link -Force
        $o = (New-Object -ComObject Shell.Application).NameSpace($desktop).ParseName('TripSorter.lnk').GetLink
        $o.Path = $exe
        $o.Arguments = $arguments
        $o.WorkingDirectory = $root
        $o.SetIconLocation($icon, 0)
        $o.Save()
        $o = (New-Object -ComObject Shell.Application).NameSpace($desktop).ParseName('TripSorter.lnk').GetLink
        if ($o.Path -ne $exe) { throw 'Windows did not accept the folder name.' }
    }
    exit 0
} catch {
    Write-Output ([string]$_)
    exit 1
}
