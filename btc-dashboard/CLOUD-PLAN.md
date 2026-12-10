# Plan: run the recorder 24/7 on a cloud server

**Status: plan only. Nothing has been set up.** Written December 10, 2026.

A laptop sleeps, travels, restarts for updates and loses Wi-Fi. A small cloud server does none of that.
The recorder, paper trading and the learning model run there around the clock. Your Mac stays the place
where you look at the dashboard and run the research lab.

## What it costs

| Item | Cost |
|---|---|
| **DigitalOcean Basic Droplet**, 1 GB RAM, 1 CPU, 25 GB SSD, New York region | **$6.00 / month** ($72 / year) |
| Optional: DigitalOcean weekly backups (20% of the server price) | +$1.20 / month |
| Data transfer | $0 (each server includes far more than the recorder uses; downloads into the server are free) |
| Uptime alert e-mails (healthchecks.io, free plan) | $0 |
| **Total** | **$6.00 / month**, or $7.20 with backups |

- **Billing.** It's billed by the hour, up to the monthly price. Deleting the server stops the charges.
- **Prices.** They come from DigitalOcean's published tiers ($4 / $6 / $12 …). Confirm on the "Create Droplet"
  page before paying.
- **Why not the $4 server.** It has only 512 MB of memory, which is tight for the recorder plus the daily
  learning-model retrain.
- **Cheaper alternative.** Hetzner's US location (Ashburn, Virginia) is listed at about **$4.60 / month** for
  a 2 CPU / 4 GB server. It includes less data transfer in the US (1 TB), which is still far more than this
  needs. Prices changed in April 2026, so check hetzner.com first. The steps below work the same on
  Hetzner; only the website differs.
- **Why a US region.** Kalshi is a US exchange, and US servers are closest to its API. The recorder works
  from anywhere it can reach the API.

## How the pieces fit

```
  Cloud server (always on)                         Your Mac
  ─────────────────────────                        ─────────────────────────────────────
  recorder.py  → recorder.db  ← server.py   ◄── SSH tunnel ──  browser: http://localhost:8001
   (BTC + 8 markets, paper trading,                (live dashboard, My calls, Research Lab)
    learning model, watchdog restarts)
  hourly snapshot  backup/recorder.db  ──── rsync, hourly ───► ~/btc-dashboard-cloud/recorder.db
                                                   (research lab, weekly report, offline viewing)
```

- **Live dashboard: through an SSH tunnel.** Your browser talks to the dashboard running on the server,
  over an encrypted SSH connection. "My calls" are saved straight into the server's database. The
  dashboard is never open to the internet: it only listens on the server itself (`127.0.0.1`).
- **Copy for research: synced back every hour.** The server makes a safe snapshot of the database every
  hour, and your Mac downloads only the changed parts (`rsync`). The research lab, `report.py` and
  `diagnose.py` run on that copy with `--db`.
- **One recorder only.** Turn the Mac's recorder off once the server is running. Two recorders would
  write to two different databases.

## Step by step (about 45 minutes the first time)

Commands marked **Mac** go in Terminal on your Mac. Commands marked **Server** go in the window that is
logged in to the server, which shows `root@btc-recorder` or `btc@btc-recorder`. Run them one at a time.

### 1. Make an SSH key on your Mac (your password-free login to the server)
**Mac:**
```
ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519 -C "btc-recorder" -f ~/.ssh/id_ed25519 -N ""
```
```
cat ~/.ssh/id_ed25519.pub
```
Copy the whole line it prints (it starts with `ssh-ed25519`). It is the public half, safe to paste into
DigitalOcean. Never share `~/.ssh/id_ed25519` (without `.pub`).

### 2. Create the server
1. Sign up at digitalocean.com and add a payment method.
2. Click **Create → Droplets** and choose:
   - **Region:** New York.
   - **Image:** Ubuntu 24.04 (LTS) x64.
   - **Size:** Basic → Regular → **$6/mo** (1 GB / 1 CPU).
   - **Authentication:** SSH Key → New SSH Key → paste the line from step 1.
   - **Hostname:** `btc-recorder`.
   - **Backups:** optional (+$1.20/month).
3. Click **Create Droplet**. After about a minute it shows an **IP address** like `164.90.1.23`. In
   every command below, replace `IP` with it.

### 3. First login and basic setup
**Mac:**
```
ssh root@IP
```
Type `yes` when it asks about the fingerprint (first time only). You are now on the server.

**Server:**
```
apt update && apt -y upgrade
```
```
apt -y install python3 sqlite3 rsync
```
```
adduser --disabled-password --gecos "" btc && rsync -a --chown=btc:btc ~/.ssh /home/btc/
```
```
ufw allow OpenSSH && ufw --force enable
```
The firewall now lets in only SSH logins. Ubuntu installs security updates automatically.
```
exit
```

### 4. Stop the Mac's recorder and copy everything to the server
**Mac:**
```
bash ~/btc-dashboard/uninstall-mac.sh
```
```
rsync -av --exclude recorder.lock --exclude '__pycache__' ~/btc-dashboard/ btc@IP:btc-dashboard/
```
This copies the code and your data: `recorder.db` with all samples, paper trades, calls and the
model, plus `history.db` if you have it. Paper trading continues from the same trades. Nothing resets,
and the locked rules don't change.

### 5. Run the recorder and dashboard as always-on services
**Mac:**
```
ssh root@IP
```
**Server** (paste the whole block at once):
```
cat > /etc/systemd/system/btc-recorder.service <<'EOF'
[Unit]
Description=BTC dashboard recorder
After=network-online.target
Wants=network-online.target
[Service]
User=btc
WorkingDirectory=/home/btc/btc-dashboard
ExecStart=/usr/bin/python3 recorder.py
Restart=always
RestartSec=30
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/btc-dashboard.service <<'EOF'
[Unit]
Description=BTC dashboard web page (localhost only)
After=network-online.target
[Service]
User=btc
WorkingDirectory=/home/btc/btc-dashboard
ExecStart=/usr/bin/python3 server.py
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
EOF
```
```
systemctl daemon-reload && systemctl enable --now btc-recorder btc-dashboard
```
```
systemctl status btc-recorder --no-pager
```
It should say **active (running)**. Then:
```
tail -n 5 /home/btc/btc-dashboard/recorder.log
```
New "BTC …" lines appear every minute.
- **Crash:** `Restart=always` starts the recorder again within 30 seconds.
- **Server restart:** `enable` starts it again after a reboot.
- **Stuck:** the recorder's built-in watchdog exits if its loop gets stuck, and systemd restarts it.
- **Sleep:** a server never sleeps.

### 6. Hourly snapshot for your Mac
**Server** (as root, still logged in):
```
mkdir -p /home/btc/btc-dashboard/backup && chown btc:btc /home/btc/btc-dashboard/backup
```
```
echo '7 * * * * btc cd /home/btc/btc-dashboard && sqlite3 recorder.db ".backup backup/recorder.db.tmp" && mv backup/recorder.db.tmp backup/recorder.db' > /etc/cron.d/btc-snapshot
```
SQLite's `.backup` makes a consistent copy while the recorder keeps writing.

### 7. An e-mail if the server stops recording (free)
1. Sign up at healthchecks.io (free plan) and create a check named `btc-recorder`.
   - **Period:** 5 minutes. **Grace:** 10 minutes.
   - Copy its ping URL (`https://hc-ping.com/…`).
2. **Server:** paste this, with your URL in place of `PING_URL`:
```
echo '*/5 * * * * btc cd /home/btc/btc-dashboard && python3 -c "import sqlite3,time,sys; t=sqlite3.connect(\"recorder.db\").execute(\"SELECT MAX(ts) FROM samples\").fetchone()[0]; sys.exit(0 if t and time.time()-t<120 else 1)" && curl -fsS -m 10 PING_URL >/dev/null' > /etc/cron.d/btc-alive
```
It pings only while fresh data is arriving. If pings stop for 15 minutes, healthchecks.io e-mails you.
```
exit
```

### 8. Watch the live dashboard from your Mac
**Mac:**
```
ssh -N -L 8001:localhost:8000 btc@IP
```
Leave that window open; it shows nothing while it works. Then open **http://localhost:8001** in your
browser. That's the server's dashboard: live data, My calls (saved on the server), the Research Lab
and paper trading. Close the window or press Ctrl+C to disconnect; the server keeps recording.

Optional shortcut. Run this once:
```
echo "alias btc='ssh -N -L 8001:localhost:8000 btc@IP'" >> ~/.zshrc
```
From then on, typing `btc` in a new Terminal window connects.

### 9. Copy the data to your Mac every hour (for the research lab)
**Mac:**
```
mkdir -p ~/btc-dashboard-cloud && rsync -a --exclude '*.db*' --exclude '*.log*' ~/btc-dashboard/ ~/btc-dashboard-cloud/
```
```
rsync -az btc@IP:btc-dashboard/backup/recorder.db ~/btc-dashboard-cloud/recorder.db
```
Then you can run, for example, `cd ~/btc-dashboard-cloud && python3 research/report.py` or
`python3 research/lab.py calibrate`. To repeat the sync every hour automatically, add it to your Mac's
crontab. Run `crontab -e`, then add:
```
15 * * * * rsync -az btc@IP:btc-dashboard/backup/recorder.db ~/btc-dashboard-cloud/recorder.db
```
`~/btc-dashboard-cloud` is a **read copy**: the next sync overwrites anything you change there. Make your
calls through the live dashboard (step 8).

## Updating the code later
After downloading a new version to `~/btc-dashboard` on your Mac, as usual:

**Mac:**
```
rsync -av --exclude '*.db*' --exclude '*.log*' --exclude recorder.lock --exclude backup ~/btc-dashboard/ btc@IP:btc-dashboard/
```
```
ssh root@IP systemctl restart btc-recorder btc-dashboard
```
The `--exclude` flags make sure the server's database is never overwritten.

## Things to know
- **Bitstamp** blocks some cloud servers. The recorder then uses the median of Coinbase and Kraken, as
  it already does when one exchange fails.
- **Notifications.** Mac notifications (paper-trading alerts, the Mac watchdog) don't exist on the
  server. Use the healthchecks.io e-mail (step 7) and the dashboard's red ⚠ badges instead.
- **Disk space.** The recorder adds about 12 MB a day (about 4.5 GB a year), well within 25 GB. Check
  with `ssh btc@IP df -h /`.
- **Going back to the Mac.**
  1. Stop the server's recorder: `ssh root@IP systemctl disable --now btc-recorder`.
  2. Copy the database back: `rsync -av btc@IP:btc-dashboard/backup/recorder.db ~/btc-dashboard/recorder.db`
     (right after a snapshot).
  3. Run `bash ~/btc-dashboard/install-mac.sh`.
- **Cancel.** In DigitalOcean, open the droplet → **Destroy**. Billing stops. Copy the database to your Mac
  first (step 9).
