# Running 24/5 on this PC and reaching the panel from anywhere

The bot and its control panel run on this Windows PC. The panel listens only on
`127.0.0.1:5000`. A **Cloudflare Tunnel** gives it an HTTPS address on the internet without
opening any port on your router.

## 1. One-time PC setup

1. **MT5 terminal**
   - Log into the **demo** account and tick *Save password*.
   - Tools → Options → Expert Advisors → enable **Allow algorithmic trading**.
   - Turn on the **Algo Trading** button in the toolbar.
2. **Never sleep.** Run in PowerShell:
   ```powershell
   powercfg /change standby-timeout-ac 0
   powercfg /change hibernate-timeout-ac 0
   ```
   Also turn off automatic restarts for Windows Update during market hours
   (Settings → Windows Update → Advanced options → Active hours).
3. **Auto-login.** Optional, but needed for unattended restarts after a power cut. The bot runs
   in your user session because MT5 needs a desktop session.
4. **Panel password**
   ```powershell
   copy config\panel.env.example config\panel.env
   notepad config\panel.env      # set PANEL_PASSWORD and PANEL_SECRET
   ```
5. **Start the bot automatically at logon**
   ```powershell
   powershell -ExecutionPolicy Bypass -File deploy\register_task.ps1
   Start-ScheduledTask -TaskName "MT5 Trading Bot"
   ```
   To run it by hand instead: `powershell -ExecutionPolicy Bypass -File deploy\run_bot.ps1`.
   Check it locally at <http://127.0.0.1:5000>.

## 2. Put the panel online (Cloudflare Tunnel)

Install `cloudflared` once:
```powershell
winget install --id Cloudflare.cloudflared
```

### Option A: Quick tunnel (no account, random URL)
```powershell
cloudflared tunnel --url http://127.0.0.1:5000
```
It prints an address like `https://something-random.trycloudflare.com`. That address
**changes every time** you restart the command, and the command must stay running.

### Option B: Named tunnel (free Cloudflare account, fixed URL on your own domain)
```powershell
cloudflared tunnel login
cloudflared tunnel create trading-panel
cloudflared tunnel route dns trading-panel panel.yourdomain.com
cloudflared tunnel run --url http://127.0.0.1:5000 trading-panel
cloudflared service install      # optional: run the tunnel as a Windows service
```

**Recommended extra lock:** in the Cloudflare dashboard (Zero Trust → Access → Applications),
add an Access policy so only your email can reach `panel.yourdomain.com`. You then need two
things to get in: Cloudflare's email check *and* the panel password.

## 3. Security notes

- The panel can close every position. Use a long, unique `PANEL_PASSWORD`.
- After 5 wrong passwords from one IP, logins from that IP are refused for 15 minutes.
- Never port-forward 5000 on your router. Use only the tunnel.
- `config/panel.env` and `config/credentials.yaml` are gitignored. Keep it that way.
- The bot refuses to trade if MT5 is logged into a **real** account unless you set
  `ALLOW_REAL_ACCOUNT=1`. Leave it unset while testing on demo.

## 4. What runs when

| Time (UTC) | What happens |
|---|---|
| Mon 00:05 → Fri 20:00 | New entries allowed (Lazy only 10:00–17:00 in London / overlap sessions) |
| Fri 20:00 | No new entries |
| Fri 20:45 | ACTIVE agent closes its positions; LAZY keeps its broker SL/TP |
| Weekend | Data polling slows to once a minute; nothing trades |
| 00:00 daily | Daily P&L, daily-loss lockout and the Lazy 1-trade/day counter reset |
