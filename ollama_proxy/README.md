# Standalone local Ollama authentication proxy

This proxy is separate from the PAJES application. It listens only on
`127.0.0.1:11436` and forwards only `GET /api/tags` and `POST /api/chat` to
Ollama on `127.0.0.1:11434`.

It requires `PAJES_OLLAMA_PROXY_TOKEN` and fails closed if that environment
variable is missing or empty. The `.env.proxy.example` file contains a
placeholder only.

## Windows PowerShell startup

From the PAJES project root:

```powershell
$env:PAJES_OLLAMA_PROXY_TOKEN = "replace-with-a-long-random-local-token"
py -m ollama_proxy.proxy
```

For unattended startup without a permanently open terminal, run once from an
elevated/non-elevated PowerShell session as the Windows user that will run the
proxy:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\ollama_proxy\install-proxy-task.ps1 -ProjectRoot "$PWD"
```

The installer prompts for a token of at least 32 characters and stores a
current-user DPAPI-protected copy under
`%LOCALAPPDATA%\PAJES\ollama-proxy.token.dat`. The protected file is not Git
configuration and contains no plaintext token.

The scheduled task `PAJES Ollama Auth Proxy` starts at logon and runs
`start-proxy.ps1` hidden. `start-proxy.ps1` restarts the Python proxy after an
unexpected exit. Task Scheduler should be used rather than a permanently open
terminal.

To rotate the token, delete the protected token file and rerun the installer,
then update the corresponding Ollama provider secret and restart the tunnel if
its Access policy or service credentials depend on the proxy credential.

Stop Ollama? Start Ollama separately as usual, for example:

```powershell
ollama serve
```

The proxy will remain available at `http://127.0.0.1:11436`. Do not configure
it to listen on another interface or publish port 11436 publicly.

Example authorized request:

```powershell
$headers = @{ Authorization = "Bearer $env:PAJES_OLLAMA_PROXY_TOKEN" }
Invoke-RestMethod -Uri "http://127.0.0.1:11436/api/tags" -Headers $headers
```

## Tests

From the project root:

```powershell
py -m unittest ollama_proxy.test_proxy
```

No third-party Python packages are required.

## Cloudflare Tunnel (manual dashboard configuration)

The tunnel public hostname must be `ollama.excimaa.ca` and its service
destination must be `http://127.0.0.1:11436`, never `127.0.0.1:11434`.
Configure HTTPS on the public hostname and a Cloudflare Access policy appropriate
for the PAJES Render backend. If Cloudflare Access service authentication is
used, configure the tunnel separately and store service credentials only in
Render environment variables.

The tunnel token previously exposed must be considered compromised. Rotate it
in Cloudflare before restarting the tunnel. Do not add the tunnel token to Git,
the PAJES frontend, or application logs. Do not modify existing website/email
DNS records. Do not claim Access is configured until Cloudflare policies and a
live Render-to-hostname test have been verified.
