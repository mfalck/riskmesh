<#
.SYNOPSIS
    Installs or updates the RiskMesh desktop application on Windows, for one user, without
    administrator rights and without git.

.DESCRIPTION
    - makes a Python virtual environment in <Folder>\venv (or reuses it: running the script again
      updates RiskMesh),
    - installs RiskMesh with the desktop application from GitHub (or from -Source),
    - writes a riskmesh.toml in <Folder>\data, where RiskMesh keeps its data (never overwritten),
    - puts a RiskMesh shortcut on the desktop and in the Start menu, starting in <Folder>\data.

    Run it with:
        powershell -ExecutionPolicy Bypass -File install-windows.ps1
    The -ExecutionPolicy Bypass applies to this one run only. See docs/INSTALL_WINDOWS.md.

.PARAMETER Folder
    Where RiskMesh is installed. Default: RiskMesh in your user folder.
.PARAMETER Python
    Which Python to use, as the py launcher knows it (e.g. 3.14). Default: the newest 3.10 or later.
.PARAMETER Source
    What to install: a version tag (v1.0.0), a branch (main), a .zip URL or a folder with a
    pyproject.toml. Default: main.
.PARAMETER NoShortcut
    No shortcuts on the desktop or in the Start menu.
.PARAMETER Demo
    Load the example company into a new, empty data folder, to try RiskMesh out.
#>
[CmdletBinding()]
param(
    [string]$Folder = (Join-Path $HOME "RiskMesh"),
    [string]$Python = "",
    [string]$Source = "main",
    [switch]$NoShortcut,
    [switch]$Demo
)

$ErrorActionPreference = "Stop"
$Repository = "https://github.com/mfalck/riskmesh"

function Write-Step([string]$text) { Write-Host "-> $text" -ForegroundColor Cyan }
function Stop-Install([string]$text) { Write-Host "RiskMesh was not installed: $text" -ForegroundColor Red; exit 1 }

function Invoke-Checked([string]$exe, [string[]]$arguments, [string]$what) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { Stop-Install "$what failed (exit code $LASTEXITCODE)." }
}

# --- Python ----------------------------------------------------------------------------------
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Stop-Install "the Python launcher 'py' was not found. Install Python 3.10 or later from python.org (it includes 'py'), then run this again."
}
if (-not $Python) {
    $found = @(& py -0 2>$null | ForEach-Object { if ($_ -match '-V:(3\.(\d+))') { [pscustomobject]@{ Tag = $Matches[1]; Minor = [int]$Matches[2] } } } |
             Where-Object { $_.Minor -ge 10 } | Sort-Object Minor -Descending)
    if (-not $found) { Stop-Install "no Python 3.10 or later was found ('py -0' lists the installed ones)." }
    $Python = $found[0].Tag
}
$version = & py "-$Python" -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
if ($LASTEXITCODE -ne 0 -or -not $version) { Stop-Install "Python $Python was not found ('py -0' lists the installed ones)." }
if ([int]($version.Split('.')[1]) -lt 10) { Stop-Install "RiskMesh needs Python 3.10 or later, not $version." }
Write-Step "Python $version, installing into $Folder"

# --- what to install -------------------------------------------------------------------------
if (Test-Path -LiteralPath (Join-Path $Source "pyproject.toml")) {
    $package = ([Uri](Resolve-Path -LiteralPath $Source).Path).AbsoluteUri   # a local copy of the source, as file:///
} elseif ($Source -match '^https://') {
    $package = $Source
} elseif ($Source -match '^v\d') {
    $package = "$Repository/archive/refs/tags/$Source.zip"
} else {
    $package = "$Repository/archive/refs/heads/$Source.zip"
}

# --- the virtual environment ----------------------------------------------------------------
$venv = Join-Path $Folder "venv"
$venvPython = Join-Path $venv "Scripts\python.exe"
New-Item -ItemType Directory -Force -Path $Folder | Out-Null
if (Test-Path -LiteralPath $venvPython) {
    $old = & $venvPython -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ($old -ne $version) {
        Stop-Install "$venv uses Python $old. Run again with -Python $old, or delete the venv folder (your data in $Folder\data stays)."
    }
    Write-Step "Updating the existing installation"
} else {
    Write-Step "Making a virtual environment"
    Invoke-Checked "py" @("-$Python", "-m", "venv", $venv) "Making the virtual environment"
}
Invoke-Checked $venvPython @("-m", "pip", "install", "--quiet", "--upgrade", "pip") "Updating pip"
Write-Step "Installing RiskMesh with the desktop application (this takes a few minutes)"
Invoke-Checked $venvPython @("-m", "pip", "install", "--quiet", "--upgrade", "riskmesh[gui,pdf] @ $package") "Installing RiskMesh"
# pip leaves an installed RiskMesh alone when the version number is the same, so a fix since the
# last release would not arrive: RiskMesh itself (not the libraries it uses) is installed again
Invoke-Checked $venvPython @("-m", "pip", "install", "--quiet", "--force-reinstall", "--no-deps", "riskmesh @ $package") "Updating RiskMesh"
$riskmesh = Join-Path $venv "Scripts\riskmesh.exe"
$gui = Join-Path $venv "Scripts\riskmesh-gui.exe"
$installed = & $venvPython -c "from importlib.metadata import version; print(version('riskmesh'))"
& $venvPython -c "import PySide6" 2>$null
if ($LASTEXITCODE -ne 0) { Stop-Install "the desktop application (PySide6) does not run on Python $version. Try an older Python with -Python." }

# --- the data folder -------------------------------------------------------------------------
$data = Join-Path $Folder "data"
New-Item -ItemType Directory -Force -Path $data | Out-Null
$config = Join-Path $data "riskmesh.toml"
if (Test-Path -LiteralPath $config) {
    Write-Step "Keeping the configuration in $config"
} else {
    Invoke-Checked $riskmesh @("config", "init", $config) "Writing the configuration"
}
if ($Demo) {
    if (Test-Path -LiteralPath (Join-Path $data "riskmesh_data.json")) {
        Write-Host "   The data folder has data already: the example company was not loaded." -ForegroundColor Yellow
    } else {
        Push-Location $data
        try { Invoke-Checked $riskmesh @("demo") "Loading the example company" } finally { Pop-Location }
    }
}

# --- shortcuts -------------------------------------------------------------------------------
if (-not $NoShortcut) {
    $shell = New-Object -ComObject WScript.Shell
    $places = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
    foreach ($place in $places) {
        $link = $shell.CreateShortcut((Join-Path $place "RiskMesh.lnk"))
        $link.TargetPath = $gui
        $link.WorkingDirectory = $data
        $link.Description = "RiskMesh: quantitative risk management"
        $link.Save()
    }
    Write-Step "Shortcuts on the desktop and in the Start menu"
}

Write-Host ""
Write-Host "RiskMesh $installed is installed." -ForegroundColor Green
Write-Host "  Program: $venv"
Write-Host "  Data:    $data  (back this folder up)"
Write-Host "  Start:   the RiskMesh shortcut, or $gui"
Write-Host "  Update:  run this script again with the same -Folder."
