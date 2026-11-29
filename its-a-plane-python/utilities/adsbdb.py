"""
adsbdb.py — Aircraft registration lookup via api.adsbdb.com.
Free, no API key required.

Accepts ICAO hex (from OpenSky icao24) or N-number — both work identically.
Returns aircraft type, manufacturer, and registered operator/brand.

Cache TTL is 30 days — aircraft registrations almost never change.
"""

import logging
import threading
import requests
from time import time

logger = logging.getLogger(__name__)

BASE_URL   = "https://api.adsbdb.com/v0/aircraft"
CACHE_TTL  = 60 * 60 * 24 * 30   # 30 days
TIMEOUT    = 8
_MAX_CACHE = 500
_EVICT_N   = 100

# Leased aircraft are often registered to a financial trustee (e.g.
# "UMB BANK NA TRUSTEE", "BANK OF UTAH TRUSTEE", "WELLS FARGO TRUST CO NA")
# rather than the airline that flies them. Those names are useless for
# display, so the operator field is blanked and callers fall back to the
# route/callsign-based airline name. Word-bounded to avoid matching
# airlines like "Bankair".
import re as _re
_TRUSTEE_RE = _re.compile(r"\b(BANK|TRUSTEE|TRUST)\b", _re.IGNORECASE)


def _is_trustee(owner: str) -> bool:
    return bool(owner) and bool(_TRUSTEE_RE.search(owner))


# Brand-new deliveries (e.g. 737 MAX B38M/B39M) are often still registered
# to the manufacturer in adsbdb, so "Boeing" shows instead of the airline.
# Treat these like trustees: blank the operator and let the route/callsign
# lookup supply the real carrier. Test flights flying under their own
# registration still show the raw owner via resolve_airline.
_MANUFACTURER_RE = _re.compile(
    r"^(THE\s+)?(BOEING|AIRBUS|EMBRAER|BOMBARDIER|DE HAVILLAND|ATR|COMAC|MITSUBISHI)\b",
    _re.IGNORECASE,
)


def _is_placeholder_owner(owner: str, manufacturer: str = "") -> bool:
    if not owner:
        return False
    if _is_trustee(owner) or _MANUFACTURER_RE.search(owner):
        return True
    return bool(manufacturer) and owner.strip().lower() == manufacturer.strip().lower()

# { identifier → {"data": dict|None, "ts": float} }
_cache: dict = {}
_cache_lock  = threading.Lock()


def get_aircraft_info(identifier: str) -> dict:
    """
    Look up an aircraft by ICAO hex (e.g. 'a9fb92') or registration (e.g. 'N742SK').
    Both formats are accepted by adsbdb identically.

    Returns a dict with:
        icao_type           — e.g. "CRJ7"
        type_full           — e.g. "CRJ 700 701"
        manufacturer        — e.g. "Bombardier"
        operator            — e.g. "American Eagle"  (marketing brand, not legal owner)
        operator_flag_code  — e.g. "SKW"             (actual ICAO operator)
        registration        — e.g. "N742SK"
        mode_s              — e.g. "A9FB92"
        url_photo           — full photo URL or ""
        url_photo_thumbnail — thumbnail URL or ""

    Returns {} if not found or on error.
    """
    if not identifier:
        return {}

    key = identifier.strip().upper()
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None and (time() - cached["ts"]) < CACHE_TTL:
            return cached["data"] or {}

    try:
        r = requests.get(f"{BASE_URL}/{key}", timeout=TIMEOUT)
        if r.status_code == 404:
            with _cache_lock:
                _cache[key] = {"data": None, "ts": time()}
            return {}
        r.raise_for_status()
        raw = r.json().get("response", {}).get("aircraft") or None
        if not raw:
            with _cache_lock:
                _cache[key] = {"data": None, "ts": time()}
            return {}

        _owner = raw.get("registered_owner", "")
        data = {
            "icao_type":            raw.get("icao_type", ""),
            "type_full":            raw.get("type", ""),
            "manufacturer":         raw.get("manufacturer", ""),
            "operator":             "" if _is_placeholder_owner(_owner, raw.get("manufacturer", "")) else _owner,
            "registered_owner":     _owner,
            "operator_flag_code":   raw.get("registered_owner_operator_flag_code", ""),
            "registration":         raw.get("registration", ""),
            "mode_s":               raw.get("mode_s", ""),
            "url_photo":            raw.get("url_photo") or "",
            "url_photo_thumbnail":  raw.get("url_photo_thumbnail") or "",
        }
        with _cache_lock:
            _cache[key] = {"data": data, "ts": time()}
            if len(_cache) > _MAX_CACHE:
                oldest = sorted(_cache, key=lambda k: _cache[k]["ts"])[:_EVICT_N]
                for k in oldest:
                    del _cache[k]
        #print(f"[adsbdb] {key} → {data['registration']} {data['icao_type']} — {data['operator']}")
        return data

    except Exception as e:
        logger.error(f"[adsbdb] lookup failed for {key}: {e}")
        return {}
