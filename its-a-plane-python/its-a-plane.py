#!/usr/bin/python3
import threading
import os
import json
import sys
import logging

# Route logging + stray print()/stderr through the journal at a consistent format
logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("urllib3.connectionpool").setLevel(logging.ERROR)


class _PrintToLog:
    def __init__(self, logger): self._log = logger
    def write(self, msg):
        msg = msg.rstrip()
        if msg:
            self._log.info(msg)
    def flush(self): pass


sys.stdout = _PrintToLog(logging.getLogger("stdout"))
sys.stderr = _PrintToLog(logging.getLogger("stderr"))

def _ensure_config():
    """
    Create default config files on first run if they don't exist.
    This lets the web UI load even before the user has configured anything.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cfg_dir  = os.path.join(base_dir, "config")
    os.makedirs(cfg_dir, exist_ok=True)

    cfg_path = os.path.join(cfg_dir, "config.json")
    sec_path = os.path.join(cfg_dir, "secrets.json")

    default_cfg = {
        "location": {
            "zone_home": {
                "tl_y": 41.921123,
                "tl_x": -87.695088,
                "br_y": 41.840319,
                "br_x": -87.539345
            },
            "location_home": [41.882772, -87.623225],
            "temperature_location": "41.882772,-87.623225",
            "temperature_units": "imperial",
            "distance_units": "imperial",
            "speed_units": "imperial",
            "clock_format": "12hr",
            "journey_code": "ORD",
            "journey_blank_filler": " ? "
        },
        "display": {
            "brightness": 100,
            "brightness_night": 50,
            "night_brightness": False,
            "night_start": "22:00",
            "night_end": "06:00",
            "gpio_slowdown": 2,
            "hat_pwm_enabled": False,
            "forecast_days": 3,
            "forecast_mode": "daily",
            "forecast_hourly_start": "05:00",
            "forecast_hourly_end": "09:00",
            "animated_weather_icons": True
        },
        "flights": {
            "min_altitude": 2000,
            "max_farthest": 3,
            "max_closest": 3,
            "email": ""
        },
        "master_slave": {
            "master_tracker": "",
            "other_tracker_hostnames": []
        },
        "route_cache": {
            "enabled": True,
            "days": 30
        },
        "api_sources": {
            "order": ["AirLabs", "FlightAware", "FR24"],
            "enabled": {
                "AirLabs": True,
                "FlightAware": True,
                "FR24": True
            }
        },
    }

    default_sec = {
        "tomorrow_api_key": "",
        "opensky_client_id": "",
        "opensky_client_secret": "",
        "airlabs_api_keys": [],
        "flightaware_api_keys": [],
        "flightaware_monthly_limit": 5.00,
        "flightradar24_key": "",
        "moon_key": ""
    }

    if not os.path.exists(cfg_path):
        with open(cfg_path, "w") as f:
            json.dump(default_cfg, f, indent=2)
        print("[Setup] Created default config/config.json — edit via web UI at :8080/config")

    if not os.path.exists(sec_path):
        with open(sec_path, "w") as f:
            json.dump(default_sec, f, indent=2)
        print("[Setup] Created default config/secrets.json — add your API keys via web UI at :8080/config")


if __name__ == "__main__":
    base_dir = os.path.dirname(os.path.abspath(__file__))

    # Ensure config files exist before anything else loads
    _ensure_config()

    sys.path.insert(0, base_dir)

    # Build/open the airports and cities SQLite databases now, while still
    # root: the LED matrix drops privileges later, after which new files
    # can't be created. The first run converts the JSON files (~30 s on a Pi 3).
    try:
        from utilities import airports as _airports, landmarks as _landmarks
        _airports.preload()
        _landmarks.preload()
    except Exception as e:
        print(f"[Startup] Geo database preload failed: {e}")

    # Start the web UI in a background thread of this process (one Python
    # process instead of two — saves ~30 MB on a Pi 3; logs go to the journal)
    from web.apppublic import app as _flask_app
    from utilities.web_port import get_web_port
    _web_port = get_web_port()
    def _run_flask():
        _flask_app.run(host="0.0.0.0", port=_web_port, debug=False, use_reloader=False)
    threading.Thread(target=_run_flask, daemon=True).start()

    # Start display loop
    from display import Display
    run_text = Display()
    run_text.run()
