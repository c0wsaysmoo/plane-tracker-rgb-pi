"""
geodb.py — SQLite storage for the two big static lookup tables.

airports_raw.json (~95k codes) and cities.json (~100k places) used to be
json.load()ed into memory: about 60 MB of Python objects on a Pi with
~415 MB usable. Each is now converted once into its own SQLite file in the
project root, and lookups query it. The OS page cache holds whatever is
actually read, so the process itself stays small.

    airports.sqlite   table airports(code UNIQUE, lat, lon, name)
    cities.sqlite     table cities(name, lat, lon, state, country)

The JSON files stay the source of truth. A database is (re)built when it's
missing, when its schema version changes, or when its JSON file is newer than
the database (for example after copying a new cities.json across). Airports
are also rebuilt from the live CSV download (see airports.py).

The conversion runs in a short-lived subprocess, so the temporary JSON
objects (~60 MB) never stay in the tracker process:

    python3 -m utilities.geodb airports <airports_raw.json> [source] [db path]
    python3 -m utilities.geodb cities   <cities.json>       [source] [db path]

Standard library only (sqlite3), Python 3.9 compatible.
"""

import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.request import pathname2url

logger = logging.getLogger(__name__)

BASE_DIR       = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AIRPORTS_DB    = os.path.join(BASE_DIR, "airports.sqlite")
CITIES_DB      = os.path.join(BASE_DIR, "cities.sqlite")
SCHEMA_VERSION = "1"


class GeoDB:
    """One read-only SQLite file shared by all threads (queries are tiny and
    serialised by a lock). replace() builds a new file beside it and swaps it in."""

    def __init__(self, path):
        self.path  = path
        self._conn = None
        self._lock = threading.Lock()

    def _connect(self):
        if self._conn is None:
            if not os.path.exists(self.path):
                return None
            uri = "file:" + pathname2url(os.path.abspath(self.path)) + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._conn.execute("PRAGMA cache_size=-256")   # 256 KiB page cache
        return self._conn

    def query(self, sql, params=()):
        """Rows for sql, or [] if the database doesn't exist (yet)."""
        with self._lock:
            conn = self._connect()
            if conn is None:
                return []
            return conn.execute(sql, params).fetchall()

    def meta(self, key, default=None):
        try:
            rows = self.query("SELECT value FROM meta WHERE key=?", (key,))
        except sqlite3.Error:
            return default
        return rows[0][0] if rows else default

    def exists(self):
        return os.path.exists(self.path)

    def is_stale(self, source_path=None):
        """True if the database must be rebuilt: missing, old schema, or older
        than its JSON source."""
        if not self.exists():
            return True
        if self.meta("schema") != SCHEMA_VERSION:
            return True
        if source_path and os.path.exists(source_path):
            try:
                built_at = float(self.meta("built_at", 0) or 0)
            except ValueError:
                built_at = 0
            if os.path.getmtime(source_path) > built_at:
                return True
        return False

    def replace(self, fill, meta=None):
        """Build a fresh database with fill(conn), then atomically swap it in.
        Raises on failure, leaving the current database untouched."""
        tmp = self.path + ".tmp"
        if os.path.exists(tmp):
            os.remove(tmp)
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            fill(conn)
            info = {"schema": SCHEMA_VERSION, "built_at": repr(time.time())}
            info.update(meta or {})
            conn.executemany("INSERT INTO meta VALUES (?, ?)",
                             [(k, str(v)) for k, v in info.items()])
            conn.commit()
        except BaseException:
            conn.close()
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        conn.close()
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            os.replace(tmp, self.path)


# ---------------------------------------------------------------------------
# Table builders
# ---------------------------------------------------------------------------

def fill_airports(conn, rows):
    """rows: iterable of (code, lat, lon, name). A repeated code keeps its
    first position but takes the latest values, the same as assigning into a
    dict, so iteration order matches the old in-memory dict."""
    conn.execute("CREATE TABLE airports (code TEXT NOT NULL UNIQUE, "
                 "lat REAL NOT NULL, lon REAL NOT NULL, name TEXT NOT NULL)")
    conn.executemany(
        "INSERT INTO airports (code, lat, lon, name) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(code) DO UPDATE SET lat=excluded.lat, lon=excluded.lon, name=excluded.name",
        rows)
    conn.execute("CREATE INDEX airports_lat ON airports (lat)")


def fill_cities(conn, rows):
    """rows: iterable of (name, lat, lon, state, country); rowid keeps file order."""
    conn.execute("CREATE TABLE cities (name TEXT, lat REAL NOT NULL, "
                 "lon REAL NOT NULL, state TEXT, country TEXT)")
    conn.executemany("INSERT INTO cities VALUES (?, ?, ?, ?, ?)", rows)
    conn.execute("CREATE INDEX cities_lat ON cities (lat)")


def _airport_rows_from_json(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    for code, e in data.items():
        try:
            yield (code, float(e["lat"]), float(e["lon"]), e.get("name", "") or "")
        except (KeyError, TypeError, ValueError):
            continue


def _city_rows_from_json(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    for e in data:
        if len(e) == 5:
            name, lat, lon, state, country = e
        elif len(e) == 4:
            name, lat, lon, state = e
            country = "US"
        else:
            continue
        yield (name, lat, lon, state, country)


def build_from_json(kind, json_path, source="json", db_path=None):
    """Convert a JSON file into its database, in this process. Returns row count."""
    if kind == "airports":
        db, fill, rows = GeoDB(db_path or AIRPORTS_DB), fill_airports, _airport_rows_from_json(json_path)
    elif kind == "cities":
        db, fill, rows = GeoDB(db_path or CITIES_DB), fill_cities, _city_rows_from_json(json_path)
    else:
        raise ValueError(f"unknown table {kind!r}")
    count = [0]

    def counted():
        for r in rows:
            count[0] += 1
            yield r

    db.replace(lambda conn: fill(conn, counted()),
               meta={"source": source, "source_file": os.path.basename(json_path)})
    return count[0]


def ensure_built(kind, db, json_path, source="json"):
    """Rebuild db from json_path if it's stale. Conversion runs in a child
    process so its temporary memory is returned to the OS; falls back to
    building in-process if that fails. Returns True if db is usable."""
    if not db.is_stale(json_path):
        return True
    if not json_path or not os.path.exists(json_path):
        return db.exists()
    logger.info(f"[GeoDB] Building {os.path.basename(db.path)} from {os.path.basename(json_path)}...")
    started = time.time()
    try:
        res = subprocess.run(
            [sys.executable, "-m", "utilities.geodb", kind, json_path, source, db.path],
            cwd=BASE_DIR, capture_output=True, text=True, timeout=600)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "").strip()[-500:])
    except Exception as e:
        logger.warning(f"[GeoDB] Subprocess build failed ({e}) — building in-process")
        try:
            build_from_json(kind, json_path, source, db.path)
        except Exception as e2:
            logger.error(f"[GeoDB] Could not build {db.path}: {e2}")
            return db.exists()
    # Drop any connection to the old file
    with db._lock:
        if db._conn is not None:
            db._conn.close()
            db._conn = None
    logger.info(f"[GeoDB] Built {os.path.basename(db.path)} in {time.time() - started:.1f}s")
    return db.exists()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) < 3:
        print("usage: python3 -m utilities.geodb {airports|cities} <file.json> [source] [db path]")
        sys.exit(2)
    n = build_from_json(*sys.argv[1:5])
    print(f"{sys.argv[1]}: {n} rows")
