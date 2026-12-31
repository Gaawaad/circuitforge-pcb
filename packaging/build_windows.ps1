# Builds dist\CircuitForge-<version>.exe, and the same program as a folder in a ZIP. Needs Python 3.11 or newer.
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

Run $py @("packaging\get_ngspice.py")

if (-not $SkipTests) {
    Run $py @("-m", "pytest", "-q")
    # Again with the real Windows display and fonts, which the first run does without.
    $env:QT_QPA_PLATFORM = "windows"
    Run $py @("-m", "pytest", "-q", "tests/test_export.py", "tests/test_view3d.py", "-k", "documents or reference_lists or test_view3d")
    Remove-Item Env:QT_QPA_PLATFORM
}
Run $py @("-m", "PyInstaller", "packaging\circuitforge.spec", "--noconfirm", "--clean")

$version = & $py -c "import circuitforge; print(circuitforge.__version__)"
$single = "dist\CircuitForge-$version.exe"
Move-Item "dist\CircuitForge-single.exe" $single -Force

# Start each packaged program once, draw the example board, save a picture, and quit.
foreach ($program in @("dist\CircuitForge\CircuitForge.exe", $single)) {
    $picture = Join-Path $root "dist\smoke-test.png"
    if (Test-Path $picture) { Remove-Item $picture }
    $smoke = Start-Process $program -ArgumentList "--smoke-test", "`"$picture`"" -Wait -PassThru
    if ($smoke.ExitCode -ne 0 -or -not (Test-Path $picture)) { throw "$program did not start correctly" }
}

$zip = "dist\CircuitForge-$version-windows-x64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path "dist\CircuitForge" -DestinationPath $zip
Write-Host "Built $single and $zip"
