[CmdletBinding()]
param(
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$TokenFile = (Join-Path $env:LOCALAPPDATA "PAJES\ollama-proxy.token.dat")
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Security

function Read-ProtectedToken {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Proxy token file not found: $Path. Run install-proxy-task.ps1 once to create it."
    }

    $protected = [IO.File]::ReadAllBytes($Path)
    $plainBytes = [Security.Cryptography.ProtectedData]::Unprotect(
        $protected,
        $null,
        [Security.Cryptography.DataProtectionScope]::CurrentUser
    )
    $token = [Text.Encoding]::UTF8.GetString($plainBytes)
    [Array]::Clear($plainBytes, 0, $plainBytes.Length)

    if ($token.Length -lt 32 -or $token -ne $token.Trim()) {
        throw "The protected proxy token is missing or invalid."
    }
    return $token
}

$token = Read-ProtectedToken -Path $TokenFile
$env:PAJES_OLLAMA_PROXY_TOKEN = $token

Set-Location -LiteralPath $ProjectRoot
$python = Get-Command py -ErrorAction SilentlyContinue
if (-not $python) {
    $python = Get-Command python -ErrorAction SilentlyContinue
}
if (-not $python) {
    throw "Neither 'py' nor 'python' is available."
}

while ($true) {
    if ($python.Name -eq "py") {
        & py -m ollama_proxy.proxy
    } else {
        & python -m ollama_proxy.proxy
    }
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 2) {
        throw "Proxy failed closed due to invalid configuration."
    }
    Write-Warning "PAJES Ollama proxy stopped unexpectedly (exit $exitCode); restarting in 5 seconds."
    Start-Sleep -Seconds 5
}
