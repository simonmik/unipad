"""LAN IP discovery helper for startup banners."""

from __future__ import annotations

import socket


def detect_lan_ip() -> str | None:
    """Return the host's primary LAN IPv4 address without sending external packets."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("192.0.2.1", 80))
            ip = sock.getsockname()[0]
            return ip if ip and not ip.startswith("127.") else None
        finally:
            sock.close()
    except OSError:
        return None


def format_access_urls(host: str, port: int) -> dict[str, str]:
    urls: dict[str, str] = {"local": f"http://127.0.0.1:{port}"}
    if host in ("0.0.0.0", "::"):
        lan = detect_lan_ip()
        if lan:
            urls["lan"] = f"http://{lan}:{port}"
    elif host not in ("127.0.0.1", "localhost"):
        urls["lan"] = f"http://{host}:{port}"
    return urls
