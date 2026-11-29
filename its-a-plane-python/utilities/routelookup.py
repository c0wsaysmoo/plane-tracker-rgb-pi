"""
routelookup.py — Orchestrates route lookup across the configured APIs.
Default source priority (set the order on the config page):
  1. AirLabs        (free tier, 1,000 calls/month per key)
  2. FlightAware    (free $5 credit, ~1,000 calls/month per key)
  3. FR24           (paid FlightRadar24 API, 1 credit per flight)

Responsibility: route data ONLY.
    - origin airport (IATA + coords)
    - destination airport (IATA + coords)
    - scheduled/actual departure and arrival times

Aircraft type and operator name are looked up separately via adsbdb
using the icao24 hex from the ADS-B feed and merged in overhead.py.
"""

import calendar
import json
import logging
import os
import threading
from datetime import datetime
from time import time

logger = logging.getLogger(__name__)

BASE_DIR          = os.path.dirname(os.path.dirname(__file__))
_route_cache      = {}
_route_cache_lock = threading.Lock()
CACHE_TTL         = 3600  # 1 hour
_MAX_CACHE        = 500
_EVICT_N          = 100

DEFAULT_ORDER = ["AirLabs", "FlightAware", "FR24"]

# Each client self-disables if no key is configured
from utilities.airlabs     import get_flight_details as _airlabs_details, get_tracked_flight as _airlabs_tracked, is_available as _airlabs_ok
from utilities.flightaware import get_flight_details as _fa_details,      get_tracked_flight as _fa_tracked,      is_available as _fa_ok

try:
    from utilities.flightradar import FR24Client as _FR24Client
    _fr24_client = _FR24Client()
except Exception:
    _fr24_client = None


def _fr24_ok():
    return bool(_fr24_client and _fr24_client.ok)


def _fr24_details(callsign):
    return _fr24_client.get_flight_details(callsign, None, None) if _fr24_client else {}


def _fr24_tracked(callsign):
    return _fr24_client.get_tracked_flight(callsign) if _fr24_client else None


USAGE_FILE = os.path.join(BASE_DIR, "api_usage.json")
API_LOG    = os.path.join(BASE_DIR, "api_calls.log")
_usage_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Usage tracking — each source resets on its own billing day (config page)
# ---------------------------------------------------------------------------

def _billing_period_start(reset_day=1):
    day = max(1, min(31, int(reset_day)))
    today = datetime.now().date()
    def _clamp(year, month):
        return min(day, calendar.monthrange(year, month)[1])
    if today.day >= _clamp(today.year, today.month):
        return today.replace(day=_clamp(today.year, today.month)).isoformat()
    prev_year, prev_month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    return today.replace(year=prev_year, month=prev_month, day=_clamp(prev_year, prev_month)).isoformat()


def _load_usage():
    try:
        from config import AIRLABS_RESET_DAY, FLIGHTAWARE_RESET_DAY, FR24_RESET_DAY
    except Exception:
        AIRLABS_RESET_DAY = FLIGHTAWARE_RESET_DAY = FR24_RESET_DAY = 1
    al_p = _billing_period_start(AIRLABS_RESET_DAY)
    fa_p = _billing_period_start(FLIGHTAWARE_RESET_DAY)
    fr_p = _billing_period_start(FR24_RESET_DAY)
    try:
        with open(USAGE_FILE, "r") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    # Reset each source independently when its billing period rolls over
    if data.get("AirLabs_period_start") != al_p:
        data["AirLabs"] = 0
        data["AirLabs_period_start"] = al_p
    if data.get("FlightAware_period_start") != fa_p:
        data["FlightAware"] = 0.0
        data["FlightAware_period_start"] = fa_p
    if data.get("FR24_period_start") != fr_p:
        data["FR24"] = 0
        data["FR24_period_start"] = fr_p
    for _k in ("month", "period_start"):
        data.pop(_k, None)
    return data


def _save_usage(data):
    try:
        tmp = USAGE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, USAGE_FILE)
    except Exception:
        pass


def _sync_usage(data):
    """AirLabs and FlightAware keep their own per-key usage files (they count
    every request, including tracked-flight lookups). Mirror their totals
    here so the config page shows one set of numbers."""
    try:
        from utilities.airlabs import _load_usage as _al_usage
        data["AirLabs"] = _al_usage().get("calls", 0)
    except Exception:
        pass
    try:
        from utilities.flightaware import _load_usage as _fa_usage
        data["FlightAware"] = round(
            sum(v.get("cost", 0.0) for v in _fa_usage().get("keys", {}).values()), 3)
    except Exception:
        pass
    return data


def _log_usage(source, callsign, origin, dest):
    """Update the usage summary and append a line to the call log."""
    with _usage_lock:
        data = _sync_usage(_load_usage())
        if source.startswith("FR24"):
            data["FR24"] = data.get("FR24", 0) + 1
        _save_usage(data)
    try:
        ts    = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        route = f"{origin or '?'}→{dest or '?'}"
        al    = data.get("AirLabs", 0)
        fa    = data.get("FlightAware", 0.0)
        fr    = data.get("FR24", 0)
        line  = (f"{ts}  {source:20s}  {callsign:10s}  {route:12s}  "
                 f"[AL:{al} FA:${fa:.3f} FR:{fr}]\n")
        with open(API_LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Plausibility check — is the plane roughly between origin and destination?
# ---------------------------------------------------------------------------

def _is_plausible(result, plane_lat, plane_lon):
    """
    Rejects codeshare mismatches where the same flight number is used on a
    completely different route. True if plausible or coords are missing.
    """
    import math
    o_lat = result.get("origin_lat")
    o_lon = result.get("origin_lon")
    d_lat = result.get("dest_lat")
    d_lon = result.get("dest_lon")
    if not all((o_lat, o_lon, d_lat, d_lon, plane_lat, plane_lon)):
        return True
    def _nm(la1, lo1, la2, lo2):
        la1, lo1, la2, lo2 = map(math.radians, (la1, lo1, la2, lo2))
        a = math.sin((la2-la1)/2)**2 + math.cos(la1)*math.cos(la2)*math.sin((lo2-lo1)/2)**2
        return 3440.07 * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    total = _nm(o_lat, o_lon, d_lat, d_lon)
    to_o  = _nm(plane_lat, plane_lon, o_lat, o_lon)
    to_d  = _nm(plane_lat, plane_lon, d_lat, d_lon)
    margin = 1.5 if total < 100 else 1.25
    return (to_o + to_d) <= total * margin


# ---------------------------------------------------------------------------
# Normalise — extract only route fields from any API response
# ---------------------------------------------------------------------------

def _normalise(result):
    """
    Extract route-only fields from any API response dict.
    Returns None if there's no usable origin/destination.
    """
    if not result:
        return None

    origin = result.get("origin_iata", "?") or "?"
    dest   = result.get("dest_iata", "?")   or "?"

    return {
        "origin":               origin,
        "origin_latitude":      result.get("origin_lat"),
        "origin_longitude":     result.get("origin_lon"),
        "destination":          dest,
        "destination_latitude": result.get("dest_lat"),
        "destination_longitude":result.get("dest_lon"),
        "plane_type":           result.get("plane_type", "") or result.get("aircraft_type", ""),
        "airline_name":         result.get("airline_name", ""),
        "time_scheduled_departure": result.get("time_scheduled_departure"),
        "time_scheduled_arrival":   result.get("time_scheduled_arrival"),
        "time_real_departure":      result.get("time_real_departure"),
        "time_estimated_arrival":   result.get("time_estimated_arrival"),
        "trail":                    result.get("trail", []),
    }


# ---------------------------------------------------------------------------
# Empty route — returned when nothing is found
# ---------------------------------------------------------------------------

_EMPTY_ROUTE = {
    "origin":               "?",
    "origin_latitude":      None,
    "origin_longitude":     None,
    "destination":          "?",
    "destination_latitude": None,
    "destination_longitude":None,
    "plane_type":           "",
    "airline_name":         "",
    "time_scheduled_departure": None,
    "time_scheduled_arrival":   None,
    "time_real_departure":      None,
    "time_estimated_arrival":   None,
    "trail":                    [],
}


def _source_config():
    try:
        from config import API_SOURCE_ORDER as _order, API_SOURCE_ENABLED as _enabled
    except ImportError:
        _order, _enabled = DEFAULT_ORDER, {}
    return _order, _enabled


# ---------------------------------------------------------------------------
# RouteClient
# ---------------------------------------------------------------------------

class RouteClient:
    def __init__(self):
        self._last_source = None
        _order, _enabled = _source_config()
        active = [s for s in _order if _enabled.get(s, True)]
        if active:
            logger.info(f"[RouteClient] Active sources: {' → '.join(active)}")
        else:
            logger.warning("[RouteClient] No route sources enabled — flights will show callsign only")

    @property
    def ok(self):
        return True

    @property
    def last_source(self):
        return self._last_source

    def get_route(self, callsign, plane_lat, plane_lon):
        """
        Look up route data (origin, destination, times) for a callsign.
        Returns a dict with route fields only — airline name and plane type
        come from adsbdb in overhead.py.
        """
        import re as _re

        with _route_cache_lock:
            cached = _route_cache.get(callsign)
            if cached is not None and (time() - cached["ts"]) < CACHE_TTL:
                return cached["data"]

        def _cache(data):
            with _route_cache_lock:
                _route_cache[callsign] = {"data": data, "ts": time()}
                if len(_route_cache) > _MAX_CACHE:
                    oldest = sorted(_route_cache, key=lambda k: _route_cache[k]["ts"])[:_EVICT_N]
                    for k in oldest:
                        del _route_cache[k]
            return data

        # Only ICAO airline callsigns (e.g. UAL123, SKW4521) have routes;
        # registrations (e.g. N107AV) are private/GA flights.
        if not _re.match(r"^[A-Z]{3}[A-Z0-9]+$", callsign):
            return _cache(dict(_EMPTY_ROUTE))

        _order, _enabled = _source_config()

        _SOURCE_FNS = {
            "AirLabs":     (_airlabs_details, _airlabs_ok),
            "FlightAware": (_fa_details,      _fa_ok),
            "FR24":        (_fr24_details,    _fr24_ok),
        }

        dubious_route = None
        dubious_key   = None
        dubious_count = 0

        for source in _order:
            if not _enabled.get(source, True):
                continue
            if source not in _SOURCE_FNS:
                continue
            fn, check = _SOURCE_FNS[source]
            if not check():
                continue
            result = fn(callsign)
            _log_usage(source, callsign,
                       result.get("origin_iata") if result else None,
                       result.get("dest_iata") if result else None)
            if not result or result.get("origin_iata") in ("?", "", None):
                continue

            if _is_plausible(result, plane_lat, plane_lon):
                normalised = _normalise(result)
                if normalised:
                    self._last_source = source
                    return _cache(normalised)
            else:
                key = (result.get("origin_iata"), result.get("dest_iata"))
                logger.warning(f"[RouteClient] {source} {key[0]}→{key[1]} dubious for {callsign} — holding")
                if dubious_route is None:
                    dubious_route = result
                    dubious_key   = key
                    dubious_count = 1
                elif key == dubious_key:
                    dubious_count += 1
                    if dubious_count >= 2:
                        logger.info(f"[RouteClient] CONSENSUS({dubious_count}) on {key[0]}→{key[1]} for {callsign} — accepting")
                        _log_usage(f"CONSENSUS({dubious_count})", callsign, key[0], key[1])
                        normalised = _normalise(dubious_route)
                        if normalised:
                            self._last_source = source
                            return _cache(normalised)
                # conflicting dubious — already logged, continue to next source

        if dubious_route is not None:
            logger.warning(f"[RouteClient] DUBIOUS({dubious_count}) accepting {dubious_key[0]}→{dubious_key[1]} for {callsign}")
            _log_usage(f"DUBIOUS({dubious_count})", callsign, dubious_key[0], dubious_key[1])
            normalised = _normalise(dubious_route)
            if normalised:
                return _cache(normalised)

        _log_usage("NONE", callsign, None, None)
        return _cache(dict(_EMPTY_ROUTE))

    def get_tracked_route(self, callsign):
        """
        Route lookup for a tracked flight (searched globally, not zone-bounded).
        Tries the enabled sources in the configured order.
        Returns a route dict or None if nothing found.
        """
        import re as _re
        if not _re.match(r"^[A-Z]{3}[A-Z0-9]+$", callsign):
            return None

        _order, _enabled = _source_config()
        _TRACK_FNS = {
            "AirLabs":     (_airlabs_tracked, _airlabs_ok),
            "FlightAware": (_fa_tracked,      _fa_ok),
            "FR24":        (_fr24_tracked,    _fr24_ok),
        }

        for source in _order:
            if not _enabled.get(source, True):
                continue
            if source not in _TRACK_FNS:
                continue
            fn, check = _TRACK_FNS[source]
            if not check():
                continue
            result = fn(callsign)
            if not result or not (result.get("origin") or result.get("destination")):
                continue
            _log_usage(f"{source}(tracked)", callsign,
                       result.get("origin"), result.get("destination"))
            self._last_source = source
            return {
                "origin":               result.get("origin", "?"),
                "origin_latitude":      None,
                "origin_longitude":     None,
                "destination":          result.get("destination", "?"),
                "destination_latitude": result.get("dest_lat"),
                "destination_longitude":result.get("dest_lon"),
                "time_scheduled_departure": result.get("time_scheduled_departure"),
                "time_scheduled_arrival":   result.get("time_scheduled_arrival"),
                "time_real_departure":      result.get("time_real_departure"),
                "time_estimated_arrival":   result.get("time_estimated_arrival"),
                "trail":                    [],
            }

        return None
