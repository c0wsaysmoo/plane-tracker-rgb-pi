import folium
import os
import math
from config import LOCATION_HOME, DISTANCE_UNITS


WEB_DIR = os.path.dirname(__file__)
MAPS_DIR = os.path.join(WEB_DIR, "static", "maps")
os.makedirs(MAPS_DIR, exist_ok=True)

def get_unit_label():
    return "mi" if DISTANCE_UNITS.lower() == "imperial" else "km"

def great_circle_points(start, end, steps=50):
    lat1, lon1 = map(math.radians, start)
    lat2, lon2 = map(math.radians, end)
    d = 2 * math.asin(math.sqrt(
        math.sin((lat2 - lat1)/2)**2 +
        math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1)/2)**2
    ))
    if d == 0:
        return [start, end]
    points = []
    for i in range(steps + 1):
        f = i / steps
        A = math.sin((1 - f) * d) / math.sin(d)
        B = math.sin(f * d) / math.sin(d)
        x = A * math.cos(lat1) * math.cos(lon1) + B * math.cos(lat2) * math.cos(lon2)
        y = A * math.cos(lat1) * math.sin(lon1) + B * math.cos(lat2) * math.sin(lon2)
        z = A * math.sin(lat1) + B * math.sin(lat2)
        lat = math.atan2(z, math.sqrt(x*x + y*y))
        lon = math.atan2(y, x)
        points.append([math.degrees(lat), math.degrees(lon)])
    return points

def align_to_reference_tile(lon, ref_lon):
    if lon is None or ref_lon is None:
        return lon
    while lon - ref_lon > 180:
        lon -= 360
    while lon - ref_lon < -180:
        lon += 360
    return lon

def unwrap_from(points, start_lon):
    """
    Make longitudes continuous along a path, working outward from start_lon.
    Aligning each point on its own instead would make a path that crosses the
    edge of the map tile jump 360 degrees and draw a line across the world.
    """
    out = []
    prev = start_lon
    for lat, lon in points:
        prev = align_to_reference_tile(lon, prev)
        out.append([lat, prev])
    return out

def generate_closest_map(entries, filename="closest.html"):
    m = folium.Map(location=LOCATION_HOME[:2], zoom_start=10)
    unit_label = get_unit_label()
    colors = ["red","blue","green","purple","pink","darkred","darkblue","darkgreen","cadetblue","brown"]

    folium.Marker(LOCATION_HOME[:2], popup="Home", icon=folium.Icon(color="orange")).add_to(m)
    all_locs = [LOCATION_HOME[:2]]

    for idx, entry in enumerate(entries):
        color = colors[idx % len(colors)]
        plane_loc  = [entry["plane_latitude"], entry["plane_longitude"]]
        dist_origin = entry.get("distance_origin") or 0
        dist_dest   = entry.get("distance_destination") or 0
        dist_home   = entry.get("distance") or 0

        popup_text = f"""
        <div style="font-size:14px; font-family:Arial; line-height:1.4; white-space:nowrap;">
            <b>Timestamp:</b> {entry.get('timestamp','')}<br>
            <b>Flight:</b> {entry.get('callsign','Plane')}<br>
            <b>From:</b> {entry.get('origin','')}<br>
            <b>To:</b> {entry.get('destination','')}<br>
            <b>Plane:</b> {entry.get('plane','')}<br>
            <b>Distance to Home:</b> {dist_home:.4f} {unit_label}<br>
            <b>Distance Origin:</b> {dist_origin:.4f} {unit_label}<br>
            <b>Distance Destination:</b> {dist_dest:.4f} {unit_label}
        </div>
        """
        folium.Marker(plane_loc, popup=popup_text, icon=folium.Icon(color=color)).add_to(m)
        all_locs.append(plane_loc)

    m.fit_bounds(all_locs)
    filepath = os.path.join(MAPS_DIR, filename)
    m.save(filepath)
    return filepath


def generate_farthest_map(entries, filename="farthest.html"):
    unit_label = get_unit_label()
    colors = ["red","blue","green","purple","pink","darkred","darkblue","darkgreen","cadetblue","brown"]

    m = folium.Map(location=LOCATION_HOME[:2], zoom_start=4)
    folium.Marker(LOCATION_HOME[:2], popup="Home", icon=folium.Icon(color="orange")).add_to(m)

    all_locs = [LOCATION_HOME[:2]]
    ref_lon = None

    for idx, entry in enumerate(entries):
        color = colors[idx % len(colors)]

        plane_lat  = entry.get("plane_latitude")
        plane_lon  = entry.get("plane_longitude")
        origin_lat = entry.get("origin_latitude")
        origin_lon = entry.get("origin_longitude")
        dest_lat   = entry.get("destination_latitude")
        dest_lon   = entry.get("destination_longitude")

        # Skip entries missing essential coordinates
        if None in (plane_lat, plane_lon, origin_lat, origin_lon):
            continue

        if ref_lon is None:
            ref_lon = plane_lon

        plane_lon  = align_to_reference_tile(plane_lon, ref_lon)

        dist_origin = entry.get("distance_origin") or 0
        dist_dest   = entry.get("distance_destination") or 0
        dist_home   = entry.get("distance") or 0

        plane_popup = f"""
        <div style="font-size:14px; font-family:Arial; line-height:1.4; white-space:nowrap;">
            <b>Timestamp:</b> {entry.get('timestamp','')}<br>
            <b>Flight:</b> {entry.get('callsign','Plane')}<br>
            <b>From:</b> {entry.get('origin','')}<br>
            <b>To:</b> {entry.get('destination','')}<br>
            <b>Plane:</b> {entry.get('plane','')}<br>
            <b>Distance to Home:</b> {dist_home:.4f} {unit_label}<br>
            <b>Distance Origin:</b> {dist_origin:.4f} {unit_label}<br>
            <b>Distance Destination:</b> {dist_dest:.4f} {unit_label}
        </div>
        """

        folium.Marker([plane_lat, plane_lon], popup=plane_popup, icon=folium.Icon(color=color)).add_to(m)

        # --- Actual flight path (trail) — solid line ---
        trail = entry.get("trail", [])
        if trail:
            # trail is oldest-first (trail[0] = first ADS-B contact).
            # Prepend a great-circle arc from origin to fill coverage gaps
            # (e.g. transoceanic legs where ADS-B was absent).
            interpolated = great_circle_points(
                [origin_lat, origin_lon], trail[0], steps=50
            )
            for i in range(len(trail) - 1):
                arc = great_circle_points(trail[i], trail[i + 1], steps=20)
                interpolated.extend(arc[1:])
            if not interpolated:
                interpolated = trail
            # Unwrap backwards from the plane so the line meets its marker
            flown = unwrap_from(interpolated[::-1], plane_lon)[::-1]
            folium.PolyLine(flown, color=color, weight=2, opacity=0.9,
                            tooltip=f"Flown: {entry.get('origin','')}→current").add_to(m)
        else:
            gc1 = great_circle_points([origin_lat, origin_lon], [plane_lat, plane_lon])
            flown = unwrap_from(gc1[::-1], plane_lon)[::-1]
            folium.PolyLine(flown, color=color, weight=2, opacity=0.9,
                            tooltip=f"Path: {entry.get('origin','')} to Current").add_to(m)

        # --- Remaining path — dashed great circle (only if destination known) ---
        if dest_lat is not None and dest_lon is not None:
            gc2 = great_circle_points([plane_lat, plane_lon], [dest_lat, dest_lon])
            gc2 = unwrap_from(gc2, plane_lon)
            folium.PolyLine(gc2, color=color, weight=2, opacity=0.9, dash_array="5,5",
                            tooltip=f"Remaining: current→{entry.get('destination','')}").add_to(m)
            dest_lon = gc2[-1][1]

        # Airport dots go where their lines end, which may be on the
        # neighbouring copy of the world
        origin_lon = flown[0][1]
        folium.CircleMarker([origin_lat, origin_lon], radius=5, color=color, fill=True, fill_color=color,
                            popup=f"{entry.get('origin','UNK')} Airport\nDistance: {dist_origin:.2f} {unit_label}").add_to(m)
        if dest_lat is not None and dest_lon is not None:
            folium.CircleMarker([dest_lat, dest_lon], radius=5, color=color, fill=True, fill_color=color,
                                popup=f"{entry.get('destination','UNK')} Airport\nDistance: {dist_dest:.2f} {unit_label}").add_to(m)

        all_locs.append([plane_lat, plane_lon])
        all_locs.append([origin_lat, origin_lon])
        if dest_lat is not None and dest_lon is not None:
            all_locs.append([dest_lat, dest_lon])

    m.fit_bounds(all_locs)
    filepath = os.path.join(MAPS_DIR, filename)
    m.save(filepath)
    return filepath
