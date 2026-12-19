"""Merge research/feeds_*.json + X handles into data/sources.json and load into DB."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from sitrep.db import Database

# --- Region mapping from research JSON names to ARCHITECTURE codes ---

REGION_MAP = {
    "global": "GLOBAL",
    "europe": "EU",
    "mena": "MENA",
    "africa": "AFR",
    "latam": "LATAM",
    "north_america": "NA",
    "russia_central_asia": "RU-CIS",
}

# asia_pacific needs country-level disambiguation
_EASIA_COUNTRIES = {"JP", "CN", "KR", "HK", "TW", "MN"}
_SEASIA_COUNTRIES = {"TH", "PH", "MY", "MM", "ID", "VN", "SG", "KH", "LA", "BN"}
_SASIA_COUNTRIES = {"IN", "PK", "BD", "NP", "LK", "AF"}
_OCEANIA_COUNTRIES = {"AU", "NZ", "FJ", "PG", "WS", "TO"}


def map_region(raw_region: str, country: str) -> str:
    if raw_region in REGION_MAP:
        return REGION_MAP[raw_region]
    if raw_region == "asia_pacific":
        c = country.upper()
        if c in _EASIA_COUNTRIES:
            return "EASIA"
        if c in _SEASIA_COUNTRIES:
            return "SEASIA"
        if c in _SASIA_COUNTRIES:
            return "SASIA"
        if c in _OCEANIA_COUNTRIES:
            return "OCEANIA"
        return "EASIA"
    return "GLOBAL"


# --- Owner group derivation ---

_OWNER_PATTERNS = [
    (r"bbc", "bbc"),
    (r"france\s?24", "france24"),
    (r"\bdw\b|deutsche welle", "dw"),
    (r"guardian", "guardian"),
    (r"sky news", "sky_news"),
    (r"\bcbc\b", "cbc"),
    (r"abc australia", "abc_au"),
    (r"\bscmp\b|south china morning", "scmp"),
    (r"\bcna\b|channel\s?news\s?asia", "cna"),
    (r"straits times", "straits_times"),
    (r"\bsmh\b|sydney morning", "smh"),
    (r"times of india", "times_of_india"),
    (r"hindustan times", "hindustan_times"),
    (r"\bthe hindu\b", "the_hindu"),
    (r"indian express", "indian_express"),
    (r"\brfi\b", "rfi"),
    (r"euronews", "euronews"),
    (r"rt\s", "rt"),
    (r"\btass\b", "tass"),
    (r"xinhua", "xinhua"),
    (r"global times", "global_times"),
    (r"\bcgtn\b", "cgtn"),
    (r"jerusalem post", "jpost"),
    (r"yonhap", "yonhap"),
    (r"france24", "france24"),
    (r"independent", "independent"),
    (r"le monde", "le_monde"),
    (r"the local", "the_local"),
    (r"\brnz\b", "rnz"),
    (r"un news", "un_news"),
    (r"al jazeera", "aljazeera"),
    (r"cnbc", "cnbc"),
]


def derive_owner_group(name: str, url: str) -> str:
    """Derive owner_group from feed name or URL."""
    text = f"{name} {url}".lower()
    for pat, group in _OWNER_PATTERNS:
        if re.search(pat, text, re.I):
            return group
    # fallback: domain second-level
    from urllib.parse import urlparse
    parsed = urlparse(url)
    host = parsed.hostname or ""
    parts = host.split(".")
    if len(parts) >= 2:
        return parts[-2]
    return name.lower().replace(" ", "_")[:30]


# --- Source ID derivation ---

def derive_source_id(name: str, url: str) -> str:
    """Generate a unique source ID from feed name."""
    sid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return sid[:60]


# --- Classify feed kind ---

def classify_kind(feed: dict) -> str:
    fmt = feed.get("format", "rss").lower()
    cat = feed.get("category", "").lower()
    url = feed.get("url", "").lower()
    if fmt in ("geojson", "json") and cat in ("hazard", "cyber", "aviation", "health",
                                                "nuclear", "infra_status", "government",
                                                "markets", "firehose"):
        # check if it's a structured alert
        if any(k in url for k in ("earthquake.usgs.gov", "api.weather.gov", "gdacs.org",
                                   "cisa.gov", "tsunami.gov", "swpc.noaa.gov", "who.int",
                                   "gdeltproject.org", "faa.gov", "ioda", "eonet",
                                   "volcanoes.usgs.gov")):
            return "json_alert"
    if fmt == "atom":
        if any(k in url for k in ("tsunami.gov",)):
            return "json_alert"
        return "atom"
    return "rss"


# --- Interval clamps from tier ---

def interval_for_feed(feed: dict, tier: int) -> dict:
    poll_s = feed.get("poll_seconds")
    # alert feeds have specific intervals
    url = feed.get("url", "").lower()
    if any(k in url for k in ("earthquake.usgs.gov",)):
        return {"min_s": 60, "max_s": 300, "interval_s": poll_s or 120}
    if "api.weather.gov" in url:
        return {"min_s": 120, "max_s": 600, "interval_s": poll_s or 300}
    if "gdacs.org" in url:
        return {"min_s": 300, "max_s": 1200, "interval_s": poll_s or 600}
    if "cisa.gov" in url:
        return {"min_s": 3600, "max_s": 7200, "interval_s": poll_s or 3600}

    # tier-based for news
    intervals = {
        1: (90, 600, 180),
        2: (180, 1200, 300),
        3: (300, 1800, 600),
        4: (600, 3600, 1200),
    }
    min_s, max_s, start_s = intervals.get(tier, (300, 1800, 600))
    if poll_s:
        start_s = max(min_s, min(max_s, poll_s))
    return {"min_s": min_s, "max_s": max_s, "interval_s": start_s}


# --- X handles from x_ingestion.md ---

X_HANDLES = [
    {"handle": "Reuters", "tag": "WIRE", "tier": 1, "owner_group": "reuters"},
    {"handle": "AP", "tag": "WIRE", "tier": 1, "owner_group": "ap"},
    {"handle": "AFP", "tag": "WIRE", "tier": 1, "owner_group": "afp"},
    {"handle": "BBCBreaking", "tag": "WIRE", "tier": 1, "owner_group": "bbc"},
    {"handle": "WhiteHouse", "tag": "OFFICIAL", "tier": 1, "owner_group": "whitehouse"},
    {"handle": "CISAgov", "tag": "OFFICIAL", "tier": 1, "owner_group": "cisa"},
    {"handle": "USGS_Quakes", "tag": "OFFICIAL", "tier": 1, "owner_group": "usgs"},
    {"handle": "NWS", "tag": "OFFICIAL", "tier": 1, "owner_group": "nws"},
    {"handle": "BNONews", "tag": "AGG", "tier": 2, "owner_group": "bnonews"},
    {"handle": "spectatorindex", "tag": "AGG", "tier": 4, "owner_group": "spectatorindex"},
    {"handle": "sentdefender", "tag": "OSINT", "tier": 4, "owner_group": "sentdefender"},
    {"handle": "Faytuks", "tag": "OSINT", "tier": 4, "owner_group": "faytuks"},
    {"handle": "OSINTdefender", "tag": "OSINT", "tier": 4, "owner_group": "osintdefender"},
    {"handle": "IntelCrab", "tag": "OSINT", "tier": 4, "owner_group": "intelcrab"},
]

# GDELT lane queries
GDELT_QUERIES = [
    "sourcelang:eng (explosion OR earthquake OR attack OR evacuation)",
    "sourcelang:eng (shooting OR missile OR tsunami OR coup)",
    "sourcelang:eng sourcecountry:US (breaking OR emergency)",
    "sourcelang:eng sourcecountry:UA (attack OR strike OR offensive)",
    "sourcelang:eng sourcecountry:IL (attack OR strike OR rocket)",
    "sourcelang:eng (nuclear OR radiation OR chemical)",
    "sourcelang:eng (pandemic OR outbreak OR epidemic)",
    "sourcelang:eng (cyberattack OR ransomware OR breach)",
]


def build_sources(research_dir: Path) -> List[dict]:
    """Merge all research/feeds_*.json + X handles into source list."""
    sources = []
    seen_urls = set()
    seen_ids = set()

    # Load all feeds_*.json
    for path in sorted(research_dir.glob("feeds_*.json")):
        try:
            feeds = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        for feed in feeds:
            url = feed.get("url", "")
            if url in seen_urls:
                continue
            seen_urls.add(url)

            name = feed.get("name", "")
            country = feed.get("country", "XX")
            raw_region = feed.get("region", "global")
            region = map_region(raw_region, country)
            tier = feed.get("tier", 3)
            state_media = feed.get("state_media", False)

            owner_group = derive_owner_group(name, url)
            source_id = derive_source_id(name, url)

            # ensure unique id
            base_id = source_id
            counter = 2
            while source_id in seen_ids:
                source_id = f"{base_id}_{counter}"
                counter += 1
            seen_ids.add(source_id)

            kind = classify_kind(feed)
            intervals = interval_for_feed(feed, tier)
            category = feed.get("category", None)
            lang = feed.get("lang", "en")

            # determine class
            source_class = "news"
            if kind == "json_alert":
                source_class = "primary_alert"
            elif category in ("government",) and tier <= 1:
                source_class = "official"

            sources.append({
                "id": source_id,
                "name": name,
                "url": url,
                "owner_group": owner_group,
                "country": country,
                "region": region,
                "tier": tier,
                "state_affiliated": state_media,
                "state_country": country if state_media else None,
                "wire_syndicated": False,
                "class": source_class,
                "lang": lang,
                "kind": kind,
                "category_hint": category,
                "intervals": intervals,
            })

    # Add X handles (A3)
    for xh in X_HANDLES:
        handle = xh["handle"]
        source_id = f"x:{handle.lower()}"
        if source_id in seen_ids:
            continue
        seen_ids.add(source_id)

        # owner_group: official accounts map to outlet
        og = xh["owner_group"]

        # class per A3
        tag = xh["tag"]
        if tag in ("WIRE", "OFFICIAL"):
            sc = "x_official"
        else:
            sc = "x"

        sources.append({
            "id": source_id,
            "name": f"X: @{handle}",
            "url": f"https://x.com/{handle}",
            "owner_group": og,
            "country": "US",
            "region": "GLOBAL",
            "tier": xh["tier"],
            "state_affiliated": False,
            "state_country": None,
            "wire_syndicated": False,
            "class": sc,
            "lang": "en",
            "kind": "x",
            "category_hint": None,
            "intervals": {"min_s": 120, "max_s": 300, "interval_s": 120},
        })

    # Add GDELT lanes
    for i, query in enumerate(GDELT_QUERIES):
        source_id = f"gdelt:lane_{i}"
        if source_id in seen_ids:
            continue
        seen_ids.add(source_id)
        base_url = (
            "https://api.gdeltproject.org/api/v2/doc/doc"
            f"?query={query}&mode=artlist&format=json&maxrecords=50"
            "&timespan=15min&sort=datedesc"
        )
        sources.append({
            "id": source_id,
            "name": f"GDELT Lane {i}",
            "url": base_url,
            "owner_group": f"gdelt_lane_{i}",
            "country": "XX",
            "region": "GLOBAL",
            "tier": 4,
            "state_affiliated": False,
            "state_country": None,
            "wire_syndicated": False,
            "class": "gdelt",
            "lang": "en",
            "kind": "json_alert",
            "category_hint": "firehose",
            "intervals": {"min_s": 900, "max_s": 1800, "interval_s": 900},
        })

    return sources


def save_sources_json(sources: List[dict], output_path: Path) -> None:
    """Write sources to data/sources.json."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(sources, indent=1))


def load_sources_into_db(sources: List[dict], db: Database) -> None:
    """Load sources and feeds into the database (sync, for startup)."""
    def _load(conn) -> None:
        for src in sources:
            conn.execute(
                "INSERT OR REPLACE INTO sources(id, name, owner_group, country, region,"
                " tier, state_affiliated, state_country, wire_syndicated, class, lang)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    src["id"], src["name"], src["owner_group"], src["country"],
                    src["region"], src["tier"], int(src.get("state_affiliated", False)),
                    src.get("state_country"), int(src.get("wire_syndicated", False)),
                    src["class"], src.get("lang", "en"),
                ),
            )

            # Insert feed row (skip X handles - they don't have feed URLs in the same way)
            if src.get("kind") != "x":
                intervals = src.get("intervals", {})
                conn.execute(
                    "INSERT OR IGNORE INTO feeds(source_id, url, kind, category_hint,"
                    " min_s, max_s, interval_s, state, enabled)"
                    " VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        src["id"], src["url"], src.get("kind", "rss"),
                        src.get("category_hint"),
                        intervals.get("min_s"), intervals.get("max_s"),
                        intervals.get("interval_s"),
                        "active", 1,
                    ),
                )
        conn.commit()

    db.run_sync(_load)


def seed(research_dir: Path, data_dir: Path, db: Database) -> int:
    """Full seed: build sources, save JSON, load into DB. Returns count."""
    sources = build_sources(research_dir)
    save_sources_json(sources, data_dir / "sources.json")
    load_sources_into_db(sources, db)
    return len(sources)
