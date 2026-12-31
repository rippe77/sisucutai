# Synchronize the tested dependencies before the backed-up catalogue migration.
param([string]$Config, [switch]$Offline, [switch]$Core, [string]$ReframeArchive)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'setup.ps1') @PSBoundParameters
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$options = @('--json')
if ($Config) { $options += @('--config', $Config) }
& $python -m sisucutai.cli @options upgrade
exit $LASTEXITCODE
