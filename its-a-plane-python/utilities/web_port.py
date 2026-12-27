"""Choose the web UI port: WEB_PORT in the environment, default 8080."""
import logging
import os
import socket

logger = logging.getLogger(__name__)

DEFAULT_PORT = 8080


def get_web_port():
    """Return the port to serve on, falling back to 8080 if WEB_PORT is
    invalid or not permitted. The port is test-bound first because Werkzeug
    handles a failed bind itself and exits, so it can't be caught around
    app.run()."""
    raw = os.environ.get("WEB_PORT", "").strip()
    if not raw:
        return DEFAULT_PORT
    try:
        port = int(raw)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        logger.error("Invalid WEB_PORT %r; using %s.", raw, DEFAULT_PORT)
        return DEFAULT_PORT
    try:
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", port))
    except PermissionError:
        logger.error(
            "No permission to bind port %s (ports below 1024 need root or "
            "CAP_NET_BIND_SERVICE); falling back to %s.", port, DEFAULT_PORT)
        return DEFAULT_PORT
    except OSError:
        pass  # e.g. port in use: let Flask report it
    return port
