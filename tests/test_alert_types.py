"""Invariant: every alert type emitted by a parser is in the API contract.

IMPLEMENT.md pins the alert type vocabulary; the UI maps each value to a tab.
A stray literal ('hazard', 'other') silently disappears from the alert panel,
so the source is scanned rather than trusting one fixture per parser.
"""
import ast
from pathlib import Path

VALID_ALERT_TYPES = {
    "quake", "nws", "gdacs", "cyber", "tsunami", "volcano", "space",
    "health", "infra", "aviation", "gov",
}

ALERTS_SRC = Path(__file__).resolve().parents[1] / "src" / "sitrep" / "fetch" / "alerts.py"


def _type_literals() -> set[str]:
    tree = ast.parse(ALERTS_SRC.read_text())
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, ast.Constant)
                and key.value == "type"
                and isinstance(value, ast.Constant)
                and isinstance(value.value, str)
            ):
                found.add(value.value)
    return found


def test_all_alert_type_literals_are_in_contract():
    literals = _type_literals()
    assert literals, "no alert type literals found — scanner broken?"
    assert literals <= VALID_ALERT_TYPES, f"off-contract alert types: {literals - VALID_ALERT_TYPES}"


def test_eonet_mapping_covers_contract():
    from sitrep.fetch.alerts import _EONET_TYPES

    assert set(_EONET_TYPES.values()) <= VALID_ALERT_TYPES
