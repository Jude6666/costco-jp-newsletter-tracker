"""
Gmail OAuth2 setup script.
Run this ONCE to authorize the app to read your Gmail.

Steps:
  1. Go to https://console.cloud.google.com/
  2. Create a project (e.g. "costco-tracker")
  3. Enable the Gmail API
  4. Create OAuth 2.0 credentials (Desktop app type)
  5. Download the JSON file and rename it to: gmail_credentials.json
  6. Run: python setup_gmail.py

A browser window will open for you to log in and grant permission.
The token is saved to gmail_token.pickle for future runs.
"""

import pickle
import sys
from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
CREDENTIALS_PATH = Path("gmail_credentials.json")
TOKEN_PATH = Path("gmail_token.pickle")


def setup():
    if not CREDENTIALS_PATH.exists():
        print(
            "❌  gmail_credentials.json not found!\n\n"
            "Please follow these steps:\n"
            "  1. Go to https://console.cloud.google.com/\n"
            "  2. Create / select a project\n"
            "  3. APIs & Services → Enable APIs → search 'Gmail API' → Enable\n"
            "  4. APIs & Services → Credentials → + Create Credentials\n"
            "         → OAuth client ID → Desktop application\n"
            "  5. Download the JSON file\n"
            "  6. Rename it to 'gmail_credentials.json' in this folder\n"
            "  7. Run this script again"
        )
        sys.exit(1)

    creds = None
    if TOKEN_PATH.exists():
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_PATH), SCOPES
            )
            creds = flow.run_local_server(port=0)

        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    print("Gmail authorization successful!")
    print(f"    Token saved to: {TOKEN_PATH}")
    print("\nYou can now run the app:")
    print("    python run.py")


if __name__ == "__main__":
    setup()
