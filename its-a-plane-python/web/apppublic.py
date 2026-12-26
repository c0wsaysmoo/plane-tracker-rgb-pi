#!/usr/bin/python3
from flask import Flask, render_template, jsonify, send_from_directory, request
import json
import os
import sys
import subprocess
import time
from datetime import datetime, timezone

# Suppress Flask request logging
import logging
logging.getLogger('werkzeug').setLevel(logging.ERROR)

logger = logging.getLogger(__name__)

# Ensure project root is in path for utilities imports
_WEB_DIR  = os.path.dirname(__file__)
_BASE_DIR = os.path.abspath(os.path.join(_WEB_DIR, ".."))
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)

try:
    from config import MASTER_TRACKER as _MASTER_TRACKER
except Exception:
    _MASTER_TRACKER = ""

WEB_DIR  = _WEB_DIR
BASE_DIR = _BASE_DIR
app = Flask(
    __name__,
    template_folder=os.path.join(WEB_DIR, "templates"),
    static_folder=os.path.join(WEB_DIR, "static")
)

CLOSEST_FILE  = os.path.join(BASE_DIR, "close.txt")
FARTHEST_FILE = os.path.join(BASE_DIR, "farthest.txt")
TRACKED_FILE  = os.path.join(BASE_DIR, "tracked_flight.json")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"Could not load {path}: {e}")
        return default


def search_route(origin, destination):
    """Search for flights on a route using FR24 flight-summary/light."""
    origin      = origin.strip().upper()
    destination = destination.strip().upper()
    try:
        from utilities.flightradar import FR24Client
        fr24 = FR24Client()
        if not fr24.ok:
            return {"found": False, "error": "FR24 not configured"}

        from datetime import datetime, timezone, timedelta
        import requests as _req
        now_utc  = datetime.now(timezone.utc)
        from_utc = (now_utc - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S")
        to_utc   = (now_utc + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S")

        from config import FLIGHTRADAR24_KEY as _KEY
        r = _req.get(
            "https://fr24api.flightradar24.com/api/flight-summary/light",
            headers={"Accept": "application/json", "Accept-Version": "v1",
                     "Authorization": f"Bearer {_KEY}"},
            params={"flight_datetime_from": from_utc, "flight_datetime_to": to_utc,
                    "airports": f"outbound:{origin},inbound:{destination}",
                    "limit": 20, "sort": "desc"},
            timeout=10,
        )
        if r.status_code != 200:
            return {"found": False, "error": f"FR24 HTTP {r.status_code}"}

        flights = r.json().get("data", [])
        results = []
        for f in flights:
            results.append({
                "callsign":    f.get("callsign", "").strip(),
                "number":      f.get("flight", ""),
                "airline":     f.get("painted_as", ""),
                "origin":      origin,
                "destination": destination,
                "dep_time":    f.get("datetime_takeoff", ""),
                "is_live":     not f.get("flight_ended", True),
                "status":      "En route" if not f.get("flight_ended", True) else "Landed",
            })
        return {"found": bool(results), "flights": results}
    except Exception as e:
        logger.exception("Route search error")
        return {"found": False, "error": str(e)}

def _fa_lookup_callsign(callsign):
    """
    Call FlightAware /flights/{ident} and return flights from yesterday through
    tomorrow as picker dicts — so a long-haul that departed yesterday but is
    still airborne, or tomorrow's departure, can both be found and tracked.
    """
    from time import time as _time
    from datetime import timedelta
    now = _time()
    results = []
    try:
        from utilities.flightaware import _get_active_key, _parse_flight, BASE_URL, _increment_usage, is_available as _fa_ok
        import requests as _req
        if not _fa_ok():
            return []
        key = _get_active_key()
        now_utc = datetime.now(timezone.utc)
        r = _req.get(
            f"{BASE_URL}/flights/{callsign}",
            headers={"x-apikey": key},
            params={
                "max_pages": 1,
                "start": (now_utc - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end":   (now_utc + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            timeout=10,
        )
        _increment_usage(key)
        # Log the lookup call
        try:
            from utilities.routelookup import _log_usage
            _log_usage("FlightAware(lookup)", callsign, None, None)
        except Exception:
            pass
        if r.status_code != 200:
            logger.warning(f"[lookup] FlightAware HTTP {r.status_code} for {callsign}")
            return []
        flights = r.json().get("flights", [])
        logger.info(f"[lookup] FlightAware returned {len(flights)} flights for {callsign}")
        for f in flights:
            parsed = _parse_flight(f)
            sched_dep = parsed.get("time_scheduled_departure")
            # Yesterday through tomorrow (landed/cancelled ones are dropped
            # later in the merge, leaving e.g. a still-airborne long-haul)
            if sched_dep and abs(sched_dep - now) > 2 * 86400:
                continue
            origin = parsed.get("origin_iata", "")
            dest   = parsed.get("dest_iata", "")
            if not origin and not dest:
                continue
            status = f.get("status", "Scheduled")
            # Use the operating ident FA resolved, not the searched one — a
            # marketing number like UA4746 resolves to SKW4746, which is what
            # the aircraft broadcasts and what ADS-B tracking needs
            actual_ident = (f.get("ident_icao") or f.get("ident") or callsign).strip().upper()
            results.append({
                "flight_id":           f.get("fa_flight_id", ""),
                "callsign":            actual_ident,
                "registration":        f.get("registration", ""),
                "aircraft":            f.get("aircraft_type", ""),
                "airline":             parsed.get("airline_name", ""),
                "origin":              origin,
                "destination":         dest,
                "latitude":            0, "longitude": 0, "altitude": 0,
                "is_live":             status == "En Route",
                "status":              status,
                "scheduled_departure": sched_dep,
                "cached_route": {
                    "origin":               origin,
                    "origin_latitude":      parsed.get("origin_lat"),
                    "origin_longitude":     parsed.get("origin_lon"),
                    "destination":          dest,
                    "destination_latitude": parsed.get("dest_lat"),
                    "destination_longitude":parsed.get("dest_lon"),
                    "time_scheduled_departure": sched_dep,
                    "time_scheduled_arrival":   parsed.get("time_scheduled_arrival"),
                    "time_real_departure":      parsed.get("time_real_departure"),
                    "time_estimated_arrival":   parsed.get("time_estimated_arrival"),
                },
            })
    except Exception as e:
        logger.exception("[lookup] _fa_lookup_callsign error")
    return results


# --- Routes ---

@app.get("/")
def index():
    try:
        from config import JOURNEY_CODE_SELECTED
    except Exception:
        JOURNEY_CODE_SELECTED = "ORD"
    return render_template("index.html", airport_code=JOURNEY_CODE_SELECTED)

@app.get("/closest/json")
def closest_json():
    return jsonify(load_json(CLOSEST_FILE, {}))

@app.get("/farthest/json")
def farthest_json():
    return jsonify(load_json(FARTHEST_FILE, []))

@app.get("/api_calls/log")
def api_calls_log():
    return render_template("api_calls_log.html")

@app.get("/api_calls/log/json")
def api_calls_log_json():
    return send_from_directory(BASE_DIR, "api_calls.log", mimetype="text/plain")

@app.get("/closest/log")
def closest_log_page():
    return render_template("log_viewer.html",
        title="Closest Flights Log", data_url="/closest/json", mode="flights")

@app.get("/farthest/log")
def farthest_log_page():
    return render_template("log_viewer.html",
        title="Farthest Flights Log", data_url="/farthest/json", mode="flights")

@app.get("/counter/log")
def counter_log_page():
    return render_template("log_viewer.html",
        title="Flight Counter Log", data_url="/counter", mode="counter")

@app.get("/closest")
def closest_page():
    return render_template("closest_map.html")

@app.get("/farthest")
def farthest_page():
    return render_template("farthest_map.html")

@app.get("/tracked/json")
def tracked_json():
    return jsonify(load_json(TRACKED_FILE, {"callsign": ""}))

@app.post("/tracked/lookup")
def tracked_lookup():
    """
    Call 1: Look up a callsign.
    - AirLabs / FR24 (whichever is enabled first in the source order) → the
      current or next instance of the flight
    - FlightAware /flights/{ident} → scheduled instances (always fetched, so a
      currently-flying instance never hides later departures of the same number)
    - Both lists are merged into one picker; single combined result auto-selects
    - Fallback: ADS-B position only
    """
    data     = request.get_json(force=True)
    callsign = data.get("callsign", "").strip().upper()
    if not callsign:
        return jsonify({"found": False, "error": "No callsign provided"})

    try:
        live_results = []

        # ── Path 1: AirLabs / FR24 (first enabled source that finds it) ──
        try:
            from utilities.routelookup import (
                _source_config, _airlabs_tracked, _airlabs_ok,
                _fr24_tracked, _fr24_ok, _log_usage,
            )
            from utilities.airports import get_airport_coords as _gac
            _order, _enabled = _source_config()
            _fns = {"AirLabs": (_airlabs_tracked, _airlabs_ok),
                    "FR24":    (_fr24_tracked,    _fr24_ok)}
            for source in _order:
                if source not in _fns or not _enabled.get(source, True):
                    continue
                fn, check = _fns[source]
                if not check():
                    continue
                f = fn(callsign)
                _log_usage(f"{source}(lookup)", callsign,
                           f.get("origin") if f else None,
                           f.get("destination") if f else None)
                if not f or not (f.get("origin") or f.get("destination")):
                    continue
                origin_iata = f.get("origin") or ""
                dest_iata   = f.get("destination") or ""
                oc = _gac(origin_iata) if origin_iata else {}
                dc = _gac(dest_iata)   if dest_iata   else {}
                is_live   = bool(f.get("is_live"))
                sched_dep = f.get("time_scheduled_departure")
                if is_live and sched_dep and sched_dep > time.time():
                    # Airborne flights can't depart in the future: the source sent
                    # another leg's time. Left as-is, the tracker would wait for it
                    # before looking for the plane. Use the real departure instead.
                    real_dep  = f.get("time_real_departure")
                    sched_dep = real_dep if real_dep and real_dep <= time.time() else None
                live_results = [{
                    "flight_id":           f.get("flight_id", ""),
                    "callsign":            callsign,
                    "registration":        f.get("registration", ""),
                    "aircraft":            f.get("aircraft_type", "") or f.get("plane", ""),
                    "airline":             f.get("airline_name", ""),
                    "origin":              origin_iata,
                    "destination":         dest_iata,
                    "latitude":            f.get("latitude") or 0,
                    "longitude":           f.get("longitude") or 0,
                    "altitude":            f.get("altitude") or 0,
                    "is_live":             is_live,
                    "status":              "Airborne" if is_live else "Scheduled",
                    "scheduled_departure": float(sched_dep) if sched_dep else None,
                    "cached_route": {
                        "origin":               origin_iata,
                        "origin_latitude":      oc.get("lat"),
                        "origin_longitude":     oc.get("lon"),
                        "destination":          dest_iata,
                        "destination_latitude": f.get("dest_lat") or dc.get("lat"),
                        "destination_longitude":f.get("dest_lon") or dc.get("lon"),
                        "time_scheduled_departure": sched_dep,
                        "time_scheduled_arrival":   f.get("time_scheduled_arrival"),
                        "time_real_departure":      f.get("time_real_departure"),
                        "time_estimated_arrival":   f.get("time_estimated_arrival"),
                    },
                }]
                logger.info(f"[lookup] {source}: {origin_iata}→{dest_iata} for {callsign}")
                break
        except Exception:
            logger.exception("[lookup] AirLabs/FR24 lookup error")

        # ── Path 2: FlightAware scheduled lookup ──
        # Always fetched, even when Path 1 found an airborne flight, so that when
        # several flights share a callsign the later scheduled instances are
        # offered in the picker instead of auto-selecting the one flying now.
        try:
            fa_results = _fa_lookup_callsign(callsign)
        except Exception:
            fa_results = []

        live_now = [lr for lr in live_results if lr.get("is_live")]
        merged = list(live_results)
        for r in fa_results:
            status = (r.get("status") or "").lower()
            # Can't track a flight that already landed or was cancelled
            if "arrived" in status or "cancel" in status:
                continue
            if live_now and "en route" in status:
                # FlightAware's copy of the flight Path 1 already reports live.
                # AirLabs can mix in the schedule of another leg with the same
                # flight number, so keep FlightAware's times for this leg.
                for lr in live_now:
                    if (lr.get("origin"), lr.get("destination")) != (r.get("origin"), r.get("destination")):
                        continue
                    lr["scheduled_departure"] = r.get("scheduled_departure") or lr.get("scheduled_departure")
                    lr["registration"] = lr.get("registration") or r.get("registration", "")
                    lr_route, fa_route = lr.get("cached_route") or {}, r.get("cached_route") or {}
                    for k in ("time_scheduled_departure", "time_scheduled_arrival",
                              "time_real_departure", "time_estimated_arrival"):
                        if fa_route.get(k):
                            lr_route[k] = fa_route[k]
                continue
            dep = r.get("scheduled_departure")
            if dep and any(abs(dep - lr["scheduled_departure"]) < 1800
                           for lr in live_results if lr.get("scheduled_departure")):
                continue
            merged.append(r)
        merged.sort(key=lambda r: r.get("scheduled_departure") or 0)

        if len(merged) == 1:
            r = merged[0]
            dep = r.get("scheduled_departure")
            dep_str = f" DEP {datetime.fromtimestamp(dep, tz=timezone.utc).strftime('%H:%M UTC')}" if dep else ""
            return jsonify({"found": True, "multiple": False, "callsign": callsign, "flight": r,
                            "summary": f"{r['airline'] or callsign} {r['origin']}→{r['destination']} ({r['status']}){dep_str}"})
        elif len(merged) > 1:
            n_live = sum(1 for r in merged if r.get("status") == "Airborne")
            note = f" ({n_live} airborne)" if n_live else ""
            return jsonify({"found": True, "multiple": True, "callsign": callsign, "flights": merged,
                            "summary": f"{len(merged)} flights found{note} — please select one"})

        # ── Path 3: ADS-B position-only fallback ──
        from utilities.opensky import OpenSkyClient
        state = OpenSkyClient().find_callsign(callsign)
        if state:
            return jsonify({
                "found": True, "multiple": False, "callsign": callsign,
                "flight": {
                    "flight_id": "", "callsign": callsign,
                    "registration": state.get("icao24", ""),
                    "aircraft": "", "airline": "", "origin": "", "destination": "",
                    "latitude": state.get("latitude"), "longitude": state.get("longitude"),
                    "altitude": state.get("altitude", 0), "is_live": True,
                    "status": "Airborne", "scheduled_departure": None, "cached_route": None,
                },
                "summary": f"{callsign} is airborne (position only — no route data)",
            })

        return jsonify({
            "found": False, "callsign": callsign,
            "summary": f"{callsign} not found — check the callsign or try again closer to departure.",
        })

    except Exception as e:
        logger.exception("[lookup] Error")
        return jsonify({"found": False, "error": str(e)})

def _save_tracked(payload):
    with open(TRACKED_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


@app.post("/tracked/set")
def tracked_set():
    """Track a flight. mode "replace" (default) tracks just this flight and drops
    any queued legs; mode "append" adds it as the next leg of a multi-leg trip.
    The overhead loop moves on to queued legs as each one lands."""
    data         = request.get_json(force=True)
    callsign     = data.get("callsign", "").strip().upper()
    cached_route = data.get("cached_route")
    flight_id    = data.get("flight_id", "")
    sched_dep    = data.get("scheduled_departure")
    mode         = data.get("mode", "replace")
    try:
        leg = {"callsign": callsign}
        if cached_route:  leg["cached_route"]        = cached_route
        if flight_id:     leg["flight_id"]           = flight_id
        if sched_dep:     leg["scheduled_departure"] = sched_dep

        current = load_json(TRACKED_FILE, {"callsign": ""})
        if mode == "append" and callsign and current.get("callsign"):
            queue = current.get("queue") or []
            queue.append(leg)
            # Keep legs in departure order; legs with no known time go last
            queue.sort(key=lambda l: (l.get("scheduled_departure") is None,
                                      l.get("scheduled_departure") or 0))
            current["queue"] = queue
            _save_tracked(current)
            n = (current.get("leg") or 1) + 1 + next(i for i, l in enumerate(queue) if l is leg)
            return jsonify({"message": f"Added {callsign} as leg {n}."})

        _save_tracked(leg)
        msg = f"Now tracking {callsign}." if callsign else "Tracking cleared."
        return jsonify({"message": msg})
    except Exception as e:
        return jsonify({"message": f"Error saving: {e}"}), 500

@app.post("/tracked/remove")
def tracked_remove():
    """Remove one leg. index 0 is the current leg (the next queued leg takes its
    place); 1+ are queued legs in order."""
    index = int((request.get_json(force=True) or {}).get("index", -1))
    try:
        current = load_json(TRACKED_FILE, {"callsign": ""})
        queue   = current.get("queue") or []
        if index == 0:
            if queue:
                new = dict(queue[0])
                new["leg"] = current.get("leg") or 1
                if queue[1:]:
                    new["queue"] = queue[1:]
            else:
                new = {"callsign": ""}
            _save_tracked(new)
        elif 1 <= index <= len(queue):
            queue.pop(index - 1)
            if queue:
                current["queue"] = queue
            else:
                current.pop("queue", None)
            _save_tracked(current)
        else:
            return jsonify({"message": "No such leg."}), 400
        return jsonify({"message": "Leg removed."})
    except Exception as e:
        return jsonify({"message": f"Error saving: {e}"}), 500

@app.post("/search/route")
def search_route_endpoint():
    data        = request.get_json(force=True)
    origin      = data.get("origin", "").strip().upper()
    destination = data.get("destination", "").strip().upper()
    if not origin or not destination:
        return jsonify({"found": False, "error": "Origin and destination required"})
    return jsonify(search_route(origin, destination))

@app.get("/debug/route")
def debug_route():
    """Debug endpoint (deprecated)."""
    return jsonify({"error": "Debug route endpoint deprecated"})

@app.get("/overhead/json")
def overhead_json():
    """Return current overhead flight data for slave trackers."""
    try:
        with open(os.path.join(BASE_DIR, "current_overhead.json"), "r") as f:
            data = json.load(f)
        if not isinstance(data, list):
            data = []
    except Exception:
        data = []
    return jsonify(data)

@app.get("/tracked/json/live")
def tracked_json_live():
    """Return the *live* tracked flight data (position/altitude/ETA) for slave
    trackers. current_tracked.json is written every grab cycle by Overhead._grab;
    it carries the live fields, unlike tracked_flight.json which only stores the
    set callsign/route. Falls back to the static file if the live file is missing."""
    def _with_landmark(data):
        # Attach the nearest-landmark name so the web mirror can render the same
        # stats line as the matrix (trackedstats.py derives this live from lat/lon).
        try:
            if (isinstance(data, dict)
                    and data.get("latitude") is not None
                    and data.get("longitude") is not None
                    and "nearest_landmark" not in data):
                from utilities.landmarks import get_nearest_landmark
                nearest = get_nearest_landmark(data["latitude"], data["longitude"])
                if nearest and nearest.get("name"):
                    data["nearest_landmark"] = nearest["name"]
        except Exception:
            pass
        return data
    try:
        with open(os.path.join(BASE_DIR, "current_tracked.json"), "r") as f:
            return jsonify(_with_landmark(json.load(f)))
    except Exception:
        try:
            with open(os.path.join(BASE_DIR, "tracked_flight.json"), "r") as f:
                return jsonify(_with_landmark(json.load(f)))
        except Exception:
            return jsonify({"callsign": ""})

@app.get("/weather/json")
def weather_json():
    """Serve cached weather data (temp, humidity, weatherCode, forecast) to slave Pis."""
    _cache_dir = os.path.join(BASE_DIR, ".cache")
    temp_data = humidity_data = weather_code_data = None
    forecast_data = []
    try:
        with open(os.path.join(_cache_dir, "temperature.json"), "r") as f:
            obj = json.load(f)
            vals = obj.get("data", [])
            if isinstance(vals, list) and len(vals) >= 2:
                temp_data, humidity_data = vals[0], vals[1]
                weather_code_data = vals[2] if len(vals) >= 3 else None
    except Exception:
        pass
    try:
        with open(os.path.join(_cache_dir, "forecast.json"), "r") as f:
            obj = json.load(f)
            forecast_data = obj.get("data", [])
    except Exception:
        forecast_data = []
    hourly_data = []
    try:
        with open(os.path.join(_cache_dir, "hourly_forecast.json"), "r") as f:
            obj = json.load(f)
            hourly_data = obj.get("data", [])
    except Exception:
        hourly_data = []
    moon_phase = None
    try:
        with open(os.path.join(_cache_dir, "moonphase.json"), "r") as f:
            obj = json.load(f)
            moon_phase = obj.get("data")
    except Exception:
        pass
    return jsonify({
        "temperature": temp_data,
        "humidity":    humidity_data,
        "weatherCode": weather_code_data,
        "forecast":         forecast_data,
        "hourly_forecast":  hourly_data,
        "moonPhase":        moon_phase,
    })

@app.get("/clock/json")
def clock_json():
    """Serve astronomy data and pre-computed clock alerts to slave Pis."""
    result = {"sunrise": "", "sunset": "", "alerts": []}
    try:
        with open(os.path.join(BASE_DIR, ".cache", "suntimes.json"), "r") as f:
            obj = json.load(f)
        data = obj.get("data", obj)
        result.update({
            "sunrise": data.get("sunrise", ""),
            "sunset":  data.get("sunset", ""),
        })
    except Exception:
        pass

    alerts = []
    try:
        from utilities.airport_status import get_airport_alerts
        alerts.extend(get_airport_alerts())
    except Exception:
        pass
    try:
        from utilities.iss import get_iss_alert
        iss = get_iss_alert()
        if iss:
            alerts.append(iss)
    except Exception:
        pass
    try:
        from utilities.nws import get_nws_alerts
        alerts.extend(get_nws_alerts())
    except Exception:
        pass
    result["alerts"] = alerts

    return jsonify(result)

@app.get("/iss/json")
def iss_json():
    """Serve computed ISS alert and pass data to slave Pis."""
    try:
        from utilities.iss import get_iss_alert, get_iss_pass_data, get_iss_position, get_iss_passes
        return jsonify({"alert": get_iss_alert(),
                        "pass_data": get_iss_pass_data(),
                        "position": get_iss_position(),
                        "passes": get_iss_passes()})
    except Exception:
        return jsonify({"alert": None, "pass_data": None, "position": None, "passes": []})

@app.get("/api/iss-position")
def iss_position():
    """Current ISS sub-satellite point for the route maps. {lat, lon, alt_km} or null."""
    try:
        from utilities.iss import get_iss_position
        return jsonify(get_iss_position())
    except Exception:
        return jsonify(None)

@app.get("/api/iss-passes")
def iss_passes():
    """Upcoming ISS passes over the home location, for the stats page."""
    try:
        from utilities.iss import get_iss_passes
        return jsonify(get_iss_passes())
    except Exception:
        return jsonify([])

@app.get("/api/iss-groundtrack")
def iss_groundtrack():
    """ISS ground track for the route maps. {points, current_index} or null."""
    try:
        from utilities.iss import get_iss_groundtrack
        return jsonify(get_iss_groundtrack())
    except Exception:
        return jsonify(None)

@app.get("/nws/json")
def nws_json():
    """Serve computed NWS weather alerts to slave Pis."""
    try:
        from utilities.nws import get_nws_alerts
        return jsonify(get_nws_alerts())
    except Exception:
        return jsonify([])

@app.get("/airport-status/json")
def airport_status_json():
    """Serve computed FAA airport alerts to slave Pis."""
    try:
        from utilities.airport_status import get_airport_alerts
        return jsonify(get_airport_alerts())
    except Exception:
        return jsonify([])

@app.get("/logos/<path:filename>")
def serve_logo(filename):
    """Serve airline logo PNGs from ~/logos/."""
    import io
    from PIL import Image
    logo_path = os.path.expanduser(f"~/logos/{filename}")
    if not os.path.isfile(logo_path):
        return ("Not found", 404)
    try:
        img = Image.open(logo_path).convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        from flask import Response
        return Response(buf.read(), mimetype="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})
    except Exception as e:
        return (str(e), 500)

@app.get("/icons/<path:filename>")
def serve_icon(filename):
    """Serve weather icon PNGs upscaled to 64x64 for web display."""
    import io
    from PIL import Image
    # Try common icon locations
    for candidate in [
        os.path.join(BASE_DIR, "icons", filename),
        os.path.join(BASE_DIR, "..", "icons", filename),
        os.path.expanduser(f"~/icons/{filename}"),
    ]:
        if os.path.isfile(candidate):
            icon_path = candidate
            break
    else:
        app.logger.warning(f"Icon not found: {filename} (checked BASE_DIR={BASE_DIR})")
        return ("Not found", 404)
    try:
        img = Image.open(icon_path).convert("RGBA")
        img = img.resize((64, 64), Image.NEAREST)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        from flask import Response
        return Response(buf.read(), mimetype="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})
    except Exception as e:
        return (str(e), 500)

@app.get("/stats")
def stats_page():
    return render_template("stats.html")

@app.get("/stats/<date>")
def stats_day_page(date):
    return render_template("stats_day.html")

@app.get("/airport-code")
def airport_code():
    try:
        import importlib
        import config as _config
        importlib.reload(_config)
        code = getattr(_config, "JOURNEY_CODE_SELECTED", "ORD")
        lat, lon = getattr(_config, "LOCATION_HOME", [None, None])
    except Exception:
        code = "ORD"
        lat, lon = None, None

    location_name = ""
    if lat is not None and lon is not None:
        try:
            import requests as _req
            # Cache in app context so Nominatim is only called once per run
            cache_key = f"_nominatim_{lat}_{lon}"
            cached = getattr(app, cache_key, None)
            if cached is not None:
                location_name = cached
            else:
                r = _req.get(
                    "https://nominatim.openstreetmap.org/reverse",
                    params={"lat": lat, "lon": lon, "format": "json", "zoom": 15},
                    headers={"User-Agent": "plane-tracker-rgb-pi/1.0"},
                    timeout=5,
                )
                if r.status_code == 200:
                    addr = r.json().get("address", {})
                    # Try neighbourhood/suburb first, then fall back to town/city
                    neighbourhood = (
                        addr.get("neighbourhood")
                        or addr.get("suburb")
                        or addr.get("city_district")
                        or addr.get("district")
                        or addr.get("quarter")
                        or addr.get("village")
                    )
                    city = (
                        addr.get("city")
                        or addr.get("town")
                        or addr.get("county")
                    )
                    if neighbourhood and city:
                        location_name = f"{neighbourhood}, {city}"
                    elif city:
                        location_name = city
                    setattr(app, cache_key, location_name)
        except Exception as e:
            logger.warning(f"Reverse geocode failed: {e}")

    return jsonify({"code": code, "name": location_name})

@app.get("/counter")
def flight_counter():
    """Return full flight counter log in new date-keyed format."""
    try:
        with open(os.path.join(BASE_DIR, "flight_counter.json"), "r") as f:
            log = json.load(f)
        # Handle old flat format
        if "date" in log and "callsigns" in log:
            log = {log["date"]: {
                "date": log["date"],
                "count": log["count"],
                "flights": [{"callsign": c, "time": "00:00:00", "hour": 0} for c in log["callsigns"]],
                "first_seen": "",
                "last_seen": "",
            }}
        # Apply display airport-code overrides (config: airport_code_overrides) so the stats
        # maps/charts show the preferred code. This also merges history logged
        # under either code onto one node, since both resolve to the same place.
        try:
            from config import display_airport_code as _dac
            for _day in log.values():
                for _fl in _day.get("flights", []):
                    if _fl.get("origin"):
                        _fl["origin"] = _dac(_fl["origin"])
                    if _fl.get("dest"):
                        _fl["dest"] = _dac(_fl["dest"])
        except Exception:
            pass
        return jsonify(log)
    except Exception:
        return jsonify({})

@app.get("/counter/summary")
def flight_counter_summary():
    """Return daily summary stats for graphing."""
    try:
        with open(os.path.join(BASE_DIR, "flight_counter.json"), "r") as f:
            log = json.load(f)

        # Handle both old format (flat) and new format (date-keyed)
        if "date" in log and "callsigns" in log:
            # Old format — single day flat object
            log = {log["date"]: {
                "date": log["date"],
                "count": log["count"],
                "flights": [{"callsign": c, "hour": 0} for c in log["callsigns"]],
                "first_seen": "",
                "last_seen": "",
            }}

        summary = []
        for day, data in sorted(log.items()):
            by_hour = [0] * 24
            for flight in data.get("flights", []):
                by_hour[flight.get("hour", 0)] += 1
            summary.append({
                "date":       day,
                "count":      data["count"],
                "by_hour":    by_hour,
                "first_seen": data.get("first_seen", ""),
                "last_seen":  data.get("last_seen", ""),
            })
        return jsonify(summary)
    except Exception as e:
        return jsonify([])

@app.get("/maps/<path:filename>")
def maps(filename):
    maps_dir = os.path.join(WEB_DIR, "static/maps")
    return send_from_directory(maps_dir, filename)

@app.get("/config")
def config_page():
    return render_template("config.html")

@app.get("/api/config")
def config_get():
    cfg_path = os.path.join(BASE_DIR, "config", "config.json")
    sec_path = os.path.join(BASE_DIR, "config", "secrets.json")
    os.makedirs(os.path.join(BASE_DIR, "config"), exist_ok=True)
    try:
        with open(cfg_path, "r") as f: cfg = json.load(f)
    except Exception: cfg = {}
    try:
        with open(sec_path, "r") as f: sec = json.load(f)
    except Exception: sec = {}
    def _mask(v):
        if isinstance(v, str) and len(v) > 8: return v[:4] + "****" + v[-4:]
        return v
    sec_masked = {}
    for k, v in sec.items():
        if isinstance(v, list): sec_masked[k] = [_mask(i) for i in v]
        else: sec_masked[k] = _mask(v)
    return jsonify({"config": cfg, "secrets": sec_masked})

@app.post("/api/config")
def config_save():
    data = request.get_json(force=True)
    errors = []
    if "config" in data:
        try:
            cfg_path = os.path.join(BASE_DIR, "config", "config.json")
            os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(data["config"], f, indent=2)
        except Exception as e: errors.append(f"Config save error: {e}")
    if "secrets" in data:
        try:
            sec_path = os.path.join(BASE_DIR, "config", "secrets.json")
            os.makedirs(os.path.dirname(sec_path), exist_ok=True)
            try:
                with open(sec_path, "r") as f: existing = json.load(f)
            except Exception: existing = {}
            for k, v in data["secrets"].items():
                if isinstance(v, list):
                    merged = []
                    for i, item in enumerate(v):
                        if isinstance(item, str) and "****" in item:
                            merged.append(existing.get(k, [None]*(i+1))[i] if i < len(existing.get(k,[])) else item)
                        else: merged.append(item)
                    existing[k] = merged
                elif isinstance(v, str) and "****" in v: pass
                else: existing[k] = v
            with open(sec_path, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)
        except Exception as e: errors.append(f"Secrets save error: {e}")
    try:
        import config as _config; _config.reload()
    except Exception as e: errors.append(f"Reload error: {e}")
    if errors: return jsonify({"ok": False, "errors": errors}), 500
    return jsonify({"ok": True, "message": "Config saved and reloaded"})

@app.post("/api/restart")
def api_restart():
    import subprocess, threading
    def _do_restart():
        import time; time.sleep(0.5)
        result = subprocess.run(["sudo", "systemctl", "restart", "its-a-plane"], capture_output=True)
        if result.returncode != 0:
            open(os.path.join(BASE_DIR, ".restart_requested"), "w").close()
    threading.Thread(target=_do_restart, daemon=True).start()
    return jsonify({"ok": True})

@app.get("/api/system")
def api_system():
    import subprocess
    import os
    result = {}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            result["cpu_temp_c"] = round(int(f.read().strip()) / 1000, 1)
    except Exception: result["cpu_temp_c"] = None
    try:
        with open("/proc/uptime") as f:
            result["uptime_secs"] = int(float(f.read().split()[0]))
    except Exception: result["uptime_secs"] = None
    try:
        with open("/proc/loadavg") as f:
            parts = f.read().split()
            result["load_1"]  = float(parts[0])
            result["load_5"]  = float(parts[1])
            result["load_15"] = float(parts[2])
    except Exception:
        result["load_1"] = result["load_5"] = result["load_15"] = None
    result["cpu_count"] = os.cpu_count() or 1
    try:
        # Copy the existing environment and safely add/override TZ and LANG
        custom_env = os.environ.copy()
        custom_env["LANG"] = "C"
        custom_env["TZ"] = "UTC"
        
        r = subprocess.run(["systemctl", "show", "its-a-plane", "--property=ActiveEnterTimestamp"],
                           capture_output=True, text=True, timeout=3, env=custom_env)
        ts_str = r.stdout.strip().replace("ActiveEnterTimestamp=", "")
        if ts_str and ts_str != "n/a":
            from datetime import timezone as _tz
            dt = datetime.strptime(ts_str, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=_tz.utc)
            result["service_uptime_secs"] = int((datetime.now(_tz.utc) - dt).total_seconds())
        else: result["service_uptime_secs"] = None
    except Exception as e: 
        logger.warning(f"Uptime parse error: {e}")
        result["service_uptime_secs"] = None
    return jsonify(result)

@app.get("/api/usage")
def api_usage():
    try:
        with open(os.path.join(BASE_DIR, "api_usage.json"), "r") as f:
            data = json.load(f)
        return jsonify(data)
    except Exception:
        return jsonify({"AirLabs": 0, "FlightAware": 0.0, "FR24": 0})

@app.get("/api/airport-coords")
def airport_coords_endpoint():
    """Resolve a comma-separated list of IATA codes to lat/lon."""
    codes = request.args.get("codes", "").split(",")
    try:
        from utilities.airports import get_airport_coords
    except Exception:
        return jsonify({})
    try:
        from config import airport_name_override
    except Exception:
        airport_name_override = lambda c: ""
    result = {}
    for raw in codes[:200]:
        code = raw.strip().upper()
        if not code:
            continue
        coords = get_airport_coords(code)
        if coords:
            name = coords.get("name", "")
            # Name override (e.g. PBI) to replace an unwanted database name. The
            # frontend still abbreviates it (e.g. "Palm Beach International
            # Airport" -> "Palm Beach"), same as every other airport.
            override = airport_name_override(code)
            if override:
                name = override
            result[code] = {"lat": coords["lat"], "lon": coords["lon"], "name": name}
    return jsonify(result)

@app.post("/api/route-coords")
def route_coords_endpoint():
    """Resolve "ORIG↔DEST" routes to coordinates for both ends. Codes that match
    more than one airport (e.g. PVG: Shanghai vs Hampton Roads) are resolved to
    whichever pairing best fits a flight seen over the home watch zone."""
    routes = (request.get_json(force=True, silent=True) or {}).get("routes", [])
    try:
        from utilities.airports import resolve_route
    except Exception:
        return jsonify({})
    try:
        from config import airport_name_override
    except Exception:
        airport_name_override = lambda c: ""
    ref_lat = ref_lon = None
    try:
        import importlib
        import config as _config
        importlib.reload(_config)
        z = getattr(_config, "ZONE_HOME", None)
        if z:
            ref_lat = (z["tl_y"] + z["br_y"]) / 2
            ref_lon = (z["tl_x"] + z["br_x"]) / 2
        else:
            ref_lat, ref_lon = _config.LOCATION_HOME[:2]
    except Exception:
        pass

    def _out(code, entry):
        if not entry:
            return None
        return {"lat": entry["lat"], "lon": entry["lon"],
                "name": airport_name_override(code) or entry.get("name", "")}

    result = {}
    for route in routes[:500]:
        parts = str(route).split("↔")
        if len(parts) != 2:
            continue
        o, d = parts[0].strip().upper(), parts[1].strip().upper()
        oc, dc = resolve_route(o, d, ref_lat, ref_lon)
        result[route] = {"o": _out(o, oc), "d": _out(d, dc)}
    return jsonify(result)

@app.get("/api/aircraft-types")
def api_aircraft_types():
    """Serve aircraft type code → friendly name lookup to the frontend.
    Reads aircraft_types.json from the project root (one level up from web/).
    Both ICAO codes (e.g. 'B738') and short codes (e.g. '738') resolve to
    the friendly name (e.g. 'Boeing 737-800').
    """
    types_path = os.path.join(BASE_DIR, "aircraft_types.json")
    try:
        with open(types_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    # Flatten: ICAO code → name, and every short code → same name
    result = {}
    for icao, entry in raw.items():
        name = entry.get("name", icao)
        result[icao] = name
        for short in entry.get("short_codes", []):
            result[short] = name
    return jsonify(result)

@app.get("/api/airlines")
def api_airlines():
    """Serve the full airlines.json lookup table to the frontend."""
    airlines_path = os.path.join(BASE_DIR, "airlines.json")
    try:
        with open(airlines_path, "r", encoding="utf-8") as f:
            return jsonify(json.load(f))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.get("/api/wifi/status")
def wifi_status():
    """Return current WiFi connection info via nmcli."""
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
             "device", "wifi", "list"],
            capture_output=True, text=True, timeout=10
        )
        networks = []
        connected_ssid = None
        seen = set()
        for line in result.stdout.strip().splitlines():
            parts = line.split(":")
            if len(parts) < 4:
                continue
            active   = parts[0]
            ssid     = parts[1]
            signal   = parts[2]
            security = ":".join(parts[3:])
            if not ssid or ssid in seen:
                continue
            seen.add(ssid)
            entry = {
                "ssid":     ssid,
                "signal":   int(signal) if signal.isdigit() else 0,
                "security": security.strip(),
                "active":   active in ("yes", "*"),
            }
            if active in ("yes", "*"):
                connected_ssid = ssid
            networks.append(entry)
        networks.sort(key=lambda x: x["signal"], reverse=True)

        # Fallback: if scan didn't identify active network, ask NM directly
        if not connected_ssid:
            active_result = subprocess.run(
                ["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"],
                capture_output=True, text=True, timeout=5
            )
            for line in active_result.stdout.splitlines():
                parts = line.split(":")
                if len(parts) >= 3 and parts[1] == "802-11-wireless" and parts[2] == "wlan0":
                    conn_name = parts[0]
                    if conn_name.startswith("netplan-wlan0-"):
                        connected_ssid = conn_name[len("netplan-wlan0-"):]
                    else:
                        connected_ssid = conn_name
                    break

        # Mark the matching network as active in the list
        if connected_ssid:
            for n in networks:
                if n["ssid"] == connected_ssid:
                    n["active"] = True
                    break

        ip_result = subprocess.run(
            ["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", "wlan0"],
            capture_output=True, text=True, timeout=5
        )
        ip_addr = ""
        for line in ip_result.stdout.splitlines():
            if "IP4.ADDRESS" in line:
                ip_addr = line.split(":")[-1].split("/")[0].strip()
                break

        return jsonify({
            "connected_ssid": connected_ssid,
            "ip_address":     ip_addr,
            "networks":       networks,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/wifi/scan")
def wifi_scan():
    """Trigger a fresh nmcli scan and return updated network list."""
    try:
        subprocess.run(
            ["sudo", "nmcli", "device", "wifi", "rescan"],
            capture_output=True, text=True, timeout=15
        )
        time.sleep(2)
        result = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY",
             "device", "wifi", "list"],
            capture_output=True, text=True, timeout=10
        )
        networks = []
        seen = set()
        for line in result.stdout.strip().splitlines():
            parts = line.split(":")
            if len(parts) < 4:
                continue
            active   = parts[0]
            ssid     = parts[1]
            signal   = parts[2]
            security = ":".join(parts[3:])
            if not ssid or ssid in seen:
                continue
            seen.add(ssid)
            networks.append({
                "ssid":     ssid,
                "signal":   int(signal) if signal.isdigit() else 0,
                "security": security.strip(),
                "active":   active in ("yes", "*"),
            })
        networks.sort(key=lambda x: x["signal"], reverse=True)
        return jsonify({"networks": networks})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/wifi/connect")
def wifi_connect():
    """Connect to a WiFi network. Body: { ssid, password }"""
    try:
        data     = request.get_json(force=True) or {}
        ssid     = (data.get("ssid")     or "").strip()
        password = (data.get("password") or "").strip()
        if not ssid:
            return jsonify({"success": False, "error": "SSID is required"}), 400
        cmd = ["sudo", "nmcli", "device", "wifi", "connect", ssid]
        if password:
            cmd += ["password", password]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            return jsonify({"success": True, "message": f"Connected to {ssid}"})
        else:
            err = (result.stderr or result.stdout).strip()
            return jsonify({"success": False, "error": err})
    except subprocess.TimeoutExpired:
        # Normal when switching networks — Pi drops the connection mid-request
        return jsonify({
            "success": True,
            "switched": True,
            "message": "Connection in progress. The Pi may have switched networks — "
                       "reconnect your device and navigate to the Pi's new IP.",
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@app.get("/display")
def display_page():
    from flask import make_response
    resp = make_response(render_template("display.html"))
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    return resp

@app.get("/logs")
def logs_page():
    return render_template("logs.html")

@app.get("/api/logs")
def api_logs():
    """Return recent journalctl lines for the its-a-plane service."""
    since = request.args.get("since", "")
    n     = request.args.get("n", "500")
    try:
        cmd = ["journalctl", "-u", "its-a-plane.service", "--no-pager", "-o", "short-iso"]
        if since:
            cmd += ["--since", since]
        else:
            cmd += ["-n", n]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        lines = result.stdout.splitlines()
        return jsonify({"lines": lines, "error": None})
    except Exception as e:
        return jsonify({"lines": [], "error": str(e)})

@app.get("/api/service-file")
def api_service_file():
    """Return the contents of the its-a-plane systemd service file."""
    try:
        path = "/etc/systemd/system/its-a-plane.service"
        with open(path, "r") as f:
            content = f.read()
        return jsonify({"content": content, "path": path, "error": None})
    except Exception as e:
        return jsonify({"content": None, "path": None, "error": str(e)})


@app.get("/logs-hub")
def logs_hub():
    return render_template("logs_hub.html")

@app.get("/unknowns")
def unknowns_page():
    return render_template("unknowns.html")

@app.get("/api/unknowns")
def api_unknowns():
    try:
        from utilities.unknowns import get_unknowns
        return jsonify(get_unknowns())
    except Exception as e:
        return jsonify({"airlines": {}, "airports": {}, "aircraft": {}, "error": str(e)})

@app.post("/api/unknowns/dismiss")
def api_unknowns_dismiss():
    data = request.get_json(force=True)
    try:
        from utilities.unknowns import dismiss
        dismiss(data.get("category"), data.get("code"))
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


if __name__ == "__main__":
    # Web port is configurable: WEB_PORT in the environment (default 8080).
    # Set WEB_PORT=80 for a plain http://<pi>/ URL - needs root or
    # CAP_NET_BIND_SERVICE for ports below 1024, so if binding fails we fall
    # back to 8080 instead of dying and taking the web UI down with us.
    _port = int(os.environ.get("WEB_PORT", "8080"))
    try:
        app.run(host="0.0.0.0", port=_port, debug=False, use_reloader=False)
    except PermissionError:
        logging.error(
            "No permission to bind port %s (ports <1024 need root or "
            "CAP_NET_BIND_SERVICE); falling back to 8080.", _port)
        app.run(host="0.0.0.0", port=8080, debug=False, use_reloader=False)
