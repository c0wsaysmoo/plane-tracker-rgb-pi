"""
airports.py — Local airport coordinate lookup.
Airports live in airports.sqlite in the project root (see geodb.py), built
from airports_raw.json the first time and then refreshed straight from the
airport-codes.csv download. Lookups query SQLite rather than holding ~95k
entries in memory (~35 MB as Python dicts).

Source: https://github.com/datasets/airport-codes
No API key required. Works offline once the database exists.

Usage:
    from utilities.airports import get_airport_coords
    coords = get_airport_coords("ORD")  # {"lat": 41.978, "lon": -87.904, "name": ...}
    coords = get_airport_coords("KORD") # same result
"""

import csv
import io
import json
import logging
import math
import os
import threading
import time

import requests

from utilities.geodb import GeoDB, AIRPORTS_DB, ensure_built, fill_airports

logger = logging.getLogger(__name__)

BASE_DIR    = os.path.dirname(os.path.dirname(__file__))
# Raw dataset only — custom entries are layered on at load time. The old
# airports.json could have custom overrides baked in (wiping e.g. Shanghai PVG),
# so it is only used as an offline fallback if the first download fails.
# Both JSON files are now only seeds for airports.sqlite; the download no
# longer rewrites them.
CACHE_FILE  = os.path.join(BASE_DIR, "airports_raw.json")
LEGACY_FILE = os.path.join(BASE_DIR, "airports.json")
CUSTOM_FILE = os.path.join(BASE_DIR, "airports_custom.json")
CSV_URL     = "https://raw.githubusercontent.com/datasets/airport-codes/master/data/airport-codes.csv"
_MIN_ROWS   = 10000      # a download with fewer CSV rows than this is treated as truncated

_store            = GeoDB(AIRPORTS_DB)   # code -> lat, lon, name (IATA and ICAO keys)
_custom           = {}       # code -> entry from airports_custom.json; overrides _store
_custom_pos       = {}       # code -> sort key, so scans keep the old dict's order
_loaded           = False
_load_lock        = threading.Lock()
_last_refresh     = 0.0      # epoch seconds of last successful download
_REFRESH_COOLDOWN = 86400    # only re-download once per 24 hours on a miss
_not_found        = set()    # codes confirmed missing even after a fresh download
_refresh_lock     = threading.Lock()
_refresh_pending  = False    # True while a background refresh thread is running
_alternates       = {}       # code -> entries a custom override displaced (e.g. PVG Shanghai vs Hampton Roads)
_SAME_PLACE_KM    = 50       # entries closer than this are treated as the same airport


def _haversine_km(a, b):
    p = math.pi / 180
    x = (math.sin((b["lat"] - a["lat"]) * p / 2) ** 2 +
         math.cos(a["lat"] * p) * math.cos(b["lat"] * p) *
         math.sin((b["lon"] - a["lon"]) * p / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(min(1.0, x)))


def _raw_row(code):
    """(rowid, lat, lon, name) from the database, ignoring custom overrides."""
    rows = _store.query("SELECT rowid, lat, lon, name FROM airports WHERE code = ?", (code,))
    return rows[0] if rows else None


def _get(code):
    """Entry for an exact code (custom override first), as a new dict, or None."""
    e = _custom.get(code)
    if e is not None:
        return dict(e)
    row = _raw_row(code)
    return {"lat": row[1], "lon": row[2], "name": row[3]} if row else None


def _apply_custom():
    """Load airports_custom.json; its entries override the database.
    Any entry a custom code displaces from a different location is kept in
    _alternates so route-aware lookups can still pick it."""
    global _custom, _custom_pos, _alternates
    custom, positions, alternates = {}, {}, {}
    if os.path.exists(CUSTOM_FILE):
        try:
            with open(CUSTOM_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for i, (code, entry) in enumerate(data.items()):
                code = code.upper().strip()
                entry = dict(entry, lat=float(entry["lat"]), lon=float(entry["lon"]))
                row = _raw_row(code)
                if row:
                    existing = {"lat": row[1], "lon": row[2], "name": row[3]}
                    if _haversine_km(existing, entry) > _SAME_PLACE_KM:
                        alts = alternates.setdefault(code, [])
                        if not any(_haversine_km(existing, a) <= _SAME_PLACE_KM for a in alts):
                            alts.append(existing)
                    positions.setdefault(code, (0, row[0]))   # keeps the database's position
                else:
                    positions.setdefault(code, (1, i))        # new codes sort after the database
                custom[code] = entry
            logger.info(f"[Airports] Applied {len(custom)} custom entries from airports_custom.json")
        except Exception as e:
            logger.warning(f"[Airports] Could not load airports_custom.json: {e}")
    _custom, _custom_pos, _alternates = custom, positions, alternates


def _download_and_build():
    """Download the CSV and stream it straight into a new airports.sqlite.
    Nothing is held in memory beyond one CSV row. Returns True on success."""
    global _last_refresh, _not_found
    logger.info("[Airports] Downloading airport database...")
    count = [0]

    def rows(reader):
        for row in reader:
            # Parse coordinates — stored as "lat,lon" in coordinates field
            coords_str = row.get("coordinates", "")
            if not coords_str:
                continue
            try:
                # Dataset "coordinates" field is "latitude,longitude"
                parts = coords_str.split(",")
                lat = float(parts[0].strip())
                lon = float(parts[1].strip())
            except (ValueError, AttributeError, IndexError):
                continue
            count[0] += 1

            iata = (row.get("iata_code") or "").strip().upper()
            icao = (row.get("ident") or "").strip().upper()
            name = (row.get("name") or "").strip()

            # Index by IATA code
            if iata and iata != "0":
                yield (iata, lat, lon, name)
            # Index by ICAO code too
            if icao:
                yield (icao, lat, lon, name)

    try:
        with requests.get(CSV_URL, timeout=30, stream=True) as r:
            r.raise_for_status()
            r.raw.decode_content = True
            reader = csv.DictReader(io.TextIOWrapper(r.raw, encoding="utf-8", newline=""))

            def fill(conn):
                fill_airports(conn, rows(reader))
                if count[0] < _MIN_ROWS:
                    raise ValueError(f"only {count[0]} rows — download looks truncated")

            _store.replace(fill, meta={"source": "download", "source_file": CSV_URL})
    except Exception as e:
        logger.error(f"[Airports] Download failed: {e}")
        return False

    # Custom entries are layered on at load time, so the entries they displace
    # survive as alternates.
    _apply_custom()
    _last_refresh = time.time()
    _not_found = set()  # reset so newly-added airports can be found
    logger.info(f"[Airports] Database built — {count[0]} airports saved to airports.sqlite")
    return True


def _load():
    """Open airports.sqlite, building it from airports_raw.json (or the
    download, or the legacy airports.json) if needed."""
    global _loaded, _last_refresh
    if _loaded:
        return
    with _load_lock:
        if _loaded:
            return
        if not ensure_built("airports", _store, CACHE_FILE):
            if not _download_and_build() and os.path.exists(LEGACY_FILE):
                if ensure_built("airports", _store, LEGACY_FILE, source="legacy"):
                    logger.warning("[Airports] Using legacy airports.json until a download succeeds")
        if _store.meta("source") == "download":
            # Keep the 24 h download cooldown across restarts
            try:
                _last_refresh = float(_store.meta("built_at", 0) or 0)
            except ValueError:
                pass
        _apply_custom()
        _loaded = True


def preload():
    """Build/open the database now. Call at startup, before the LED matrix
    drops root privileges, so the database file can be created."""
    _load()


def _background_refresh():
    """Download a fresh airport database in a background thread (non-blocking)."""
    global _refresh_pending
    with _refresh_lock:
        try:
            _download_and_build()
        finally:
            _refresh_pending = False


def get_airport_coords(code):
    """
    Look up airport coordinates by IATA or ICAO code.
    Returns {"lat": float, "lon": float, "name": str} or empty dict if not found.
    On a cache miss, kicks off a background refresh (non-blocking) if cooldown has
    elapsed; returns {} immediately so the display never freezes.

    Examples:
        get_airport_coords("ORD")   -> {"lat": 41.978, "lon": -87.904, ...}
        get_airport_coords("KORD")  -> {"lat": 41.978, "lon": -87.904, ...}
        get_airport_coords("EGLL")  -> {"lat": 51.477, "lon": -0.461, ...}
    """
    global _refresh_pending
    _load()
    if not code:
        return {}

    code = code.strip().upper()

    # Placeholder values used when route lookup fails — never valid airport codes
    if code in ("?", "???", "N/A", "UNK", "UNKN", "ZZZZ"):
        return {}

    # Skip codes already confirmed missing (cleared after a successful refresh)
    if code in _not_found:
        return {}

    def _lookup(c):
        e = _get(c)
        if e is not None:
            return e
        if len(c) == 4 and c[0] == "K":
            return _get(c[1:])
        if len(c) == 3:
            return _get("K" + c)
        return None

    result = _lookup(code)
    if result:
        return result

    # Miss — schedule a background refresh if cooldown has elapsed and none is running
    if time.time() - _last_refresh > _REFRESH_COOLDOWN and not _refresh_pending:
        _refresh_pending = True
        logger.warning(f"[Airports] '{code}' not found — scheduling background refresh...")
        t = threading.Thread(target=_background_refresh, daemon=True)
        t.start()
    else:
        # Cooldown active or refresh already in progress — mark as not found for now
        _not_found.add(code)
        logger.warning(f"[Airports] '{code}' not found in database")
    try:
        from utilities.unknowns import log_unknown_airport
        log_unknown_airport(code)
    except Exception:
        pass

    return {}


def get_airport_candidates(code):
    """
    All distinct airports a code could refer to, primary match first.
    A 3-letter code can collide with a different airport's code, e.g. PVG is
    Shanghai Pudong (IATA) but also Hampton Roads Executive (FAA, ICAO KPVG).
    """
    primary = get_airport_coords(code)
    if not primary:
        return []
    code = code.strip().upper()
    candidates = [primary]
    extras = list(_alternates.get(code, []))
    if len(code) == 3:
        e = _get("K" + code)
        if e:
            extras.append(e)
    elif len(code) == 4 and code[0] == "K":
        e = _get(code[1:])
        if e:
            extras.append(e)
    for e in extras:
        if not any(_haversine_km(e, c) <= _SAME_PLACE_KM for c in candidates):
            candidates.append(e)
    return candidates


def resolve_route(origin, dest, ref_lat=None, ref_lon=None):
    """
    Resolve both ends of a route, disambiguating codes that match more than one
    airport. The flight was seen near (ref_lat, ref_lon), so the pairing with the
    smallest detour through that point (origin -> ref -> dest minus the direct
    distance) wins. Without a reference point, the primary matches are used.
    Returns (origin_entry, dest_entry); either may be {} if unknown.
    """
    oc = get_airport_candidates(origin) if origin else []
    dc = get_airport_candidates(dest) if dest else []
    if not oc or not dc:
        return (oc[0] if oc else {}), (dc[0] if dc else {})
    if ref_lat is None or ref_lon is None or (len(oc) == 1 and len(dc) == 1):
        return oc[0], dc[0]
    ref = {"lat": ref_lat, "lon": ref_lon}
    best, best_extra = (oc[0], dc[0]), None
    for o in oc:
        for d in dc:
            extra = _haversine_km(o, ref) + _haversine_km(ref, d) - _haversine_km(o, d)
            # Only abandon the primary match when an alternate is clearly better
            if o is not oc[0] or d is not dc[0]:
                extra += 100
            if best_extra is None or extra < best_extra:
                best, best_extra = (o, d), extra
    return best


def get_airport_name(code):
    """
    Look up airport name by IATA or ICAO code.
    Returns a string like "Chicago O'Hare International Airport" or "" if not found.
    Triggers a refresh on miss, same as get_airport_coords.
    """
    if not code:
        return ""
    entry = get_airport_coords(code)  # handles load, fallback, and refresh
    return entry.get("name", "") if entry else ""


def _three_letter_near(lat, lon, d):
    """3-letter codes whose position (after custom overrides) is within ±d
    degrees of lat/lon, as (code, entry), in the old dict's iteration order."""
    found = []
    for rowid, code, la, lo, name in _store.query(
            "SELECT rowid, code, lat, lon, name FROM airports "
            "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? AND length(code) = 3",
            (lat - d, lat + d, lon - d, lon + d)):
        if code not in _custom:
            found.append(((0, rowid), code, {"lat": la, "lon": lo, "name": name}))
    for code, e in _custom.items():
        if len(code) == 3 and abs(e["lat"] - lat) <= d and abs(e["lon"] - lon) <= d:
            found.append((_custom_pos[code], code, dict(e)))
    found.sort(key=lambda t: t[0])
    return [(code, e) for _, code, e in found]


def icao_to_iata(icao_code):
    """Convert 4-letter ICAO code to 3-letter IATA code using the airports database.
    Falls back to stripping leading K for US airports if not found."""
    if not icao_code or len(icao_code) != 4:
        return icao_code or "?"
    _load()
    # Search for a 3-letter key that maps to same coords as this ICAO
    icao_coords = _get(icao_code.upper())
    if icao_coords:
        for code, coords in _three_letter_near(icao_coords["lat"], icao_coords["lon"], 0.01):
            if (abs(coords["lat"] - icao_coords["lat"]) < 0.01 and
                    abs(coords["lon"] - icao_coords["lon"]) < 0.01):
                return code
    # Fall back to stripping K for US airports
    if icao_code[0] == "K":
        return icao_code[1:]
    return icao_code


def get_nearest_airport(lat, lon, max_dist_km=15):
    """
    Find the nearest airport IATA code to given coordinates.
    Returns IATA code string or None if nothing within max_dist_km.
    """
    _load()
    if not lat or not lon:
        return None

    best_code = None
    best_dist = float("inf")

    # Anything within max_dist_km (1 degree ~ 111 km) is inside this box
    radius = max_dist_km / 111 * 1.001
    for code, entry in _three_letter_near(lat, lon, radius):  # IATA codes only
        dlat = entry["lat"] - lat
        dlon = entry["lon"] - lon
        dist = (dlat**2 + dlon**2) ** 0.5  # degrees
        if dist < best_dist:
            best_dist = dist
            best_code = code

    # Convert rough degree distance to km (1 degree ~ 111km)
    if best_dist * 111 <= max_dist_km:
        return best_code
    return None


def refresh():
    """Force re-download of airport database."""
    _load()
    _download_and_build()


if __name__ == "__main__":
    # Test
    for code in ["ORD", "KORD", "JFK", "EGLL", "HND", "LAX", "CHS"]:
        coords = get_airport_coords(code)
        print(f"{code}: {coords}")
