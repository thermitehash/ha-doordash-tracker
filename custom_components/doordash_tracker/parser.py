"""Pure parsing helpers for DoorDash tracking pages (no Home Assistant imports)."""
from __future__ import annotations

import html
import re

CODE_RE = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
# SMS texts often carry a short link (https://drd.sh/<id>) that redirects to
# the tracking page.
SHORT_LINK_RE = re.compile(r"(?:https?://)?drd\.sh/[A-Za-z0-9_-]+", re.I)
# Orders placed on a merchant's order.online site (e.g. Starbucks) track at
# https://order.online/orders/<order UUID>/track. That UUID is an order ID, not
# a Drive urlCode, and the page is a different one.
ORDER_ONLINE_RE = re.compile(
    r"order\.online/orders/(" + CODE_RE.pattern + r")", re.I
)
PAGE_CODE_RE = re.compile(
    r"urlCode(?:=|\\?[\"']\s*:\s*\\?[\"'])(" + CODE_RE.pattern + r")"
)
LABELS = {1: "CONFIRMED", 2: "TO THE STORE", 3: "ON THE WAY", 4: "DELIVERED"}

STATE_IDLE = "idle"
STATE_ERROR = "error"

# Unverified against a real page: labels and JSON keys DoorDash might use for
# the drop-off address. Replace with the real ones once a page is captured.
ADDRESS_LABEL_RE = re.compile(
    r"^(?:delivery address|delivering to|deliver to|drop[- ]?off(?: address| location)?)"
    r"\s*[:\-]?\s*(.*)$",
    re.I,
)
# order.online pages: <span data-testid="address-text" aria-label="<address>">
ADDRESS_ATTR_RE = re.compile(
    r'data-testid="address-text"[^>]*?aria-label="([^"]{5,200})"'
)
# order.online pages embed delivery times as UTC ISO timestamps in escaped
# JSON, e.g. \"estimatedDeliveryTime\":\"2026-01-01T16:36:54Z\".
_TS = r'\\?"\s*:\s*\\?"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z)'
ETA_KEYS = ("estimatedDeliveryTime", "maxEstimatedDeliveryTime", "minEstimatedDeliveryTime")
ETA_JSON_RES = [re.compile(r"\b" + key + _TS) for key in ETA_KEYS]
DELIVERED_JSON_RE = re.compile(r"\bactualDeliveryTime" + _TS)
STEP_RE = re.compile(r"Step\s+(\d)\s+out\s+of\s+(\d)")
ADDRESS_JSON_RE = re.compile(
    r'"(?:printableAddress|formattedAddress|dropoffAddress|deliveryAddress)"\s*:\s*"([^"]{5,200})"'
)


def extract_order_online(value: str | None) -> str | None:
    """Return the order UUID from an order.online tracking URL, if present."""
    if not value:
        return None
    match = ORDER_ONLINE_RE.search(value)
    return match.group(1).lower() if match else None


def extract_code(value: str | None) -> str | None:
    """Return the Drive urlCode UUID from a full tracking URL or a bare code.

    An order.online URL's UUID is an order ID, not a urlCode, so it is ignored.
    """
    if not value or extract_order_online(value):
        return None
    match = CODE_RE.search(value)
    return match.group(0).lower() if match else None


def extract_short_link(value: str | None) -> str | None:
    """Return the first drd.sh short link in the text, as an https URL."""
    if not value:
        return None
    match = SHORT_LINK_RE.search(value)
    if not match:
        return None
    link = match.group(0)
    return link if link.lower().startswith("http") else f"https://{link}"


def extract_code_from_page(raw: str) -> str | None:
    """Return the urlCode named in page HTML (a link or embedded JSON)."""
    match = PAGE_CODE_RE.search(raw or "")
    return match.group(1).lower() if match else None


def tracking_url(code: str) -> str:
    """Build the minimal tracking URL (strips device/consumer IDs)."""
    return f"https://www.doordash.com/orders/drive?urlCode={code}"


def order_online_url(order_id: str) -> str:
    """Build the minimal order.online tracking URL (strips device/consumer IDs)."""
    return f"https://order.online/orders/{order_id}/track"


def page_summary(raw: str, limit: int = 1500) -> str:
    """Describe a fetched page for debug logs, without dumping all of it."""
    raw = raw or ""
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    scripts = re.findall(r'(?i)<script[^>]*\bid="([^"]+)"', raw)
    text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()
    return (
        f"{len(raw)} bytes; title={_clean(title.group(1)) if title else ''!r}; "
        f"script ids={scripts[:10]}; visible text={text[:limit]!r}"
    )


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" ,")[:200]


def extract_destination(raw: str, segments: list[str]) -> str:
    """Return the drop-off address shown on the page, or "" if none is found.

    Looks for a text node labelled like "Delivery address" (the address is the
    rest of that node or the next one), then for an address field in embedded
    JSON.
    """
    match = ADDRESS_ATTR_RE.search(raw)
    if match:
        return _clean(html.unescape(match.group(1)))
    for i, seg in enumerate(segments):
        match = ADDRESS_LABEL_RE.match(seg)
        if not match:
            continue
        rest = match.group(1).strip()
        if rest:
            return _clean(rest)
        if i + 1 < len(segments):
            return _clean(segments[i + 1])
    match = ADDRESS_JSON_RE.search(raw)
    if match:
        try:
            value = match.group(1).encode().decode("unicode_escape")
        except UnicodeDecodeError:
            value = match.group(1)
        return _clean(html.unescape(value))
    return ""


def extract_eta_utc(raw: str) -> str:
    """Return the estimated delivery time (UTC ISO string) from embedded JSON, or ""."""
    for regex in ETA_JSON_RES:
        match = regex.search(raw or "")
        if match:
            return match.group(1)
    return ""


def parse(raw: str) -> dict | None:
    """Parse tracking-page HTML. Returns None if no step indicator is found."""
    text = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    segments = [
        s for s in (re.sub(r"\s+", " ", html.unescape(t)).strip()
                    for t in re.split(r"<[^>]+>", text))
        if s
    ]
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    flat = re.sub(r"\s+", " ", text)

    step_match = STEP_RE.search(flat)
    if not step_match:
        return None
    step = int(step_match.group(1))
    total = int(step_match.group(2)) or 4
    if total != 4:  # normalize if DoorDash changes the step count
        step = max(1, min(4, round(step * 4 / total)))

    # Some pages repeat the step text ("Step 3 out of 4 : Step 3 out of 4 ...").
    after = flat[step_match.end():]
    repeat = re.match(r"\s*[:\-]?\s*" + STEP_RE.pattern, after)
    if repeat:
        after = after[repeat.end():]
    detail_match = re.match(r"\s*[:\-]?\s*([A-Z][^.!]{4,150}[.!])", after)
    detail = detail_match.group(1).strip() if detail_match else ""
    detail_low = detail.lower()

    label = LABELS.get(step, "DOORDASH")
    if step < 4 and ("arriving" in detail_low or "almost there" in detail_low):
        label = "ARRIVING NOW"
    if "delivered" in detail_low or DELIVERED_JSON_RE.search(raw):
        step, label = 4, "DELIVERED"

    eta = ""
    clock = re.search(r"\b(\d{1,2}:\d{2})\s*([AaPp][Mm])\b", flat)
    if clock:
        eta = f"{clock.group(1)} {clock.group(2).upper()}"
    else:
        minutes = re.search(r"\b(\d{1,3})\s*(?:-\s*\d{1,3}\s*)?min", flat, re.I)
        if minutes:
            eta = f"{minutes.group(1)} MIN"

    return {
        "state": str(step),
        "label": label,
        "detail": detail[:200],
        "eta": eta,
        # UTC; the caller turns it into a local clock time and replaces eta.
        "eta_utc": extract_eta_utc(raw),
        "destination": extract_destination(raw, segments),
    }
