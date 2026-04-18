"""
Gmail API client for fetching Costco newsletter emails.
Uses OAuth2 for authentication. Run setup_gmail.py first to authorize.
"""

import base64
import os
import pickle
from datetime import datetime
from pathlib import Path
from typing import Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Gmail API scopes — read-only is sufficient
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

TOKEN_PATH = Path("gmail_token.pickle")
CREDENTIALS_PATH = Path(os.getenv("GMAIL_CREDENTIALS_FILE", "gmail_credentials.json"))

# Costco Japan sender domains / keywords to filter emails
COSTCO_SENDER_KEYWORDS = [
    "costco",
    "コストコ",
]

# Subject keywords to detect email type
WAREHOUSE_KEYWORDS = ["倉庫", "warehouse", "ウェアハウス", "店頭", "店舗"]
ONLINE_KEYWORDS = ["オンライン", "online", "通販", "ネット", "web"]


def get_gmail_service():
    """Authenticate and return a Gmail API service object."""
    creds: Optional[Credentials] = None

    if TOKEN_PATH.exists():
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                raise FileNotFoundError(
                    f"Gmail credentials not found at {CREDENTIALS_PATH}. "
                    "Run setup_gmail.py first."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_PATH), SCOPES
            )
            creds = flow.run_local_server(port=0)

        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    return build("gmail", "v1", credentials=creds)


def detect_email_type(subject: str, sender: str) -> str:
    """
    Detect whether the email is for warehouse or online based on
    subject and sender. Defaults to 'warehouse' if ambiguous.
    """
    text = (subject + " " + sender).lower()
    for kw in ONLINE_KEYWORDS:
        if kw.lower() in text:
            return "online"
    return "warehouse"


def fetch_costco_emails(service, max_results: int = 20,
                        after_message_id: Optional[str] = None) -> list[dict]:
    """
    Fetch Costco newsletter emails from Gmail inbox.

    Returns a list of dicts with keys:
        id, subject, sender, email_type, received_at, parts
    """
    # Build query to find Costco emails
    query = "from:costco OR subject:コストコ OR subject:Costco"
    if after_message_id:
        # Fetch only newer messages — Gmail doesn't support "after message ID"
        # directly, so we filter in Python after fetching
        pass

    try:
        results = service.users().messages().list(
            userId="me",
            q=query,
            maxResults=max_results,
            labelIds=["INBOX"],
        ).execute()
    except HttpError as e:
        print(f"[Gmail] Error fetching messages: {e}")
        return []

    messages = results.get("messages", [])
    if not messages:
        print("[Gmail] No Costco emails found.")
        return []

    emails = []
    for msg_meta in messages:
        msg_id = msg_meta["id"]
        try:
            msg = service.users().messages().get(
                userId="me",
                id=msg_id,
                format="full",
            ).execute()
        except HttpError as e:
            print(f"[Gmail] Error fetching message {msg_id}: {e}")
            continue

        headers = {h["name"].lower(): h["value"]
                   for h in msg["payload"].get("headers", [])}

        subject = headers.get("subject", "")
        sender = headers.get("from", "")
        date_str = headers.get("date", "")

        # Parse received date
        received_at = _parse_date(msg.get("internalDate"))

        email_type = detect_email_type(subject, sender)

        emails.append({
            "id": msg_id,
            "subject": subject,
            "sender": sender,
            "email_type": email_type,
            "received_at": received_at,
            "payload": msg["payload"],
        })

    return emails


def extract_message_parts(payload: dict) -> list[dict]:
    """
    Recursively walk the MIME tree and collect:
      - HTML body parts
      - Inline images (Content-Disposition: inline, Content-Type: image/*)
      - Image attachments
    Returns list of dicts: {type, mime_type, data, cid, filename, part_id}
    """
    parts = []
    _walk_parts(payload, parts)
    return parts


def _walk_parts(part: dict, results: list):
    mime_type = part.get("mimeType", "")
    body = part.get("body", {})
    headers = {h["name"].lower(): h["value"]
               for h in part.get("headers", [])}

    content_id = headers.get("content-id", "").strip("<>")
    content_disp = headers.get("content-disposition", "")
    filename = part.get("filename", "")

    if mime_type == "text/html":
        data = body.get("data", "")
        if data:
            results.append({
                "type": "html",
                "mime_type": mime_type,
                "data": base64.urlsafe_b64decode(data).decode("utf-8", errors="replace"),
                "cid": None,
                "filename": None,
                "part_id": part.get("partId", ""),
            })

    elif mime_type.startswith("image/"):
        data = body.get("data", "")
        attachment_id = body.get("attachmentId", "")
        results.append({
            "type": "image",
            "mime_type": mime_type,
            "data": data,                    # base64 encoded, may be empty for attachments
            "attachment_id": attachment_id,  # non-empty for large images stored separately
            "cid": content_id,
            "filename": filename,
            "part_id": part.get("partId", ""),
        })

    # Recurse into sub-parts
    for sub in part.get("parts", []):
        _walk_parts(sub, results)


def download_attachment(service, message_id: str, attachment_id: str) -> Optional[bytes]:
    """Download a Gmail attachment by its attachment ID."""
    try:
        att = service.users().messages().attachments().get(
            userId="me",
            messageId=message_id,
            id=attachment_id,
        ).execute()
        data = att.get("data", "")
        return base64.urlsafe_b64decode(data) if data else None
    except HttpError as e:
        print(f"[Gmail] Error downloading attachment {attachment_id}: {e}")
        return None


def _parse_date(internal_date: Optional[str]) -> datetime:
    """Convert Gmail's internalDate (ms since epoch) to datetime."""
    if internal_date:
        try:
            return datetime.utcfromtimestamp(int(internal_date) / 1000)
        except (ValueError, TypeError):
            pass
    return datetime.utcnow()
