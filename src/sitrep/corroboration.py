"""Corroboration scoring and confirmation labels."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

TIER_WEIGHT = {1: 1.0, 2: 0.8, 3: 0.6, 4: 0.3}
GDELT_WEIGHT = 0.15


@dataclass
class OriginInfo:
    origin_key: str
    tier: int
    region: str
    state_affiliated: bool
    source_class: str  # news, x, x_official, official, primary_alert, gdelt


def compute_corroboration(origins: Sequence[OriginInfo]) -> dict:
    """Compute corroboration score and label for a cluster.

    Returns dict with keys:
        independent_count, state_count, x_count, corroboration, confirm_label,
        region_count, unverified_high
    """
    # separate state/non-state/x origins
    non_state: Dict[str, OriginInfo] = {}
    state: Dict[str, OriginInfo] = {}
    x_origins: Dict[str, OriginInfo] = {}
    has_primary_alert = False
    has_official = False
    has_x_official_wire = False  # x_official from wire/major outlet

    for o in origins:
        if o.source_class in ("primary_alert", "official"):
            has_primary_alert = True
            has_official = True
            non_state[o.origin_key] = o
        elif o.state_affiliated:
            state[o.origin_key] = o
        elif o.source_class in ("x", "x_official"):
            x_origins[o.origin_key] = o
            if o.source_class == "x_official" and o.tier <= 2:
                has_x_official_wire = True
            # x origins also count in non-state for independence
            non_state[o.origin_key] = o
        elif o.source_class == "gdelt":
            non_state[o.origin_key] = o
        else:
            non_state[o.origin_key] = o

    independent_count = len(non_state)
    state_count = len(state)
    x_count = len(x_origins)

    # Corroboration score
    c = 0.0
    regions = set()
    tiers = set()
    for key, o in non_state.items():
        w = GDELT_WEIGHT if o.source_class == "gdelt" else TIER_WEIGHT.get(o.tier, 0.3)
        c += w
        regions.add(o.region)
        tiers.add(o.tier)

    region_bonus = min(0.75, 0.25 * (len(regions) - 1)) if len(regions) > 1 else 0.0
    tier_bonus = 0.25 if len(tiers) >= 2 else 0.0
    corr = c + region_bonus + tier_bonus

    if has_primary_alert:
        corr = max(corr, 3.0)

    # Labels (precedence order)
    if has_official or has_primary_alert:
        label = "OFFICIAL"
    elif independent_count == 0 and state_count >= 1:
        label = "STATE_MEDIA_ONLY"
    elif _is_confirmed(non_state, regions, tiers):
        label = "CONFIRMED"
    elif independent_count >= 2:
        label = "DEVELOPING"
    elif independent_count == 1:
        label = "SINGLE_SOURCE"
    else:
        label = "SINGLE_SOURCE"

    # X_ONLY: all non-state origins are x class and no x_official with wire tier
    all_x = all(
        o.source_class in ("x", "x_official") for o in non_state.values()
    ) if non_state else False
    # official agency X accounts count as official, not X_ONLY
    if all_x and not has_official and independent_count >= 1:
        # check for x_official members that are agency accounts
        has_agency = any(
            o.source_class == "x_official" and o.tier <= 1
            for o in non_state.values()
        )
        if not has_agency:
            label = "X_ONLY" if label not in ("OFFICIAL",) else label
            # cap label: cannot exceed DEVELOPING
            if label == "CONFIRMED":
                label = "DEVELOPING"

    return {
        "independent_count": independent_count,
        "state_count": state_count,
        "x_count": x_count,
        "corroboration": round(corr, 3),
        "confirm_label": label,
        "region_count": len(regions),
        "unverified_high": False,  # set by severity
    }


def _is_confirmed(
    non_state: Dict[str, OriginInfo],
    regions: set,
    tiers: set,
) -> bool:
    """CONFIRMED: >=3 independent AND (>=2 tiers OR >=2 regions),
    or tier-1 + any 1 other."""
    n = len(non_state)
    if n >= 3 and (len(tiers) >= 2 or len(regions) >= 2):
        return True
    if n >= 2:
        has_t1 = any(o.tier == 1 for o in non_state.values())
        if has_t1:
            return True
    return False
