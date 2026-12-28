# Run from the checkout after updating. Upgrade the configured private catalogue only.
param([string] $Config)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$options = @('--json')
if ($Config) { $options += @('--config', $Config) }
& $python -m sisucutai.cli @options upgrade
exit $LASTEXITCODE
