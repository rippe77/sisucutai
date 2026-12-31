# By default install the complete local toolchain. Explicit feature switches narrow the scope.
param(
    [switch]$Core, [switch]$Audio, [switch]$Graphics, [switch]$Masks, [switch]$Native, [switch]$All,
    [switch]$Offline, [string]$Config, [string]$ReframeArchive
)
$ErrorActionPreference = 'Stop'
if ($Config) { $Config = (Resolve-Path -LiteralPath $Config).Path }
if ($ReframeArchive) { $ReframeArchive = (Resolve-Path -LiteralPath $ReframeArchive).Path }
$full = $All -or -not ($Core -or $Audio -or $Graphics -or $Masks -or $Native)
if ($Core -and ($Audio -or $Graphics -or $Masks -or $Native -or $All -or $ReframeArchive)) {
    throw 'Use -Core alone to install only the Python core.'
}
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    if (-not ($Config -or $env:SISUCUTAI_CONFIG -or (Test-Path -LiteralPath 'settings.local.toml'))) {
        [System.IO.File]::Copy((Resolve-Path 'settings.example.toml').Path, (Join-Path $PWD 'settings.local.toml'), $false)
    }
    $sync = @('sync', '--locked', '--inexact')
    $features = @()
    $doctor = @('--json')
    if ($Config) {
        $features += @('--config', $Config)
        $doctor += @('--config', $Config)
    }
    if ($Offline) { $sync += '--offline'; $features += '--offline' }
    if ($full -or $Audio) { $sync += @('--extra', 'audio') }
    if ($full) { $features += '--all' }
    if ($Audio) { $features += '--audio' }
    if ($Graphics -or $Masks) { $features += '--graphics' }
    if ($Masks) { $features += '--masks' }
    if ($Native -or $ReframeArchive) { $features += '--native' }
    if ($ReframeArchive) { $features += @('--archive', $ReframeArchive) }
    & uv @sync
    if ($LASTEXITCODE -ne 0) { throw 'uv sync failed. Check Python, network access and uv.lock.' }
    $python = '.\.venv\Scripts\python.exe'
    & $python -m sisucutai.install @features
    $failure = $LASTEXITCODE
    $doctor += 'doctor'
    if (-not $Offline) { $doctor += '--updates' }
    $report = & $python -m sisucutai.cli @doctor | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or -not $report.ok) { throw "doctor failed. $($report.error.message)" }
    $report.data.components.actions.PSObject.Properties | ForEach-Object {
        Write-Warning "$($_.Name) - $($_.Value)"
    }
    if (-not $Offline) {
        $updates = $report.data.updates
        foreach ($name in $updates.available) {
            $item = $updates.components.$name
            $old = if ($item.pinned) { $item.pinned } else { $item.installed }
            Write-Host "Review $name - $old -> $($item.latest)"
        }
        foreach ($name in $updates.review) {
            $item = $updates.components.$name
            Write-Warning "Compatibility review required for $name $($item.latest) ($($item.state))."
        }
        if ($updates.unavailable) { Write-Warning "Release checks unavailable: $($updates.unavailable -join ', ')" }
        if ($updates.components.reframe360.fork_changed_since_test) {
            Write-Host 'The fork moved beyond the tested commit. Review changes before changing the pin.'
        }
    }
    if ($failure) { throw 'Some components failed. Check the messages above and retry setup.' }
    Write-Host 'Local checks complete. For details run sisucutai doctor --deep.'
} finally {
    Pop-Location
}
