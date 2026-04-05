param(
    [string]$Py = "python"
)

# Simple Windows build script for PyInstaller one-file exe.
# Usage: powershell -ExecutionPolicy Bypass -File build_win.ps1

$ErrorActionPreference = "Stop"

& $Py -m venv .venv
& .\\.venv\\Scripts\\Activate.ps1
pip install --upgrade pip
pip install "pyinstaller>=6,<7"

pyinstaller --onefile --noconsole --name ffmpeg-join-gui ffmpeg_join_ui.py

Write-Host "Done. Binary at dist\\ffmpeg-join-gui.exe"
