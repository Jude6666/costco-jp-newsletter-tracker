# Ubuntu Deployment Guide

## 1. Server prep

```bash
sudo apt update && sudo apt install -y python3.12-venv git caddy
sudo useradd -m -s /bin/bash costco
sudo mkdir -p /opt/costco-tracker /var/log/caddy
sudo chown costco:costco /opt/costco-tracker
```

## 2. Deploy the code

```bash
sudo -u costco bash
cd /opt/costco-tracker
git clone <your-repo> .         # or scp the files over
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 3. Configure secrets

Copy `.env` to the server and edit:

```bash
nano /opt/costco-tracker/.env
```

Make sure:
- `ADMIN_PASSWORD` is a strong random string (not `1234`)
- `ADMIN_SECRET` is set (32+ random hex chars — already generated for you)
- `GOOGLE_APPLICATION_CREDENTIALS` points to the Google service account JSON on the server
- `GMAIL_CREDENTIALS_FILE` points to the Gmail OAuth JSON

Copy the credential JSON files to `/opt/costco-tracker/`.

## 4. Initialize Gmail auth (one-time)

Gmail OAuth requires a browser on first run. Either:
- Run `python setup_gmail.py` locally, then copy `gmail_token.pickle` to the server
- Or run it on the server with X-forwarding

## 5. systemd service

```bash
sudo cp /opt/costco-tracker/deploy/costco-tracker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now costco-tracker
sudo systemctl status costco-tracker
```

## 6. HTTPS via Caddy

```bash
sudo cp /opt/costco-tracker/deploy/Caddyfile /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile   # replace yourdomain.com
sudo systemctl reload caddy
```

Caddy automatically obtains a Let's Encrypt cert. Make sure ports 80 and 443 are open in your firewall and your domain's A record points to the server IP.

## 7. Verify

- `https://yourdomain.com/` → public search page
- `https://yourdomain.com/admin` → redirects to login; enter your admin password
- Nightly fetch fires at `NIGHTLY_FETCH_HOUR` (local server time — set timezone with `timedatectl set-timezone Asia/Tokyo` if needed)

## Updates

```bash
cd /opt/costco-tracker
sudo -u costco git pull
sudo -u costco .venv/bin/pip install -r requirements.txt
sudo systemctl restart costco-tracker
```

## Logs

```bash
sudo journalctl -u costco-tracker -f    # app logs
sudo tail -f /var/log/caddy/costco-tracker.log    # HTTP access logs
```
