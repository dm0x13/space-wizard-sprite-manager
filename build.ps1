<#
.SYNOPSIS
    One-command PyInstaller build for the Space Wizard Sprite Manager.

.DESCRIPTION
    Ensures pyinstaller is installed into the project venv, then runs the
    one-FOLDER build defined in sprite-manager.spec. Prints the resulting exe
    path on success.

    Run from anywhere; paths are anchored to this script's directory
    (Tools/SpriteManager). PowerShell 5.1 compatible (no '&&').

.EXAMPLE
    .\build.ps1
#>
[CmdletBinding()]
param()

# NOTE: pyinstaller writes its INFO log to stderr. With ErrorActionPreference
# 'Stop' that native stderr is promoted to a terminating error and aborts the
# build mid-run, so we keep 'Continue' and gate every step on $LASTEXITCODE.
# The explicit `throw`s below still fire unconditionally on failure.
$ErrorActionPreference = "Continue"

# Anchor to this script's directory (Tools/SpriteManager) regardless of CWD.
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$VenvPyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
$Spec = Join-Path $Root "sprite-manager.spec"

if (-not (Test-Path -LiteralPath $VenvPython)) {
    throw "venv python not found at $VenvPython. Create it: py -3 -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e `".[dev]`""
}
if (-not (Test-Path -LiteralPath $Spec)) {
    throw "spec file not found at $Spec"
}

Write-Host "==> Ensuring pyinstaller is installed in the venv..."
& $VenvPython -m pip install pyinstaller
if ($LASTEXITCODE -ne 0) { throw "pip install pyinstaller failed (exit $LASTEXITCODE)" }

Write-Host "==> Building (one-folder, --clean --noconfirm)..."
& $VenvPyInstaller $Spec --noconfirm --clean --distpath (Join-Path $Root "dist") --workpath (Join-Path $Root "build")
if ($LASTEXITCODE -ne 0) { throw "pyinstaller build failed (exit $LASTEXITCODE)" }

$ExePath = Join-Path $Root "dist\sprite-manager\sprite-manager.exe"
if (-not (Test-Path -LiteralPath $ExePath)) {
    throw "Build finished but exe not found at $ExePath"
}

Write-Host ""
Write-Host "==> Build succeeded."
Write-Host "Exe: $ExePath"
