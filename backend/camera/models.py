"""Sanitized camera, event, and backend connection models.

Explicitly omits sensitive fields (MAC addresses, RTSP/RTSPS URLs, tokens,
and credentials) so they can never leak to API responses or the iPad frontend.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

CameraStatus = Literal["online", "offline", "connecting", "unknown"]
CameraConnectionState = Literal[
    "not_configured",
    "connected",
    "auth_error",
    "unreachable",
    "error",
]


class CameraSummary(BaseModel):
    """Sanitized representation of a configured or discovered camera."""

    id: str
    name: str
    status: CameraStatus
    is_online: bool
    model: str = "IP Camera"
    has_snapshot: bool = True
    supports_history: bool = False


class CameraBackendStatus(BaseModel):
    """Sanitized health summary of the active camera backend."""

    source: str = "protect"
    configured: bool
    connected: bool
    status: CameraConnectionState
    auth_mode: str = "none"
    camera_count: int = 0
    supports_history: bool = False
    message: str = ""
    last_sync_utc: str | None = None


class CameraEventSummary(BaseModel):
    """Sanitized historical motion / smart-detection event for playback UI."""

    id: str
    camera_id: str
    event_type: str = "motion"
    smart_types: list[str] = []
    start_ms: int
    end_ms: int
    duration_seconds: int
    time_label: str
    has_thumbnail: bool = False
    thumbnail_id: str | None = None
