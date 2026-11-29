"""
overhead.py — Auto-selects master or slave mode based on config.
If MASTER_TRACKER = "" this Pi runs the full ADS-B + route-lookup stack.
If MASTER_TRACKER = "hostname" this Pi polls the master for data.
"""

import logging
from collections import OrderedDict

logger = logging.getLogger(__name__)

try:
    from config import MASTER_TRACKER
except (ImportError, ModuleNotFoundError, NameError):
    MASTER_TRACKER = ""

if MASTER_TRACKER:
    import os, json, math as _math
    from threading import Thread, Lock
    import requests
    from requests.exceptions import ConnectionError
    from urllib3.exceptions import NewConnectionError, MaxRetryError

    BASE_DIR = os.path.dirname(os.path.dirname(__file__))

    try:
        from config import LOCATION_HOME as _SLAVE_HOME
    except Exception:
        _SLAVE_HOME = [41.882724, -87.623350]

    try:
        from config import DISTANCE_UNITS as _DISTANCE_UNITS
    except Exception:
        _DISTANCE_UNITS = "imperial"

    _R = 3958.8

    def _hav(lat1, lon1, lat2, lon2):
        import math as m
        lat1,lon1,lat2,lon2 = map(m.radians,(lat1,lon1,lat2,lon2))
        dlat,dlon = lat2-lat1, lon2-lon1
        a = m.sin(dlat/2)**2 + m.cos(lat1)*m.cos(lat2)*m.sin(dlon/2)**2
        miles = _R * 2 * m.atan2(m.sqrt(a), m.sqrt(1-a))
        if _DISTANCE_UNITS == "metric":
            return miles * 1.609
        elif _DISTANCE_UNITS == "nautical":
            return miles * 0.868976
        return miles

    def _bear(lat, lon):
        import math as m
        la1,lo1 = map(m.radians,_SLAVE_HOME)
        la2,lo2 = map(m.radians,(lat,lon))
        b = m.atan2(m.sin(lo2-lo1)*m.cos(la2), m.cos(la1)*m.sin(la2)-m.sin(la1)*m.cos(la2)*m.cos(lo2-lo1))
        return (m.degrees(b)+360)%360

    def _card(d):
        return ["N","NE","E","SE","S","SW","W","NW"][int((d+22.5)/45)%8]

    def _recalc(flights):
        for f in flights:
            lat,lon = f.get("plane_latitude"), f.get("plane_longitude")
            if lat and lon:
                f["distance"]  = _hav(lat, lon, _SLAVE_HOME[0], _SLAVE_HOME[1])
                f["direction"] = _card(_bear(lat, lon))
        return flights

    def _url(path):
        host = MASTER_TRACKER.rstrip("/")
        if not host.startswith("http"):
            host = f"http://{host}.local:8080"
        return f"{host}{path}"

    class Overhead:
        def __init__(self):
            self._lock = Lock()
            self._data, self._tracked_data = [], None
            self._new_data = self._processing = False
            self._fr24_ok = True
            self._master_connected = None
            logger.info(f"[Overhead] Slave mode — polling master at {_url('')}")

        def grab_data(self):
            with self._lock:
                if self._processing:
                    return
                self._processing = True
            Thread(target=self._grab, daemon=True).start()

        def _grab(self):
            with self._lock:
                self._new_data = False
            try:
                r = requests.get(_url("/overhead/json"), timeout=10)
                r.raise_for_status()
                data = r.json()
                if not isinstance(data, list): data = []
                data = _recalc(data)
                tracked = None
                try:
                    tr = requests.get(_url("/tracked/json/live"), timeout=10)
                    tr.raise_for_status()
                    td = tr.json()
                    tracked = td if td.get("callsign") else None
                except Exception as e:
                    logger.warning(f"[Slave] Tracked poll failed: {e}")
                with self._lock:
                    self._data, self._tracked_data = data, tracked
                    self._new_data = True
                    self._processing = False
                    self._master_connected = True
            except (ConnectionError, NewConnectionError, MaxRetryError) as e:
                logger.error(f"[Slave] Cannot reach master: {e}")
                with self._lock:
                    self._new_data = self._processing = False
                    self._master_connected = False
            except Exception as e:
                logger.exception("[Slave] Error")
                with self._lock:
                    self._new_data = self._processing = False
                    self._master_connected = False

        @property
        def new_data(self):
            with self._lock: return self._new_data
        @property
        def processing(self):
            with self._lock: return self._processing
        @property
        def data(self):
            with self._lock:
                self._new_data = False
                return self._data
        @property
        def tracked_data(self):
            with self._lock: return self._tracked_data
        @property
        def data_is_empty(self): return len(self._data) == 0
        @property
        def fr24_ok(self): return self._fr24_ok
        @property
        def last_source(self):
            if self._master_connected is True:  return "MasterOK"
            if self._master_connected is False: return "MasterError"
            return None

else:
        # ---------------------------------------------------------------
        # MASTER MODE — full ADS-B + route-lookup stack
        # ---------------------------------------------------------------
        logger.info("[Overhead] Master mode — running full ADS-B + route-lookup stack")

        import os
        import json
        import math
        import requests as _requests
        from datetime import date, datetime
        from time import sleep, time
        from threading import Thread, Lock

        from requests.exceptions import ConnectionError
        from urllib3.exceptions import NewConnectionError, MaxRetryError

        from config import (
            DISTANCE_UNITS,
            CLOCK_FORMAT,
            MAX_FARTHEST,
            MAX_CLOSEST,
        )

        from setup import email_alerts
        from web import map_generator, upload_helper
        
        # --- PATCHED IMPORTS ---
        from utilities.opensky    import OpenSkyClient, PRIMARY_NAME
        from utilities.routelookup import RouteClient
        from utilities.adsbdb     import get_aircraft_info
        from utilities.airlines   import get_airline_name
        # -----------------------

        import re as _re_cs
        _ICAO_CALLSIGN_RE = _re_cs.compile(r"^[A-Z]{3}[A-Z0-9]+$")
        # All-letter registration callsigns that would otherwise pass the
        # ICAO test: Canada C-F/C-G/C-I (CGABC), Mexico XA/XB/XC (XAABC).
        _REG_CALLSIGN_RE  = _re_cs.compile(r"^(C[FGI]|X[ABC])[A-Z]{3}$")

        def resolve_airline(aircraft, route, callsign):
            """Airline display name: adsbdb operator (trustee names already
            filtered out) → route source name → ICAO callsign-prefix lookup.
            Planes flying under their own registration show the raw
            registered owner (even a trustee) instead of a prefix match."""
            name = aircraft.get("operator") or route.get("airline_name", "")
            if name:
                return name
            callsign = (callsign or "").upper()
            owner = aircraft.get("registered_owner", "")
            if not _ICAO_CALLSIGN_RE.match(callsign):
                return owner
            reg = aircraft.get("registration", "").replace("-", "").upper()
            if reg and reg == callsign:
                return owner
            if _REG_CALLSIGN_RE.match(callsign):
                return owner
            return get_airline_name(callsign[:3], callsign=callsign)

        try:
            from config import ZONE_HOME, LOCATION_HOME
            ZONE_DEFAULT     = ZONE_HOME
            LOCATION_DEFAULT = LOCATION_HOME
        except (ImportError, ModuleNotFoundError, NameError):
            ZONE_DEFAULT     = {"tl_y": 41.904318, "tl_x": -87.647367, "br_y": 41.851654, "br_x": -87.573027}
            LOCATION_DEFAULT = [41.882724, -87.623350]

        try:
            from config import MIN_ALTITUDE
        except (ImportError, ModuleNotFoundError, NameError):
            MIN_ALTITUDE = 0

        MAX_FLIGHT_LOOKUP = 5
        EARTH_RADIUS_M    = 3958.8
        BASE_DIR          = os.path.dirname(os.path.dirname(__file__))
        LOG_FILE          = os.path.join(BASE_DIR, "close.txt")
        LOG_FILE_FARTHEST = os.path.join(BASE_DIR, "farthest.txt")
        TRACKED_FILE      = os.path.join(BASE_DIR, "tracked_flight.json")
        COUNTER_FILE      = os.path.join(BASE_DIR, "flight_counter.json")

        def safe_load_json(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, list) else []
            except (FileNotFoundError, json.JSONDecodeError):
                return []

        def safe_write_json(path, data):
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)

        def _write_current_tracked(tracked_data):
            """Publish the live tracked flight dict for slave trackers to poll.
            Writes {"callsign": ""} when nothing is being tracked live."""
            try:
                path = os.path.join(BASE_DIR, "current_tracked.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(tracked_data or {"callsign": ""}, f)
            except Exception as e:
                logger.error(f"Failed to write current_tracked.json: {e}")

        def ordinal(n):
            return f"{n}{'tsnrhtdd'[(n//10 % 10 != 1) * (n % 10 < 4) * n % 10::4]}"

        def haversine(lat1, lon1, lat2, lon2):
            lat1, lon1 = map(math.radians, (lat1, lon1))
            lat2, lon2 = map(math.radians, (lat2, lon2))
            dlat = lat2 - lat1
            dlon = lon2 - lon1
            a = math.sin(dlat/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
            c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
            miles = EARTH_RADIUS_M * c
            if DISTANCE_UNITS == "metric":
                return miles * 1.609
            elif DISTANCE_UNITS == "nautical":
                return miles * 0.868976
            return miles

        def degrees_to_cardinal(deg):
            dirs = ["N","NE","E","SE","S","SW","W","NW"]
            return dirs[int((deg+22.5)/45)%8]

        def plane_bearing(lat, lon):
            lat1, lon1 = map(math.radians, LOCATION_DEFAULT)
            lat2, lon2 = map(math.radians, (lat, lon))
            b = math.atan2(math.sin(lon2-lon1)*math.cos(lat2), math.cos(lat1)*math.sin(lat2)-math.sin(lat1)*math.cos(lat2)*math.cos(lon2-lon1))
            return (math.degrees(b)+360)%360

        def distance_from_home(lat, lon):
            return haversine(lat, lon, LOCATION_DEFAULT[0], LOCATION_DEFAULT[1])

        def estimate_stale_data(last_data):
            """Dead-reckon a tracked flight forward when we temporarily lose it
            (primary-source timeout or a no-coverage gap). Advances the position along
            the last heading, then recomputes distance-remaining and ETA from the
            projected position so the whole display keeps moving smoothly instead
            of freezing or snapping to an edge. is_live=False marks it estimated
            (red marker). Anchored on the last live sample, so each cycle projects
            from the same point with a growing elapsed time — stable and monotonic."""
            data = dict(last_data)
            data["is_live"] = False
            last_ts   = data.get("last_seen_ts")
            if not last_ts:
                return data
            speed_kts   = data.get("ground_speed", 0) or 0
            elapsed_hrs = max(0.0, (time() - last_ts) / 3600)

            def _to_display(nm):
                # nm is nautical miles: →km ×1.852, →statute miles ×1.15078
                if DISTANCE_UNITS == "metric":   return nm * 1.852
                if DISTANCE_UNITS == "nautical": return nm
                return nm * 1.15078

            # 1) Project the last known position forward along the last heading.
            lat     = data.get("latitude")
            lon     = data.get("longitude")
            heading = data.get("heading")
            projected = False
            if lat is not None and lon is not None and heading is not None and speed_kts > 0:
                ang  = (speed_kts * elapsed_hrs) / 3440.07   # angular distance (radians)
                brng = math.radians(heading)
                la1  = math.radians(lat)
                lo1  = math.radians(lon)
                la2  = math.asin(math.sin(la1) * math.cos(ang)
                                 + math.cos(la1) * math.sin(ang) * math.cos(brng))
                lo2  = lo1 + math.atan2(math.sin(brng) * math.sin(ang) * math.cos(la1),
                                        math.cos(ang) - math.sin(la1) * math.sin(la2))
                data["latitude"]  = math.degrees(la2)
                data["longitude"] = (math.degrees(lo2) + 540) % 360 - 180
                data.pop("nearest_landmark", None)   # force recompute from new position
                projected = True

            # 2) Recompute distance-remaining + ETA from the projected position.
            dest_lat = data.get("dest_lat")
            dest_lon = data.get("dest_lon")
            if projected and dest_lat and dest_lon:
                la1 = math.radians(data["latitude"])
                lo1 = math.radians(data["longitude"])
                la2 = math.radians(dest_lat)
                lo2 = math.radians(dest_lon)
                a = (math.sin((la2 - la1) / 2) ** 2
                     + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2)
                rem_nm  = 3440.07 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
                rem_disp = _to_display(rem_nm)
                # Never show more distance than last known — the plane only
                # advances toward the destination in this model, so if a long
                # gap projects it past the field, hold at arrival rather than
                # letting the marker slide back left.
                anchor_rem = last_data.get("dist_remaining")
                if anchor_rem is not None:
                    rem_disp = min(rem_disp, anchor_rem)
                data["dist_remaining"]       = rem_disp
                data["distance_destination"] = rem_disp
                hrs = rem_nm / speed_kts if speed_kts > 0 else 0
                data["time_estimated_arrival"] = time() + hrs * 3600
                total_mins = int(hrs * 60)
                h, m = divmod(total_mins, 60)
                data["time_remaining"] = f"{h}:{m:02d}" if h > 0 else f"{m}m"
                return data

            # 3) Fallback (no heading/position or no dest coords): decrement scalars.
            last_time_str = data.get("time_remaining", "")
            if last_time_str:
                try:
                    if ":" in last_time_str:
                        parts = last_time_str.split(":")
                        last_mins = int(parts[0]) * 60 + int(parts[1])
                    else:
                        last_mins = int(last_time_str.replace("m", ""))
                    est_mins = max(0, last_mins - int(elapsed_hrs * 60))
                    h, m = divmod(est_mins, 60)
                    data["time_remaining"] = f"{h}:{m:02d}" if h > 0 else f"{m}m"
                except (ValueError, IndexError):
                    pass
            last_dist = data.get("dist_remaining")
            if last_dist is not None and speed_kts > 0:
                data["dist_remaining"] = max(0, last_dist - _to_display(speed_kts * elapsed_hrs))
            return data

        def _load_counter_log():
            try:
                with open(COUNTER_FILE, "r") as f:
                    return json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                return {}

        def _save_counter_log(data):
            try:
                from config import STATS_LOG_DAYS as _max_days
            except (ImportError, AttributeError):
                _max_days = 0
            if _max_days and _max_days > 0:
                from datetime import date, timedelta
                cutoff = str(date.today() - timedelta(days=_max_days))
                data = {k: v for k, v in data.items() if k >= cutoff}
            # Compact separators: this file only grows, and it's re-read in full by
            # the web stats pages, so no indent (~30% smaller).
            with open(COUNTER_FILE, "w") as f:
                json.dump(data, f, separators=(",", ":"))

        def calculate_eta(dist_nm, speed_kts, altitude_ft, vertical_speed=0):
            import math as _m
            if dist_nm < 15:
                dist_nm += 6
            elif dist_nm < 50:
                dist_nm *= 1.15

            TOD_dist   = altitude_ft / 1000 * 3
            desc_speed = speed_kts * 0.75

            if vertical_speed < -200:
                hours = dist_nm / desc_speed
            else:
                descent_dist = min(TOD_dist, dist_nm)
                cruise_dist  = max(0, dist_nm - descent_dist)
                hours = (cruise_dist / speed_kts) + (descent_dist / desc_speed)

            return hours

        # Callsigns already counted today. With this, the counter file is only read
        # and rewritten when a new callsign appears, instead of for every flight on
        # every 30 s poll. If the file changes on disk (edited or deleted), the
        # mtime check makes the next call re-read it.
        _counter_seen = {"date": None, "mtime": None, "callsigns": set()}

        def _counter_mtime():
            try:
                return os.path.getmtime(COUNTER_FILE)
            except OSError:
                return None

        def log_flight_count(callsign, entry=None):
            if entry is None: entry = {}
            from datetime import datetime
            now     = datetime.now()
            today   = str(now.date())
            if (_counter_seen["date"] == today
                    and _counter_seen["mtime"] == _counter_mtime()
                    and (not callsign or callsign in _counter_seen["callsigns"])):
                return
            now_str = now.strftime("%H:%M:%S")
            log     = _load_counter_log()
            if today not in log:
                log[today] = {"date": today, "count": 0, "flights": [], "first_seen": now_str, "last_seen": now_str}
            seen = [e["callsign"] for e in log[today]["flights"]]
            if callsign and callsign not in seen:
                log[today]["flights"].append({
                    "callsign": callsign,
                    "time":     now_str,
                    "hour":     now.hour,
                    "origin":   entry.get("origin", ""),
                    "dest":     entry.get("destination", ""),
                    "aircraft": entry.get("plane", ""),
                })
                log[today]["count"]     = len(log[today]["flights"])
                log[today]["last_seen"] = now_str
                _save_counter_log(log)
            _counter_seen["date"]      = today
            _counter_seen["mtime"]     = _counter_mtime()
            _counter_seen["callsigns"] = {e.get("callsign") for e in log[today]["flights"]}

        # Seconds before a leg's scheduled departure that we start polling for it
        TRACKED_POLL_WINDOW_SECS = 30 * 60

        def load_tracked_file():
            """Return the full tracked_flight.json dict."""
            try:
                with open(TRACKED_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                return {"callsign": ""}

        def tracked_leg_key(tracked_file):
            """Identity of the current leg. Keyed on more than the callsign so that
            a through-flight (same number LAX→DEN then DEN→ORD) still counts as a
            new leg and resets the per-flight state."""
            return "|".join(str(tracked_file.get(k) or "") for k in
                            ("callsign", "flight_id", "scheduled_departure"))

        def advance_tracked_queue():
            """Promote the next queued leg to current, or clear tracking if the
            queue is empty. Returns the new tracked_flight.json dict."""
            tracked_file = load_tracked_file()
            queue = tracked_file.get("queue") or []
            if queue:
                new_file = dict(queue[0])
                new_file["leg"] = (tracked_file.get("leg") or 1) + 1
                if queue[1:]:
                    new_file["queue"] = queue[1:]
                logger.info(f"[Tracked] Advancing to leg {new_file['leg']}: {new_file.get('callsign')}")
            else:
                new_file = {"callsign": ""}
            with open(TRACKED_FILE, "w", encoding="utf-8") as f:
                json.dump(new_file, f, indent=2)
            return new_file

        def log_flight_data(entry):
            try:
                entry["timestamp"] = email_alerts.get_timestamp()
                lst = safe_load_json(LOG_FILE)
                callsigns = {f.get("callsign"): f for f in lst}
                new_call  = entry.get("callsign")
                new_dist  = entry.get("distance", float("inf"))
                notify    = False
                if new_call in callsigns:
                    idx = next(i for i, f in enumerate(lst) if f.get("callsign") == new_call)
                    if new_dist < lst[idx].get("distance", float("inf")):
                        lst[idx] = entry
                    else:
                        return
                else:
                    lst.append(entry)
                lst.sort(key=lambda x: x.get("distance", float("inf")))
                top_n = lst[:MAX_CLOSEST]
                if new_call not in [f["callsign"] for f in top_n]:
                    return
                rank = next(i+1 for i,f in enumerate(top_n) if f["callsign"] == new_call)
                if new_call not in callsigns:
                    notify = True
                safe_write_json(LOG_FILE, top_n)
                if notify:
                    html = map_generator.generate_closest_map(top_n, filename="closest.html")
                    url  = upload_helper.upload_map_to_server(html)
                    subject = f"New {ordinal(rank)} Closest Flight - {entry.get('callsign','Unknown')}"
                    email_alerts.send_flight_summary(subject, entry, map_url=url)
            except Exception as e:
                logger.exception("Failed to log closest flight")

        def log_farthest_flight(entry, opensky=None):
            try:
                d_o = entry.get("distance_origin") or -1
                d_d = entry.get("distance_destination") or -1
                if d_o < 0 and d_d < 0:
                    return
                reason  = "origin" if d_o >= d_d else "destination"
                far     = d_o if reason == "origin" else d_d
                airport = entry.get(reason)
                if not airport or airport in ("?", "???", ""):
                    return

                lst         = safe_load_json(LOG_FILE_FARTHEST)
                for f in lst:
                    f["farthest_value"] = float(f.get("farthest_value", 0))
                airport_map = {f["_airport"]: f for f in lst}
                existing    = airport_map.get(airport)
                notify      = False
                if existing:
                    if (entry.get("distance") or 9e9) < existing.get("distance", 9e9):
                        lst = [entry if f["_airport"] == airport else f for f in lst]
                    else:
                        return
                else:
                    if len(lst) >= MAX_FARTHEST:
                        if far <= min(f["farthest_value"] for f in lst):
                            return
                        lst.sort(key=lambda x: x["farthest_value"])
                        lst.pop(0)
                    lst.append(entry)
                    notify = True

                # Only now, once the flight has made the list, fetch its trail for
                # the map. This used to run for every flight on every poll.
                icao24 = entry.get("icao24", "")
                if icao24 and not entry.get("trail") and opensky:
                    try:
                        trail = opensky.get_flight_trail(icao24)
                        if trail:
                            entry["trail"] = trail
                    except Exception:
                        pass
                entry["timestamp"]      = email_alerts.get_timestamp()
                entry["reason"]         = reason
                entry["farthest_value"] = far
                entry["_airport"]       = airport
                lst.sort(key=lambda x: float(x.get("farthest_value", 0)), reverse=True)
                lst = lst[:MAX_FARTHEST]
                safe_write_json(LOG_FILE_FARTHEST, lst)
                html = map_generator.generate_farthest_map(lst, filename="farthest.html")
                if notify:
                    url  = upload_helper.upload_map_to_server(html)
                    rank = next(i for i,f in enumerate(lst) if f["_airport"] == airport) + 1
                    cs   = entry.get("callsign", "UNKNOWN")
                    subject = (f"New Farthest Flight ({reason}) - {cs}" if rank == 1 else f"{ordinal(rank)}-Farthest Flight ({reason}) - {cs}")
                    email_alerts.send_flight_summary(subject, entry, reason, map_url=url)
            except Exception as e:
                logger.exception("Failed to log farthest flight")

        class Overhead:
            def __init__(self):
                self._opensky  = OpenSkyClient()
                self._routes   = RouteClient()
                self._lock     = Lock()
                self._data             = []
                self._tracked_data     = None
                self._new_data         = False
                self._processing       = False
                self._route_cache      = {}   # callsign → route dict (1 hr TTL handled by RouteClient)
                self._aircraft_cache   = OrderedDict()   # icao24 → adsbdb dict (bounded, see _remember_aircraft)
                self._AIRCRAFT_CACHE_MAX = 3000
                self._tracked_was_live        = False
                self._tracked_miss_count      = 0
                self._TRACKED_MISS_THRESHOLD  = 3
                self._tracked_last_callsign   = ""
                self._tracked_last_key        = ""
                self._tracked_pos_source      = ""
                self._tracked_last_eta        = None
                self._tracked_last_data       = None
                self._tracked_route_cached    = None
                self._tracked_route_callsign  = ""
                self._tracked_route_refreshed = False  # True after first live route refresh
                self._tracked_first_airborne_ts = None  # timestamp when first seen airborne

            def _remember_aircraft(self, icao24, data):
                """Bounded insert for the aircraft cache — prevents unbounded RAM growth.

                Aircraft info is static per airframe, so we keep the most-recently-seen
                self._AIRCRAFT_CACHE_MAX entries and evict the oldest. Near a busy airport
                the icao24 space is effectively unbounded, so this cap is what stops the
                slow memory climb that used to exhaust RAM after ~2 weeks.
                """
                c = self._aircraft_cache
                c[icao24] = data
                c.move_to_end(icao24)
                while len(c) > self._AIRCRAFT_CACHE_MAX:
                    c.popitem(last=False)

            def grab_data(self):
                with self._lock:
                    if self._processing:
                        return
                    self._processing = True
                Thread(target=self._grab, daemon=True).start()

            def _grab(self):
                with self._lock:
                    self._new_data   = False

                self._routes._last_source = None
                overhead_data = []
                tracked_data  = None

                try:
                    zone_states = self._opensky.get_zone_states()
                    zone_states.sort(key=lambda s: distance_from_home(s["latitude"], s["longitude"]))
                    zone_states = zone_states[:MAX_FLIGHT_LOOKUP]

                    current_callsigns = {s["callsign"] for s in zone_states}
                    self._route_cache = {k: v for k, v in self._route_cache.items()
                                         if k in current_callsigns}

                    try:
                        from config import BLOCKED_CALLSIGNS
                        _BLOCKED = {c.upper() for c in BLOCKED_CALLSIGNS}
                    except Exception:
                        _BLOCKED = set()

                    for state in zone_states:
                        callsign  = state["callsign"]
                        if callsign.upper() in _BLOCKED:
                            continue
                        icao24    = state.get("icao24", "")
                        plane_lat = state["latitude"]
                        plane_lon = state["longitude"]
                        # ── Source 1: adsbdb
                        aircraft = self._aircraft_cache.get(icao24)
                        if aircraft is None:
                            aircraft = get_aircraft_info(icao24) if icao24 else {}
                            self._remember_aircraft(icao24, aircraft)
                            icao_type = aircraft.get("icao_type", "")
                            if icao_type:
                                try:
                                    from utilities.unknowns import log_unknown_aircraft
                                    log_unknown_aircraft(icao_type, callsign=callsign)
                                except Exception:
                                    pass
                        else:
                            self._aircraft_cache.move_to_end(icao24)  # LRU touch on hit

                        # ── Source 2: RouteClient
                        route = self._route_cache.get(callsign)
                        if route is None:
                            route = self._routes.get_route(callsign, plane_lat, plane_lon)
                            self._route_cache[callsign] = route

                        airline_final = resolve_airline(aircraft, route, callsign)

                        # ── Merge logic (minus photo/manufacturer/type_full)
                        origin_lat = route.get("origin_latitude")
                        origin_lon = route.get("origin_longitude")
                        dest_lat   = route.get("destination_latitude")
                        dest_lon   = route.get("destination_longitude")
                        dist_o = haversine(plane_lat, plane_lon, origin_lat, origin_lon) if origin_lat else 0
                        dist_d = haversine(plane_lat, plane_lon, dest_lat,   dest_lon)   if dest_lat   else 0

                        entry = {
                            "plane":   aircraft.get("icao_type") or route.get("plane_type", ""),
                            "airline": airline_final,
                            "registration":   aircraft.get("registration", ""),
                            "owner_icao":     callsign[:3] if len(callsign) >= 3 else "",
                            "owner_iata":     "N/A",
                            "origin":                route.get("origin", "?"),
                            "origin_latitude":       origin_lat,
                            "origin_longitude":      origin_lon,
                            "destination":           route.get("destination", "?"),
                            "destination_latitude":  dest_lat,
                            "destination_longitude": dest_lon,
                            "time_scheduled_departure": route.get("time_scheduled_departure"),
                            "time_scheduled_arrival":   route.get("time_scheduled_arrival"),
                            "time_real_departure":      route.get("time_real_departure"),
                            "time_estimated_arrival":   route.get("time_estimated_arrival"),
                            "trail":                    route.get("trail", []),
                            "callsign":             callsign,
                            "icao24":               icao24,
                            "plane_latitude":       plane_lat,
                            "plane_longitude":      plane_lon,
                            "altitude":             state.get("altitude", 0),
                            "ground_speed":         state.get("ground_speed", 0),
                            "heading":              state.get("heading", 0),
                            "vertical_speed":       state.get("vertical_speed", 0),
                            "distance":             distance_from_home(plane_lat, plane_lon),
                            "direction":            degrees_to_cardinal(plane_bearing(plane_lat, plane_lon)),
                            "distance_origin":      dist_o,
                            "distance_destination": dist_d,
                        }

                        overhead_data.append(entry)
                        log_flight_data(entry)
                        log_farthest_flight(entry, opensky=self._opensky)
                        log_flight_count(callsign, entry)

                    # ── Tracked flight logic ──────────────────────────────────────────
                    tracked_file     = self._maybe_advance_leg(load_tracked_file())
                    tracked_callsign = (tracked_file.get("callsign") or "").strip().upper()
                    if tracked_callsign:
                        leg_key = tracked_leg_key(tracked_file)
                        if leg_key != self._tracked_last_key:
                            self._tracked_last_key        = leg_key
                            self._tracked_last_callsign   = tracked_callsign
                            self._tracked_pos_source      = ""
                            self._tracked_was_live        = False
                            self._tracked_miss_count      = 0
                            self._tracked_last_eta        = None
                            self._tracked_last_data       = None
                            self._tracked_route_callsign  = ""
                            self._tracked_route_refreshed = False
                            self._tracked_first_airborne_ts = None
                            cached = tracked_file.get("cached_route")
                            if cached and cached.get("origin"):
                                self._tracked_route_cached   = cached
                                self._tracked_route_callsign = tracked_callsign
                                logger.info(f"[Tracked] Pre-cached route: {cached.get('origin')}→{cached.get('destination')}")
                            else:
                                self._tracked_route_cached = None

                        # ── Polling window: don't poll adsb until 30min before scheduled dep ──
                        sched_dep  = tracked_file.get("scheduled_departure")
                        now_ts     = time()

                        if sched_dep and not self._tracked_was_live:
                            secs_until_dep = sched_dep - now_ts
                            if secs_until_dep > TRACKED_POLL_WINDOW_SECS:
                                # Too early — display shows forecast normally, skip adsb poll.
                                # Publish empty tracked + fresh overhead so slaves stay in sync.
                                try:
                                    current_file = os.path.join(BASE_DIR, "current_overhead.json")
                                    with open(current_file, "w", encoding="utf-8") as f:
                                        json.dump(overhead_data, f)
                                except Exception as e:
                                    logger.error(f"Failed to write current_overhead.json: {e}")
                                _write_current_tracked(None)
                                with self._lock:
                                    self._data         = overhead_data
                                    self._tracked_data = None
                                    self._new_data     = True
                                    self._processing   = False
                                return

                        # Live position from the ADS-B feed. It also supplies ground
                        # returns, so after landing it tracks the flight to the gate.
                        os_state = self._opensky.find_callsign(tracked_callsign)
                        pos_source = PRIMARY_NAME
                        # If not yet seen airborne, ignore ground returns (pre-departure)
                        if os_state and os_state.get("on_ground") and not self._tracked_was_live:
                            os_state = None

                        if os_state and pos_source != self._tracked_pos_source:
                            logger.info(f"[Tracked] {tracked_callsign} position source → {pos_source}")
                            self._tracked_pos_source = pos_source

                        if os_state:
                            if not self._tracked_was_live:
                                self._tracked_first_airborne_ts = time()
                            self._tracked_was_live   = True
                            self._tracked_miss_count = 0
                            icao24 = os_state.get("icao24", "")

                            aircraft = self._aircraft_cache.get(icao24)
                            if aircraft is None:
                                aircraft = get_aircraft_info(icao24) if icao24 else {}
                                self._remember_aircraft(icao24, aircraft)
                            else:
                                self._aircraft_cache.move_to_end(icao24)  # LRU touch on hit
                            # No icao24 match — fall back to the type/reg the feed sent
                            if not aircraft and os_state.get("aircraft_type"):
                                aircraft = {"icao_type":    os_state["aircraft_type"],
                                            "registration": os_state.get("registration", "")}

                            # On first confirmed airborne: do one live route refresh 2 minutes
                            # after first seen airborne — gives the route APIs time to
                            # reflect the actual departure.
                            airborne_secs = (
                                (time() - self._tracked_first_airborne_ts)
                                if self._tracked_first_airborne_ts else 0
                            )
                            needs_route = (
                                airborne_secs >= 120
                                and not os_state.get("on_ground", False)
                                and (
                                    self._tracked_route_callsign != tracked_callsign
                                    or not self._tracked_route_cached
                                    or not self._tracked_route_refreshed
                                )
                            )
                            if needs_route:
                                logger.info(f"[Tracked] {datetime.now().strftime('%H:%M:%S')} — firing ping 2 (route refresh)")
                                # Route refresh via the configured source cascade
                                live_route = self._routes.get_tracked_route(tracked_callsign)

                                if live_route:
                                    self._tracked_route_cached    = live_route
                                    self._tracked_route_callsign  = tracked_callsign
                                    self._tracked_route_refreshed = True
                                    logger.info(f"[Tracked] Route refreshed: {live_route.get('origin')}→{live_route.get('destination')}")

                            route_info = self._tracked_route_cached or {}
                            dest_lat   = route_info.get("destination_latitude")
                            dest_lon   = route_info.get("destination_longitude")

                            # AirLabs tracked doesn't return origin/dest coords — look them up
                            if not dest_lat or not dest_lon:
                                dest_code = route_info.get("destination", "")
                                if dest_code and dest_code != "?":
                                    from utilities.airports import get_airport_coords as _gac
                                    _dc = _gac(dest_code)
                                    dest_lat = _dc.get("lat")
                                    dest_lon = _dc.get("lon")

                            origin_lat_ri = route_info.get("origin_latitude")
                            origin_lon_ri = route_info.get("origin_longitude")
                            if not origin_lat_ri or not origin_lon_ri:
                                origin_code = route_info.get("origin", "")
                                if origin_code and origin_code != "?":
                                    from utilities.airports import get_airport_coords as _gac
                                    _oc = _gac(origin_code)
                                    origin_lat_ri = _oc.get("lat")
                                    origin_lon_ri = _oc.get("lon")

                            tracked_data = {
                                "callsign":       tracked_callsign,
                                "number":         tracked_callsign,
                                "airline_name":   resolve_airline(aircraft, route_info, tracked_callsign),
                                "aircraft_type":  aircraft.get("icao_type", ""),
                                "plane":          aircraft.get("icao_type", ""),
                                "registration":   aircraft.get("registration", ""),
                                "owner_icao":     tracked_callsign[:3] if len(tracked_callsign) >= 3 else "",
                                "is_live":        True,
                                "origin":         route_info.get("origin", ""),
                                "destination":    route_info.get("destination", ""),
                                "dest_lat":       dest_lat,
                                "dest_lon":       dest_lon,
                                "origin_lat":     origin_lat_ri,
                                "origin_lon":     origin_lon_ri,
                                "time_scheduled_departure": route_info.get("time_scheduled_departure"),
                                "time_scheduled_arrival":   route_info.get("time_scheduled_arrival"),
                                "time_real_departure":      route_info.get("time_real_departure"),
                                "time_estimated_arrival":   route_info.get("time_estimated_arrival"),
                                "altitude":       os_state.get("altitude", 0),
                                "ground_speed":   os_state.get("ground_speed", 0),
                                "heading":        os_state.get("heading", 0),
                                "vertical_speed": os_state.get("vertical_speed", 0),
                                "latitude":       os_state["latitude"],
                                "longitude":      os_state["longitude"],
                                "on_ground":      os_state.get("on_ground", False),
                                "last_seen_ts":   time(),
                                "position_source": pos_source,
                            }

                            # Seed dist/ETA from the last known good sample so a
                            # momentary low-speed or coverage-edge record (which
                            # can't recompute ETA below, since that needs gs>50)
                            # holds progress steady instead of snapping to 0% or
                            # 100%. The gs>50 block overwrites these with fresh
                            # values whenever a good sample is available. Also
                            # keeps progress pinned once the flight is on ground.
                            if self._tracked_last_data:
                                for k in ("dist_remaining", "total_distance", "distance_destination", "time_remaining"):
                                    if k in self._tracked_last_data:
                                        tracked_data[k] = self._tracked_last_data[k]

                            # ETA / distance remaining
                            if dest_lat and dest_lon and os_state.get("ground_speed", 0) > 50:
                                import math as _math
                                lat1 = _math.radians(os_state["latitude"])
                                lon1 = _math.radians(os_state["longitude"])
                                lat2 = _math.radians(dest_lat)
                                lon2 = _math.radians(dest_lon)
                                dlat, dlon = lat2 - lat1, lon2 - lon1
                                a = _math.sin(dlat/2)**2 + _math.cos(lat1)*_math.cos(lat2)*_math.sin(dlon/2)**2
                                dist_nm = 3440.07 * 2 * _math.atan2(_math.sqrt(a), _math.sqrt(1-a))
                                hours_remaining = calculate_eta(
                                    dist_nm,
                                    os_state["ground_speed"],
                                    os_state.get("altitude", 0),
                                    os_state.get("vertical_speed", 0),
                                )
                                from time import time as _time
                                eta_ts = _time() + hours_remaining * 3600
                                tracked_data["time_estimated_arrival"] = eta_ts
                                # Do NOT overwrite time_scheduled_arrival — it must stay fixed
                                # so the delay calculation in journey.py reflects actual lateness
                                try:
                                    from config import DISTANCE_UNITS as _DU
                                except Exception:
                                    _DU = "imperial"
                                dist_display = dist_nm if _DU == "nautical" else (dist_nm * 1.15078 if _DU == "imperial" else dist_nm * 1.852)
                                tracked_data["dist_remaining"]        = dist_display
                                tracked_data["distance_destination"]  = dist_display
                                total_mins = int(hours_remaining * 60)
                                hrs  = total_mins // 60
                                mins = total_mins % 60
                                tracked_data["time_remaining"] = f"{hrs}:{mins:02d}" if hrs else f"{mins}m"

                                if dest_lat and dest_lon and origin_lat_ri and origin_lon_ri:
                                    origin_lat = origin_lat_ri
                                    origin_lon = origin_lon_ri
                                    lat1o = _math.radians(origin_lat)
                                    lon1o = _math.radians(origin_lon)
                                    ao = (_math.sin((lat2-lat1o)/2)**2
                                          + _math.cos(lat1o)*_math.cos(lat2)*_math.sin((lon2-lon1o)/2)**2)
                                    total_nm = 3440.07 * 2 * _math.atan2(_math.sqrt(ao), _math.sqrt(1-ao))
                                    tracked_data["total_distance"] = total_nm if _DU == "nautical" else (total_nm * 1.15078 if _DU == "imperial" else total_nm * 1.852)

                            if os_state.get("stale"):
                                # Anchor on when the position was actually seen,
                                # then project forward — shown as estimated, not live
                                tracked_data["last_seen_ts"] = os_state["position_ts"]
                                self._tracked_last_data = tracked_data
                                tracked_data = estimate_stale_data(tracked_data)
                            else:
                                self._tracked_last_data = tracked_data
                            self._tracked_last_eta = tracked_data.get("time_estimated_arrival")

                        else:
                            # OpenSky didn't find it — stale handling
                            if self._tracked_was_live:
                                now_ts = time()
                                eta    = self._tracked_last_eta
                                if eta is not None:
                                    mins_since_eta = (now_ts - eta) / 60
                                    if mins_since_eta > 0:
                                        self._tracked_miss_count += 1
                                        if self._tracked_miss_count >= self._TRACKED_MISS_THRESHOLD:
                                            self._do_auto_wipe()
                                        elif self._tracked_last_data:
                                            tracked_data = estimate_stale_data(self._tracked_last_data)
                                    else:
                                        self._tracked_miss_count = 0
                                        if self._tracked_last_data:
                                            tracked_data = estimate_stale_data(self._tracked_last_data)
                                else:
                                    self._tracked_miss_count += 1
                                    if self._tracked_miss_count >= self._TRACKED_MISS_THRESHOLD:
                                        self._do_auto_wipe()
                                    elif self._tracked_last_data:
                                        tracked_data = estimate_stale_data(self._tracked_last_data)

                    # Multi-leg trips: tell the scenes which leg this is (e.g. 1/2)
                    if tracked_data:
                        legs = (tracked_file.get("leg") or 1) + len(tracked_file.get("queue") or [])
                        if legs > 1:
                            tracked_data["leg"]  = tracked_file.get("leg") or 1
                            tracked_data["legs"] = legs
                        else:
                            tracked_data.pop("leg", None)
                            tracked_data.pop("legs", None)

                    # Finalize
                    try:
                        current_file = os.path.join(BASE_DIR, "current_overhead.json")
                        with open(current_file, "w", encoding="utf-8") as f:
                            json.dump(overhead_data, f)
                    except Exception as e:
                        logger.error(f"Failed to write current_overhead.json: {e}")

                    # Publish the live tracked flight so slave trackers can show it.
                    # tracked_flight.json only holds the *set* callsign/route; this
                    # file carries the live position/altitude/ETA that /tracked/json/live serves.
                    _write_current_tracked(tracked_data)

                    with self._lock:
                        self._data         = overhead_data
                        self._tracked_data = tracked_data
                        self._new_data     = True
                        self._processing   = False

                except (ConnectionError, NewConnectionError, MaxRetryError) as e:
                    logger.error(f"Data grab failed — connection error: {e}")
                    with self._lock:
                        self._fr24_ok    = False
                        self._new_data   = False
                        self._processing = False
                except Exception:
                    # Without this, an unexpected error leaves _processing stuck
                    # True and the display never fetches again until restart
                    logger.exception("Data grab failed — unexpected error")
                    with self._lock:
                        self._new_data   = False
                        self._processing = False
            # -----------------------

            def _maybe_advance_leg(self, tracked_file):
                """Move on to the next queued leg early when it's about to depart
                and the current leg isn't in the air — e.g. leg 1 is parked at the
                gate with its transponder still on, or was never picked up at all.
                A current leg that's still airborne keeps priority until it lands."""
                queue = tracked_file.get("queue") or []
                if not queue:
                    return tracked_file
                if not tracked_file.get("callsign"):
                    # Current leg was removed — promote the next one
                    return self._advance_leg()
                next_dep = queue[0].get("scheduled_departure")
                if not next_dep or time() < next_dep - TRACKED_POLL_WINDOW_SECS:
                    return tracked_file
                last = self._tracked_last_data
                airborne = (self._tracked_was_live and last
                            and not last.get("on_ground")
                            and tracked_leg_key(tracked_file) == self._tracked_last_key)
                if airborne:
                    return tracked_file
                return self._advance_leg()

            def _advance_leg(self):
                try:
                    new_file = advance_tracked_queue()
                except Exception as e:
                    logger.error(f"Failed to advance tracked queue: {e}")
                    new_file = {"callsign": ""}
                self._reset_tracked_state()
                return new_file

            def _do_auto_wipe(self):
                try:
                    new_file = advance_tracked_queue()
                    if new_file.get("callsign"):
                        logger.info("Tracked leg ended — moved to next leg.")
                    else:
                        logger.info("Tracked flight ended — auto-cleared.")
                except Exception as e:
                    logger.error(f"Failed to auto-clear tracked flight: {e}")
                self._reset_tracked_state()

            def _reset_tracked_state(self):
                self._tracked_was_live        = False
                self._tracked_miss_count      = 0
                self._tracked_last_eta        = None
                self._tracked_last_data       = None
                self._tracked_last_callsign   = ""
                self._tracked_last_key        = ""
                self._tracked_pos_source      = ""
                self._tracked_route_refreshed = False
                self._tracked_first_airborne_ts = None

            @property
            def new_data(self):
                with self._lock: return self._new_data

            @property
            def processing(self):
                with self._lock: return self._processing

            @property
            def data(self):
                with self._lock:
                    self._new_data = False
                    return self._data

            @property
            def tracked_data(self):
                with self._lock: return self._tracked_data

            @property
            def data_is_empty(self):
                return len(self._data) == 0

            @property
            def fr24_ok(self):
                # Updated to use internal ok status from the patched RouteClient
                return self._routes.ok

            @property
            def last_source(self):
                return self._routes.last_source
            @property
            def last_position_source(self):
                from utilities.opensky import PRIMARY_NAME
                return getattr(self._opensky, "last_source", PRIMARY_NAME)