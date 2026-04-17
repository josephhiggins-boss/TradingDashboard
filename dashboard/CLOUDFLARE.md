# Cloudflare + Trading Dashboard

Your **jo3vo.io** zone is on Cloudflare (orange-cloud / proxied). The **dashboard** is separate: it reaches your PC via **Cloudflare Tunnel** (`cloudflared`), not by opening a port on your router.

## What runs where

| Piece | Role |
|--------|------|
| **jo3vo.io** (marketing site) | Hosted where you deploy it; DNS is proxied through Cloudflare. |
| **dashboard.jo3vo.io** (example) | DNS record **created by the tunnel** (or manually) → traffic **in** through the tunnel → **http://127.0.0.1:8050** on your machine. |
| **Trading Dashboard** | Always binds **127.0.0.1:8050** locally; `cloudflared` connects to it. |

## One-time: authenticate `cloudflared`

In PowerShell (browser will open):

```powershell
& "E:\Projects\TradingDashboard\bin\cloudflared.exe" tunnel login
```

- Log into the **same Cloudflare account** that owns **jo3vo.io**.
- When asked for a zone, pick **jo3vo.io** so DNS for `dashboard.jo3vo.io` can be created.

## Create tunnel + DNS + config (CLI)

```powershell
cd E:\Projects\TradingDashboard
.\setup_cloudflare_tunnel.ps1
```

Defaults: tunnel name `jo3vo-dashboard`, hostname `dashboard.jo3vo.io`, service `http://127.0.0.1:8050`, writes config under `%USERPROFILE%\.cloudflared\config-jo3vo-trading-dashboard.yml`.

This script runs `cloudflared tunnel route dns …` so **Cloudflare DNS** gets the right record for your zone. **Proxy status** for that hostname is managed by Cloudflare; tunnels work with your zone already “protected.”

## Every time you want the dashboard on the public URL

1. Start the app: `.\run_dashboard.ps1`
2. Start the tunnel: `.\run_jo3vo_tunnel.ps1`

Leave both running while you use **https://dashboard.jo3vo.io/login** (or whatever hostname you configured).

To start the tunnel **without tying up a terminal**, use:

```powershell
.\start_jo3vo_tunnel_detached.ps1
```

## Error 1033 (“Cloudflare Tunnel error”)

This means **Cloudflare has no active `cloudflared` connector** for your tunnel (DNS can still point at Cloudflare, but nothing is connected from your PC).

1. **Diagnose:** `.\diagnose_cloudflare_tunnel.ps1` — checks cert, config, port **8050**, and active tunnel connections.
2. **Fix:** start the connector:
   - `.\start_jo3vo_tunnel_detached.ps1`, or
   - `.\run_jo3vo_tunnel.ps1` (foreground; Ctrl+C stops it).
3. **Still failing:** run `& .\bin\cloudflared.exe tunnel login` once, then `.\setup_cloudflare_tunnel.ps1` if the config is missing.
4. **After reboot:** the tunnel does **not** auto-start unless you install a Windows service or a scheduled task — run step 2 again (or see “Persist tunnel on Windows” below).

### Persist tunnel on Windows (recommended)

**Install as a Windows service** (starts at boot, runs as `LOCAL SYSTEM`; copies certs/config into `System32\config\systemprofile\.cloudflared\` per [Cloudflare docs](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/configure-tunnels/local-management/as-a-service/windows/)):

```powershell
# Right-click PowerShell → Run as administrator
cd E:\Projects\TradingDashboard
.\install_jo3vo_tunnel_service.ps1
```

Check: **Services** (`services.msc`) → **Cloudflared agent** should be **Running** and **Automatic**. Or: `Get-Service Cloudflared`.

**Remove the service** (e.g. to go back to a manual tunnel window):

```powershell
.\uninstall_jo3vo_tunnel_service.ps1
```

**Without a service:** run `.\start_jo3vo_tunnel_detached.ps1` at logon or from Task Scheduler (uses your user profile config only).

The **dashboard app** (`run_dashboard.ps1` on port **8050**) is separate: the tunnel service does not start Python.

### Keep the dashboard process running (Windows)

Use a **Scheduled Task at logon** + a small **restart loop** so a crash does not leave you with HTTP 502 until you notice.

1. **Install autostart (one-time, same user as your login):**

   ```powershell
   cd E:\Projects\TradingDashboard
   .\install_dashboard_autostart.ps1
   ```

2. **Test without rebooting:**

   ```powershell
   Start-ScheduledTask -TaskName TradingDashboardJo3vo
   ```

   Logs: `TradingDashboard\logs\dashboard-daemon.log` (restart lines).

3. **Remove autostart:**

   ```powershell
   .\uninstall_dashboard_autostart.ps1
   ```

The task runs `run_dashboard_daemon.ps1`, which **restarts `python server.py` every time it exits** (5 second delay). Do not run `run_dashboard.ps1` manually at the same time — only one process can bind to port **8050**.

**Headless / multi-user / run before logon:** Task Scheduler can be adjusted in `taskschd.msc` (triggers and “Run whether user is logged on or not”) — paths, `.env`, and data dirs must still be valid for that account.

## TradingDashboard `.env` over HTTPS

When you use the **public HTTPS** URL (not only `http://127.0.0.1:8050`):

```env
DASHBOARD_SESSION_HTTPS_ONLY=true
```

Restart the dashboard after changing this.

## SSL/TLS mode (zone)

For **tunnel hostnames**, Cloudflare terminates TLS at the edge; the tunnel to your PC is separate. Common zone setting **Full (strict)** is fine for your main site. If you ever **proxy** an origin that is **only** `localhost`, use tunnel docs instead of changing SSL mode to “Flexible.”

## If you use Cloudflare WAF / Bot Fight

If the dashboard URL gets **blocked or challenged**, create a **WAF custom rule** (or lower sensitivity) for hostname **dashboard.jo3vo.io** so your own session isn’t blocked. You can still keep strict rules on **jo3vo.io** apex.

## Cloudflare Access (Zero Trust) in front of the dashboard

Optional. If you enable **Access** on `dashboard.jo3vo.io`, visitors may need to pass **Cloudflare Access** first, then your **dashboard `/login`**. That’s two layers of auth—only add Access if you want that.

## Remotely managed tunnel (dashboard only)

In **Zero Trust → Networks → Tunnels**, you can create a **managed** tunnel and use the **token** install command instead of local `config.yml`:

```powershell
cloudflared tunnel run --token <TOKEN>
```

Set the tunnel’s **public hostname** to `http://127.0.0.1:8050` in the dashboard. Same `.env` advice as above for HTTPS.

## Main site link (jo3vo.io)

Set **`VITE_TRADING_DASHBOARD_URL`** (or the default in `src/lib/dashboard.ts`) to your real HTTPS dashboard URL, e.g. `https://dashboard.jo3vo.io/login`.
