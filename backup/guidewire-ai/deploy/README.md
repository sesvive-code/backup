# Sesvive HTTPS deployment on EC2 Windows

| HTTPS hostname | Loopback upstream |
| --- | --- |
| ai.sesvive.com | 127.0.0.1:8000 |
| dest.sesvive.com | 127.0.0.1:8002 |

Guidewire AI serves a Vite-built React frontend through FastAPI and Uvicorn. Rate Book Destination serves its own static UI and FastAPI API. Both use same-origin browser requests. Chat uses streamed HTTP responses. The Nginx upstream configuration preserves the requested hostname, sets forwarded headers itself, and disables response buffering. Each app keeps its exact-host allowlist and its existing database settings.

## 1. DNS and AWS ingress

At GoDaddy, verify that both `ai` and `dest` A records point to `13.126.97.1`. Check for stale AAAA records and confirm the public address is stable across instance stops and starts.

In the EC2 console, select the instance with private IP `172.31.3.220` and inspect **all** attached security groups. Their allow rules are combined. Add the following inbound rules to the group designated for web traffic. [AWS EC2 security group instructions](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/changing-security-group.html)

| Type | Protocol and port | IPv4 source |
| --- | --- | --- |
| HTTP | TCP 80 | `0.0.0.0/0` for ACME HTTP validation and redirects |
| HTTPS | TCP 443 | Approved client CIDRs, or `0.0.0.0/0` for public access |

Keep existing management access. After both HTTPS endpoints work, remove ingress for 8000 and 8002 across the attached groups, including any wider range that exposes those ports. If a wider rule also permits required services, replace it with explicit rules for those services first. If outbound rules are restricted, permit DNS resolution and HTTPS to the ACME and download endpoints. HTTPS and host validation do not control who can use application functions. Scope HTTPS ingress to authorized client networks if the applications are private.

## 2. Install Nginx and the ACME client

In elevated Windows PowerShell from `sesvive-ai\guidewire-ai`, run:

```powershell
& .\deploy\deploy-ec2.ps1 -Phase Install
```

The script installs the pinned Nginx for Windows and win-acme releases under `%ProgramFiles%\SesviveProxy`. It registers the `Sesvive Nginx` startup task under SYSTEM and installs program-scoped Windows Firewall rules for TCP 80 and 443. The certificate directory grants access to SYSTEM and Administrators. Nginx runs in the foreground under Task Scheduler. [Nginx for Windows](https://nginx.org/en/docs/windows.html)

From a separate network, confirm both URLs below return `sesvive-acme-ready`. During certificate bootstrap, ordinary HTTP paths return HTTP 503.

```powershell
curl.exe -fsS http://ai.sesvive.com/.well-known/acme-challenge/sesvive-probe
curl.exe -fsS http://dest.sesvive.com/.well-known/acme-challenge/sesvive-probe
```

## 3. Start the domain-configured applications and issue the certificate

Keep the existing app account, working directory, and application environment. Stop each existing Uvicorn process with Ctrl+C in its terminal. Start these commands in separate PowerShell terminals from `guidewire-ai`.

```powershell
npm.cmd --prefix frontend run build
& .\start-ec2.ps1 -ReverseProxy
```

```powershell
& .\start-ec2.ps1 -Destination -ReverseProxy
```

Use fresh terminals or set `GUIDEWIRE_DESTINATION_BROWSER_URL=https://dest.sesvive.com/` and `GUIDEWIRE_SYNC_BROWSER_URL=https://ai.sesvive.com/ratebook-sync/` if a terminal already has the former port-based values. Proxy mode allows both domain names and sets the reciprocal browser links to HTTPS. It disables forwarded-header trust until the old direct routes are removed.

Run the certificate step in elevated PowerShell. The optional email is for the ACME account. The command accepts the Let's Encrypt terms and requests one certificate valid for both subdomains. The HTTP challenge continues to use port 80 after the redirect is enabled.

```powershell
$certificateEmail = Read-Host 'ACME contact email'
& .\deploy\deploy-ec2.ps1 -Phase IssueCertificate -CertificateEmail $certificateEmail
```

After issuance, win-acme registers a daily renewal task and calls the Nginx configuration test and reload hook whenever PEM files are refreshed. Check its task status and renewal records with the following commands. [win-acme automatic renewal](https://www.win-acme.com/manual/automatic-renewal) · [PEM files](https://www.win-acme.com/reference/plugins/store/pemfiles)

```powershell
Get-ScheduledTask | Where-Object TaskName -Match 'acme|Sesvive Nginx' | Get-ScheduledTaskInfo
& "$env:ProgramFiles\SesviveProxy\win-acme\wacs.exe" --baseuri https://acme-v02.api.letsencrypt.org/ --list
```

## 4. Verify and close the backend ports

Check both routes from EC2 and then from a separate network. Run the two commands with `--resolve` on EC2, and the remaining checks from the client network.

```powershell
curl.exe -fsS -o NUL --resolve ai.sesvive.com:443:127.0.0.1 https://ai.sesvive.com/
curl.exe -fsS -o NUL --resolve dest.sesvive.com:443:127.0.0.1 https://dest.sesvive.com/
curl.exe -I http://ai.sesvive.com/
curl.exe -I http://dest.sesvive.com/
curl.exe -fsS https://ai.sesvive.com/api/health
curl.exe -fsS https://dest.sesvive.com/api/ratebooks
```

Expect HTTP 308 from the HTTP URLs and a successful certificate-verified response from each HTTPS URL. Verify a chat stream and the cross-app links. Once both work externally, run the backend isolation phase from elevated PowerShell and remove the AWS ingress rules for 8000 and 8002.

```powershell
& .\deploy\deploy-ec2.ps1 -Phase Privatize
```

This phase checks both HTTPS routes locally, deletes only the known private-IP TCP forwards to the two loopback services, and adds Windows Firewall blocks scoped to the private IP for those ports. Then restart both apps with trusted loopback proxy headers enabled.

```powershell
& .\start-ec2.ps1 -ReverseProxy -TrustProxyHeaders
# In the destination terminal
& .\start-ec2.ps1 -Destination -ReverseProxy -TrustProxyHeaders
```

Verify that direct TCP connections from the client fail on 8000 and 8002 and that both HTTPS URLs still work. After a Windows restart, Task Scheduler starts Nginx automatically. Start the upstream applications under their existing account or service on boot so their source paths, database environment, and local Ollama access are preserved.

After the initial deployment, run `.\start-all.bat` from `guidewire-ai` to start Nginx and both backends together. The batch file opens one PowerShell window per backend and checks both HTTPS routes. Use an elevated terminal if the Nginx startup task needs to be started manually.

Run `.\stop-all.bat` from an elevated terminal to stop Nginx and both backends. The Nginx startup task stays registered for the next boot.

## Troubleshooting

- If HTTP challenge requests time out, check the A records, security groups, Windows Firewall, and the Nginx startup task. If they return 404, check the `acme\.well-known\acme-challenge` folder and that the request uses one of the configured names.
- A 502 from Nginx means an upstream was unavailable. Check the loopback Uvicorn listener and its logs. An upstream 400 with `Invalid host header` means the app needs to be restarted with the deployment allowlist or the original host needs to be preserved.
- For certificate errors, check system time, the ACME client's logs under `%ProgramData%\simple-acme` or `%ProgramData%\win-acme`, and the certificate names and expiry. Validate and reload with `& "$env:ProgramFiles\SesviveProxy\reload-nginx.ps1"` from elevated PowerShell. Nginx logs are under `%ProgramFiles%\SesviveProxy\nginx\logs`.
