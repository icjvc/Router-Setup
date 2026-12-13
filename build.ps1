$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path "assets\icon.ico")) {
    python tools\make_icon.py
}

$icon = Join-Path $PSScriptRoot "assets\icon.ico"
# Local secrets stay untracked by Git but are bundled into the executable so it
# works out of the box on this machine.
$secrets = Join-Path $PSScriptRoot "secrets_config.json"

$pyInstallerArgs = @(
    "--noconfirm",
    "--clean",
    "--onefile",
    "--noconsole",
    "--name", "B525-AutoSetup",
    "--icon", $icon,
    "--add-data", "$icon;assets",
    "--distpath", "dist",
    "--workpath", "build\work",
    "--specpath", "build"
)

if (Test-Path $secrets) {
    $pyInstallerArgs += @("--add-data", "$secrets;.")
    Write-Host "Bundling local secrets_config.json into the executable."
} else {
    Write-Warning "secrets_config.json missing; using safe placeholder credentials."
}

$pyInstallerArgs += "main.py"

python -m PyInstaller @pyInstallerArgs

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

Write-Host ""
Write-Host "Built: $PSScriptRoot\dist\B525-AutoSetup.exe"
