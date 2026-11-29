"""
build_cities.py — Download GeoNames datasets and build a compact
cities.json for use by landmarks.py.

Run once:
    python build_cities.py

Output: utilities/cities.json
Format: [[name, lat, lon, state_abbr, country_code], ...]
  - state_abbr is only populated for US entries (e.g. "OR"), empty string elsewhere
  - country_code is ISO 3166-1 alpha-2 (e.g. "US", "GB", "FR")

Sources:
  - cities15000.zip  — all cities/towns worldwide with population > 15,000 (~25k entries)
  - allCountries.zip — filtered to feature class T (terrain) and major H (water) codes

Feature codes included:
  T class (terrain/mountains): MT, PK, VLC, HLL, MNTN, MTNS, VAL, GRGE, CAPE, CLF, CRTR
  H class (major water only):  OCN, SEA, BAY, LK, LKI, LKNI, LKOI, LKSI, STM, STMH, GULF, CHAN, COVE
"""

import io
import json
import os
import sys
import urllib.request
import zipfile

OUT_PATH = os.path.join(os.path.dirname(__file__), "..", "cities.json")

CITIES_URL      = "https://download.geonames.org/export/dump/cities15000.zip"
ALLCOUNTRIES_URL = "https://download.geonames.org/export/dump/allCountries.zip"

# GeoNames tab-separated field indices
F_NAME       = 1
F_LAT        = 4
F_LON        = 5
F_FCLASS     = 6
F_FCODE      = 7
F_COUNTRY    = 8
F_ADMIN1     = 10
F_POPULATION = 14

# US state FIPS → abbreviation
US_ADMIN1 = {
    "01":"AL","02":"AK","04":"AZ","05":"AR","06":"CA","08":"CO","09":"CT",
    "10":"DE","11":"DC","12":"FL","13":"GA","15":"HI","16":"ID","17":"IL",
    "18":"IN","19":"IA","20":"KS","21":"KY","22":"LA","23":"ME","24":"MD",
    "25":"MA","26":"MI","27":"MN","28":"MS","29":"MO","30":"MT","31":"NE",
    "32":"NV","33":"NH","34":"NJ","35":"NM","36":"NY","37":"NC","38":"ND",
    "39":"OH","40":"OK","41":"OR","42":"PA","44":"RI","45":"SC","46":"SD",
    "47":"TN","48":"TX","49":"UT","50":"VT","51":"VA","53":"WA","54":"WV",
    "55":"WI","56":"WY",
}

# T feature codes to include (mountains, peaks, terrain features)
T_CODES = {
    "MT",    # mountain
    "PK",    # peak
    "VLC",   # volcano
    "HLL",   # hill
    "MNTN",  # mountain
    "MTNS",  # mountains
    "VAL",   # valley
    "GRGE",  # gorge
    "CAPE",  # cape / headland
    "CLF",   # cliff
    "CRTR",  # crater
    "RDGE",  # ridge
    "PLN",   # plain
    "PLAT",  # plateau
    "DSRT",  # desert
    "ISL",   # island
    "ISLS",  # islands
    "PEN",   # peninsula
}

# H feature codes to include (major water bodies only)
H_CODES = {
    "OCN",   # ocean
    "SEA",   # sea
    "BAY",   # bay
    "GULF",  # gulf
    "CHAN",  # channel
    "COVE",  # cove
    "LK",    # lake
    "LKI",   # intermittent lake
    "LKNI",  # intermittent salt lake
    "LKOI",  # intermittent oxbow lake
    "LKSI",  # salt lake
    "STM",   # stream / river
    "STMH",  # headwaters
    "STMM",  # stream mouth
    "RSVR",  # reservoir
    "FJIORD",# fjord
}

def download_zip(url, desc):
    print(f"Downloading {desc}...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "build_cities/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        total = int(resp.headers.get("Content-Length", 0))
        data = b""
        chunk = 1024 * 256
        while True:
            buf = resp.read(chunk)
            if not buf:
                break
            data += buf
            if total:
                pct = len(data) / total * 100
                print(f"\r  {pct:.0f}% ({len(data)//1024//1024} MB)", end="", flush=True)
    print()
    return data

def parse_cities(data_bytes, filename):
    """Parse a cities*.txt GeoNames file → list of [name, lat, lon, state, country]"""
    results = []
    zf = zipfile.ZipFile(io.BytesIO(data_bytes))
    with zf.open(filename) as f:
        for line in f:
            try:
                fields = line.decode("utf-8").rstrip("\n").split("\t")
                if len(fields) < 15:
                    continue
                name    = fields[F_NAME].strip()
                lat     = float(fields[F_LAT])
                lon     = float(fields[F_LON])
                country = fields[F_COUNTRY].strip()
                admin1  = fields[F_ADMIN1].strip()
                state   = US_ADMIN1.get(admin1, "") if country == "US" else ""
                if name:
                    results.append([name, lat, lon, state, country])
            except (ValueError, IndexError):
                continue
    return results

def parse_features(data_bytes):
    """Parse allCountries.txt, keeping only T and major H feature codes."""
    results = []
    zf = zipfile.ZipFile(io.BytesIO(data_bytes))
    print("Scanning allCountries.txt for T/H features...", flush=True)
    with zf.open("allCountries.txt") as f:
        for i, line in enumerate(f):
            if i % 500000 == 0:
                print(f"  ...{i//1000000}M rows scanned", flush=True)
            try:
                fields = line.decode("utf-8").rstrip("\n").split("\t")
                if len(fields) < 15:
                    continue
                fclass = fields[F_FCLASS].strip()
                fcode  = fields[F_FCODE].strip()

                if fclass == "T" and fcode in T_CODES:
                    pass  # include
                elif fclass == "H" and fcode in H_CODES:
                    pass  # include
                else:
                    continue

                name    = fields[F_NAME].strip()
                lat     = float(fields[F_LAT])
                lon     = float(fields[F_LON])
                country = fields[F_COUNTRY].strip()
                admin1  = fields[F_ADMIN1].strip()
                state   = US_ADMIN1.get(admin1, "") if country == "US" else ""
                if name:
                    results.append([name, lat, lon, state, country])
            except (ValueError, IndexError):
                continue
    return results

def main():
    # 1. Cities
    cities_data = download_zip(CITIES_URL, "cities15000.zip")
    cities = parse_cities(cities_data, "cities15000.txt")
    print(f"  → {len(cities):,} cities/towns")

    # 2. Terrain + water features from allCountries
    all_data = download_zip(ALLCOUNTRIES_URL, "allCountries.zip (~350 MB, this takes a while)")
    features = parse_features(all_data)
    print(f"  → {len(features):,} terrain/water features")

    # 3. Merge and deduplicate by (name, country) — cities take priority
    seen = {(r[0], r[4]) for r in cities}
    deduped_features = []
    for r in features:
        key = (r[0], r[4])
        if key not in seen:
            seen.add(key)
            deduped_features.append(r)

    combined = cities + deduped_features
    print(f"  → {len(combined):,} total entries after dedup")

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(combined, f, separators=(",", ":"), ensure_ascii=False)

    size_kb = os.path.getsize(OUT_PATH) // 1024
    print(f"\nWrote {OUT_PATH} ({size_kb} KB)")

if __name__ == "__main__":
    main()
