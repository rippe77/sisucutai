param(
    [switch]$Pull,
    [switch]$Stop,
    [ValidateSet('qwen3-vl:2b','qwen3-vl:2b-instruct')]
    [string]$Model = 'qwen3-vl:2b',
    [string]$Executable = (Join-Path $PSScriptRoot '..\.vs-data\tools\ollama-0.40.26\ollama.exe')
)
$ErrorActionPreference = 'Stop'
$exe = (Resolve-Path -LiteralPath $Executable).Path
$store = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\.vs-data\ollama'))
$url = 'http://127.0.0.1:11434'
$pidFile = Join-Path $store 'server.pid'
if (-not (Test-Path -LiteralPath $store)) {
    New-Item -ItemType Directory -Path $store | Out-Null
}
$server = $null
if (Test-Path -LiteralPath $pidFile) {
    $prior = Get-Process -Id ([int](Get-Content -LiteralPath $pidFile -Raw)) -ErrorAction SilentlyContinue
    if ($prior -and $prior.Path -eq $exe) { $server = $prior }
}
if ($Stop) {
    if ($server) {
        $loaded = (Invoke-RestMethod -Uri "$url/api/ps" -TimeoutSec 5).models
        foreach ($entry in $loaded) {
            $unload = @{model=$entry.name; keep_alive=0; stream=$false} | ConvertTo-Json
            Invoke-RestMethod -Method Post -Uri "$url/api/generate" -ContentType 'application/json' -Body $unload -TimeoutSec 30 | Out-Null
        }
        Stop-Process -InputObject $server
        $server.WaitForExit()
        Write-Output 'Stopped the project Ollama process.'
    }
    return
}
if (-not $server) {
    $listener = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    if ($listener.Port -contains 11434) { throw 'Another process already listens on port 11434.' }
    $options = @{
        USERPROFILE = $store
        HOME = $store
        OLLAMA_MODELS = (Join-Path $store 'models')
        OLLAMA_HOST = '127.0.0.1:11434'
        OLLAMA_NO_CLOUD = '1'
        OLLAMA_CONTEXT_LENGTH = '4096'
        OLLAMA_MAX_LOADED_MODELS = '1'
        OLLAMA_NUM_PARALLEL = '1'
    }
    $saved = @{}
    try {
        foreach ($key in $options.Keys) {
            $saved[$key] = [Environment]::GetEnvironmentVariable($key)
            [Environment]::SetEnvironmentVariable($key, $options[$key])
        }
        $server = Start-Process -FilePath $exe -ArgumentList 'serve' -WindowStyle Hidden -PassThru -WorkingDirectory $store -RedirectStandardError (Join-Path $store 'server.log') -RedirectStandardOutput (Join-Path $store 'stdout.log')
        $server.Id | Set-Content -LiteralPath $pidFile -Encoding ascii
    } finally {
        foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    }
}
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    if ($server.HasExited) { throw 'The local process exited. Check .vs-data\ollama\server.log.' }
    try {
        $status = Invoke-RestMethod -Uri "$url/api/version" -TimeoutSec 2
        break
    } catch { Start-Sleep -Milliseconds 500 }
}
if (-not $status.version) { throw 'Local model runtime did not respond.' }
Write-Output "Running Ollama $($status.version) on loopback with cloud features disabled."
if ($Pull) {
    $body = @{model=$Model; stream=$false} | ConvertTo-Json
    $result = Invoke-RestMethod -Method Post -Uri "$url/api/pull" -ContentType 'application/json' -Body $body -TimeoutSec 1200
    if ($result.status -ne 'success') { throw 'The model download did not complete.' }
}
(Invoke-RestMethod -Uri "$url/api/tags").models | Select-Object name,size,digest | Format-List
