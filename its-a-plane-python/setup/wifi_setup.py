#!/usr/bin/env python3
"""
wifi_setup.py — first-boot WiFi setup for trackers mailed to someone else.

On boot, waits for NetworkManager to join a saved WiFi network. If none comes
up, it starts an open hotspot (default "PlaneTracker-Setup") with a captive
portal: join it from a phone, the setup page pops up, pick a network, type the
password, and the Pi switches over and remembers it.

While the hotspot is up it periodically drops it to retry the saved networks,
so a power cut where the Pi boots before the router is back fixes itself.

Runs as root from wifi-setup.service (installed by install_wifi_setup.sh).
Stdlib only — the hotspot has no internet, so nothing can be fetched.
"""
import html
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

IFACE       = "wlan0"
AP_CON      = "wifi-setup-hotspot"           # NM profile name for the hotspot
AP_SSID     = os.environ.get("WIFI_SETUP_SSID", "PlaneTracker-Setup")
AP_PASSWORD = os.environ.get("WIFI_SETUP_PASSWORD", "")   # empty = open network
AP_IP       = "10.42.0.1"                    # NM "shared" mode default gateway
PORT        = 80
FLAG        = "/run/wifi-setup.active"       # netwatch.sh stands down; LED matrix shows setup screen
QR_FILE     = "/run/wifi-setup.qr"           # join-the-hotspot QR as rows of 0/1 (1 = dark), for the matrix
QR_MAX_VERSION = 3                           # 29x29 modules — the largest that fits the 32-row matrix

BOOT_WAIT     = 90     # seconds to wait for a saved network before hotspotting
RETRY_EVERY   = 300    # while hotspotting, retry saved networks this often...
IDLE_REQUIRED = 180    # ...but only if nobody has used the portal this recently

logging.basicConfig(level=logging.INFO, format="wifi-setup: %(message)s")
log = logging.getLogger("wifi-setup")


# ── nmcli helpers ────────────────────────────────────────────────────────────

def nmcli(*args, timeout=60):
    return subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout)


def _split_terse(line):
    """Split an `nmcli -t` line on unescaped colons (SSIDs may contain ':')."""
    fields, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    fields.append("".join(cur))
    return fields


def wifi_connected():
    """True if wlan0 is on a real network (not our own hotspot)."""
    out = nmcli("-t", "-f", "DEVICE,STATE,CONNECTION", "device").stdout
    for line in out.splitlines():
        dev, state, con = (_split_terse(line) + ["", ""])[:3]
        if dev == IFACE:
            return state == "connected" and con != AP_CON
    return False


def wait_for_wifi(seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if wifi_connected():
            return True
        time.sleep(3)
    return wifi_connected()


def scan():
    """Visible networks, strongest first, one entry per SSID."""
    nmcli("device", "wifi", "rescan", "ifname", IFACE, timeout=20)
    time.sleep(3)
    out = nmcli("-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                "ifname", IFACE, timeout=20).stdout
    best = {}
    for line in out.splitlines():
        ssid, signal, security = (_split_terse(line) + ["", ""])[:3]
        if not ssid or ssid == AP_SSID:
            continue
        signal = int(signal) if signal.isdigit() else 0
        if ssid not in best or signal > best[ssid]["signal"]:
            best[ssid] = {"ssid": ssid, "signal": signal, "security": security.strip()}
    return sorted(best.values(), key=lambda n: n["signal"], reverse=True)


def saved_profiles():
    """UUIDs of saved client-mode WiFi profiles (excludes any hotspot profiles)."""
    out = nmcli("-t", "-f", "UUID,TYPE,NAME", "connection", "show").stdout
    uuids = []
    for line in out.splitlines():
        uuid, typ, name = (_split_terse(line) + ["", ""])[:3]
        if typ != "802-11-wireless" or name == AP_CON:
            continue
        mode = nmcli("-g", "802-11-wireless.mode", "connection", "show", uuid).stdout.strip()
        if mode != "ap":
            uuids.append(uuid)
    return uuids


def start_ap():
    nmcli("connection", "delete", AP_CON)
    cmd = ["connection", "add", "type", "wifi", "ifname", IFACE, "con-name", AP_CON,
           "autoconnect", "no", "ssid", AP_SSID,
           "802-11-wireless.mode", "ap", "802-11-wireless.band", "bg",
           "ipv4.method", "shared", "ipv4.addresses", f"{AP_IP}/24",
           "ipv6.method", "disabled"]
    if AP_PASSWORD:
        cmd += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", AP_PASSWORD]
    nmcli(*cmd)
    r = nmcli("connection", "up", AP_CON)
    if r.returncode != 0:
        log.error("hotspot failed to start: %s", (r.stderr or r.stdout).strip())
        return False
    log.info("hotspot '%s' up at %s", AP_SSID, AP_IP)
    return True


def stop_ap():
    nmcli("connection", "down", AP_CON)
    time.sleep(2)


def try_saved():
    """Hotspot must be down. Try each saved network; True once one connects."""
    for uuid in saved_profiles():
        if nmcli("--wait", "30", "connection", "up", uuid).returncode == 0 and wifi_connected():
            return True
    return False


def connect_new(ssid, password, security, hidden):
    """Hotspot must be down. Save + join a new network; (ok, error_message)."""
    name = f"wifi-{ssid}"
    nmcli("connection", "delete", name)
    nmcli("device", "wifi", "rescan", "ifname", IFACE, timeout=20)
    time.sleep(3)

    cmd = ["connection", "add", "type", "wifi", "ifname", IFACE, "con-name", name,
           "ssid", ssid, "autoconnect", "yes", "connection.autoconnect-priority", "10"]
    if password:
        # WPA3-only networks need SAE; mixed WPA2/WPA3 networks accept PSK.
        wpa3_only = "WPA3" in security and "WPA2" not in security and "WPA1" not in security
        cmd += ["wifi-sec.key-mgmt", "sae" if wpa3_only else "wpa-psk", "wifi-sec.psk", password]
    if hidden:
        cmd += ["802-11-wireless.hidden", "yes"]
    r = nmcli(*cmd)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()

    r = nmcli("--wait", "45", "connection", "up", name, timeout=90)
    if r.returncode == 0 and wait_for_wifi(10):
        return True, ""
    nmcli("connection", "delete", name)
    return False, f"Couldn't join “{ssid}”. Double-check the password and try again."


def write_qr():
    """Save a 'join this WiFi' QR for the LED matrix. Skipped (text-only screen)
    if python3-qrcode is missing or the code won't fit on the matrix."""
    try:
        import qrcode
        from qrcode import constants
    except ImportError:
        log.info("python3-qrcode not installed — no QR on the display")
        return

    esc = lambda s: "".join("\\" + c if c in '\\;,:"' else c for c in s)
    if AP_PASSWORD:
        payload = f"WIFI:T:WPA;S:{esc(AP_SSID)};P:{esc(AP_PASSWORD)};;"
    else:
        payload = f"WIFI:T:nopass;S:{esc(AP_SSID)};;"

    # Most error correction that still fits — LED glare costs a few modules
    for level in (constants.ERROR_CORRECT_Q, constants.ERROR_CORRECT_M, constants.ERROR_CORRECT_L):
        qr = qrcode.QRCode(error_correction=level, border=0)
        qr.add_data(payload)
        qr.make(fit=True)
        if qr.version <= QR_MAX_VERSION:
            with open(QR_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join("".join("1" if m else "0" for m in row)
                                  for row in qr.get_matrix()))
            return
    log.info("hotspot name too long for an on-screen QR — text only")


# ── shared state between the portal and the main loop ───────────────────────

class State:
    def __init__(self):
        self.lock         = threading.Lock()   # held while the hotspot is down
        self.networks     = []
        self.last_error   = ""
        self.last_request = 0.0
        self.done         = threading.Event()


STATE = State()


def attempt_connect(ssid, password, security, hidden):
    with STATE.lock:
        time.sleep(2)                          # let the "connecting" page reach the phone
        log.info("trying new network '%s'", ssid)
        stop_ap()
        ok, err = connect_new(ssid, password, security, hidden)
        if ok:
            log.info("connected to '%s'", ssid)
            STATE.done.set()
            return
        log.info("failed to join '%s': %s", ssid, err)
        STATE.last_error = err
        STATE.networks = scan() or STATE.networks
        start_ap()


# ── captive portal ──────────────────────────────────────────────────────────

PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Plane Tracker WiFi Setup</title>
<style>
  :root {{ --bg:#0b0b0b; --panel:#151515; --line:#2a2a2a; --amber:#ffb300;
          --dim:#a07a20; --green:#69f0ae; --red:#ff6e40; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--amber);
          font:15px/1.45 ui-monospace,Menlo,Consolas,monospace; }}
  main {{ max-width:460px; margin:0 auto; padding:24px 16px 40px; }}
  h1 {{ font-size:20px; letter-spacing:2px; margin:0 0 4px; }}
  p  {{ color:var(--dim); margin:0 0 18px; }}
  .err {{ border:1px solid var(--red); color:var(--red); padding:10px 12px;
          border-radius:6px; margin-bottom:16px; }}
  .net {{ display:flex; align-items:center; gap:10px; padding:12px; margin-bottom:6px;
          background:var(--panel); border:1px solid var(--line); border-radius:6px; cursor:pointer; }}
  .net:has(input:checked) {{ border-color:var(--amber); }}
  .net input {{ accent-color:var(--amber); }}
  .ssid {{ flex:1; word-break:break-all; }}
  .meta {{ color:var(--dim); font-size:12px; white-space:nowrap; }}
  label.f {{ display:block; margin:18px 0 6px; color:var(--dim); font-size:12px;
             letter-spacing:1px; text-transform:uppercase; }}
  input[type=text], input[type=password] {{ width:100%; padding:12px; font:inherit;
          background:var(--panel); color:var(--amber); border:1px solid var(--line); border-radius:6px; }}
  .show {{ display:flex; gap:8px; align-items:center; margin-top:8px; color:var(--dim); font-size:13px; }}
  button {{ width:100%; margin-top:22px; padding:14px; font:inherit; font-weight:bold;
            letter-spacing:2px; background:var(--amber); color:#000; border:0; border-radius:6px; }}
  .none {{ color:var(--dim); padding:12px 0; }}
</style></head>
<body><main>
  <h1>&#9992; PLANE TRACKER</h1>
  <p>Pick your home WiFi so the tracker can get online.</p>
  {error}
  <form method="post" action="/connect">
    {networks}
    <label class="net"><input type="radio" name="ssid" value="__other__">
      <span class="ssid">Other / hidden network&hellip;</span></label>
    <label class="f" for="other">Network name (only for &ldquo;Other&rdquo;)</label>
    <input type="text" id="other" name="other" autocapitalize="off" autocomplete="off"
           oninput="if(this.value)document.querySelector('[value=__other__]').checked=true">
    <label class="f" for="pw">WiFi password</label>
    <input type="password" id="pw" name="password" autocapitalize="off" autocomplete="off">
    <label class="show"><input type="checkbox"
           onchange="pw.type=this.checked?'text':'password'"> show password</label>
    <button type="submit">CONNECT</button>
  </form>
</main></body></html>"""

CONNECTING = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connecting&hellip;</title>
<style>
  body {{ margin:0; background:#0b0b0b; color:#ffb300;
          font:15px/1.5 ui-monospace,Menlo,Consolas,monospace; }}
  main {{ max-width:460px; margin:0 auto; padding:24px 16px; }}
  p {{ color:#c9a040; }} b {{ color:#ffb300; }}
</style></head>
<body><main>
  <h1>Connecting to {ssid}&hellip;</h1>
  <p>Your phone will disconnect from <b>{ap}</b> in a moment &mdash; that's normal.</p>
  <p><b>If it worked:</b> {ap} disappears and the tracker starts up within a minute or two.
     Once your phone is back on your home WiFi, the tracker's settings page is at
     <b>http://{host}.local:8080</b></p>
  <p><b>If {ap} comes back</b> after a minute or so, the password was probably wrong &mdash;
     join it again and retry.</p>
</main></body></html>"""


def _bars(signal):
    return "▂▄▆█"[: max(1, min(4, (signal + 24) // 25))]


def render_page():
    rows = []
    for i, n in enumerate(STATE.networks):
        lock = "\U0001F512 " if n["security"] else ""
        rows.append(
            f'<label class="net"><input type="radio" name="ssid" '
            f'value="{html.escape(n["ssid"], quote=True)}"{" checked" if i == 0 else ""}>'
            f'<span class="ssid">{html.escape(n["ssid"])}</span>'
            f'<span class="meta">{lock}{_bars(n["signal"])}</span></label>')
    networks = "\n".join(rows) or '<div class="none">No networks found nearby &mdash; use &ldquo;Other&rdquo; below.</div>'
    error = f'<div class="err">{html.escape(STATE.last_error)}</div>' if STATE.last_error else ""
    return PAGE.format(networks=networks, error=error)


class Portal(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body="", headers=None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        STATE.last_request = time.time()
        host = (self.headers.get("Host") or "").split(":")[0]
        if self.path.split("?")[0] == "/" and host in (AP_IP, ""):
            self._send(200, render_page())
        else:
            # Any other URL (phone connectivity checks like /generate_204 or
            # /hotspot-detect.html) gets bounced here, which pops up the portal.
            self._send(302, "", {"Location": f"http://{AP_IP}/"})

    def do_POST(self):
        STATE.last_request = time.time()
        if self.path != "/connect":
            return self._send(302, "", {"Location": f"http://{AP_IP}/"})
        length = min(int(self.headers.get("Content-Length") or 0), 4096)
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        ssid     = (form.get("ssid") or [""])[0]
        password = (form.get("password") or [""])[0]
        hidden   = ssid == "__other__"
        if hidden:
            ssid = (form.get("other") or [""])[0].strip()

        security = next((n["security"] for n in STATE.networks if n["ssid"] == ssid), "")
        error = ""
        if not ssid:
            error = "Pick a network (or type one in under “Other”)."
        elif security and not password:
            error = f"“{ssid}” needs a password."
        elif password and not (8 <= len(password) <= 64):
            error = "WiFi passwords are 8–63 characters — check it and try again."
        elif STATE.lock.locked():
            error = "Still working on the last attempt — give it a minute."
        if error:
            STATE.last_error = error
            return self._send(303, "", {"Location": "/"})

        STATE.last_error = ""
        self._send(200, CONNECTING.format(ssid=html.escape(ssid), ap=html.escape(AP_SSID),
                                          host=html.escape(socket.gethostname())))
        threading.Thread(target=attempt_connect, args=(ssid, password, security, hidden),
                         daemon=True).start()


# ── main ────────────────────────────────────────────────────────────────────

def main():
    if os.geteuid() != 0:
        sys.exit("wifi_setup.py must run as root")
    if not shutil.which("nmcli"):
        sys.exit("NetworkManager (nmcli) not found — needs Raspberry Pi OS Bookworm or newer")
    if nmcli("-t", "-f", "RUNNING", "general").stdout.strip() != "running":
        # e.g. Bullseye still on dhcpcd: nmcli is installed but not in charge of
        # wlan0. Exit cleanly (no restart loop) rather than fight dhcpcd for it.
        log.info("NetworkManager isn't running — setup hotspot disabled")
        return

    nmcli("radio", "wifi", "on")
    if wait_for_wifi(BOOT_WAIT):
        log.info("already online — nothing to do")
        return

    log.info("no saved network came up — starting setup hotspot")
    # Run the cleanup below on `systemctl stop` too, so the flag never goes stale
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    write_qr()                               # before FLAG, so the matrix finds it
    with open(FLAG, "w", encoding="utf-8") as f:
        f.write(AP_SSID)                     # the LED matrix shows this name
    server = None
    try:
        STATE.networks = scan()
        if not start_ap():
            sys.exit(1)                      # systemd restarts us in 30s
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Portal)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        last_retry = time.time()
        while not STATE.done.wait(10):
            if (time.time() - last_retry >= RETRY_EVERY
                    and time.time() - STATE.last_request >= IDLE_REQUIRED
                    and saved_profiles()
                    and STATE.lock.acquire(blocking=False)):
                try:
                    log.info("retrying saved networks")
                    stop_ap()
                    if try_saved():
                        log.info("a saved network is back")
                        STATE.done.set()
                    else:
                        STATE.networks = scan() or STATE.networks
                        start_ap()
                finally:
                    STATE.lock.release()
                    last_retry = time.time()
    finally:
        if server:
            server.shutdown()
        nmcli("connection", "delete", AP_CON)
        for path in (FLAG, QR_FILE):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    main()
