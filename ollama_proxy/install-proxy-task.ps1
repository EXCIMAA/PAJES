[CmdletBinding()]
param(
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$TokenFile = (Join-Path $env:LOCALAPPDATA "PAJES\ollama-proxy.token.dat")
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Security

$tokenDirectory = Split-Path -Parent $TokenFile
New-Item -ItemType Directory -Path $tokenDirectory -Force | Out-Null

if (-not (Test-Path -LiteralPath $TokenFile)) {
    $secureToken = Read-Host "Enter a new random PAJES Ollama proxy token (at least 32 characters)" -AsSecureString
    $credential = [Management.Automation.PSCredential]::new("token", $secureToken)
    $token = $credential.GetNetworkCredential().Password
} else {
    $protected = [IO.File]::ReadAllBytes($TokenFile)
    $plainBytes = [Security.Cryptography.ProtectedData]::Unprotect(
        $protected,
        $null,
        [Security.Cryptography.DataProtectionScope]::CurrentUser
    )
    $token = [Text.Encoding]::UTF8.GetString($plainBytes)
    [Array]::Clear($plainBytes, 0, $plainBytes.Length)
}

if ($token.Length -lt 32 -or $token -ne $token.Trim()) {
    throw "Proxy token must be at least 32 characters and have no leading/trailing whitespace."
}

$plainBytes = [Text.Encoding]::UTF8.GetBytes($token)
$protected = [Security.Cryptography.ProtectedData]::Protect(
    $plainBytes,
    $null,
    [Security.Cryptography.DataProtectionScope]::CurrentUser
)
[IO.File]::WriteAllBytes($TokenFile, $protected)
[Array]::Clear($plainBytes, 0, $plainBytes.Length)
[Array]::Clear($protected, 0, $protected.Length)

$taskName = "PAJES Ollama Auth Proxy"
$wrapper = Join-Path $PSScriptRoot "start-proxy.ps1"
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$wrapper`" -ProjectRoot `"$ProjectRoot`" -TokenFile `"$TokenFile`"" `
    -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Force | Out-Null

Start-ScheduledTask -TaskName $taskName
Write-Host "Configured and started scheduled task '$taskName'."
