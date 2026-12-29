# Builds dist\CircuitForge and a ZIP of it. Needs Python 3.11 or newer.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
param([string]$Python = "python", [switch]$SkipTests)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Run([string]$Program, [string[]]$Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program $Arguments failed with exit code $LASTEXITCODE" }
}

$venv = Join-Path $root "build\venv"
if (-not (Test-Path "$venv\Scripts\python.exe")) { Run $Python @("-m", "venv", $venv) }
$py = "$venv\Scripts\python.exe"
Run $py @("-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", "packaging\requirements-windows.txt")

if (-not $SkipTests) { Run $py @("-m", "pytest", "-q") }
Run $py @("-m", "PyInstaller", "packaging\circuitforge.spec", "--noconfirm", "--clean")

# Start the packaged program once, draw the example board, and quit.
$smoke = Start-Process "dist\CircuitForge\CircuitForge.exe" -ArgumentList "--smoke-test" -Wait -PassThru
if ($smoke.ExitCode -ne 0) { throw "The packaged program did not start correctly" }

$version = & $py -c "import circuitforge; print(circuitforge.__version__)"
$zip = "dist\CircuitForge-$version-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path "dist\CircuitForge" -DestinationPath $zip
Write-Host "Built $zip"
