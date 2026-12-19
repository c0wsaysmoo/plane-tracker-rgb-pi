import requests
import socket
import os
from requests.adapters import HTTPAdapter

# Pi B (server)
SERVER_DOMAIN = "c0wsaysmoo.ddnsgeek.com"
SERVER_URL = f"https://{SERVER_DOMAIN}"

# Used only if every lookup below fails. Update if you ever notice it's stale.
_FALLBACK_IP = "168.91.232.31"


def _resolve_server_ip() -> str:
    """
    Look up the server's current public IP so the clocks follow Dynu
    automatically, while still connecting by IP (bypasses SNI interception
    on some networks).
    1) DNS-over-HTTPS via Google (works even if local DNS is filtered)
    2) normal system DNS
    3) last-known IP
    """
    try:
        r = requests.get("https://dns.google/resolve",
                         params={"name": SERVER_DOMAIN, "type": "A"},
                         timeout=5)
        for ans in r.json().get("Answer", []):
            if ans.get("type") == 1:  # A record
                return ans["data"]
    except Exception:
        pass
    try:
        return socket.gethostbyname(SERVER_DOMAIN)
    except Exception:
        return _FALLBACK_IP


def _api_url() -> str:
    return f"https://{_resolve_server_ip()}"


class _CheckServerName(HTTPAdapter):
    """
    We connect by IP, but still check that the server's certificate is
    really for SERVER_DOMAIN, so nobody in between can pose as the server.
    """
    def init_poolmanager(self, *args, **kwargs):
        kwargs["assert_hostname"] = SERVER_DOMAIN
        super().init_poolmanager(*args, **kwargs)


def _session(api_url: str) -> requests.Session:
    s = requests.Session()
    s.mount(api_url, _CheckServerName())
    s.headers["Host"] = SERVER_DOMAIN
    return s


def get_upload_token(api_url: str = "") -> str:
    """Request a new upload token from the server."""
    api_url = api_url or _api_url()
    try:
        with _session(api_url) as s:
            resp = s.get(f"{api_url}/get-token", timeout=5)
        resp.raise_for_status()
        token_line = resp.text.strip()
        # Expecting format: "Your upload token: <token>"
        token = token_line.split(":")[-1].strip()
        return token
    except Exception as e:
        print(f"⚠️ Failed to get upload token ({api_url}): {e}")
        return ""


def upload_map_to_server(local_path: str) -> str:
    """
    Upload a map file to Pi B using a dynamically obtained token.
    Returns the public URL (or empty string on failure).
    """
    if not os.path.isfile(local_path):
        print(f"⚠️ File not found: {local_path}")
        return ""

    api_url = _api_url()
    token = get_upload_token(api_url)
    if not token:
        return ""

    upload_url = f"{api_url}/upload/{token}"
    try:
        with open(local_path, "rb") as f, _session(api_url) as s:
            files = {"file": f}
            resp = s.post(upload_url, files=files, timeout=10)
            resp.raise_for_status()
            # The server responds with "Uploaded as <filename>"
            uploaded_name = resp.text.strip().split("Uploaded as")[-1].strip()
            return f"{SERVER_URL}/maps/{uploaded_name}"
    except Exception as e:
        print(f"⚠️ Failed to upload map: {e}")
        return ""
