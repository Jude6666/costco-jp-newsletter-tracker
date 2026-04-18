"""
OCR processor for Costco newsletter product images.

Uses Google Cloud Vision API (free tier: 1,000 images/month) to extract
Japanese text from images, then parses it into structured product data.
"""

import os
import re
from typing import Optional

from google.cloud import vision
from google.oauth2 import service_account


def _get_vision_client():
    """
    Create a Google Cloud Vision client.
    Uses GOOGLE_APPLICATION_CREDENTIALS (service account JSON) if set,
    otherwise falls back to GOOGLE_API_KEY.
    """
    key_file = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if key_file:
        credentials = service_account.Credentials.from_service_account_file(
            key_file,
            scopes=["https://www.googleapis.com/auth/cloud-vision"],
        )
        return vision.ImageAnnotatorClient(credentials=credentials)

    # API key fallback
    api_key = os.getenv("GOOGLE_API_KEY")
    if api_key:
        from google.api_core.client_options import ClientOptions
        return vision.ImageAnnotatorClient(
            client_options=ClientOptions(api_key=api_key)
        )

    raise EnvironmentError(
        "Set GOOGLE_APPLICATION_CREDENTIALS (path to service account JSON) "
        "or GOOGLE_API_KEY in your .env file."
    )


def process_images(image_list: list[dict]) -> list[dict]:
    """
    Send images to Google Cloud Vision and extract product information.

    Args:
        image_list: list of {bytes, mime_type, source}

    Returns:
        list of extracted product dicts
    """
    if not image_list:
        return []

    client = _get_vision_client()
    all_items = []

    for img in image_list:
        try:
            raw_text = _ocr_image(client, img["bytes"])
            if not raw_text.strip():
                continue
            items = _parse_product_text(raw_text)
            for item in items:
                item["source"] = img.get("source")
            all_items.extend(items)
        except Exception as e:
            print(f"[OCR] Error processing image ({img.get('source')}): {e}")

    return all_items


def _find_dividing_line(img) -> int:
    """
    Find the Y coordinate of the horizontal dividing line between the
    product photo (top) and the white price card (bottom).

    The line is a dark horizontal strip that spans most of the image width.
    Scans from 25% to 80% of image height to avoid header/footer noise.
    Returns the Y pixel of the line, or a fallback at 55% height.
    """
    gray = img.convert("L")
    w, h = img.size
    step = max(1, w // 30)          # sample ~30 points across each row
    xs = list(range(0, w, step))

    for y in range(int(h * 0.25), int(h * 0.80)):
        pixels = [gray.getpixel((x, y)) for x in xs]
        dark_ratio = sum(1 for p in pixels if p < 80) / len(pixels)
        if dark_ratio > 0.55:       # >55% dark pixels = dividing line
            return y

    return int(h * 0.55)            # fallback: 55% from top


def _crop_to_price_card(img_bytes: bytes) -> bytes:
    """
    Crop image to the price card area by detecting the horizontal dividing line.
    Falls back to the bottom 45% if no line is found.
    """
    from PIL import Image
    import io
    img = Image.open(io.BytesIO(img_bytes))
    w, h = img.size
    line_y = _find_dividing_line(img)
    cropped = img.crop((0, line_y, w, h))
    buf = io.BytesIO()
    cropped.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _ocr_image(client, img_bytes: bytes) -> str:
    """
    Crop to the price card area, then run Google Cloud Vision
    document_text_detection on the image.
    """
    img_bytes = _crop_to_price_card(img_bytes)
    image = vision.Image(content=img_bytes)
    response = client.document_text_detection(image=image)

    if response.error.message:
        raise RuntimeError(f"Vision API error: {response.error.message}")

    return response.full_text_annotation.text if response.full_text_annotation else ""


def _parse_product_text(text: str) -> list[dict]:
    """
    Parse raw OCR text from a Costco Japan newsletter image.

    Costco product card structure (bottom section):
        [Japanese product name lines]
        [English product name]       ← ALL CAPS
        ITEM# 82396                  ← or ITEM# 90082/90083 (two items)
        4/13~4/26
        PRICE ¥1,398                 ← original price (optional)
        OFF    - ¥300                ← discount (optional)
        ¥1,098                       ← sale price
        --- OR for discount-only ---
        ¥100 OFF                     ← only discount shown, no base price
        --- OR for per-weight ---
        特別価格 ¥123/100g
    """
    # 3+ item numbers (e.g. coupon covering many SKUs like Alcon lenses):
    # no individual prices per SKU → save once using the first item number only
    multi_match = re.search(
        r"ITEM[#＃\s]*(\d{4,7})(?:\s*/\s*\d{4,7}){2,}", text, re.IGNORECASE
    )
    if multi_match:
        item = _extract_costco_format(text)
        item["item_no"] = multi_match.group(1)  # use first item number
        if item.get("item_name") or item.get("price") or item.get("discount_amount"):
            return [item]
        return []

    # Handle split item numbers: ITEM# 90082/90083 → two separate items
    split_match = re.search(
        r"ITEM[#＃\s]*(\d{4,7})\s*/\s*(\d{4,7})", text, re.IGNORECASE
    )
    if split_match:
        return _extract_split_items(text, split_match.group(1), split_match.group(2))

    item = _extract_costco_format(text)
    if item and (item.get("item_name") or item.get("price") or item.get("item_no")):
        return [item]
    return []


def _extract_split_items(text: str, item_no1: str, item_no2: str) -> list[dict]:
    """
    Handle product images that contain two items (e.g. meat with two cuts).
    e.g. ITEM# 90082/90083 with 真空パック ¥123/100g and LAカット ¥148/100g
    """
    items = []
    # Find the base name (Japanese lines before ITEM#)
    base_name = _extract_name_before_item(text)
    valid_period = _extract_validity(text)

    # Find all per-100g price entries: "切り名\n特別価格 ¥XXX/100g"
    per_weight = re.findall(
        r"([^\n¥]+)\n[^\n]*特別価格[^\n]*[¥￥]\s*([\d,]+)\s*/\s*100g",
        text, re.IGNORECASE
    )
    if not per_weight:
        # Fallback: just find all ¥XXX/100g prices
        per_weight_prices = re.findall(r"[¥￥]\s*([\d,]+)\s*/\s*100g", text)
        for i, (no, price_str) in enumerate(
            zip([item_no1, item_no2], per_weight_prices)
        ):
            n = _clean_number(price_str)
            items.append({
                "item_no": no,
                "item_name": base_name or "豚肉",
                "price": f"{int(n)}/100g" if n is not None else None,
                "original_price": None,
                "discount_amount": None,
                "notes": valid_period or None,
            })
    else:
        for i, (cut_name, price_str) in enumerate(per_weight[:2]):
            no = item_no1 if i == 0 else item_no2
            full_name = f"{base_name} {cut_name.strip()}" if base_name else cut_name.strip()
            n = _clean_number(price_str)
            items.append({
                "item_no": no,
                "item_name": full_name,
                "price": f"{int(n)}/100g" if n is not None else None,
                "original_price": None,
                "discount_amount": None,
                "notes": valid_period or None,
            })
    return items


def _extract_validity(text: str) -> Optional[str]:
    m = re.search(r"(\d{1,2}/\d{1,2}\s*[~〜～]\s*\d{1,2}/\d{1,2})", text)
    return m.group(1).strip() if m else None


def _extract_name_before_item(text: str) -> Optional[str]:
    """
    Extract product name from a cropped Costco price card.

    Price card layout (top → bottom):
        Brand name        e.g. "LIFE DRINK COMPANY"   ← include
        Japanese name     e.g. "凍頂烏龍茶"            ← include
        Flavor/feature    e.g. "桃のかおり"             ← include
        English desc      e.g. "DONG DING OOLONG TEA"  ← stop here (exclude)
        ITEM# XXXXX

    Strategy: use the LAST ALL-CAPS line before ITEM# as the cutoff
    (the English product description), then take all meaningful lines before it.
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # Find ITEM# line index
    item_idx = next(
        (i for i, l in enumerate(lines)
         if re.match(r"ITEM[#＃\s]*\d", l, re.IGNORECASE)),
        len(lines)
    )

    # Find the LAST ALL-CAPS line before ITEM# (English product description)
    english_idx = item_idx
    for i, l in enumerate(lines[:item_idx]):
        if re.match(r"^[A-Z0-9\s/&'\-\.%]{6,}$", l):
            english_idx = i   # keep updating → ends up at the LAST one

    # All lines before the English description are name candidates
    _noise = re.compile(
        r"^(PRICE|OFF|Shop\s*Now|HOT\s*BUY|NEW|SALE|LAST\s*CHANCE|ONLINE\s*ONLY)$",
        re.IGNORECASE,
    )
    name_lines = []
    for line in lines[:english_idx]:
        if len(line) < 3:
            continue
        if re.match(r"^[\d,¥￥\s\-/~〜～\.]+$", line):
            continue
        if line.endswith("。") or line.endswith("です。") or line.endswith("ます。"):
            continue
        if _noise.match(line):
            continue
        if line not in name_lines:
            name_lines.append(line)

    return " ".join(name_lines) if name_lines else None


def _extract_costco_format(text: str) -> dict:
    """
    Extract product info from a single-item Costco newsletter image.
    """
    # --- Item number ---
    item_no = None
    m = re.search(r"ITEM[#＃\s]*(\d{4,7})(?!\s*/\s*\d)", text, re.IGNORECASE)
    if m:
        item_no = m.group(1)
    if not item_no:
        m = re.search(r"商品[番号No\.#]+\s*[：:]?\s*(\d{4,7})", text)
        if m:
            item_no = m.group(1)

    # --- Validity period ---
    valid_period = _extract_validity(text)

    # --- Original price: "PRICE ¥X,XXX" ---
    original_price = None
    m = re.search(r"PRICE\s*[¥￥]\s*([\d,]+)", text, re.IGNORECASE)
    if m:
        original_price = _clean_number(m.group(1))

    # --- Per-100g pricing: "特別価格 ¥XXX/100g" ---
    per_100g = None
    m = re.search(r"特別価格\s*[¥￥]\s*([\d,]+)\s*/\s*100g", text, re.IGNORECASE)
    if m:
        per_100g = _clean_number(m.group(1))

    # --- Discount amount (multiple patterns) ---
    discount_amount = None
    # Pattern A1: "- ¥300 OFF" or "- ¥300\nOFF" (value before label)
    m = re.search(
        r"[-−▼]\s*[¥￥]\s*([\d,]+)\s*[\s\n]*(?:円\s*)?OFF",
        text, re.IGNORECASE
    )
    if m:
        discount_amount = _clean_number(m.group(1))
    # Pattern A2: "OFF - ¥300" or "OFF ¥300" (label before value — OCR column layout)
    if not discount_amount:
        m = re.search(r"\bOFF\s*[-−▼]?\s*[¥￥]\s*([\d,]+)", text, re.IGNORECASE)
        if m:
            discount_amount = _clean_number(m.group(1))
    # Pattern B: "¥100 OFF" (discount-only, no base price shown)
    # Use [ \t]+ (not \s+) to avoid matching "¥1,398\nOFF" as discount
    if not discount_amount:
        m = re.search(r"[¥￥]\s*([\d,]+)[ \t]+OFF\b", text, re.IGNORECASE)
        if m:
            discount_amount = _clean_number(m.group(1))

    # --- Sale price ---
    # Always take the last ¥XXX in text — that's the final price at the bottom of the card.
    # For per-100g cards, keep the /100g suffix.
    # For discount-only cards (¥XXX OFF, no base price), there is no final price line.
    if per_100g:
        price_str = f"{int(per_100g)}/100g"
    elif discount_amount and not original_price:
        price_str = None  # only discount amount shown, no sale price on card
    else:
        all_prices = re.findall(r"[¥￥]\s*([\d,]+)", text)
        if all_prices:
            n = _clean_number(all_prices[-1])
            price_str = str(int(n)) if n is not None and n == int(n) else (str(n) if n is not None else None)
        else:
            price_str = None

    # --- Product name ---
    item_name = _extract_name_before_item(text)

    notes_parts = []
    if valid_period:
        notes_parts.append(valid_period)

    return {
        "item_no": item_no,
        "item_name": item_name,
        "price": price_str,
        "original_price": original_price,
        "discount_amount": discount_amount,
        "notes": " ".join(notes_parts) if notes_parts else None,
    }


def _clean_number(s: str) -> Optional[float]:
    """Remove commas and convert to float."""
    try:
        return float(s.replace(",", "").replace("，", ""))
    except (ValueError, AttributeError):
        return None
