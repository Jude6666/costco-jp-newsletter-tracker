"""
Parser for Costco Japan online newsletter HTML.

Online emails contain all product data directly in the HTML — no OCR needed.

Table layout (two-column):
    <tr>  <td>badge + JP name + ITEM#84446</td>  <td>badge + JP name + ITEM#84449</td>  </tr>
    <tr>  <td>Price/Off/¥71,980 for 84446</td>   <td>Price/Off/¥39,980 for 84449</td>  </tr>

Single-column items follow the same pattern but with one td per row.

Strategy: parse each ITEM# <td> individually, then find the price <td>
by looking at the same column index in the next <tr>.
"""

import re
from typing import Optional

BADGES = {"HOT BUY", "ONLINE ONLY", "NEW", "LAST CHANCE", "SALE"}


def parse_online_email_html(html: str) -> list[dict]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()

    raw_items: dict[str, dict] = {}  # item_no → best item so far
    seen_ids = set()

    for td in soup.find_all("td"):
        if id(td) in seen_ids:
            continue

        td_text = td.get_text("\n", strip=True)
        if not re.search(r"ITEM\s*#\s*\d{4,}", td_text, re.IGNORECASE):
            continue

        seen_ids.add(id(td))

        item_no, item_name, badge = _parse_name_cell(td_text)
        if not item_no:
            continue

        price_text = _find_price_text(td)
        orig, disc, sale = _parse_price_block(price_text) if price_text else (None, None, None)

        def _to_price_str(v):
            if v is None:
                return None
            return str(int(v)) if v == int(v) else str(v)

        candidate = {
            "item_no": item_no,
            "item_name": item_name,
            "price": _to_price_str(sale),
            "original_price": orig,
            "discount_amount": disc,
            "notes": badge,
            "source": "html",
        }

        # Dedup: keep the entry with the most complete price data
        existing = raw_items.get(item_no)
        if existing is None or _score(candidate) > _score(existing):
            raw_items[item_no] = candidate

    return list(raw_items.values())


def _score(item: dict) -> int:
    """Higher = more complete price data."""
    return (item.get("price") is not None) * 2 + \
           (item.get("original_price") is not None) + \
           (item.get("discount_amount") is not None)


def _parse_name_cell(text: str):
    """Extract (item_no, item_name, badge) from a name <td>."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # Find ITEM# line
    item_line_idx = next(
        (i for i, l in enumerate(lines)
         if re.match(r"ITEM\s*#", l, re.IGNORECASE)),
        None
    )
    if item_line_idx is None:
        return None, None, None

    item_nos = re.findall(r"\d{4,8}", lines[item_line_idx])
    if not item_nos:
        return None, None, None
    item_no = item_nos[0]

    # Only note ONLINE ONLY badge; ignore HOT BUY, NEW, etc.
    badge = "ONLINE ONLY" if any(l == "ONLINE ONLY" for l in lines) else None

    # Name: lines before ITEM# that are not badges
    name_candidates = [
        l for l in lines[:item_line_idx]
        if l not in BADGES and len(l) > 1
    ]
    # Prefer Japanese lines
    jp_lines = [l for l in name_candidates
                if re.search(r"[\u3000-\u9fff\uff00-\uffef]", l)]
    item_name = " ".join(jp_lines[-2:]) if jp_lines else " ".join(name_candidates[-2:])
    item_name = item_name.strip() or None

    return item_no, item_name, badge


def _direct_tds(tr):
    """Return only direct <td> children of a <tr> (skip nested table tds)."""
    return [t for t in tr.children if getattr(t, "name", None) == "td"]


def _find_price_text(td) -> Optional[str]:
    """
    Given a name <td>, find the corresponding price <td>.

    Uses only direct-child tds so nested pricetable inner cells are ignored.
    Two strategies:
    1. Same column index in the next <tr> (two-column row layout)
    2. Next sibling <td> in the same row (inline layout)
    """
    parent_tr = td.find_parent("tr")
    if not parent_tr:
        return None

    # Column index using direct children only
    row_tds = _direct_tds(parent_tr)
    try:
        col_idx = row_tds.index(td)
    except ValueError:
        col_idx = 0

    # Strategy 1: same column in next <tr> (direct children only)
    next_tr = parent_tr.find_next_sibling("tr")
    if next_tr:
        next_tds = _direct_tds(next_tr)
        if col_idx < len(next_tds):
            candidate = next_tds[col_idx].get_text("\n", strip=True)
            if ("¥" in candidate or "Price" in candidate) and \
               not re.search(r"ITEM\s*#\s*\d", candidate, re.IGNORECASE):
                return candidate

    # Strategy 2: next sibling td in the same row
    next_td = td.find_next_sibling("td")
    if next_td:
        candidate = next_td.get_text("\n", strip=True)
        if ("¥" in candidate or "Price" in candidate) and \
           not re.search(r"ITEM\s*#\s*\d", candidate, re.IGNORECASE):
            return candidate

    return None


def _parse_price_block(text: str):
    """
    Parse (original_price, discount_amount, sale_price) from a price <td>.

    Formats:
      Price / ¥ / 89,980 / Off / ¥ / 18,000 / ¥ / 71,980 / Shop Now >
      ¥ / 7,998 / Shop Now >
      ¥ / 900 OFF / Shop Now >
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    nums = []
    has_price = False
    has_off = False
    discount_only = None

    for line in lines:
        if line == "Price":
            has_price = True
        elif line == "Off":
            has_off = True
        elif line == "Shop Now >":
            break
        elif re.match(r"^[\d,]+$", line):
            nums.append(_clean(line))
        elif re.match(r"^[¥￥]$", line):
            pass
        elif re.match(r"^[¥￥]([\d,]+)$", line):
            nums.append(_clean(line[1:]))
        elif re.search(r"([\d,]+)\s+OFF\b", line, re.IGNORECASE):
            m = re.search(r"([\d,]+)\s+OFF\b", line, re.IGNORECASE)
            discount_only = _clean(m.group(1))

    if discount_only and not nums:
        return None, discount_only, None
    if has_price and has_off and len(nums) >= 3:
        return nums[0], nums[1], nums[2]
    if has_price and has_off and len(nums) == 2:
        orig, disc = nums[0], nums[1]
        sale = round(orig - disc, 2) if orig and disc else None
        return orig, disc, sale
    if nums:
        return None, None, nums[0]
    return None, None, None


def _clean(s) -> Optional[float]:
    try:
        return float(str(s).replace(",", "").replace("，", ""))
    except (ValueError, AttributeError):
        return None
