$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path "assets\icon.ico")) {
    python tools\make_icon.py
}

$icon = Join-Path $PSScriptRoot "assets\icon.ico"

python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --noconsole `
    --name "B525-AutoSetup" `
    --icon $icon `
    --add-data "$icon;assets" `
    --distpath "dist" `
    --workpath "build\work" `
    --specpath "build" `
    main.py

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

Write-Host ""
Write-Host "Built: $PSScriptRoot\dist\B525-AutoSetup.exe"
