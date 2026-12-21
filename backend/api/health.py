"""Health and dynamic runtime metadata endpoints (strictly secret-free)."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import APIRouter, Request

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def get_health(request: Request) -> dict[str, object]:
    """Return dynamic backend health, feature flags, and sanitized status."""
    settings = request.app.state.settings
    started_at: float = request.app.state.started_at
    uptime_seconds = max(0, int(time.monotonic() - started_at))
    cam_status = request.app.state.camera_adapter.get_status()
    stream_status = request.app.state.stream_manager.get_status()
    weather_cfg = request.app.state.weather_settings
    radio_cfg = request.app.state.radio_settings
    allowed_nets = request.app.state.allowed_networks

    host_header = request.headers.get("host") or f"{settings.host}:{settings.port}"
    server_url = f"{request.url.scheme}://{host_header}"

    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "lang": settings.normalized_lang(),
        "uptime_seconds": uptime_seconds,
        "server_time_utc": datetime.now(timezone.utc).isoformat(),
        "server_time_local": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "server_url": server_url,
        "camera_source": cam_status.source,
        "camera_status": cam_status.status,
        "camera_configured": cam_status.configured,
        "camera_count": cam_status.camera_count,
        "supports_history": cam_status.supports_history,
        "stream_state": stream_status.state,
        "ffmpeg_available": stream_status.ffmpeg_available,
        "weather_enabled": weather_cfg.enabled,
        "radar_enabled": bool(weather_cfg.radar_url.strip()),
        "radio_enabled": radio_cfg.enabled,
        "allowlist_enabled": len(allowed_nets) > 0,
    }
