# Build standalone devagent.exe using PyInstaller
# Usage: .\scripts\build_exe.ps1
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\pyinstaller.exe --onefile --name devagent --paths src src/devagent/cli.py
Write-Host "Built dist\devagent.exe"
