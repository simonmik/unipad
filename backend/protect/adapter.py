"""Camera backend adapters: UniFi Protect (`uiprotect`) and Generic RTSP (`ffmpeg`).

All credentials, NVR sessions, and RTSP/RTSPS stream URLs stay strictly inside
this module and are never exposed to FastAPI responses, logs, or frontend code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from uiprotect import ProtectApiClient
from uiprotect.exceptions import (
    BadRequest,
    ClientError,
    NotAuthorized,
    NvrError,
    UnifiProtectError,
)

from backend.camera.models import (
    CameraBackendStatus,
    CameraEventSummary,
    CameraStatus,
    CameraSummary,
    CameraConnectionState,
)
from backend.config import ProtectSettings, RtspSettings
from backend.protect.errors import (
    CameraAuthError,
    CameraConnectionError,
    CameraNotConfiguredError,
    CameraNotFoundError,
    SnapshotUnavailableError,
    StreamNotEnabledError,
)

logger = logging.getLogger("unipad.cameras")

_SAFE_CAM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class CameraAdapterProtocol(Protocol):
    """Minimal async interface consumed by FastAPI routes and streaming workers."""

    def get_status(self) -> CameraBackendStatus: ...

    async def list_cameras(self, force_refresh: bool = False) -> list[CameraSummary]: ...

    async def get_snapshot(self, camera_id: str) -> bytes: ...

    async def get_stream_url(self, camera_id: str) -> str: ...

    async def list_events(
        self, camera_id: str, *, hours: int = 24, limit: int = 20
    ) -> list[CameraEventSummary]: ...

    async def get_event_thumbnail(self, thumbnail_id: str) -> bytes: ...

    async def get_recording_clip(
        self, camera_id: str, start_ms: int, end_ms: int
    ) -> bytes: ...

    async def close(self) -> None: ...


def _normalize_camera_state(
    raw_state: Any, is_connected: bool | None = None
) -> tuple[CameraStatus, bool]:
    state_str = ""
    if raw_state is not None:
        raw_val = getattr(raw_state, "value", raw_state)
        state_str = str(raw_val).upper()

    if is_connected is True or state_str == "CONNECTED":
        return "online", True
    if state_str in ("CONNECTING", "UPDATING"):
        return "connecting", False
    if is_connected is False or state_str in ("DISCONNECTED", "OFFLINE"):
        return "offline", False
    return "unknown", False


def _sanitize_protect_camera(cam: Any) -> CameraSummary:
    """Extract only safe, non-sensitive display metadata from a uiprotect camera."""
    cam_id = str(getattr(cam, "id", "")).strip()
    display_name = (
        getattr(cam, "display_name", None)
        or getattr(cam, "name", None)
        or f"Camera {cam_id[:6]}"
    )
    model = (
        getattr(cam, "market_name", None)
        or getattr(cam, "type", None)
        or getattr(cam, "model", None)
        or getattr(cam, "device_type", None)
        or "UniFi Camera"
    )
    raw_state = getattr(cam, "state", None)
    is_connected = getattr(cam, "is_connected", None)
    status, is_online = _normalize_camera_state(raw_state, is_connected)

    return CameraSummary(
        id=cam_id,
        name=str(display_name).strip(),
        status=status,
        is_online=is_online,
        model=str(model).strip(),
        has_snapshot=is_online,
        supports_history=True,
    )


class UiProtectAdapter:
    """Adapter connecting to a local UniFi Protect NVR / Console via `uiprotect`."""

    def __init__(self, settings: ProtectSettings) -> None:
        self._settings = settings
        self._client: ProtectApiClient | None = None
        self._lock = asyncio.Lock()
        self._cameras: dict[str, CameraSummary] = {}
        self._snapshot_cache: dict[str, tuple[float, bytes]] = {}
        self._thumbnail_cache: dict[str, tuple[float, bytes]] = {}
        self._status: CameraConnectionState = (
            "not_configured" if not settings.is_configured else "unreachable"
        )
        self._message: str = (
            "UniFi Protect is not configured. Set PROTECT_* variables in .env."
            if not settings.is_configured
            else "Not synced with UniFi Protect yet."
        )
        self._last_sync_utc: str | None = None

    def get_status(self) -> CameraBackendStatus:
        return CameraBackendStatus(
            source="protect",
            configured=self._settings.is_configured,
            connected=self._status == "connected",
            status=self._status,
            auth_mode=self._settings.auth_mode,
            camera_count=len(self._cameras),
            supports_history=self._settings.auth_mode == "credentials",
            message=self._message,
            last_sync_utc=self._last_sync_utc,
        )

    def _build_client(self) -> ProtectApiClient:
        cfg = self._settings
        if not cfg.is_configured:
            raise CameraNotConfiguredError("UniFi Protect is not configured in .env.")

        if cfg.auth_mode == "api_key" and cfg.api_key is not None:
            return ProtectApiClient(
                host=cfg.host.strip(),
                port=cfg.port,
                api_key=cfg.api_key.get_secret_value().strip(),
                verify_ssl=cfg.verify_ssl,
                store_sessions=False,
            )

        assert cfg.password is not None
        return ProtectApiClient(
            host=cfg.host.strip(),
            port=cfg.port,
            username=cfg.username.strip(),
            password=cfg.password.get_secret_value(),
            verify_ssl=cfg.verify_ssl,
            store_sessions=False,
        )

    async def _reset_client(self) -> None:
        if self._client is not None:
            client = self._client
            self._client = None
            for closer in ("close_session", "close_public_api_session"):
                fn = getattr(client, closer, None)
                if fn is not None:
                    try:
                        await fn()
                    except Exception:
                        pass

    async def _ensure_client(self) -> ProtectApiClient:
        if not self._settings.is_configured:
            self._status = "not_configured"
            raise CameraNotConfiguredError("UniFi Protect is not configured in .env.")
        if self._client is None:
            self._client = self._build_client()
        return self._client

    async def _sync_cameras_locked(self) -> list[CameraSummary]:
        client = await self._ensure_client()
        timeout = self._settings.timeout_seconds

        try:
            if client.is_public_only:
                raw_cameras = await asyncio.wait_for(
                    client.get_cameras_public(), timeout=timeout
                )
            else:
                bootstrap = await asyncio.wait_for(client.update(), timeout=timeout)
                raw_cameras = list(bootstrap.cameras.values())
        except NotAuthorized as exc:
            self._status = "auth_error"
            self._message = "Authentication failed on UniFi Protect. Verify credentials or API key."
            logger.warning("UniFi Protect authentication failed (credentials redacted).")
            await self._reset_client()
            raise CameraAuthError(self._message) from exc
        except (ClientError, NvrError, BadRequest, UnifiProtectError, OSError, asyncio.TimeoutError) as exc:
            self._status = "unreachable"
            self._message = "Could not reach UniFi Protect on the local network."
            logger.warning("UniFi Protect connection error: %s", type(exc).__name__)
            await self._reset_client()
            raise CameraConnectionError(self._message) from exc

        sanitized = [_sanitize_protect_camera(cam) for cam in raw_cameras if getattr(cam, "id", None)]
        for item in sanitized:
            item.supports_history = not client.is_public_only
        sanitized.sort(key=lambda c: (c.name.lower(), c.id))
        self._cameras = {cam.id: cam for cam in sanitized}
        self._status = "connected"
        self._last_sync_utc = datetime.now(timezone.utc).isoformat()
        self._message = f"Connected to UniFi Protect ({len(sanitized)} camera(s))."
        return sanitized

    async def list_cameras(self, force_refresh: bool = False) -> list[CameraSummary]:
        if not self._settings.is_configured:
            self._status = "not_configured"
            raise CameraNotConfiguredError(self._message)

        async with self._lock:
            if force_refresh or not self._cameras or self._status != "connected":
                return await self._sync_cameras_locked()
            return list(self._cameras.values())

    async def get_snapshot(self, camera_id: str) -> bytes:
        if not self._settings.is_configured:
            self._status = "not_configured"
            raise CameraNotConfiguredError(self._message)

        now = time.monotonic()
        cached = self._snapshot_cache.get(camera_id)
        if cached is not None and (now - cached[0]) < self._settings.snapshot_cache_ttl:
            return cached[1]

        async with self._lock:
            if not self._cameras or self._status != "connected":
                await self._sync_cameras_locked()
            if camera_id not in self._cameras:
                raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
            client = await self._ensure_client()
            timeout = self._settings.timeout_seconds

        try:
            if client.is_public_only:
                image_bytes = await asyncio.wait_for(
                    client.get_public_api_camera_snapshot(camera_id, high_quality=False),
                    timeout=timeout,
                )
            else:
                image_bytes = await asyncio.wait_for(
                    client.get_camera_snapshot(
                        camera_id,
                        width=self._settings.snapshot_width,
                        height=self._settings.snapshot_height,
                    ),
                    timeout=timeout,
                )
        except NotAuthorized as exc:
            async with self._lock:
                self._status = "auth_error"
                self._message = "Authentication expired or rejected by UniFi Protect."
                await self._reset_client()
            raise CameraAuthError(self._message) from exc
        except (ClientError, NvrError, BadRequest, UnifiProtectError, OSError, asyncio.TimeoutError) as exc:
            async with self._lock:
                self._status = "unreachable"
                self._message = "Connection to UniFi Protect lost while fetching snapshot."
                await self._reset_client()
            raise CameraConnectionError(self._message) from exc

        if not image_bytes:
            raise SnapshotUnavailableError("Camera did not return a snapshot image.")

        self._snapshot_cache[camera_id] = (time.monotonic(), image_bytes)
        return image_bytes

    @staticmethod
    def _pick_private_rtsp_alias(raw_camera: dict[str, Any]) -> str | None:
        """Prefer lowest-bandwidth enabled RTSP channel (Low -> Medium -> High)."""
        channels = raw_camera.get("channels")
        if not isinstance(channels, list):
            return None

        by_id: dict[int, str] = {}
        fallback: list[str] = []
        for ch in channels:
            if not isinstance(ch, dict):
                continue
            alias = ch.get("rtspAlias")
            enabled = ch.get("isRtspEnabled")
            if isinstance(alias, str) and alias.strip() and enabled is not False:
                ch_id = ch.get("id")
                if isinstance(ch_id, int):
                    by_id[ch_id] = alias.strip()
                else:
                    fallback.append(alias.strip())

        for preferred_id in (2, 1, 0):
            if preferred_id in by_id:
                return by_id[preferred_id]
        return fallback[0] if fallback else None

    async def get_stream_url(self, camera_id: str) -> str:
        """Resolve a private backend-only RTSPS URL for FFmpeg transcoding."""
        if not self._settings.is_configured:
            self._status = "not_configured"
            raise CameraNotConfiguredError(self._message)

        async with self._lock:
            if not self._cameras or self._status != "connected":
                await self._sync_cameras_locked()
            if camera_id not in self._cameras:
                raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
            client = await self._ensure_client()
            timeout = self._settings.timeout_seconds

            try:
                if client.is_public_only:
                    streams = await asyncio.wait_for(
                        client.get_camera_rtsps_streams(camera_id), timeout=timeout
                    )
                    if streams is not None:
                        for quality in ("low", "medium", "high"):
                            url = streams.get_stream_url(quality, srtp=False)
                            if isinstance(url, str) and url.strip():
                                return url.strip()
                        for quality in streams.get_active_stream_qualities():
                            url = streams.get_stream_url(quality, srtp=False)
                            if isinstance(url, str) and url.strip():
                                return url.strip()
                    raise StreamNotEnabledError(
                        "No active RTSPS stream found. Enable Secure RTSPS (Low or Medium) in UniFi Protect."
                    )

                raw_cam = await asyncio.wait_for(
                    client.api_request(f"cameras/{camera_id}"), timeout=timeout
                )
                if isinstance(raw_cam, dict):
                    alias = self._pick_private_rtsp_alias(raw_cam)
                    if alias:
                        host = self._settings.host.strip()
                        port = self._settings.rtsps_port
                        return f"rtsps://{host}:{port}/{alias}"

                raise StreamNotEnabledError(
                    "RTSPS is not enabled on this camera. Enable Secure RTSPS (Low or Medium) in UniFi Protect."
                )
            except StreamNotEnabledError:
                raise
            except NotAuthorized as exc:
                self._status = "auth_error"
                await self._reset_client()
                raise CameraAuthError("Authentication expired on UniFi Protect.") from exc
            except (ClientError, NvrError, BadRequest, UnifiProtectError, OSError, asyncio.TimeoutError) as exc:
                self._status = "unreachable"
                await self._reset_client()
                raise CameraConnectionError("Could not query camera stream from UniFi Protect.") from exc

    async def list_events(
        self, camera_id: str, *, hours: int = 24, limit: int = 20
    ) -> list[CameraEventSummary]:
        if not self._settings.is_configured:
            self._status = "not_configured"
            raise CameraNotConfiguredError(self._message)

        async with self._lock:
            if not self._cameras or self._status != "connected":
                await self._sync_cameras_locked()
            if camera_id not in self._cameras:
                raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
            client = await self._ensure_client()
            timeout = self._settings.timeout_seconds

        if client.is_public_only:
            return []

        clamped_hours = max(1, min(hours, 72))
        clamped_limit = max(1, min(limit, 50))
        now_dt = datetime.now(timezone.utc)
        start_ms = int((now_dt.timestamp() - clamped_hours * 3600) * 1000)
        end_ms = int(now_dt.timestamp() * 1000)

        try:
            raw_events = await asyncio.wait_for(
                client.api_request(
                    "events",
                    params={
                        "start": start_ms,
                        "end": end_ms,
                        "cameras": camera_id,
                        "types": ["motion", "smartDetectZone"],
                        "orderDirection": "DESC",
                        "limit": clamped_limit * 2,
                    },
                ),
                timeout=timeout,
            )
        except NotAuthorized as exc:
            async with self._lock:
                self._status = "auth_error"
                await self._reset_client()
            raise CameraAuthError("Authentication expired on UniFi Protect.") from exc
        except (ClientError, NvrError, BadRequest, UnifiProtectError, OSError, asyncio.TimeoutError) as exc:
            raise CameraConnectionError("Could not load recent camera events.") from exc

        if not isinstance(raw_events, list):
            return []

        local_today = datetime.now().astimezone().date()
        results: list[CameraEventSummary] = []
        for item in raw_events:
            if not isinstance(item, dict):
                continue
            if str(item.get("camera") or "").strip() != camera_id:
                continue
            ev_id = str(item.get("id") or "").strip()
            ev_start = item.get("start")
            if not ev_id or not isinstance(ev_start, (int, float)):
                continue
            ev_start_ms = int(ev_start)
            ev_end_raw = item.get("end")
            ev_end_ms = (
                int(ev_end_raw)
                if isinstance(ev_end_raw, (int, float)) and ev_end_raw > ev_start_ms
                else ev_start_ms + 15000
            )
            dur_s = max(1, int(round((ev_end_ms - ev_start_ms) / 1000.0)))
            local_dt = datetime.fromtimestamp(ev_start_ms / 1000.0, tz=timezone.utc).astimezone()
            time_label = (
                local_dt.strftime("%H:%M:%S")
                if local_dt.date() == local_today
                else local_dt.strftime("%m-%d %H:%M")
            )
            raw_smart = item.get("smartDetectTypes")
            smart_types = (
                [str(s).strip() for s in raw_smart if isinstance(s, str) and s.strip()]
                if isinstance(raw_smart, list)
                else []
            )
            raw_type = str(item.get("type") or "motion")
            ev_type = "smart" if raw_type == "smartDetectZone" or smart_types else "motion"
            raw_thumb = item.get("thumbnail")
            thumb_id = str(raw_thumb).strip() if isinstance(raw_thumb, str) and raw_thumb.strip() else None

            results.append(
                CameraEventSummary(
                    id=ev_id,
                    camera_id=camera_id,
                    event_type=ev_type,
                    smart_types=smart_types,
                    start_ms=ev_start_ms,
                    end_ms=ev_end_ms,
                    duration_seconds=dur_s,
                    time_label=time_label,
                    has_thumbnail=thumb_id is not None,
                    thumbnail_id=thumb_id,
                )
            )

        results.sort(key=lambda e: e.start_ms, reverse=True)
        return results[:clamped_limit]

    async def get_event_thumbnail(self, thumbnail_id: str) -> bytes:
        if not self._settings.is_configured:
            raise CameraNotConfiguredError(self._message)
        now = time.monotonic()
        cached = self._thumbnail_cache.get(thumbnail_id)
        if cached is not None and (now - cached[0]) < 120.0:
            return cached[1]

        async with self._lock:
            client = await self._ensure_client()
            timeout = self._settings.timeout_seconds

        if client.is_public_only:
            raise SnapshotUnavailableError("Event thumbnails require local Protect login.")

        try:
            image_bytes = await asyncio.wait_for(
                client.get_event_thumbnail(thumbnail_id, width=320, height=180),
                timeout=timeout,
            )
        except NotAuthorized as exc:
            async with self._lock:
                self._status = "auth_error"
                await self._reset_client()
            raise CameraAuthError("Authentication expired on UniFi Protect.") from exc
        except (ClientError, NvrError, BadRequest, UnifiProtectError, OSError, asyncio.TimeoutError) as exc:
            raise SnapshotUnavailableError("Event thumbnail unavailable.") from exc

        if not image_bytes:
            raise SnapshotUnavailableError("Event thumbnail unavailable.")
        if len(self._thumbnail_cache) > 60:
            self._thumbnail_cache.clear()
        self._thumbnail_cache[thumbnail_id] = (time.monotonic(), image_bytes)
        return image_bytes

    async def get_recording_clip(self, camera_id: str, start_ms: int, end_ms: int) -> bytes:
        if not self._settings.is_configured:
            raise CameraNotConfiguredError(self._message)
        if end_ms <= start_ms:
            raise SnapshotUnavailableError("Invalid recording time range.")

        duration_ms = min(max(end_ms - start_ms, 5000), 180000)
        start_dt = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc)
        end_dt = datetime.fromtimestamp((start_ms + duration_ms) / 1000.0, tz=timezone.utc)

        async with self._lock:
            if not self._cameras or self._status != "connected":
                await self._sync_cameras_locked()
            if camera_id not in self._cameras:
                raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
            client = await self._ensure_client()

        if client.is_public_only:
            raise SnapshotUnavailableError("Historical clip playback requires local Protect login.")

        for channel_idx in (2, 1, 0):
            try:
                clip_bytes = await asyncio.wait_for(
                    client.get_camera_video(
                        camera_id,
                        start=start_dt,
                        end=end_dt,
                        channel_index=channel_idx,
                        validate_channel_id=False,
                    ),
                    timeout=20.0,
                )
                if clip_bytes:
                    return clip_bytes
            except NotAuthorized as exc:
                async with self._lock:
                    self._status = "auth_error"
                    await self._reset_client()
                raise CameraAuthError("Authentication expired on UniFi Protect.") from exc
            except Exception:
                continue

        raise SnapshotUnavailableError("No recording available for that time range.")

    async def close(self) -> None:
        async with self._lock:
            await self._reset_client()
            self._snapshot_cache.clear()
            self._thumbnail_cache.clear()


class GenericRtspAdapter:
    """Adapter for standard RTSP/RTSPS IP cameras (Reolink, Frigate, Hikvision, Tapo, etc.)."""

    def __init__(self, settings: RtspSettings, *, ffmpeg_bin: str = "ffmpeg") -> None:
        self._settings = settings
        self._ffmpeg_bin = ffmpeg_bin
        self._cameras: dict[str, CameraSummary] = {}
        self._stream_urls: dict[str, str] = {}
        self._snapshot_cache: dict[str, tuple[float, bytes]] = {}
        self._loaded = False
        self._last_sync_utc: str | None = None
        self._load_config()

    def _load_config(self) -> None:
        path: Path = self._settings.cameras_file
        self._cameras.clear()
        self._stream_urls.clear()
        self._loaded = False
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not parse RTSP cameras file %s: %s", path.name, type(exc).__name__)
            return
        if not isinstance(raw, list):
            return
        for item in raw:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or "").strip()
            name = str(item.get("name") or cid).strip()
            url = str(item.get("rtsp_url") or "").strip()
            model = str(item.get("model") or "RTSP Camera").strip()
            if not cid or not _SAFE_CAM_ID_RE.match(cid):
                continue
            if not (url.startswith("rtsp://") or url.startswith("rtsps://")):
                continue
            self._cameras[cid] = CameraSummary(
                id=cid,
                name=name,
                status="online",
                is_online=True,
                model=model,
                has_snapshot=True,
                supports_history=False,
            )
            self._stream_urls[cid] = url
        self._loaded = len(self._cameras) > 0
        self._last_sync_utc = datetime.now(timezone.utc).isoformat()

    def get_status(self) -> CameraBackendStatus:
        return CameraBackendStatus(
            source="rtsp",
            configured=self._loaded,
            connected=self._loaded,
            status="connected" if self._loaded else "not_configured",
            auth_mode="rtsp_file" if self._loaded else "none",
            camera_count=len(self._cameras),
            supports_history=False,
            message=(
                f"Loaded {len(self._cameras)} RTSP camera(s)."
                if self._loaded
                else "No RTSP cameras configured. Copy config/cameras.example.json to config/cameras.json."
            ),
            last_sync_utc=self._last_sync_utc,
        )

    async def list_cameras(self, force_refresh: bool = False) -> list[CameraSummary]:
        if force_refresh or not self._loaded:
            self._load_config()
        if not self._loaded:
            raise CameraNotConfiguredError(
                "No RTSP cameras configured. Copy config/cameras.example.json to config/cameras.json."
            )
        return list(self._cameras.values())

    async def get_snapshot(self, camera_id: str) -> bytes:
        if not self._loaded:
            raise CameraNotConfiguredError("RTSP cameras are not configured.")
        if camera_id not in self._stream_urls:
            raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
        now = time.monotonic()
        cached = self._snapshot_cache.get(camera_id)
        if cached is not None and (now - cached[0]) < self._settings.snapshot_cache_ttl:
            return cached[1]

        from backend.streaming.manager import resolve_ffmpeg_binary

        ffmpeg = resolve_ffmpeg_binary(self._ffmpeg_bin)
        if not ffmpeg:
            raise SnapshotUnavailableError("FFmpeg is required for RTSP snapshots.")

        url = self._stream_urls[camera_id]
        args = [
            "-hide_banner",
            "-loglevel",
            "error",
            "-rtsp_transport",
            "tcp",
        ]
        if url.lower().startswith("rtsps://"):
            args.extend(["-tls_verify", "0"])
        args.extend(
            [
                "-i",
                url,
                "-frames:v",
                "1",
                "-vf",
                f"scale={self._settings.snapshot_width}:{self._settings.snapshot_height}:force_original_aspect_ratio=decrease",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "-q:v",
                "5",
                "pipe:1",
            ]
        )
        proc = await asyncio.create_subprocess_exec(
            ffmpeg,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self._settings.timeout_seconds
            )
        except asyncio.TimeoutError as exc:
            proc.kill()
            raise SnapshotUnavailableError("Timed out grabbing RTSP snapshot.") from exc

        if proc.returncode != 0 or not stdout:
            raise SnapshotUnavailableError("Could not capture RTSP snapshot.")
        self._snapshot_cache[camera_id] = (time.monotonic(), stdout)
        return stdout

    async def get_stream_url(self, camera_id: str) -> str:
        if not self._loaded:
            raise CameraNotConfiguredError("RTSP cameras are not configured.")
        if camera_id not in self._stream_urls:
            raise CameraNotFoundError(f"Camera '{camera_id}' was not found.")
        return self._stream_urls[camera_id]

    async def list_events(
        self, camera_id: str, *, hours: int = 24, limit: int = 20
    ) -> list[CameraEventSummary]:
        return []

    async def get_event_thumbnail(self, thumbnail_id: str) -> bytes:
        raise SnapshotUnavailableError("History events are only supported with UniFi Protect.")

    async def get_recording_clip(self, camera_id: str, start_ms: int, end_ms: int) -> bytes:
        raise SnapshotUnavailableError("Historical playback is only supported with UniFi Protect.")

    async def close(self) -> None:
        self._snapshot_cache.clear()
