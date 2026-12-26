"""
airlines.py — Airline name lookup from local database.
Downloads Airlines.csv from GitHub on first run, caches as airlines.json.
Run this file directly to download: python3 airlines.py
 
Source: https://github.com/rikgale/ICAOList
"""
 
import json
import logging
import os
import requests
 
logger = logging.getLogger(__name__)
 
BASE_DIR   = os.path.dirname(os.path.dirname(__file__))
CACHE_FILE = os.path.join(BASE_DIR, "airlines.json")
CSV_URL    = "https://raw.githubusercontent.com/npow/airline-codes/master/airlines.json"
 
# Pretty display names that override the database for common regionals
_OVERRIDES = {
    # American Eagle operators
    "ENY": "American Eagle",   "JIA": "American Eagle",
    "PDT": "American Eagle",   "PSA": "American Eagle",
    # United Express operators
    "GJS": "United Express",   "CPZ": "United Express",
    "ASH": "United Express",   "G7":  "United Express",
    # Delta Connection operators
    "EDV": "Delta Connection", "ASQ": "Delta Connection",
    # Dual-brand (brand resolved by the route lookup per flight)
    "RPA": "Republic Airways",
    "SKW": "SkyWest Airlines",
    # Alaska
    "QXE": "Horizon Air",
    # Other
    "TIV": "Thrive Aviation",
    "TWY": "Solairus Aviation",
    "MXY": "Breeze Airways",
    "NSH": "Sterling Aviation",
    "CSB": "21 Air",
    "CSG": "China Southern Cargo",
    "CXK": "ATP Flight School",
    "VAR": "United Aviate Academy",
    "USC": "AirNet",
    "LXJ": "Flexjet",
    "WSN": "Advanced Air",
    "JSX": "JSX",
    "EJA": "NetJets",
    "WUP": "Wheels Up",
    "WJA": "WestJet",
    "JZA": "Jazz Aviation",
    "CBC": "SkyShare",
    "NCJ": "North Central Aviation",
    "WGN": "Western Global Airlines",
    # Active airlines missing from the downloaded database
    "VXP": "Avelo Airlines",        # DB has stale "Mali Air Express" for VXP (IATA: XP)
    "EJU": "easyJet Europe",        # easyJet European AOC (IATA: EC)
    "EZS": "easyJet",               # easyJet Swiss AOC (IATA: DS)
    "ITY": "ITA Airways",           # Alitalia successor (IATA: AZ)
    "JJP": "Jetstar Japan",         # (IATA: GK)
    "JLJ": "J-Air",                 # JAL regional subsidiary
    "KHV": "Air Cambodia",          # (IATA: K6)
    "SJX": "STARLUX Airlines",      # Taiwan full-service (IATA: JX)
    "TGU": "TAG Airlines",          # Guatemala (IATA: 5U)
    "TTW": "Tigerair Taiwan",       # (IATA: IT)
    "VJC": "VietJet Air",           # Vietnam LCC
    "VOE": "Volotea",               # European LCC (IATA: V7)
    "VTU": "Turpial Airlines",      # Venezuela
    "JRE": "flyExclusive",
    "KMK": "Kamaka Air",
    "KFB": "STAjets",
    "KOW": "Baker Aviation",
    "APZ": "Air Premia",
    "PXT": "Pacific Coast Jet",
    "NXC": "NexGen Aviation",
    "BYF": "San Carlos Flight School",      # BAYFLIGHT
    "PGR": "Prestige Air Group",            # PRESTIGE AIR
    "RVJ": "Aircraft Management Group",     # RIVERSJET
    "XLJ": "Xcel Jet",                      # XCELJET
    "DOW": "Best Jets International",        # DOWNTOWN
    "KII": "Kalitta Charters II",           # DRAGSTER
    "KPO": "Nxt Jet",                       # KRYPTO
    "LKF": "Aviation Advisor",              # LAKEFRONT
    "NJM": "Northern Jet Management",       # NORTHERN JET
    "RQT": "Airquest Aviation",             # AIRQUEST
    "CUL": "Coulson Aviation",              # COULSON
    "HRC": "Harco Aviation",                # HARCO
    "FDY": "Southern Airways Express",      # FRIENDLY
    "DLX": "Dreamline Aviation",            # DREAMLINE
    "CMD": "CALSTAR",                       # CALSTARMED
    "CMB": "U.S. Transportation Command",   # CAMBER
    "CNV": "U.S. Navy Reserve Logistics",   # CONVOY
    "PDU": "Purdue University",             # PURDUE
    "TKK": "Aero Ways",                     # TARKA
    "BEL": "Brussels Airlines",             # BEE-LINE
    "STM": "Skystream Airlines",            # SKYSTREAM
    "TZP": "ZIPAIR Tokyo",                  # ZIPAIR
    "NBT": "Norse Atlantic Airways",        # LONGSHIP
    "EVK": "Everett Aviation",              # EVERETT
    "PNO": "Panorama Aviation",             # PNO704
    "UBT": "Norse UK",                      # Norse Atlantic UK AOC
    "RKJ": "Charter Airlines",              # RKJ232
    "AKJ": "Akasa Air",                 # AKASA AIR
    "APK": "Air Peace",                 # AIR PEACE
    "ARU": "Aruba Airlines",            # ARUBA
    "AZO": "Azimuth",                   # AZIMUTH
    "BOV": "Boliviana",                 # BOLIVIANA
    "BYD": "beOnd",                     # BEOND
    "CDC": "Loong Air",                 # LOONGAIR
    "DWI": "Arajet",                    # ARAJET
    "ECO": "EcoJet",                    # ECOJET
    "EOK": "Aero K",                    # AEROK
    "FBZ": "Flybondi",                  # FLYBONDI
    "FBU": "French bee",                # FRENCH BEE
    "FJL": "Fly Jinnah",                # FLYJINNAH
    "GBG": "GullivAir",                 # GULLIVAIR
    "GWG": "Green Africa",              # GREEN AFRICA
    "HGB": "Greater Bay Airlines",      # GREATER BAY
    "HIM": "Himalaya Airlines",         # HIMALAYA
    "MHO": "Mokulele Airlines",         # MOKULELE
    "IAN": "Ibom Air",                  # IBOM
    "JMA": "Jambojet",                  # JAMBOJET
    "JYH": "9 Air",                     # 9AIR
    "KME": "Cambodia Airways",          # CAMBODIA
    "KMM": "KM Malta",                  # KM MALTA
    "LVL": "Level",                     # LEVEL
    "MAY": "Malta Air",                 # MALTA AIR
    "MBU": "Marabu",                    # MARABU
    "MGY": "Madagascar Airlines",       # MADAGASCAR
    "MML": "Hunnu Air",                 # HUNNU
    "NOZ": "Norwegian",                 # NORWEGIAN
    "NUA": "United Nigeria",            # UNITED NIGERIA
    "PBD": "Pobeda",                    # POBEDA
    "QDA": "Qingdao Airlines",          # QINGDAO
    "QLK": "QantasLink",                # QANTASLINK
    "RLH": "Ruili Airlines",            # RUILI
    "RSX": "Red Sea Airlines",          # RED SEA
    "RXI": "Riyadh Air",                # RIYADH AIR
    "RVF": "New Pacific Airlines",      # NEW PACIFIC
    "SIF": "AirSial",                   # AIRSIAL
    "SJO": "Spring Japan",              # SPRING JAPAN
    "SJV": "Super Air Jet",             # SUPER AIR
    "SQP": "SkyUp Airlines",            # SKYUP
    "SWM": "Sky Angkor Airlines",       # SKY ANGKOR
    "SZN": "Air Senegal",               # AIR SENEGAL
    "TNU": "TransNusa",                 # TRANSNUSA
    "TVJ": "Thai VietJet",              # THAI VIETJET
    "TWI": "Tailwind",                  # TAILWIND
    # Added from unknowns log, Aug 2026
    "WWF": "Owyhee Air Research",
    "GHO": "U.S. Navy",                 # GHOST
    "POD": "Craft Charter",
    "RJR": "Avionco US",
    "TAI": "Avianca El Salvador",       # formerly TACA
    "VET": "Venture Aviation Group",
    "NKT": "North Country Aviation",
    "NEW": "NEAJETS",
    "JTZ": "Nicholas Air",
    "KAY": "K5 Aviation",
    "NJZ": "Neojets",
    "JKR": "Justice Air",
    "RHH": "Redstar Aviation",
    "RLI": "Reliant Air",
    "HYS": "HiSky Europe",
    "XFL": "Executive Fliteways",
    "FUR": "U.S. Air Force",            # FURY
    "KUG": "Kuwait Government",
    "REH": "REACH Air Medical Services",
    "PWR": "Quanta Aviation Services",
    "GTW": "American Air Charter",
    "PXG": "Aitheras Aviation Group",
    "SYB": "Skyservice Business Aviation",
    "AAE": "Air Atlanta Europe",
    "MWH": "Elemental Aviation",
    "SBE": "Leviate Air Group",
    "TIG": "U.S. Air Force",            # TIGER
    "GRB": "Phoenix Air",
    # Added from unknowns log, Aug 2026 (batch 2)
    "DZR": "Midwest Aviation",
    "ERY": "Sky Quest",
    "FSY": "Private Air",
    "FWK": "Flightworks",
    "JNX": "jetNEXA",
    "NWF": "Northwest Flyers",
    "OPN": "K&R Aviation",
    "OSU": "Ohio State University Aviation",
    "PJC": "Private Jet Center",
    "TEK": "Aero-Tech Services",
    # Added from unknowns log, Oct 2026 (11 clocks)
    "AOJ": "Avcon Jet",
    "NJE": "NetJets Europe",
    "QQE": "Qatar Executive",
    "AVL": "Aviation Adventures",           # SKY VENTURES
    "AXO": "Fenix Air Charter",             # AXIO
    "BKM": "Advisors Aviation",             # CARDINAL
    "BSF": "Blue Sky Airways",              # BLUE LIGHT
    "COS": "Air 7 (Coastal Jet)",           # COASTAL JET
    "CTF": "Cutter Aviation",               # CUTTER FLIGHT
    "ELZ": "Elite Air",                     # ELITE AIR
    "EPI": "Epic Flight Academy",           # EPIC RED
    "FGR": "Trans-Pacific Air Charter",     # FRIGATE
    "FTD": "AB Jets",                       # FORTITUDE
    "FYL": "Flying Group Luxembourg",       # FLYINGLUX
    "GJE": "Global Air Charters",           # GLOBAL JETS
    "GKS": "Hans Airways",                  # SWARN
    "HOB": "HL Aircraft (Hobby Jet)",       # HOBBY JET
    "HON": "Honda Aircraft Company",        # HONDA TEST
    "ICV": "Cargolux Italia",               # CARGOLUX ITALIA
    "JCY": "Aerius Management (Jet City)",  # JET CITY
    "JLG": "Jet Logistics",                 # LOGISTICS
    "JPL": "JetsPlus",                      # SEQUOIA
    "JRT": "JetRight",                      # JETRIGHT
    "JSL": "SelectJet",                     # SELECTJET
    "LFG": "Let's Jett",                    # LETS JETT
    "LND": "Direct2",                       # WILD LANDS
    "LSI": "MSC Air Cargo",                 # POSEIDON
    "LVA": "Hawaiian Globetrotter",         # AKAAL
    "MVJ": "Mira Vista Aviation",           # MIRA VISTA
    "MVP": "Premier Private Jets",          # ALLSTAR
    "NGH": "Midwest Flying Service",        # NIGHT HOWLER
    "NOJ": "NovaJet",                       # NOVAJET
    "NUS": "Northern Illinois Flight Center",  # ENJET
    "PBR": "Fast Air",                      # POLAR BEAR
    "RKS": "Phenix Jet",                    # ROCKSTAR
    "SDE": "Air Partners",                  # STAMPEDE
    "SGO": "Admiral Beverage",              # SPEEDGOAT
    "TLK": "Starlink Aviation",             # STARLINK
    "TOG": "CSM Aviation",                  # TIOGA
    "ULC": "Albinati Aviation",             # ALBI
    "UWD": "Skyward Aviation",              # UPWARD
    "VLZ": "Volare Aviation",               # VOLARE
    "VOK": "Centennial Jets",               # VOLCANIC
    "VYR": "Executive Aviation Services",   # VEYRON
    "WMN": "Trident Aircraft",              # WATERMAN
    "XEN": "Thro Aviation (Zen Jet)",       # ZEN JET
    # Could not be confidently identified from public sources — left out on
    # purpose rather than guessing: CGJ, LVK, SYH, CFK, DPT, HKT, IMU, MWJ,
    # MYY, NTP, OBD. (TIT, BLO, VHL, CFW were military callsigns / tail
    # numbers, which unknowns.py no longer logs as airlines.)
}
 
_db               = {}
_loaded           = False
_last_refresh     = 0.0      # epoch seconds of last successful download
_REFRESH_COOLDOWN = 86400    # only re-download once per 24 hours on a miss
 
 
def _download_and_build():
    logger.info("[Airlines] Downloading airline database...")
    try:
        r = requests.get(CSV_URL, timeout=30)
        r.raise_for_status()
        airlines = r.json()
        db = {}
        for a in airlines:
            name = a.get("name", "").strip()
            icao = a.get("icao", "").strip().upper()
            iata = a.get("iata", "").strip().upper()
            if not name or name == "Private flight":
                continue
            if icao and icao != "N/A" and len(icao) == 3:
                db[icao] = _OVERRIDES.get(icao, name)
            if iata and iata != "-" and len(iata) == 2:
                db[iata] = _OVERRIDES.get(icao, name)
        # Apply overrides
        db.update(_OVERRIDES)
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(db, f)
        import time as _time
        global _last_refresh
        _last_refresh = _time.time()
        logger.info(f"[Airlines] Database built — {len(db)} entries cached")
        return db
    except Exception as e:
        logger.error(f"[Airlines] Download failed: {e} — using built-in list")
        return dict(_OVERRIDES)
 
 
def _load():
    global _db, _loaded
    if _loaded:
        return
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                _db = json.load(f)
            # Re-apply overrides: the cached file may predate additions to
            # _OVERRIDES (otherwise overrides only apply at download time,
            # so editing the table does nothing on an existing install).
            _db.update(_OVERRIDES)
            _loaded = True
            return
        except Exception:
            pass
    _db = _download_and_build()
    _loaded = True
 
 
def get_airline_name(icao, callsign=None):
    """Look up airline display name by ICAO code.
    On a cache miss, re-downloads the database if it hasn't been refreshed
    in the last 24 hours, then retries once."""
    global _db, _loaded
    if not icao:
        return ""
    _load()
    name = _db.get(icao.upper(), "")
    if name:
        return name
 
    # Miss — try a refresh if cooldown has elapsed
    import time as _time
    if _time.time() - _last_refresh > _REFRESH_COOLDOWN:
        logger.warning(f"[Airlines] '{icao}' not found — refreshing database...")
        _loaded = False
        if os.path.exists(CACHE_FILE):
            os.remove(CACHE_FILE)
        _db = _download_and_build()
        _loaded = True
        name = _db.get(icao.upper(), "")
        if name:
            logger.info(f"[Airlines] '{icao}' found after refresh: {name}")
        else:
            logger.warning(f"[Airlines] '{icao}' still not found after refresh")
            try:
                from utilities.unknowns import log_unknown_airline
                log_unknown_airline(icao, callsign=callsign)
            except Exception:
                pass
    return name
 
 
def refresh():
    """Force re-download of airline database."""
    global _db, _loaded
    _loaded = False
    if os.path.exists(CACHE_FILE):
        os.remove(CACHE_FILE)
    _load()
 
 
if __name__ == "__main__":
    refresh()
    for code in ["UAL","AAL","DAL","SKW","GJS","RPA","ENY","QTR","ETD","UAE","DLH","KAL"]:
        print(f"{code}: {get_airline_name(code)}")
