"""Article normalization, canonical URLs, dedup keys, wire detection."""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

# --- Canonical URL ---

_TRACKING_PARAMS = frozenset({
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "utm_cid", "fbclid", "gclid", "mc_cid", "mc_eid", "igshid",
    "ocid", "cmpid", "ref", "ref_src", "ref_url", "src", "source", "smid",
    "taid", "ito", "xtor", "ncid", "s_cid", "cid", "rss", "partner",
    "at_medium", "at_campaign", "_ga", "guccounter", "output",
})

_HOST_STRIP_PREFIXES = ("www.", "m.", "amp.")

_AMP_SUFFIX_RE = re.compile(r"/amp/?$")


def canonical_url(raw_url: str) -> str:
    """Normalize a URL for dedup: strip tracking, www/m/amp, sort params."""
    p = urlparse(raw_url)
    scheme = p.scheme.lower()
    host = p.hostname or ""
    host = host.lower()
    for prefix in _HOST_STRIP_PREFIXES:
        if host.startswith(prefix):
            host = host[len(prefix):]

    port = p.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = host if port is None else f"{host}:{port}"

    path = p.path
    # collapse double slashes
    while "//" in path:
        path = path.replace("//", "/")
    # strip /amp suffix
    path = _AMP_SUFFIX_RE.sub("", path)
    # strip trailing slash (except root)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # filter query params
    qs = parse_qs(p.query, keep_blank_values=True)
    filtered = {k: v for k, v in qs.items() if k.lower() not in _TRACKING_PARAMS}
    # remove amp=1
    filtered.pop("amp", None)
    sorted_qs = urlencode(sorted(filtered.items()), doseq=True) if filtered else ""

    return urlunparse((scheme, netloc, path, "", sorted_qs, ""))


def url_key(canon: str) -> bytes:
    return hashlib.sha1(canon.encode("utf-8", errors="replace")).digest()


# --- Title normalization ---

_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_WS_RE = re.compile(r"\s+")
_SUFFIX_RE = re.compile(r"\s*[\|–—-]\s+.{1,30}$")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def clean_title(raw: str, source_name: str = "") -> str:
    """Strip HTML, unescape, collapse whitespace, strip trailing site suffix."""
    t = html.unescape(raw)
    t = _TAG_RE.sub("", t)
    t = _MULTI_WS_RE.sub(" ", t).strip()
    t = unicodedata.normalize("NFKC", t)
    # strip trailing suffix like " - BBC News" or " | Reuters"
    m = _SUFFIX_RE.search(t)
    if m:
        suffix = m.group().strip().lstrip("|–—- ").strip()
        if source_name and _similar_tokens(suffix, source_name):
            t = t[: m.start()].strip()
        elif len(suffix) < 30:
            # generic strip if short
            t = t[: m.start()].strip()
    return t


def _similar_tokens(a: str, b: str) -> bool:
    at = set(a.lower().split())
    bt = set(b.lower().split())
    if not at or not bt:
        return False
    return len(at & bt) / max(len(at), len(bt)) > 0.3


def norm_title_for_key(title: str) -> str:
    t = title.casefold()
    t = _PUNCT_RE.sub("", t)
    t = _MULTI_WS_RE.sub(" ", t).strip()
    return t


def title_key(title: str) -> bytes:
    return hashlib.sha1(norm_title_for_key(title).encode("utf-8")).digest()


# --- Summary ---

def clean_summary(raw: str | None, title: str = "") -> str | None:
    if not raw:
        return None
    s = html.unescape(raw)
    s = _TAG_RE.sub("", s)
    s = _MULTI_WS_RE.sub(" ", s).strip()
    if len(s) > 600:
        # truncate at word boundary
        cut = s[:600].rfind(" ")
        s = s[:cut] if cut > 0 else s[:600]
    # drop if same as title
    if norm_title_for_key(s) == norm_title_for_key(title):
        return None
    return s or None


# --- Date handling ---

import calendar
import time
from email.utils import parsedate_tz, mktime_tz


def parse_published(
    entry_published_parsed: tuple | None,
    entry_updated_parsed: tuple | None,
    now: float,
) -> tuple[int, bool]:
    """Return (epoch_int, is_backfill)."""
    parsed = entry_published_parsed or entry_updated_parsed
    if parsed:
        try:
            epoch = int(calendar.timegm(parsed[:9]))
        except (ValueError, TypeError, OverflowError):
            return int(now), False
        # future by >10 min -> clamp
        if epoch > now + 600:
            return int(now), False
        # older than 72h and first seen now -> backfill
        if epoch < now - 72 * 3600:
            return epoch, True
        return epoch, False
    return int(now), False


# --- Wire credit detection ---

_WIRE_PATTERNS = [
    (re.compile(r"\(AP\)|\bAssociated Press\b|/AP\b", re.I), "ap"),
    (re.compile(r"\(Reuters\)|\bReuters\b", re.I), "reuters"),
    (re.compile(r"\(AFP\)|\bAgence France[- ]Presse\b|/AFP\b", re.I), "afp"),
]


def detect_wire_credit(title: str, summary: str | None) -> str | None:
    text = f"{title} {summary or ''}"
    for pat, wire in _WIRE_PATTERNS:
        if pat.search(text):
            return wire
    return None


# --- Full normalize_item ---

def normalize_item(
    entry: dict,
    feed_source_id: str,
    feed_source_name: str,
    feed_owner_group: str,
    feed_state_affiliated: bool,
    feed_wire_syndicated: bool,
    feed_id: int,
    now: float,
) -> dict | None:
    """Normalize a feedparser entry into an article dict ready for DB."""
    raw_url = entry.get("link") or entry.get("id", "")
    if not raw_url or not raw_url.startswith("http"):
        guid = entry.get("id", "")
        if guid.startswith("http"):
            raw_url = guid
        else:
            return None

    canon = canonical_url(raw_url)
    ukey = url_key(canon)
    raw_title = entry.get("title", "")
    if not raw_title:
        return None
    title = clean_title(raw_title, feed_source_name)
    if not title:
        return None
    tkey = title_key(title)

    raw_summary = entry.get("summary", entry.get("description", ""))
    summary = clean_summary(raw_summary, title)

    pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    upd_parsed = entry.get("updated_parsed")
    published_at, backfill = parse_published(pub_parsed, upd_parsed, now)

    wire = detect_wire_credit(title, summary)
    if wire:
        origin = f"wire:{wire}"
    else:
        origin = f"owner:{feed_owner_group}"

    return {
        "feed_id": feed_id,
        "source_id": feed_source_id,
        "url": raw_url,
        "canon_url": canon,
        "url_key": ukey,
        "title": title,
        "title_key": tkey,
        "summary": summary,
        "published_at": published_at,
        "first_seen_at": int(now),
        "wire_origin": wire,
        "origin_key": origin,
        "backfill": int(backfill),
    }
