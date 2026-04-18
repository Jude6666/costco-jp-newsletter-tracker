# コストコ価格トラッカー / Costco JP Newsletter Tracker

Price tracker for Costco Japan email newsletters. Fetches Gmail, extracts products, stores price history, and serves a searchable web UI.

## Features

- **Gmail auto-fetch** — nightly scheduled pull of 倉庫店 / オンライン newsletters
- **HTML parser** for online emails (no API calls)
- **Google Cloud Vision OCR** for warehouse images (Japanese text)
- **Price history** per item across time
- **Admin page** to edit auto-extracted names and batch-import emails
- **Cookie session auth** with rate-limited login

## Tech

FastAPI · SQLAlchemy · SQLite · Jinja2 · APScheduler · Google Cloud Vision API · Gmail API

## Quick start (local)

```bash
git clone https://github.com/<you>/costco-jp-newsletter-tracker.git
cd costco-jp-newsletter-tracker
python -m venv .venv
source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env: set ADMIN_PASSWORD, ADMIN_SECRET, GOOGLE_APPLICATION_CREDENTIALS, GMAIL_CREDENTIALS_FILE

python setup_gmail.py         # one-time Gmail OAuth
python run.py                 # starts web + nightly scheduler
```

Open <http://localhost:8000/> (public search) or <http://localhost:8000/admin> (login required).

## Deploying to Ubuntu

See [`deploy/DEPLOY.md`](deploy/DEPLOY.md) for a full guide using systemd + Caddy (automatic HTTPS).

## Data model

```
items            — one row per unique item_no (editable name)
  ↓ 1:N
prices           — one row per email per item (price history)
emails           — Gmail fetch log + processing status
ocr_usage        — Vision API call counter (monthly quota)
```

## Routes

| Route | Auth | Purpose |
|-------|------|---------|
| `/` | — | Search page |
| `/item/{item_no}` | — | Price history for an item |
| `/emails` | — | Processing log + Vision API quota |
| `/admin` | cookie | Email import + item editing |
| `/admin/login` | — | Password form |
| `/api/*` | — / cookie | JSON endpoints |

## License

Personal project.
