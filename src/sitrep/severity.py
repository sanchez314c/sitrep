"""Heuristic severity scoring for clusters and alert events."""
from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

# --- Keyword lexicons ---

_LETHAL = re.compile(
    r"\b(killed|dead|deaths?|casualties|massacre)\b", re.I
)
_VIOLENCE = re.compile(
    r"\b(explosion|attack|strike|shooting|missile|earthquake|tsunami|evacuat\w*)\b", re.I
)
_EXTREME = re.compile(
    r"\b(nuclear|hostage|assassination|coup|martial\s+law)\b", re.I
)
_DOWNGRADE = re.compile(
    r"\b(anniversary|opinion|analysis|what to know|explainer|poll|review)\b", re.I
)
_HEDGING = re.compile(
    r"\b(could|may|fears?|feared|warns?)\b", re.I
)
_NUMBER_RE = re.compile(r"\b(\d{1,6})\b")


def heuristic_severity_news(
    title: str,
    independent_count: int,
    is_primary: bool,
    confirm_label: str,
) -> Tuple[int, bool, str | None]:
    """Return (severity, unverified_high, reason).

    severity: 1-4 (never 5 without primary evidence)
    unverified_high: badge for >=3 keywords but single-source
    """
    if _DOWNGRADE.search(title):
        return 1, False, "downgrade modifier"

    score = 1
    reasons = []

    # lethal keywords + number scaling
    if _LETHAL.search(title):
        score += 1
        reasons.append("lethal keyword")
        # check for numbers
        numbers = [int(m.group()) for m in _NUMBER_RE.finditer(title)]
        max_num = max(numbers) if numbers else 0
        if max_num >= 100:
            score = max(score, 5)
            reasons.append(f"casualties {max_num}>=100")
        elif max_num >= 10:
            score = max(score, 4)
            reasons.append(f"casualties {max_num}>=10")

    if _VIOLENCE.search(title):
        score += 1
        reasons.append("violence keyword")

    if _EXTREME.search(title):
        score += 1
        reasons.append("extreme keyword")

    if _HEDGING.search(title):
        score = max(1, score - 1)
        reasons.append("hedging")

    # clamp to 1-4 (never 5 without primary evidence)
    score = max(1, min(4, score))

    # corroboration cap: single source + not primary -> max 3
    unverified_high = False
    keyword_count = sum(1 for p in [_LETHAL, _VIOLENCE, _EXTREME] if p.search(title))

    if independent_count <= 1 and not is_primary:
        if score >= 3:
            unverified_high = keyword_count >= 3
            score = min(3, score)
            reasons.append("single-source cap")

    # single source + not official + heuristic < 3 -> max 2
    if confirm_label == "SINGLE_SOURCE" and not is_primary and score < 3:
        score = min(2, score)

    reason = "; ".join(reasons) if reasons else None
    return score, unverified_high, reason


# --- Alert-specific severity ---

def usgs_severity(mag: float, pager_alert: str | None) -> int:
    """USGS earthquake severity mapping."""
    if pager_alert and pager_alert.lower() == "red":
        return 5
    if mag >= 7.5:
        return 4
    if mag >= 6.5:
        return 3
    if pager_alert and pager_alert.lower() in ("orange", "yellow"):
        return 3
    if mag >= 5.5:
        return 2
    return 1


def nws_severity(nws_severity_str: str, event: str, headline: str) -> int:
    """NWS alert severity mapping."""
    combined = f"{event} {headline}".lower()
    if nws_severity_str == "Extreme":
        if "tornado emergency" in combined or "flash flood emergency" in combined:
            return 4
        return 3
    if nws_severity_str == "Severe":
        return 2
    return 1


def gdacs_severity(alert_level: str) -> int:
    """GDACS alert level to severity."""
    level = alert_level.lower()
    if level == "red":
        return 4
    if level == "orange":
        return 3
    return 1


def cisa_kev_severity(known_ransomware: str | None, vendor: str | None) -> int:
    """CISA KEV severity."""
    if known_ransomware and known_ransomware.lower() == "known":
        return 3
    return 2


def count_risk_keywords(text: str | None) -> int:
    """Count distinct risk keywords in a headline (for the unverified-high badge)."""
    if not text:
        return 0
    hits: set[str] = set()
    for pat in (_LETHAL, _VIOLENCE, _EXTREME):
        for match in pat.finditer(text):
            hits.add(match.group().lower())
    return len(hits)


def x_cluster_severity_cap(
    sev: int, unverified_high: bool, keyword_count: int
) -> Tuple[int, bool]:
    """Cap severity for X-only clusters per A3."""
    capped = min(3, sev)
    uv = unverified_high or (keyword_count >= 3 and sev >= 3)
    return capped, uv


# --- Rank computation (from ARCHITECTURE section 9) ---

_SEV_WEIGHT = {1: 1, 2: 2, 3: 4, 4: 8, 5: 12}


def compute_rank(
    severity: int,
    age_hours: float,
    corroboration: float,
    confirm_label: str,
) -> float:
    """Compute display rank for a cluster."""
    sev_w = _SEV_WEIGHT.get(severity, 1)
    recency = max(0.05, 0.5 ** (age_hours / 3.0))
    corr_factor = 0.5 + min(1.0, corroboration / 4.0)
    rank = sev_w * recency * corr_factor
    if confirm_label == "STATE_MEDIA_ONLY":
        rank *= 0.7
    return round(rank, 6)
