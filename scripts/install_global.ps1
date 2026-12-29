# Register this checkout's CLI for the current Windows user. No administrator needed.
$ErrorActionPreference = 'Stop'

$projectRoot = Split-Path -Parent $PSScriptRoot
$agentExe = Join-Path $projectRoot '.venv\Scripts\devagent.exe'
if (-not (Test-Path -LiteralPath $agentExe -PathType Leaf)) {
    throw "CLI not installed at $agentExe. Install the project into .venv first."
}

$binDir = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.local\bin'
New-Item -ItemType Directory -Path $binDir -Force | Out-Null
$launcher = Join-Path $binDir 'devagent.cmd'
$batchExe = $agentExe.Replace('%', '%%')
$contents = "@echo off`r`n`"$batchExe`" %*`r`nexit /b %errorlevel%`r`n"
[IO.File]::WriteAllText($launcher, $contents, [Text.UTF8Encoding]::new($false))

$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';').TrimEnd('\') -notcontains $binDir.TrimEnd('\')) {
    $updatedPath = if ([string]::IsNullOrEmpty($userPath)) { $binDir } else { "$userPath;$binDir" }
    [Environment]::SetEnvironmentVariable('Path', $updatedPath, 'User')
}
if (($env:Path -split ';').TrimEnd('\') -notcontains $binDir.TrimEnd('\')) {
    $env:Path = "$binDir;$env:Path"
}

Write-Host "Registered: $launcher"
Write-Host 'Run devagent from any folder or drive. New terminals inherit the user PATH.'
