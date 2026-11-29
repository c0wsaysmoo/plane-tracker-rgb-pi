"""
unknowns.py — Tracks missing airline, airport, and aircraft lookups.
Writes to unknowns.json in the project root for review via the web UI.
Only logs ICAO airline callsigns (3-letter prefix + digits), skipping GA/private.
"""

import json
import logging
import os
import re
import threading
from datetime import datetime

BASE_DIR     = os.path.dirname(os.path.dirname(__file__))
UNKNOWN_FILE = os.path.join(BASE_DIR, "unknowns.json")

_lock = threading.Lock()
logger = logging.getLogger(__name__)

_ICAO_PREFIX = re.compile(r"^[A-Z]{3}[A-Z0-9]+$")
_ICAO_AIRLINE = re.compile(r"^[A-Z]{3}$")
# Airline flight IDs are the 3-letter code + a flight number that starts with a
# digit (AAL123, NJE707U). Military callsigns (BLOOD01, RHINO90) and foreign
# tail numbers (VQBOY, CFBNL) have a letter in 4th place, so they fail this.
_AIRLINE_FLIGHT = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9]{0,3}$")


def _is_airline_callsign(callsign):
    """True if this looks like an airline ICAO callsign, not a GA registration."""
    if not callsign:
        return False
    return bool(_ICAO_PREFIX.match(callsign.strip().upper()))


def _load():
    try:
        with open(UNKNOWN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"airlines": {}, "airports": {}, "aircraft": {}}
    # Prune airline entries logged before code validation existed (e.g. "N64")
    airlines = data.get("airlines", {})
    stale = [k for k in airlines if not _ICAO_AIRLINE.match(k)]
    for k in stale:
        del airlines[k]
    return data


def _save(data):
    try:
        with open(UNKNOWN_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        logger.error(f"[Unknowns] Failed to save: {e}")


def log_unknown_airline(icao, callsign=None):
    """Log a missing airline ICAO prefix. Only fires for airline callsigns."""
    if not icao:
        return
    icao = icao.strip().upper()
    # ICAO airline codes are exactly 3 letters — anything else (e.g. "N64"
    # sliced from a GA tail number) can never be an airline code
    if not _ICAO_AIRLINE.match(icao):
        return
    # Skip if the callsign that triggered this is a GA registration,
    # foreign tail number or military callsign
    if callsign and not _AIRLINE_FLIGHT.match(callsign.strip().upper()):
        return
    with _lock:
        data = _load()
        entry = data["airlines"].get(icao, {"code": icao, "count": 0, "first_seen": None, "last_seen": None, "example_callsign": callsign})
        entry["count"] += 1
        entry["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        if not entry["first_seen"]:
            entry["first_seen"] = entry["last_seen"]
        if callsign and not entry.get("example_callsign"):
            entry["example_callsign"] = callsign
        data["airlines"][icao] = entry
        _save(data)


def log_unknown_airport(code, callsign=None):
    """Log a missing airport code. Only fires when triggered by airline callsigns."""
    if not code or code in ("?", "???", "N/A", "UNK", "UNKN", "ZZZZ"):
        return
    code = code.strip().upper()
    if callsign and not _is_airline_callsign(callsign):
        return
    with _lock:
        data = _load()
        entry = data["airports"].get(code, {"code": code, "count": 0, "first_seen": None, "last_seen": None, "example_callsign": callsign})
        entry["count"] += 1
        entry["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        if not entry["first_seen"]:
            entry["first_seen"] = entry["last_seen"]
        if callsign and not entry.get("example_callsign"):
            entry["example_callsign"] = callsign
        data["airports"][code] = entry
        _save(data)


def get_unknowns():
    """Return current unknowns dict for the web UI."""
    with _lock:
        return _load()


def log_unknown_aircraft(icao_type, callsign=None):
    """Log an aircraft type code not found in aircraft_types.json."""
    if not icao_type:
        return
    icao_type = icao_type.strip().upper()
    # Only log for airline callsigns — skip GA registrations
    if callsign and not _is_airline_callsign(callsign):
        return
    # Cross-reference against aircraft_types.json
    try:
        types_path = os.path.join(BASE_DIR, "aircraft_types.json")
        import json as _json
        with open(types_path, "r") as f:
            db = _json.load(f)
        if icao_type in db:
            return
    except Exception:
        return
    with _lock:
        data = _load()
        if "aircraft" not in data:
            data["aircraft"] = {}
        entry = data["aircraft"].get(icao_type, {"code": icao_type, "count": 0, "first_seen": None, "last_seen": None, "example_callsign": callsign})
        entry["count"] += 1
        entry["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        if not entry["first_seen"]:
            entry["first_seen"] = entry["last_seen"]
        if callsign and not entry.get("example_callsign"):
            entry["example_callsign"] = callsign
        data["aircraft"][icao_type] = entry
        _save(data)


def dismiss(category, code):
    """Remove an entry (user has added it or decided to ignore it)."""
    with _lock:
        data = _load()
        if category in data and code in data[category]:
            del data[category][code]
            _save(data)
