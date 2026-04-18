"""
FastAPI web application for the Costco price tracker.
Mobile-friendly UI to browse product prices from anywhere.

Run with:  uvicorn main:app --host 0.0.0.0 --port 8000
"""

import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
load_dotenv()
from datetime import datetime
from typing import Optional

import hashlib
import secrets

from fastapi import FastAPI, Depends, HTTPException, Query, BackgroundTasks, Cookie, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.requests import Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import (
    init_db, get_db, get_latest_items, count_latest_items,
    get_item_history, search_items, get_emails, EmailType,
    record_ocr_usage, get_monthly_ocr_usage,
    get_or_create_item, update_item_name,
    Item, Price, upsert_email, ProcessStatus,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="コストコ価格トラッカー",
    description="Costco Japan Newsletter Price Tracker",
    lifespan=lifespan,
)

templates = Jinja2Templates(directory="templates")

static_path = os.path.join(os.path.dirname(__file__), "static")
if os.path.isdir(static_path):
    app.mount("/static", StaticFiles(directory=static_path), name="static")


# ---------- Template filters ----------

def format_price(value) -> str:
    if value is None:
        return "—"
    s = str(value)
    if "/" in s:
        num_part, unit_part = s.split("/", 1)
        try:
            return f"¥{int(float(num_part)):,}/{unit_part}"
        except ValueError:
            return f"¥{s}"
    try:
        return f"¥{int(float(s)):,}"
    except ValueError:
        return f"¥{s}"


def format_date(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return value.strftime("%Y/%m/%d")


templates.env.filters["price"] = format_price
templates.env.filters["date"] = format_date


# ---------- Web routes ----------

@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    db: Session = Depends(get_db),
    q: Optional[str] = Query(None, description="search query"),
    page: int = Query(1, ge=1),
):
    per_page = 30

    if q:
        items = search_items(db, q, limit=per_page)
        total = len(items)
        total_pages = 1
    else:
        items = []
        total = count_latest_items(db)
        total_pages = 1

    return templates.TemplateResponse("index.html", {
        "request": request,
        "items": items,
        "search_query": q or "",
        "page": page,
        "total_pages": total_pages,
        "total": total,
    })


@app.get("/item/{item_no}", response_class=HTMLResponse)
async def item_detail(
    request: Request,
    item_no: str,
    db: Session = Depends(get_db),
):
    result = get_item_history(db, item_no)
    if not result:
        raise HTTPException(status_code=404, detail="Item not found")

    item, history = result
    latest = history[0] if history else None
    return templates.TemplateResponse("item_detail.html", {
        "request": request,
        "item_no": item.item_no,
        "item_name": item.item_name,
        "history": history,
        "latest": latest,
    })


@app.get("/emails", response_class=HTMLResponse)
async def emails_list(
    request: Request,
    db: Session = Depends(get_db),
):
    emails = get_emails(db, limit=100)
    monthly_calls = get_monthly_ocr_usage(db)
    api_quota = 1000
    api_pct = min(int(monthly_calls / api_quota * 100), 100)
    return templates.TemplateResponse("emails.html", {
        "request": request,
        "emails": emails,
        "monthly_api_calls": monthly_calls,
        "api_quota": api_quota,
        "api_pct": api_pct,
    })


ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "1234")
ADMIN_SECRET = os.getenv("ADMIN_SECRET", secrets.token_hex(16))


def _make_token() -> str:
    """Signed token = hash(password + secret). Validates the cookie was set by us."""
    return hashlib.sha256((ADMIN_PASSWORD + ADMIN_SECRET).encode()).hexdigest()[:32]


def _is_admin(admin_token: Optional[str]) -> bool:
    return admin_token == _make_token()


@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login_page(request: Request, error: Optional[str] = Query(None)):
    return templates.TemplateResponse("admin_login.html", {
        "request": request,
        "error": error,
    })


_login_attempts: dict[str, list[float]] = {}  # ip → list of recent attempt timestamps
MAX_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60  # 15 minutes


def _check_rate_limit(ip: str) -> bool:
    """Return True if this IP has attempts remaining."""
    import time
    now = time.time()
    attempts = _login_attempts.get(ip, [])
    attempts = [t for t in attempts if now - t < WINDOW_SECONDS]
    _login_attempts[ip] = attempts
    return len(attempts) < MAX_ATTEMPTS


def _record_attempt(ip: str):
    import time
    _login_attempts.setdefault(ip, []).append(time.time())


@app.post("/admin/login")
async def admin_login(request: Request, password: str = Form(...)):
    ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(ip):
        return RedirectResponse("/admin/login?error=locked", status_code=303)

    if password != ADMIN_PASSWORD:
        _record_attempt(ip)
        return RedirectResponse("/admin/login?error=1", status_code=303)

    _login_attempts.pop(ip, None)  # clear on success
    response = RedirectResponse("/admin", status_code=303)
    response.set_cookie(
        key="admin_token",
        value=_make_token(),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
    )
    return response


@app.get("/admin/logout")
async def admin_logout():
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie("admin_token")
    return response


@app.get("/admin", response_class=HTMLResponse)
async def admin_items(
    request: Request,
    db: Session = Depends(get_db),
    q: Optional[str] = Query(None),
    admin_token: Optional[str] = Cookie(None),
):
    if not _is_admin(admin_token):
        return RedirectResponse("/admin/login", status_code=303)

    from sqlalchemy import func, nullslast

    query = db.query(Item)
    if q:
        query = query.filter(
            Item.item_name.ilike(f"%{q}%") | Item.item_no.ilike(f"%{q}%")
        )
    items = query.order_by(nullslast(Item.item_no.asc()), Item.id.asc()).all()

    count_map = dict(
        db.query(Price.item_id, func.count(Price.id))
        .filter(Price.item_id.in_([i.id for i in items]))
        .group_by(Price.item_id)
        .all()
    ) if items else {}

    return templates.TemplateResponse("admin.html", {
        "request": request,
        "items": items,
        "count_map": count_map,
        "search_query": q or "",
        "total": len(items),
    })


# ---------- API routes (JSON) ----------

@app.get("/api/items")
async def api_items(
    db: Session = Depends(get_db),
    type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = Query(0),
):
    if q:
        items = search_items(db, q, limit=limit)
    else:
        items = get_latest_items(db, email_type=type, limit=limit, offset=offset)

    return [
        {
            "id": i.item_id,
            "item_no": i.item_no,
            "item_name": i.item_name,
            "price": i.price,
            "original_price": i.original_price,
            "discount_amount": i.discount_amount,
            "notes": i.notes,
            "email_type": i.email_type,
            "email_date": i.email_date.isoformat() if i.email_date else None,
        }
        for i in items
    ]


@app.get("/api/item/{item_no}/history")
async def api_item_history(item_no: str, db: Session = Depends(get_db)):
    result = get_item_history(db, item_no)
    if not result:
        return []
    _, prices = result
    return [
        {
            "price": p.price,
            "original_price": p.original_price,
            "email_type": p.email_type,
            "email_date": p.email_date.isoformat() if p.email_date else None,
        }
        for p in prices
    ]


class ItemNameUpdate(BaseModel):
    item_name: str


@app.patch("/api/admin/item/{item_id}")
async def api_update_item_name(
    item_id: int,
    body: ItemNameUpdate,
    request: Request,
    db: Session = Depends(get_db),
):
    if not _is_admin(request.cookies.get("admin_token")):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not body.item_name.strip():
        raise HTTPException(status_code=422, detail="item_name must not be empty")
    item = update_item_name(db, item_id, body.item_name)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return {"id": item.id, "item_no": item.item_no, "item_name": item.item_name}


@app.post("/api/process")
async def trigger_processing(background_tasks: BackgroundTasks):
    from email_processor import process_new_emails
    background_tasks.add_task(process_new_emails)
    return {"status": "processing started", "message": "メールの取り込みを開始しました"}


@app.get("/api/emails/list")
async def api_emails_list(db: Session = Depends(get_db)):
    from gmail_client import get_gmail_service, fetch_costco_emails
    from database import Email

    service = get_gmail_service()
    emails = fetch_costco_emails(service, max_results=10)

    # Check processing status for each email
    gmail_ids = [e["id"] for e in emails]
    db_emails = (
        db.query(Email)
        .filter(Email.gmail_message_id.in_(gmail_ids))
        .all()
    )
    status_map = {
        e.gmail_message_id: {"status": e.status.value, "item_count": e.item_count}
        for e in db_emails
    }

    result = []
    for e in emails:
        info = status_map.get(e["id"])
        if info and info["status"] == "processed":
            status = "done"       # 取込済
        elif info and info["status"] == "pending":
            status = "pending"    # 処理中
        else:
            status = "new"        # 未取込

        result.append({
            "gmail_id": e["id"],
            "subject": e["subject"],
            "email_type": e["email_type"],
            "received_at": e["received_at"].isoformat(),
            "status": status,
            "item_count": info["item_count"] if info else 0,
        })

    return result


@app.post("/api/preview")
async def api_preview(payload: dict = None, db: Session = Depends(get_db)):
    from gmail_client import get_gmail_service, fetch_costco_emails, extract_message_parts

    target_id = (payload or {}).get("gmail_id")

    service = get_gmail_service()
    emails = fetch_costco_emails(service, max_results=10)
    if not emails:
        return {"error": "No Costco emails found", "items": []}

    if target_id:
        email_data = next((e for e in emails if e["id"] == target_id), None)
        if not email_data:
            return {"error": f"Email {target_id} not found", "items": []}
    else:
        email_data = emails[0]

    parts = extract_message_parts(email_data["payload"])

    if email_data["email_type"] == "online":
        from online_parser import parse_online_email_html
        html_body = next((p["data"] for p in parts if p["type"] == "html"), "")
        raw_items = parse_online_email_html(html_body)
        image_count = 0
    else:
        from image_extractor import get_images_from_email
        from ocr_processor import process_images

        quota = int(os.getenv("MONTHLY_VISION_QUOTA", "900"))
        used = get_monthly_ocr_usage(db)
        images = get_images_from_email(parts, service=service,
                                       message_id=email_data["id"])
        if used + len(images) > quota:
            remaining = quota - used
            return {
                "error": (
                    f"月間クォータ超過: {used}/{quota}回使用済み。"
                    f"残り{remaining}回ですが、このメールには{len(images)}枚の画像があります。"
                ),
                "items": [],
            }

        raw_items = process_images(images)
        image_count = len(images)
        record_ocr_usage(db, image_count)

    items = [i for i in raw_items if i.get("price") or i.get("item_no")]

    return {
        "email_subject": email_data["subject"],
        "email_type": email_data["email_type"],
        "email_date": email_data["received_at"].isoformat(),
        "gmail_id": email_data["id"],
        "image_count": image_count,
        "items": items,
    }


@app.post("/api/confirm")
async def api_confirm(payload: dict, db: Session = Depends(get_db)):
    from datetime import datetime as dt

    gmail_id = payload.get("gmail_id")
    subject = payload.get("email_subject", "")
    email_type_str = payload.get("email_type", "warehouse")
    email_date = dt.fromisoformat(payload["email_date"])
    items = payload.get("items", [])
    image_count = payload.get("image_count", 0)

    email_record = upsert_email(
        db,
        gmail_id=gmail_id,
        subject=subject,
        email_type=EmailType(email_type_str),
        received_at=email_date,
    )

    saved = 0
    for item in items:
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
            email_date=email_date,
        ))
        saved += 1

    email_record.status = ProcessStatus.PROCESSED
    email_record.processed_at = dt.utcnow()
    email_record.image_count = image_count
    email_record.item_count = saved
    db.commit()

    return {"saved": saved, "message": f"{saved}件を保存しました"}


@app.get("/health")
async def health():
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}
