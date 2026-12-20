"""
config.py — Compatibility shim.
Reads from config/config.json and config/secrets.json.
All existing scenes and utilities import from this module unchanged.
Call config.reload() after saving new values to pick them up at runtime.
"""
import json
import os

_BASE     = os.path.dirname(os.path.abspath(__file__))
_CFG_PATH = os.path.join(_BASE, "config", "config.json")
_SEC_PATH = os.path.join(_BASE, "config", "secrets.json")


def _load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def reload():
    """Reload config from disk — call after web UI saves changes."""
    global _cfg, _sec
    global ZONE_HOME, LOCATION_HOME, TEMPERATURE_LOCATION
    global TEMPERATURE_UNITS, DISTANCE_UNITS, SPEED_UNITS
    global CLOCK_FORMAT, JOURNEY_CODE_SELECTED, JOURNEY_BLANK_FILLER
    global AIRPORT_CODE_OVERRIDES, AIRPORT_NAME_OVERRIDES
    global BRIGHTNESS, BRIGHTNESS_NIGHT, NIGHT_BRIGHTNESS
    global NIGHT_START, NIGHT_END, GPIO_SLOWDOWN, HAT_PWM_ENABLED
    global LED_RGB_SEQUENCE, FORECAST_DAYS
    global FORECAST_MODE, FORECAST_HOURLY_START, FORECAST_HOURLY_END
    global ANIMATED_WEATHER_ICONS
    global MIN_ALTITUDE, MAX_FARTHEST, MAX_CLOSEST, EMAIL, BLOCKED_CALLSIGNS
    global AIRPORT_STATUS_LIST, ISS_ALERTS_ENABLED, WEATHER_ALERTS_ENABLED
    global ISS_MIN_ELEVATION
    global MASTER_TRACKER, OTHER_TRACKER_HOSTNAMES
    global ROUTE_CACHE_ENABLED, ROUTE_CACHE_DAYS
    global API_SOURCE_ORDER, API_SOURCE_ENABLED
    global AIRLABS_RESET_DAY, FLIGHTAWARE_RESET_DAY, FR24_RESET_DAY
    global STATS_LOG_DAYS
    global TOMORROW_API_KEY, OPENSKY_CLIENT_ID, OPENSKY_CLIENT_SECRET
    global AIRLABS_API_KEYS, AIRLABS_API_KEY
    global FLIGHTAWARE_API_KEYS, FLIGHTAWARE_API_KEY, FLIGHTAWARE_MONTHLY_LIMIT
    global FLIGHTRADAR24_KEY, AIRNOW_API_KEY

    _cfg = _load(_CFG_PATH)
    _sec = _load(_SEC_PATH)

    _loc  = _cfg.get("location", {})
    _disp = _cfg.get("display", {})
    _flt  = _cfg.get("flights", {})
    _ms   = _cfg.get("master_slave", {})
    _rc   = _cfg.get("route_cache", {})

    # Location / units
    ZONE_HOME = _loc.get("zone_home", {
        "tl_y": 0.0, "tl_x": 0.0,
        "br_y": 0.0, "br_x": 0.0,
    })
    LOCATION_HOME         = _loc.get("location_home", [0.0, 0.0])
    TEMPERATURE_LOCATION  = _loc.get("temperature_location", "")
    TEMPERATURE_UNITS     = _loc.get("temperature_units", "imperial")
    DISTANCE_UNITS        = _loc.get("distance_units", "imperial")
    SPEED_UNITS           = _loc.get("speed_units", "imperial")
    CLOCK_FORMAT          = _loc.get("clock_format", "12hr")
    JOURNEY_CODE_SELECTED = _loc.get("journey_code", "ORD")
    JOURNEY_BLANK_FILLER  = _loc.get("journey_blank_filler", " ? ")
    # Optional display-only airport code swaps, e.g. {"XXX": "YYY"} shows YYY
    # wherever XXX would appear (matrix, web mirror, stats maps).
    AIRPORT_CODE_OVERRIDES = {
        str(k).upper(): str(v)
        for k, v in _loc.get("airport_code_overrides", {}).items()
    }
    # Optional airport NAME overrides for the web map/stats popups, keyed by the
    # code as shown (include any display alias from AIRPORT_CODE_OVERRIDES).
    AIRPORT_NAME_OVERRIDES = {
        str(k).upper(): str(v)
        for k, v in _loc.get("airport_name_overrides", {}).items()
    }

    # Display
    BRIGHTNESS        = _disp.get("brightness", 100)
    BRIGHTNESS_NIGHT  = _disp.get("brightness_night", 50)
    NIGHT_BRIGHTNESS  = _disp.get("night_brightness", False)
    NIGHT_START       = _disp.get("night_start", "22:00")
    NIGHT_END         = _disp.get("night_end", "06:00")
    GPIO_SLOWDOWN     = _disp.get("gpio_slowdown", 2)
    HAT_PWM_ENABLED   = _disp.get("hat_pwm_enabled", False)
    LED_RGB_SEQUENCE  = _disp.get("led_rgb_sequence", "RGB")
    FORECAST_DAYS     = _disp.get("forecast_days", 3)
    FORECAST_MODE     = _disp.get("forecast_mode", "daily")
    FORECAST_HOURLY_START = _disp.get("forecast_hourly_start", "05:00")
    FORECAST_HOURLY_END   = _disp.get("forecast_hourly_end", "09:00")
    ANIMATED_WEATHER_ICONS = bool(_disp.get("animated_weather_icons", True))

    # Flights
    MIN_ALTITUDE         = _flt.get("min_altitude", 2000)
    MAX_FARTHEST         = _flt.get("max_farthest", 3)
    MAX_CLOSEST          = _flt.get("max_closest", 3)
    EMAIL                = _flt.get("email", "")
    BLOCKED_CALLSIGNS    = {c.strip().upper() for c in _flt.get("blocked_callsigns", []) if c.strip()}
    AIRPORT_STATUS_LIST    = _flt.get("airport_status_list", "")
    ISS_ALERTS_ENABLED     = _flt.get("iss_alerts_enabled", True)
    WEATHER_ALERTS_ENABLED = _flt.get("weather_alerts_enabled", True)
    ISS_MIN_ELEVATION      = _flt.get("iss_min_elevation", 10)

    # Master / slave
    MASTER_TRACKER          = _ms.get("master_tracker", "")
    OTHER_TRACKER_HOSTNAMES = _ms.get("other_tracker_hostnames", [])

    # Route cache
    ROUTE_CACHE_ENABLED = _rc.get("enabled", True)
    ROUTE_CACHE_DAYS    = _rc.get("days", 30)
    
    # Stats
    _stats = _cfg.get("stats", {})
    STATS_LOG_DAYS = _stats.get("stats_log_days") or 0

    # API Sources
    _apis = _cfg.get("api_sources", {})
    API_SOURCE_ORDER   = _apis.get("order",   ["AirLabs", "FlightAware", "FR24"])
    API_SOURCE_ENABLED = _apis.get("enabled", {})
    _legacy = max(1, min(31, int(_apis.get("reset_day", 1))))
    AIRLABS_RESET_DAY     = max(1, min(31, int(_apis.get("airlabs_reset_day",     _legacy))))
    FLIGHTAWARE_RESET_DAY = max(1, min(31, int(_apis.get("flightaware_reset_day", _legacy))))
    FR24_RESET_DAY        = max(1, min(31, int(_apis.get("fr24_reset_day",        _legacy))))

    # Secrets
    TOMORROW_API_KEY          = _sec.get("tomorrow_api_key", "")
    OPENSKY_CLIENT_ID         = _sec.get("opensky_client_id", "")
    OPENSKY_CLIENT_SECRET     = _sec.get("opensky_client_secret", "")
    AIRLABS_API_KEYS          = _sec.get("airlabs_api_keys", [])
    AIRLABS_API_KEY           = AIRLABS_API_KEYS[0] if AIRLABS_API_KEYS else _sec.get("airlabs_api_key", "")
    FLIGHTAWARE_API_KEYS      = _sec.get("flightaware_api_keys", [])
    FLIGHTAWARE_API_KEY       = FLIGHTAWARE_API_KEYS[0] if FLIGHTAWARE_API_KEYS else _sec.get("flightaware_api_key", "")
    FLIGHTAWARE_MONTHLY_LIMIT = _sec.get("flightaware_monthly_limit", 4.50)
    FLIGHTRADAR24_KEY         = _sec.get("flightradar24_key", "")
    AIRNOW_API_KEY            = _sec.get("airnow_api_key", "")


def display_airport_code(code):
    """Map a real IATA code to what should be shown on the display.

    Applies AIRPORT_CODE_OVERRIDES for display purposes only.
    Unknown/blank codes are returned unchanged.
    """
    if not code:
        return code
    return AIRPORT_CODE_OVERRIDES.get(str(code).upper(), code)


def airport_name_override(code):
    """Return the overridden display name for a code, or "" if none."""
    if not code:
        return ""
    return AIRPORT_NAME_OVERRIDES.get(str(code).upper(), "")


# Initial load on import
_cfg = {}
_sec = {}
reload()
