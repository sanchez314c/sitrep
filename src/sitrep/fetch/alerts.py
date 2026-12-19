"""Alert feed adapters: USGS, NWS, GDACS, CISA KEV, Tsunami, NHC,
SWPC, WHO DON, GDELT, statuspage RSS, FAA, IODA, EONET, Volcano."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional
from xml.etree import ElementTree

import feedparser

from sitrep.severity import (
    cisa_kev_severity, gdacs_severity, nws_severity, usgs_severity,
)


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# --- USGS GeoJSON ---

def parse_usgs_geojson(data: dict) -> List[dict]:
    """Parse USGS earthquake GeoJSON into alert events."""
    events = []
    for feat in data.get("features", []):
        props = feat.get("properties", {})
        geom = feat.get("geometry", {})
        coords = geom.get("coordinates", [0, 0, 0])
        mag = _safe_float(props.get("mag"))
        pager = props.get("alert")  # green/yellow/orange/red
        sev = usgs_severity(mag, pager)
        events.append({
            "alert_id": feat.get("id", ""),
            "type": "quake",
            "title": props.get("title", f"M{mag} Earthquake"),
            "severity": sev,
            "url": props.get("url"),
            "at": int(_safe_float(props.get("time", 0)) / 1000),
            "fields": {
                "mag": mag,
                "place": props.get("place"),
                "pager": pager,
                "tsunami": props.get("tsunami", 0),
                "sig": props.get("sig"),
                "lat": coords[1] if len(coords) > 1 else None,
                "lon": coords[0] if len(coords) > 0 else None,
                "depth_km": coords[2] if len(coords) > 2 else None,
            },
        })
    return events


# --- NWS GeoJSON ---

def parse_nws_alerts(data: dict) -> List[dict]:
    events = []
    for feat in data.get("features", []):
        props = feat.get("properties", {})
        sev_str = props.get("severity", "")
        event_name = props.get("event", "")
        headline = props.get("headline", "")
        sev = nws_severity(sev_str, event_name, headline)
        events.append({
            "alert_id": props.get("@id", props.get("id", "")),
            "type": "nws",
            "title": headline or event_name,
            "severity": sev,
            "url": props.get("@id"),
            "at": 0,  # will be set from sent/effective
            "fields": {
                "event": event_name,
                "severity": sev_str,
                "urgency": props.get("urgency"),
                "certainty": props.get("certainty"),
                "area": props.get("areaDesc", ""),
                "expires": props.get("expires"),
            },
        })
    return events


# --- GDACS RSS ---

_GDACS_NS = {"gdacs": "http://www.gdacs.org", "geo": "http://www.w3.org/2003/01/geo/wgs84_pos#"}


def parse_gdacs_rss(body: bytes) -> List[dict]:
    events = []
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return events
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        alert_level = (item.findtext("gdacs:alertlevel", namespaces=_GDACS_NS) or
                       item.findtext("{http://www.gdacs.org}alertlevel") or "Green")
        event_type = (item.findtext("gdacs:eventtype", namespaces=_GDACS_NS) or
                      item.findtext("{http://www.gdacs.org}eventtype") or "")
        country = (item.findtext("gdacs:country", namespaces=_GDACS_NS) or
                   item.findtext("{http://www.gdacs.org}country") or "")
        sev = gdacs_severity(alert_level)
        events.append({
            "alert_id": link or title,
            "type": "gdacs",
            "title": title,
            "severity": sev,
            "url": link,
            "at": 0,
            "fields": {
                "alert_level": alert_level,
                "event_type": event_type,
                "country": country,
            },
        })
    return events


# --- CISA KEV ---

def parse_cisa_kev(data: dict, known_cves: set[str] | None = None) -> List[dict]:
    events = []
    known = known_cves or set()
    for vuln in data.get("vulnerabilities", []):
        cve = vuln.get("cveID", "")
        if cve in known:
            continue
        ransomware = vuln.get("knownRansomwareCampaignUse")
        vendor = vuln.get("vendorProject")
        sev = cisa_kev_severity(ransomware, vendor)
        events.append({
            "alert_id": cve,
            "type": "cyber",
            "title": f"{cve}: {vuln.get('vulnerabilityName', '')}",
            "severity": sev,
            "url": f"https://nvd.nist.gov/vuln/detail/{cve}",
            "at": 0,
            "fields": {
                "cve": cve,
                "vendor": vendor,
                "product": vuln.get("product"),
                "ransomware": ransomware,
                "due_date": vuln.get("dueDate"),
                "date_added": vuln.get("dateAdded"),
            },
        })
    return events


# --- Tsunami Atom ---

def parse_tsunami_atom(body: bytes) -> List[dict]:
    events = []
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return events
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("atom:entry", ns):
        title = (entry.findtext("atom:title", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link", ns)
        link = link_el.get("href", "") if link_el is not None else ""
        updated = (entry.findtext("atom:updated", namespaces=ns) or "").strip()
        summary = (entry.findtext("atom:summary", namespaces=ns) or "").strip()
        # determine severity from title keywords
        title_up = title.upper()
        if "WARNING" in title_up:
            sev = 4
        elif "ADVISORY" in title_up or "WATCH" in title_up:
            sev = 3
        else:
            sev = 1
        events.append({
            "alert_id": link or title,
            "type": "tsunami",
            "title": title,
            "severity": sev,
            "url": link,
            "at": 0,
            "fields": {"summary": summary[:600]},
        })
    return events


# --- SWPC ---

def parse_swpc_alerts(data: list) -> List[dict]:
    events = []
    for item in data[:20]:  # latest 20
        product_id = item.get("product_id", "")
        message = item.get("message", "")
        issue = item.get("issue_datetime", "")
        # extract first line as title
        title = message.split("\n")[0][:200] if message else product_id
        sev = 1
        # K-index based: K>=7 -> 3, K>=8 -> 4
        k_match = re.search(r"Kp\s*=?\s*(\d)", message)
        if k_match:
            k = int(k_match.group(1))
            if k >= 8:
                sev = 4
            elif k >= 7:
                sev = 3
            elif k >= 5:
                sev = 2
        events.append({
            "alert_id": product_id,
            "type": "space",
            "title": title,
            "severity": sev,
            "url": None,
            "at": 0,
            "fields": {"message": message[:600]},
        })
    return events


def parse_swpc_scales(data: dict) -> List[dict]:
    events = []
    current = data.get("0", {})
    for scale_type in ("R", "S", "G"):
        info = current.get(scale_type, {})
        level = int(info.get("Scale", "0"))
        if level >= 3:
            events.append({
                "alert_id": f"swpc-{scale_type}{level}",
                "type": "space",
                "title": f"NOAA Space Weather Scale {scale_type}{level}: {info.get('Text', '')}",
                "severity": min(level, 4),
                "url": None,
                "at": 0,
                "fields": {"scale": scale_type, "level": level, "text": info.get("Text", "")},
            })
    return events


# --- WHO DON ---

def parse_who_don(data: dict) -> List[dict]:
    events = []
    for item in data.get("value", []):
        title = item.get("Title", "")
        don_id = item.get("DonId", "")
        url_name = item.get("UrlName", "")
        url = f"https://www.who.int/emergencies/disease-outbreak-news/item/{url_name}" if url_name else None
        events.append({
            "alert_id": don_id or title,
            "type": "health",
            "title": title,
            "severity": 2,
            "url": url,
            "at": 0,
            "fields": {
                "don_id": don_id,
                "summary": (item.get("Summary") or "")[:600],
            },
        })
    return events


# --- GDELT ---

def parse_gdelt_artlist(data: dict) -> List[dict]:
    articles = []
    for art in data.get("articles", []):
        articles.append({
            "url": art.get("url", ""),
            "title": art.get("title", ""),
            "domain": art.get("domain", ""),
            "seendate": art.get("seendate", ""),
            "language": art.get("language", ""),
            "source_country": art.get("sourcecountry", ""),
        })
    return articles


# --- Statuspage RSS (Cloudflare, AWS, GitHub, etc.) ---

def parse_statuspage_rss(body: bytes, alert_type: str = "infra") -> List[dict]:
    """Parse statuspage-format RSS into alert events."""
    feed = feedparser.parse(body)
    events = []
    for entry in feed.entries[:20]:
        title = entry.get("title", "")
        link = entry.get("link", "")
        summary = entry.get("summary", entry.get("description", ""))[:600]
        # severity: disruption/outage -> 3, degraded -> 2, else 1
        title_low = title.lower()
        if any(w in title_low for w in ("disruption", "outage", "major")):
            sev = 3
        elif any(w in title_low for w in ("degraded", "elevated", "partial")):
            sev = 2
        else:
            sev = 1
        events.append({
            "alert_id": link or title,
            "type": alert_type,
            "title": title,
            "severity": sev,
            "url": link,
            "at": 0,
            "fields": {"summary": summary},
        })
    return events


# --- FAA ---

def parse_faa_status(body: bytes) -> List[dict]:
    events = []
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError:
        return events
    for delay_type in root.findall(".//Delay_type"):
        name = delay_type.findtext("Name", "")
        for child in delay_type:
            if child.tag in ("Ground_Delay", "Ground_Stop", "Closure"):
                arpt = child.findtext("ARPT", "")
                reason = child.findtext("Reason", "")
                sev = 3 if child.tag in ("Ground_Stop", "Closure") else 2
                events.append({
                    "alert_id": f"faa-{arpt}-{child.tag}",
                    "type": "aviation",
                    "title": f"FAA {child.tag.replace('_',' ')}: {arpt} - {reason}",
                    "severity": sev,
                    "url": None,
                    "at": 0,
                    "fields": {"airport": arpt, "reason": reason, "type": child.tag},
                })
    return events


# --- IODA ---

def parse_ioda_events(data: dict) -> List[dict]:
    events = []
    for item in data.get("data", []):
        location = item.get("location", "")
        loc_name = item.get("location_name", "")
        score = _safe_float(item.get("score", 0))
        if not location.startswith("country/"):
            continue
        if score < 50:
            continue
        sev = 3 if score >= 80 else 2
        events.append({
            "alert_id": f"ioda-{location}-{item.get('start', '')}",
            "type": "infra",
            "title": f"Internet outage: {loc_name} (score {score:.0f})",
            "severity": sev,
            "url": None,
            "at": int(_safe_float(item.get("start", 0))),
            "fields": {
                "location": location,
                "location_name": loc_name,
                "score": score,
                "datasource": item.get("datasource"),
            },
        })
    return events


# --- NASA EONET ---

_EONET_TYPES = {
    "wildfires": "gdacs",
    "volcanoes": "volcano",
    "floods": "gdacs",
    "severeStorms": "gdacs",
    "earthquakes": "quake",
    "drought": "gdacs",
    "dustHaze": "gdacs",
    "landslides": "gdacs",
    "manmade": "infra",
    "seaLakeIce": "gdacs",
    "snow": "gdacs",
    "temperatureExtremes": "gdacs",
    "waterColor": "gdacs",
}


def parse_eonet_events(data: dict) -> List[dict]:
    events = []
    for ev in data.get("events", []):
        title = ev.get("title", "")
        link = ev.get("link", "")
        cats = [c.get("id", "") for c in ev.get("categories", [])]
        alert_type = next(
            (_EONET_TYPES[c] for c in cats if c in _EONET_TYPES), "gdacs"
        )
        events.append({
            "alert_id": ev.get("id", ""),
            "type": alert_type,
            "title": title,
            "severity": 2,
            "url": link,
            "at": 0,
            "fields": {"categories": cats},
        })
    return events


# --- USGS Volcano ---

def parse_usgs_volcano(data: list) -> List[dict]:
    events = []
    for v in data:
        color = (v.get("color_code") or "").upper()
        alert_level = (v.get("alert_level") or "").upper()
        sev = 1
        if color == "RED" or alert_level == "WARNING":
            sev = 4
        elif color == "ORANGE" or alert_level == "WATCH":
            sev = 3
        elif color == "YELLOW" or alert_level == "ADVISORY":
            sev = 2
        events.append({
            "alert_id": v.get("notice_url", v.get("volcano_name", "")),
            "type": "volcano",
            "title": f"Volcano: {v.get('volcano_name', '')} - {alert_level}",
            "severity": sev,
            "url": v.get("notice_url"),
            "at": int(_safe_float(v.get("sent_unixtime", 0))),
            "fields": {
                "volcano": v.get("volcano_name"),
                "color_code": color,
                "alert_level": alert_level,
            },
        })
    return events


# --- Generic dispatch ---

ALERT_PARSERS = {
    "usgs_geojson": parse_usgs_geojson,
    "nws_geojson": parse_nws_alerts,
    "gdacs_rss": parse_gdacs_rss,
    "cisa_kev": parse_cisa_kev,
    "tsunami_atom": parse_tsunami_atom,
    "swpc_alerts": parse_swpc_alerts,
    "swpc_scales": parse_swpc_scales,
    "who_don": parse_who_don,
    "gdelt_artlist": parse_gdelt_artlist,
    "statuspage_rss": parse_statuspage_rss,
    "faa_xml": parse_faa_status,
    "ioda_json": parse_ioda_events,
    "eonet_json": parse_eonet_events,
    "usgs_volcano": parse_usgs_volcano,
}
