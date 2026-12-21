# Security & Legacy iPad Network Quarantine Guide

Legacy iPads (such as iPad 1 on iOS 5.1.1) have unpatched WebKit and OS vulnerabilities and should **never** browse the public internet or have unrestricted access to your local network.

## Built-in Protections in UniPad

1. **Zero secrets on the client:** Camera credentials, API keys, and RTSP/RTSPS URLs stay strictly on the server and are never exposed in API responses, HTML/JS assets, or logs.
2. **Allowlisted Radio Proxy:** Radio streams are proxied strictly by allowlisted station IDs from `config/radio_stations.json` (no arbitrary URLs / no SSRF).
3. **Strict Content Security Policy:** `default-src 'self'` with zero inline `<script>` tags or `style=` attributes.
4. **IP Allowlist Middleware:** Set `UNIPAD_ALLOWED_IPS=<your-ipad-fixed-ip>` in `.env` so only your iPad (plus `127.0.0.1` for local health checks) can access the server. All other LAN hosts receive `403 Forbidden`.

## Recommended Router / Firewall Rules (e.g., UniFi / pfSense / OPNsense)

Because UniPad proxies cameras, weather, radar, and radio through the server, the iPad needs **zero internet access** and **zero access to your NVR or other LAN devices**:

1. Assign a **Fixed IP** to the iPad in DHCP (e.g., `192.0.2.50`).
2. Add a firewall rule **ALLOWING** TCP from `192.0.2.50` to `<unipad-server-ip>` port `8080` (and UDP 53/67 if DHCP/DNS is needed).
3. Add firewall rules **BLOCKING** all other **LAN** and **Internet (WAN)** traffic originating from `192.0.2.50`.
4. Use a dedicated local **View-Only** account for UniFi Protect (never an Admin/Owner account).
