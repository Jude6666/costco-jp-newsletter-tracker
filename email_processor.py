"""
Email processor: orchestrates Gmail fetch → image extraction → OCR → DB save.
Can be run manually or triggered via the scheduler.
"""

import os
from datetime import datetime
from typing import Optional

from database import (
    SessionLocal, EmailType, ProcessStatus,
    Price, get_or_create_item, upsert_email
)
from gmail_client import (
    get_gmail_service, fetch_costco_emails,
    extract_message_parts, download_attachment
)
from image_extractor import get_images_from_email
from ocr_processor import process_images


def process_new_emails(max_emails: int = 20):
    """
    Main pipeline:
      1. Fetch recent Costco emails from Gmail
      2. Skip already-processed ones
      3. Extract images from each email
      4. Run OCR on images
      5. Save items to database
    """
    print(f"[Processor] Starting at {datetime.utcnow().isoformat()}")

    try:
        service = get_gmail_service()
    except FileNotFoundError as e:
        print(f"[Processor] Gmail auth error: {e}")
        return

    emails = fetch_costco_emails(service, max_results=max_emails)
    print(f"[Processor] Found {len(emails)} Costco email(s)")

    db = SessionLocal()
    try:
        for email_data in emails:
            _process_single_email(db, service, email_data)
    finally:
        db.close()

    print(f"[Processor] Done at {datetime.utcnow().isoformat()}")


def _process_single_email(db, service, email_data: dict):
    """Process one email: skip if already done, otherwise extract and save."""
    gmail_id = email_data["id"]
    subject = email_data["subject"]
    email_type_str = email_data["email_type"]
    received_at = email_data["received_at"]

    # Upsert email record
    email_record = upsert_email(
        db,
        gmail_id=gmail_id,
        subject=subject,
        email_type=EmailType(email_type_str),
        received_at=received_at,
    )

    if email_record.status == ProcessStatus.PROCESSED:
        print(f"[Processor] Skip (already processed): {subject[:60]}")
        return

    print(f"[Processor] Processing: {subject[:60]} [{email_type_str}]")
    email_record.status = ProcessStatus.PENDING
    db.commit()

    try:
        # Parse MIME parts
        parts = extract_message_parts(email_data["payload"])

        # Extract images (inline CID + external URLs + attachments)
        images = get_images_from_email(parts, service=service,
                                       message_id=gmail_id)
        print(f"[Processor]   → {len(images)} image(s) found")

        if not images:
            print("[Processor]   → No images, marking as processed")
            _mark_done(db, email_record, success=True)
            return

        # Run OCR
        items_data = process_images(images)
        print(f"[Processor]   → {len(items_data)} item(s) extracted by OCR")

        # Save items to DB
        saved = 0
        for item in items_data:
            if not item.get("item_name"):
                continue
            item_record = get_or_create_item(
                db,
                item_no=item.get("item_no"),
                item_name=item["item_name"],
            )
            db.add(Price(
                item_id=item_record.id,
                email_id=email_record.id,
                email_type=EmailType(email_type_str),
                price=item.get("price"),
                original_price=item.get("original_price"),
                discount_amount=item.get("discount_amount"),
                notes=item.get("notes"),
                image_source=item.get("source"),
                email_date=received_at,
            ))
            saved += 1

        db.commit()
        print(f"[Processor]   → Saved {saved} item(s)")
        _mark_done(db, email_record, success=True)

    except Exception as e:
        print(f"[Processor]   ERROR: {e}")
        email_record.status = ProcessStatus.FAILED
        email_record.error_message = str(e)
        db.commit()


def _mark_done(db, email_record, success: bool):
    email_record.status = ProcessStatus.PROCESSED if success else ProcessStatus.FAILED
    email_record.processed_at = datetime.utcnow()
    db.commit()


# ---------- Scheduler ----------

def start_scheduler(hour: int = 3, minute: int = 0):
    """
    Start APScheduler to fetch new Costco emails once per day.
    Default: 03:00 every night.
    """
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    scheduler.add_job(
        process_new_emails,
        trigger="cron",
        hour=hour,
        minute=minute,
        id="fetch_costco_emails_nightly",
    )
    scheduler.start()
    print(f"[Scheduler] Nightly email check at {hour:02d}:{minute:02d}. Press Ctrl+C to stop.")
    return scheduler


if __name__ == "__main__":
    # Run once immediately when called directly
    process_new_emails()
