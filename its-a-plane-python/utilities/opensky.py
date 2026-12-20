"""
opensky.py — Zone position data, primary via a configurable ADS-B source with OpenSky fallback.
Responsibilities:
- Zone search via the configured primary source (see _SOURCES) with OpenSky bounding box as fallback
- Global callsign search for tracked flight via the primary source
- Flight trail fetch by icao24 hex via OpenSky (OAuth, for farthest flights only)
- OAuth token management (auto-refresh, used only for flight trail)
- Unit conversions (m/s → knots, metres → feet)
- Filters out ground traffic and below MIN_ALTITUDE
"""

import logging
import math
import threading
from time import sleep, time

import requests

logger = logging.getLogger(__name__)
from requests.exceptions import ConnectionError
from urllib3.exceptions import NewConnectionError, MaxRetryError

try:
    from config import OPENSKY_CLIENT_ID, OPENSKY_CLIENT_SECRET
except (ImportError, ModuleNotFoundError, NameError):
    OPENSKY_CLIENT_ID = ""
    OPENSKY_CLIENT_SECRET = ""

try:
    from config import MIN_ALTITUDE
except (ImportError, ModuleNotFoundError, NameError):
    MIN_ALTITUDE = 0

try:
    from config import ZONE_HOME, LOCATION_HOME
    ZONE_DEFAULT     = ZONE_HOME
    LOCATION_DEFAULT = LOCATION_HOME
except (ImportError, ModuleNotFoundError, NameError):
    ZONE_DEFAULT     = {"tl_y": 41.904318, "tl_x": -87.647367,
                        "br_y": 41.851654, "br_x": -87.573027}
    LOCATION_DEFAULT = [41.882724, -87.623350]

MAX_ALTITUDE = 100000

# Primary aircraft-data source. Every option below serves the ADSBExchange v2 `ac`
# schema (free, no auth) but they differ in BOTH host and URL path — switch providers
# by changing PRIMARY_SOURCE, nothing else.
# NOTE: airplanes.live was retired as a source — it now returns HTTP 403 with a
# "contact us for access" message (approval-only).
_SOURCES = {
    "adsb.lol": {
        "zone":     "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}",
        "callsign": "https://api.adsb.lol/v2/callsign/{callsign}",
    },
    "adsb.fi": {
        # Location query is v3 (max 250 NM); callsign is v2. Public, no auth; 1 req/s.
        "zone":     "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{radius}",
        "callsign": "https://opendata.adsb.fi/api/v2/callsign/{callsign}",
    },
}
PRIMARY_SOURCE = "adsb.fi"         # ← change to "adsb.lol" to switch providers
PRIMARY_NAME   = PRIMARY_SOURCE
_ZONE_URL      = _SOURCES[PRIMARY_SOURCE]["zone"]
_CALLSIGN_URL  = _SOURCES[PRIMARY_SOURCE]["callsign"]
# Community ADS-B APIs ask clients to identify themselves with a descriptive User-Agent.
HTTP_HEADERS = {"User-Agent": "its-a-plane/1.0 (Raspberry Pi flight tracker)"}

# Primary-source backoff — after this many consecutive failures, stop hitting it
# and serve from OpenSky for the backoff window, then probe the primary again.
# Prevents a rate-limit block from being prolonged by constant retries.
_PRIMARY_FAIL_THRESHOLD = 3
_PRIMARY_BACKOFF_SECS   = 900   # 15 minutes

# adsb.fi allows 1 request/second per client. The zone scan and the tracked-flight
# callsign search run back-to-back in one grab cycle (and the web lookup can fire
# at any time), so without spacing the second request often lands within the same
# second and gets HTTP 429. Module-level so every OpenSkyClient instance shares it.
_PRIMARY_MIN_INTERVAL = 1.1     # seconds between primary-source requests
_primary_req_lock     = threading.Lock()
_primary_last_req     = 0.0


def _primary_get(url):
    """GET against the primary source, spaced at least _PRIMARY_MIN_INTERVAL
    after the previous primary request from this process."""
    global _primary_last_req
    with _primary_req_lock:
        wait = _primary_last_req + _PRIMARY_MIN_INTERVAL - time()
        if wait > 0:
            sleep(wait)
        _primary_last_req = time()
    return requests.get(url, headers=HTTP_HEADERS, timeout=10)

TOKEN_URL = (
    "https://auth.opensky-network.org/auth/realms/opensky-network"
    "/protocol/openid-connect/token"
)
BASE_URL = "https://opensky-network.org"


def _parse_state(s):
    """Parse a raw OpenSky state vector into a standardised dict."""
    if len(s) < 17:
        return None
    icao24       = s[0] or ""
    callsign     = (s[1] or "").strip()
    on_ground    = s[8] or False
    latitude     = s[6]
    longitude    = s[5]
    baro_alt_m   = s[7]
    velocity_ms  = s[9]
    true_track   = s[10]
    vert_rate_ms = s[11]

    if on_ground or latitude is None or longitude is None:
        return None

    alt_ft = (baro_alt_m or 0) * 3.28084

    return {
        "icao24":         icao24,
        "callsign":       callsign,
        "latitude":       latitude,
        "longitude":      longitude,
        "altitude":       int(alt_ft),
        "ground_speed":   int((velocity_ms or 0) * 1.94384),
        "heading":        true_track or 0,
        "vertical_speed": int((vert_rate_ms or 0) * 196.85),
        "on_ground":      on_ground,
    }


class OpenSkyClient:
    """
    Flight data client.
    - Zone states and callsign search: primary source (see _SOURCES), OpenSky (fallback)
    - Flight trail: OpenSky only (OAuth required)
    """

    def __init__(self):
        self._token        = None
        self._token_expiry = 0
        self.last_source   = PRIMARY_NAME
        # Primary-source backoff state (shared by zone + callsign search)
        self._primary_fail_count    = 0
        self._primary_backoff_until = 0.0

    # ------------------------------------------------------------------
    # OpenSky token management (used only for flight trail)
    # ------------------------------------------------------------------

    def _refresh_token(self):
        if not OPENSKY_CLIENT_ID or not OPENSKY_CLIENT_SECRET:
            return
        try:
            resp = requests.post(
                TOKEN_URL,
                data={
                    "grant_type":    "client_credentials",
                    "client_id":     OPENSKY_CLIENT_ID,
                    "client_secret": OPENSKY_CLIENT_SECRET,
                },
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            self._token        = data["access_token"]
            self._token_expiry = time() + data.get("expires_in", 1800) - 60
        except Exception as e:
            logger.error(f"OpenSky token refresh failed: {e}")
            self._token = None

    def _ensure_token(self):
        if OPENSKY_CLIENT_ID and (not self._token or time() >= self._token_expiry):
            self._refresh_token()

    # ------------------------------------------------------------------
    # Zone search — primary source, OpenSky fallback
    # ------------------------------------------------------------------

    def get_zone_states(self):
        lat_min = ZONE_DEFAULT["br_y"]
        lat_max = ZONE_DEFAULT["tl_y"]
        lon_min = ZONE_DEFAULT["tl_x"]
        lon_max = ZONE_DEFAULT["br_x"]

        # During a backoff window, skip the primary source entirely and serve OpenSky
        # so a rate-limit block isn't prolonged by constant retries.
        if time() < self._primary_backoff_until:
            results = self._fetch_opensky_zone(lat_min, lat_max, lon_min, lon_max)
            self.last_source = "OpenSky"
            return results or []

        # 1. Try the primary source first
        results = self._fetch_primary_zone(lat_min, lat_max, lon_min, lon_max)

        # 2. Fall back to OpenSky only if the primary had an actual failure (None)
        # An empty list [] means the sky is genuinely empty — no fallback needed
        if results is None:
            self._primary_fail_count += 1
            if self._primary_fail_count >= _PRIMARY_FAIL_THRESHOLD:
                self._primary_backoff_until = time() + _PRIMARY_BACKOFF_SECS
                self._primary_fail_count = 0
                logger.warning(
                    f"[{PRIMARY_NAME}] {_PRIMARY_FAIL_THRESHOLD} consecutive failures — "
                    f"backing off for {_PRIMARY_BACKOFF_SECS // 60}m, using OpenSky"
                )
            else:
                logger.warning(f"[{PRIMARY_NAME}] Request failed — falling back to OpenSky")
            results = self._fetch_opensky_zone(lat_min, lat_max, lon_min, lon_max)
            self.last_source = "OpenSky"
        else:
            self._primary_fail_count = 0
            self.last_source = PRIMARY_NAME
        return results or []

    def _fetch_primary_zone(self, lat_min, lat_max, lon_min, lon_max):
        """
        Fetch zone states from the primary source using a circle that
        covers the bounding box.
        Returns None on request failure, [] if the zone is genuinely empty.
        Results are filtered back to the exact bounding box after fetching.
        """
        import math as _math

        lat_c = (lat_min + lat_max) / 2
        lon_c = (lon_min + lon_max) / 2

        def _nm(la1, lo1, la2, lo2):
            la1, lo1, la2, lo2 = map(_math.radians, (la1, lo1, la2, lo2))
            a = (_math.sin((la2-la1)/2)**2
                 + _math.cos(la1)*_math.cos(la2)*_math.sin((lo2-lo1)/2)**2)
            return 3440.07 * 2 * _math.atan2(_math.sqrt(a), _math.sqrt(1-a))

        half_w = _nm(lat_c, lon_min, lat_c, lon_max) / 2
        half_h = _nm(lat_min, lon_c, lat_max, lon_c) / 2
        radius_nm = max(1, int(_math.ceil(_math.sqrt(half_w**2 + half_h**2))))

        try:
            resp = _primary_get(_ZONE_URL.format(lat=lat_c, lon=lon_c, radius=radius_nm))
            if resp.status_code != 200:
                logger.error(f"[{PRIMARY_NAME}] Zone fetch failed: HTTP {resp.status_code}")
                return None
            ac_list = resp.json().get("ac", [])
        except Exception as e:
            logger.error(f"[{PRIMARY_NAME}] Zone fetch failed: {e}")
            return None

        results = []
        for ac in ac_list:
            lat = ac.get("lat")
            lon = ac.get("lon")
            if lat is None or lon is None:
                continue
            if not (lat_min <= lat <= lat_max and lon_min <= lon <= lon_max):
                continue
            callsign = (ac.get("flight") or "").strip()
            if not callsign:
                continue
            on_ground = ac.get("alt_baro") == "ground" or ac.get("gs", 0) < 50
            if on_ground:
                continue
            alt_baro = ac.get("alt_baro", 0)
            alt_ft   = alt_baro if isinstance(alt_baro, (int, float)) else 0
            if alt_ft < MIN_ALTITUDE or alt_ft > MAX_ALTITUDE:
                continue
            gs = ac.get("gs", 0) or 0
            vs = ac.get("baro_rate", 0) or 0
            results.append({
                "icao24":         ac.get("hex", ""),
                "callsign":       callsign,
                "latitude":       lat,
                "longitude":      lon,
                "altitude":       int(alt_ft),
                "ground_speed":   int(gs),
                "heading":        ac.get("track", 0) or 0,
                "vertical_speed": int(vs),
                "on_ground":      False,
            })

        return results

    def _fetch_opensky_zone(self, lat_min, lat_max, lon_min, lon_max):
        """
        Fetch zone states from OpenSky (fallback only).
        Returns [] on failure, stale data, or an empty sky — this is the last
        tier, so there's nothing further to fall back to.
        """
        import time as _time
        params = {
            "lamin": lat_min,
            "lamax": lat_max,
            "lomin": lon_min,
            "lomax": lon_max,
        }
        try:
            resp = requests.get(
                f"{BASE_URL}/api/states/all",
                headers=self._get_opensky_headers(),
                params=params,
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            logger.error(f"[OpenSky] Zone fetch failed: {e}")
            return []

        raw_states = data.get("states") or []

        now = _time.time()
        for s in raw_states:
            if len(s) > 4 and s[4] is not None:
                age = now - s[4]
                if age > 120:
                    logger.warning(f"[OpenSky] Stale data detected ({int(age)}s old) — skipping")
                    return []
                break

        results = []
        for s in raw_states:
            state = _parse_state(s)
            if not state:
                continue
            if not state["callsign"]:
                continue
            alt_ft = state["altitude"]
            if alt_ft < MIN_ALTITUDE or alt_ft > MAX_ALTITUDE:
                continue
            results.append(state)

        if results:
            logger.info(f"[OpenSky] Fallback returned {len(results)} aircraft")
        return results

    def _get_opensky_headers(self):
        """Return auth headers for OpenSky if credentials are available."""
        self._ensure_token()
        if self._token:
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    # ------------------------------------------------------------------
    # Global callsign search (for tracked flight) — primary source only
    # ------------------------------------------------------------------

    def find_callsign(self, callsign):
        """
        Search globally for a specific callsign using the primary source (free, no auth).
        Returns a state dict if found airborne, or None.

        Unlike the zone scan, the tracked-flight lookup keeps pinging every
        cycle even during a primary backoff window: it's a single lightweight
        request, and when it times out or the flight isn't found the caller
        dead-reckons the position instead. Going dark for the full backoff
        would drop the tracked flight into estimate mode with no chance to
        reacquire the moment the primary source responds again.
        """
        callsign_clean = callsign.strip()
        try:
            resp = _primary_get(_CALLSIGN_URL.format(callsign=callsign_clean))
            if resp.status_code != 200:
                logger.error(f"[{PRIMARY_NAME}] Callsign search failed for {callsign_clean}: HTTP {resp.status_code}")
                return None
            data = resp.json()
            ac_list = data.get("ac", [])
            if not ac_list:
                return None

            ac = ac_list[0]

            returned = (ac.get("flight") or "").strip().upper()
            if returned != callsign_clean.upper():
                return None

            # A tracked flight that's already airborne can briefly return a
            # missing/near-zero ground speed at the edge of coverage. Treating
            # that as "landed" wrongly pins the progress bar to 100% (see
            # _calc_progress). Only call it on-ground when the altitude actually
            # confirms it: an explicit "ground", or a real low altitude + low
            # speed. A gs dropout at cruise altitude stays airborne.
            _alt = ac.get("alt_baro")
            _alt_low = isinstance(_alt, (int, float)) and _alt < 1000
            on_ground = _alt == "ground" or (_alt_low and (ac.get("gs") or 0) < 50)

            lat = ac.get("lat")
            lon = ac.get("lon")
            if lat is None or lon is None:
                return None

            alt_baro = ac.get("alt_baro", 0)
            alt_ft   = alt_baro if isinstance(alt_baro, (int, float)) else 0
            gs       = ac.get("gs", 0) or 0
            vs       = ac.get("baro_rate", 0) or 0

            return {
                "icao24":         ac.get("hex", ""),
                "callsign":       callsign_clean,
                "latitude":       lat,
                "longitude":      lon,
                "altitude":       int(alt_ft),
                "ground_speed":   int(gs),
                "heading":        ac.get("track", 0) or 0,
                "vertical_speed": int(vs),
                "on_ground":      on_ground,
            }
        except Exception as e:
            logger.error(f"[{PRIMARY_NAME}] Callsign search failed for {callsign}: {e}")
            return None

    # ------------------------------------------------------------------
    # Flight trail (for farthest flights) — OpenSky only
    # ------------------------------------------------------------------

    def get_flight_trail(self, icao24):
        if not icao24:
            return []
        try:
            self._ensure_token()
            if not self._token:
                return []

            resp = requests.get(
                f"{BASE_URL}/api/tracks/all",
                headers={"Authorization": f"Bearer {self._token}"},
                params={"icao24": icao24.lower(), "time": 0},
                timeout=15,
            )
            if resp.status_code != 200:
                logger.debug(f"[OpenSky] Trail fetch HTTP {resp.status_code} for {icao24}")
                return []
            data   = resp.json()
            points = data.get("path", [])
            trail = []
            for p in points:
                if len(p) >= 6 and p[1] is not None and p[2] is not None:
                    if not p[5]:  # not on_ground
                        trail.append([p[1], p[2]])
            return trail
        except Exception as e:
            logger.error(f"[OpenSky] Trail fetch failed for {icao24}: {e}")
            return []
