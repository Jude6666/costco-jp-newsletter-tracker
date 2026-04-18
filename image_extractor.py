"""
Extracts product images from Costco email HTML bodies.

Costco newsletters embed product images as:
  1. Inline CID images (cid:xxx referenced in HTML <img src="cid:xxx">)
  2. External HTTP image URLs linked in the HTML

This module collects all images from an email and returns them
as raw bytes ready for the OCR processor.
"""

import base64
import re
from typing import Optional
import requests

# Timeout for downloading external images
HTTP_TIMEOUT = 15


def get_images_from_email(parts: list[dict], service=None,
                          message_id: str = "") -> list[dict]:
    """
    Given the parsed MIME parts of an email, collect all product images.

    Returns list of dicts:
        {bytes: <raw image bytes>, mime_type: str, source: str}
    """
    # Build CID -> image_part map for inline images
    cid_map: dict[str, dict] = {}
    image_parts: list[dict] = []
    html_body: str = ""

    for part in parts:
        if part["type"] == "html":
            html_body = part["data"]
        elif part["type"] == "image":
            if part["cid"]:
                cid_map[part["cid"]] = part
            image_parts.append(part)

    images = []

    # 1. Resolve inline CID images referenced in HTML
    if html_body:
        cid_refs = re.findall(r'src=["\']cid:([^"\']+)["\']', html_body,
                              re.IGNORECASE)
        for cid in cid_refs:
            part = cid_map.get(cid)
            if part:
                img_bytes = _decode_part(part, service, message_id)
                if img_bytes:
                    images.append({
                        "bytes": img_bytes,
                        "mime_type": part["mime_type"],
                        "source": f"cid:{cid}",
                    })

        # 2. Collect external HTTP image URLs from HTML
        external_urls = _extract_image_urls(html_body)
        for url in external_urls:
            img_bytes = _download_url(url)
            if img_bytes:
                images.append({
                    "bytes": img_bytes,
                    "mime_type": _guess_mime(url),
                    "source": url,
                })

    # 3. Image attachments not referenced as CID
    resolved_cids = {p["cid"] for p in image_parts if p["cid"]} & \
                    set(re.findall(r'src=["\']cid:([^"\']+)["\']',
                                   html_body, re.IGNORECASE))
    for part in image_parts:
        if part["cid"] and part["cid"] in resolved_cids:
            continue  # already handled above
        img_bytes = _decode_part(part, service, message_id)
        if img_bytes:
            images.append({
                "bytes": img_bytes,
                "mime_type": part["mime_type"],
                "source": part.get("filename") or f"attachment:{part['part_id']}",
            })

    return images


def _decode_part(part: dict, service, message_id: str) -> Optional[bytes]:
    """Decode image bytes from a MIME part (handles both inline and attachment)."""
    if part.get("data"):
        try:
            return base64.urlsafe_b64decode(part["data"])
        except Exception:
            return None

    if part.get("attachment_id") and service and message_id:
        # Import here to avoid circular import
        from gmail_client import download_attachment
        return download_attachment(service, message_id, part["attachment_id"])

    return None


def _extract_image_urls(html: str) -> list[str]:
    """
    Extract product image URLs from Costco email HTML.

    Costco Japan product images follow the pattern:
        .../s{item_no}.jpg  (e.g. s82396.jpg, s577344.jpg)

    We prioritise these and fall back to other JPGs only if none found.
    This reduces per-email image count from ~135 → ~30, saving Vision API quota.
    """
    all_urls = re.findall(
        r'<img[^>]+src=["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    )

    product_urls = []   # high-confidence product images  (s{digits}.jpg)
    fallback_urls = []  # other images as fallback

    for url in all_urls:
        if not url.startswith("http"):
            continue

        lower = url.lower().split("?")[0]

        # Skip tracking pixels, spacers, known non-product files
        if any(skip in lower for skip in [
            "pixel", "track", "beacon", "spacer", "1x1",
            "clear.gif", "blank.gif", "transparent",
            "logo", "head", "banner", "footer", "button",
            "icon", "arrow", "bg_", "background",
        ]):
            continue

        # Third-party tracking URLs (mi.pbz.jp etc.)
        if "costcojapan.jp" not in lower and "costco.co.jp" not in lower:
            continue

        # Costco product image pattern: s{digits}.jpg or s{digits}_1.jpg
        # s{digits}.jpg   = product photo only (no price text)
        # s{digits}_1.jpg = price card image (has price/discount text for OCR)
        filename = lower.rsplit("/", 1)[-1]
        if re.match(r"s\d{4,7}(?:_\d+)?\.jpe?g$", filename):
            product_urls.append(url)
        else:
            fallback_urls.append(url)

    # Use product images if found, otherwise fall back to all Costco images
    chosen = product_urls if product_urls else fallback_urls

    # Deduplicate while preserving order
    seen = set()
    result = []
    for url in chosen:
        if url not in seen:
            seen.add(url)
            result.append(url)

    print(f"[ImageExtractor] {len(result)} product images "
          f"({len(product_urls)} product + {len(fallback_urls)} other, "
          f"kept {'product only' if product_urls else 'fallback'})")
    return result


def _download_url(url: str) -> Optional[bytes]:
    """Download an image from a URL, return bytes or None on failure."""
    try:
        resp = requests.get(url, timeout=HTTP_TIMEOUT,
                            headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "")
        if "image" not in content_type and len(resp.content) < 100:
            return None
        return resp.content
    except Exception as e:
        print(f"[ImageExtractor] Failed to download {url}: {e}")
        return None


def _guess_mime(url: str) -> str:
    """Guess MIME type from URL extension."""
    lower = url.lower().split("?")[0]
    if lower.endswith(".png"):
        return "image/png"
    if lower.endswith(".gif"):
        return "image/gif"
    if lower.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"
