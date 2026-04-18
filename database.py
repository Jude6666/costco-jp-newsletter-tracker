"""
Database models and operations for Costco price tracker.
Uses SQLite via SQLAlchemy for easy portability and deployment.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from sqlalchemy import (
    create_engine, Column, Integer, String, Float,
    DateTime, Enum, Text, UniqueConstraint, Index, ForeignKey,
    text as sa_text, func, select
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker, relationship
import enum
import os

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///costco_prices.db")

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class EmailType(str, enum.Enum):
    WAREHOUSE = "warehouse"   # 倉庫店
    ONLINE = "online"         # オンライン


class ProcessStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"


class Email(Base):
    """Tracks each Costco email that has been fetched from Gmail."""
    __tablename__ = "emails"

    id = Column(Integer, primary_key=True, index=True)
    gmail_message_id = Column(String(255), unique=True, nullable=False)
    subject = Column(String(500))
    email_type = Column(Enum(EmailType), nullable=False)
    received_at = Column(DateTime, nullable=False)
    processed_at = Column(DateTime)
    status = Column(Enum(ProcessStatus), default=ProcessStatus.PENDING)
    error_message = Column(Text)
    image_count = Column(Integer, default=0)
    item_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)


class Item(Base):
    """
    Canonical product record. One row per unique product (identified by item_no).
    item_name is editable via the admin page.
    """
    __tablename__ = "items"

    id         = Column(Integer, primary_key=True, index=True)
    item_no    = Column(String(50), unique=True, nullable=True, index=True)  # NULL = no barcode
    item_name  = Column(String(500), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    prices = relationship("Price", back_populates="item",
                          order_by="Price.email_date.desc()")


class Price(Base):
    """
    One price entry per email per item. Many prices → one Item.
    Tracks price history over time.
    """
    __tablename__ = "prices"

    id              = Column(Integer, primary_key=True, index=True)
    item_id         = Column(Integer, ForeignKey("items.id"), nullable=False, index=True)
    email_id        = Column(Integer, nullable=False)
    email_type      = Column(Enum(EmailType), nullable=False)
    price           = Column(String(100))           # e.g. "1098" or "149/100g"
    original_price  = Column(Float)
    discount_amount = Column(Float)
    notes           = Column(Text)
    valid_from      = Column(DateTime)
    valid_until     = Column(DateTime)
    image_source    = Column(String(500))
    email_date      = Column(DateTime, nullable=False)
    created_at      = Column(DateTime, default=datetime.utcnow)

    item = relationship("Item", back_populates="prices")

    __table_args__ = (
        Index("ix_price_item_date", "item_id", "email_date"),
    )


class PriceItem(Base):
    """Legacy table — kept only so the migration can read it. Do not write to it."""
    __tablename__ = "price_items"

    id              = Column(Integer, primary_key=True, index=True)
    email_id        = Column(Integer, nullable=False)
    email_type      = Column(Enum(EmailType), nullable=False)
    item_no         = Column(String(50), index=True)
    item_name       = Column(String(500), nullable=False)
    price           = Column(String(100))
    original_price  = Column(Float)
    discount_amount = Column(Float)
    notes           = Column(Text)
    valid_from      = Column(DateTime)
    valid_until     = Column(DateTime)
    image_source    = Column(String(500))
    email_date      = Column(DateTime, nullable=False)
    created_at      = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("ix_item_no_date", "item_no", "email_date"),
    )


class OcrUsage(Base):
    """Tracks every Vision API call batch (recorded at OCR time, not save time)."""
    __tablename__ = "ocr_usage"

    id          = Column(Integer, primary_key=True)
    used_at     = Column(DateTime, default=datetime.utcnow)
    image_count = Column(Integer, nullable=False)


# ---------- Flattened view object ----------

@dataclass
class FlatItem:
    """
    Item + its latest Price merged into one object.
    Attribute names match the old PriceItem so templates need no changes.
    """
    # From Item
    item_id:         int
    item_no:         Optional[str]
    item_name:       str
    id:              int          # = Item.id, used in /item/{id} URL fallback
    # From Price (latest)
    email_id:        int
    email_type:      Any
    price:           Optional[str]
    original_price:  Optional[float]
    discount_amount: Optional[float]
    notes:           Optional[str]
    valid_from:      Any
    valid_until:     Any
    image_source:    Optional[str]
    email_date:      Any
    created_at:      Any


def _flatten(item: Item, price: Price) -> FlatItem:
    return FlatItem(
        item_id=item.id,
        item_no=item.item_no,
        item_name=item.item_name,
        id=item.id,
        email_id=price.email_id,
        email_type=price.email_type,
        price=price.price,
        original_price=price.original_price,
        discount_amount=price.discount_amount,
        notes=price.notes,
        valid_from=price.valid_from,
        valid_until=price.valid_until,
        image_source=price.image_source,
        email_date=price.email_date,
        created_at=price.created_at,
    )


# ---------- DB init & migration ----------

def init_db():
    """Create all tables if they don't exist, then run one-time migration."""
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        _migrate_price_items(db)
    finally:
        db.close()


def _migrate_price_items(db: Session) -> None:
    """
    One-time migration: copy price_items → items + prices.
    Idempotent: skips if prices table already has rows.
    """
    if db.execute(sa_text("SELECT COUNT(*) FROM prices")).scalar() > 0:
        return

    tables = db.execute(
        sa_text("SELECT name FROM sqlite_master WHERE type='table' AND name='price_items'")
    ).fetchall()
    if not tables:
        return

    rows = db.execute(sa_text(
        "SELECT id, item_no, item_name, email_id, email_type, price, "
        "original_price, discount_amount, notes, valid_from, valid_until, "
        "image_source, email_date, created_at "
        "FROM price_items ORDER BY id"
    )).fetchall()

    if not rows:
        return

    item_no_to_id: dict[str, int] = {}

    for row in rows:
        (_, item_no, item_name, email_id, email_type_str,
         price, original_price, discount_amount, notes,
         valid_from, valid_until, image_source, email_date, created_at) = row

        if item_no and item_no in item_no_to_id:
            item_id = item_no_to_id[item_no]
        else:
            result = db.execute(
                sa_text(
                    "INSERT INTO items (item_no, item_name, created_at) "
                    "VALUES (:n, :name, :ca)"
                ),
                {"n": item_no or None, "name": item_name, "ca": created_at},
            )
            db.flush()
            item_id = result.lastrowid
            if item_no:
                item_no_to_id[item_no] = item_id

        db.execute(
            sa_text(
                "INSERT INTO prices "
                "(item_id, email_id, email_type, price, original_price, "
                "discount_amount, notes, valid_from, valid_until, "
                "image_source, email_date, created_at) "
                "VALUES (:item_id, :email_id, :et, :price, :op, :da, "
                ":notes, :vf, :vu, :isrc, :ed, :ca)"
            ),
            {
                "item_id": item_id, "email_id": email_id,
                "et": email_type_str,
                "price": price, "op": original_price, "da": discount_amount,
                "notes": notes, "vf": valid_from, "vu": valid_until,
                "isrc": image_source, "ed": email_date, "ca": created_at,
            },
        )

    db.commit()
    print(f"[migrate] Migrated {len(rows)} price_items rows → items + prices.")


def get_db() -> Session:
    """Dependency for FastAPI to get a DB session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------- Query helpers ----------

def _latest_price_subq(email_type: Optional[str] = None):
    """
    Correlated scalar subquery: returns the latest Price.id for each Item.
    Used in JOIN conditions: `Price.id == _latest_price_subq()`
    """
    sub = select(Price.id).where(Price.item_id == Item.id)
    if email_type:
        sub = sub.where(Price.email_type == email_type)
    return (
        sub.order_by(Price.email_date.desc(), Price.id.desc())
        .limit(1)
        .correlate(Item)
        .scalar_subquery()
    )


def get_latest_items(db: Session, email_type: Optional[str] = None,
                     limit: int = 100, offset: int = 0) -> list[FlatItem]:
    """One FlatItem per product, showing the latest price."""
    rows = (
        db.query(Item, Price)
        .join(Price, Price.id == _latest_price_subq(email_type))
        .order_by(Price.email_date.desc(), Price.id.desc())
        .offset(offset).limit(limit)
        .all()
    )
    return [_flatten(item, price) for item, price in rows]


def count_latest_items(db: Session, email_type: Optional[str] = None) -> int:
    """Total number of distinct products (for pagination)."""
    q = db.query(func.count(func.distinct(Price.item_id)))
    if email_type:
        q = q.filter(Price.email_type == email_type)
    return q.scalar() or 0


def get_item_history(db: Session,
                     item_no_or_id: str) -> Optional[tuple[Item, list[Price]]]:
    """
    Returns (Item, [Price, ...]) ordered newest-first.
    Tries item_no match first; falls back to Item.id for items without a number.
    """
    item = db.query(Item).filter(Item.item_no == item_no_or_id).first()
    if item is None and item_no_or_id.isdigit():
        item = db.query(Item).filter(Item.id == int(item_no_or_id)).first()
    if item is None:
        return None
    prices = (
        db.query(Price)
        .filter(Price.item_id == item.id)
        .order_by(Price.email_date.desc())
        .all()
    )
    return item, prices


def search_items(db: Session, query: str, limit: int = 50) -> list[FlatItem]:
    """Full-text search on item name or item number."""
    like = f"%{query}%"
    rows = (
        db.query(Item, Price)
        .join(Price, Price.id == _latest_price_subq())
        .filter(Item.item_name.ilike(like) | Item.item_no.ilike(like))
        .order_by(Price.email_date.desc(), Price.id.desc())
        .limit(limit)
        .all()
    )
    return [_flatten(item, price) for item, price in rows]


def get_or_create_item(db: Session, item_no: Optional[str],
                       item_name: str) -> Item:
    """
    Find existing Item by item_no (if given) or create a new one.
    Items without item_no always get a new row (no dedup by name).
    """
    if item_no:
        existing = db.query(Item).filter(Item.item_no == item_no).first()
        if existing:
            return existing
    item = Item(item_no=item_no or None, item_name=item_name)
    db.add(item)
    db.flush()
    return item


def update_item_name(db: Session, item_id: int, new_name: str) -> Optional[Item]:
    """Update item_name for an item. Returns updated Item or None if not found."""
    item = db.query(Item).filter(Item.id == item_id).first()
    if item is None:
        return None
    item.item_name = new_name.strip()
    db.commit()
    db.refresh(item)
    return item


# ---------- OCR usage ----------

def record_ocr_usage(db: Session, image_count: int):
    """Record Vision API calls immediately after OCR runs."""
    db.add(OcrUsage(image_count=image_count))
    db.commit()


def get_monthly_ocr_usage(db: Session) -> int:
    """Total Vision API images processed this calendar month."""
    ym = datetime.utcnow().strftime("%Y-%m")
    result = db.execute(
        sa_text(
            "SELECT COALESCE(SUM(image_count), 0) FROM ocr_usage "
            "WHERE strftime('%Y-%m', used_at) = :ym"
        ),
        {"ym": ym},
    ).scalar()
    return int(result or 0)


# ---------- Email helpers ----------

def get_emails(db: Session, limit: int = 50) -> list[Email]:
    """Get recent processed emails."""
    return db.query(Email)\
             .order_by(Email.received_at.desc())\
             .limit(limit).all()


def upsert_email(db: Session, gmail_id: str, subject: str,
                 email_type: EmailType, received_at: datetime) -> Email:
    """Insert email record or return existing one."""
    existing = db.query(Email).filter(Email.gmail_message_id == gmail_id).first()
    if existing:
        return existing
    email = Email(
        gmail_message_id=gmail_id,
        subject=subject,
        email_type=email_type,
        received_at=received_at,
    )
    db.add(email)
    db.commit()
    db.refresh(email)
    return email
