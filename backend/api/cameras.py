"""Camera discovery, snapshot proxy, event history, and MP4 playback endpoints."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from backend.protect.adapter import CameraAdapterProtocol
from backend.protect.errors import (
    CameraAuthError,
    CameraConnectionError,
    CameraNotConfiguredError,
    CameraNotFoundError,
    SnapshotUnavailableError,
)
from backend.streaming.clips import ClipTranscodeError, PlaybackClipManager

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

_SAFE_CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_THUMB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _get_adapter(request: Request) -> CameraAdapterProtocol:
    return request.app.state.camera_adapter


def _get_clip_manager(request: Request) -> PlaybackClipManager:
    return request.app.state.clip_manager


async def _build_cameras_payload(
    adapter: CameraAdapterProtocol, *, force_refresh: bool
) -> dict[str, object]:
    try:
        cameras = await adapter.list_cameras(force_refresh=force_refresh)
        st = adapter.get_status()
        return {
            "status": "ok",
            "source": st.source,
            "configured": st.configured,
            "connected": st.connected,
            "camera_status": st.status,
            "supports_history": st.supports_history,
            "message": st.message,
            "last_sync_utc": st.last_sync_utc,
            "count": len(cameras),
            "cameras": [c.model_dump() for c in cameras],
        }
    except CameraNotConfiguredError as exc:
        st = adapter.get_status()
        return {
            "status": "not_configured",
            "source": st.source,
            "configured": False,
            "connected": False,
            "camera_status": "not_configured",
            "supports_history": False,
            "message": str(exc),
            "last_sync_utc": None,
            "count": 0,
            "cameras": [],
        }
    except CameraAuthError as exc:
        st = adapter.get_status()
        return {
            "status": "auth_error",
            "source": st.source,
            "configured": True,
            "connected": False,
            "camera_status": "auth_error",
            "supports_history": False,
            "message": str(exc),
            "last_sync_utc": st.last_sync_utc,
            "count": 0,
            "cameras": [],
        }
    except CameraConnectionError as exc:
        st = adapter.get_status()
        return {
            "status": "unreachable",
            "source": st.source,
            "configured": True,
            "connected": False,
            "camera_status": "unreachable",
            "supports_history": False,
            "message": str(exc),
            "last_sync_utc": st.last_sync_utc,
            "count": 0,
            "cameras": [],
        }


@router.get("")
async def list_cameras(
    request: Request,
    refresh: bool = Query(default=False),
) -> dict[str, object]:
    return await _build_cameras_payload(_get_adapter(request), force_refresh=refresh)


@router.post("/refresh")
async def refresh_cameras(request: Request) -> dict[str, object]:
    return await _build_cameras_payload(_get_adapter(request), force_refresh=True)


@router.get("/events/thumbnail/{thumbnail_id}")
async def get_event_thumbnail(request: Request, thumbnail_id: str) -> Response:
    if not _SAFE_THUMB_ID_RE.match(thumbnail_id):
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid thumbnail ID."})
    try:
        jpeg_bytes = await _get_adapter(request).get_event_thumbnail(thumbnail_id)
    except CameraNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"status": "not_configured", "detail": str(exc)})
    except CameraAuthError as exc:
        return JSONResponse(status_code=502, content={"status": "auth_error", "detail": str(exc)})
    except SnapshotUnavailableError as exc:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": str(exc)})

    return Response(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=120"},
    )


@router.get("/clips/{clip_id}.mp4")
async def serve_playback_clip(request: Request, clip_id: str) -> Response:
    clip_path = _get_clip_manager(request).resolve_clip_path(clip_id)
    if clip_path is None:
        return JSONResponse(
            status_code=404,
            content={"status": "not_found", "detail": "Playback clip not found or expired."},
        )
    return FileResponse(path=str(clip_path), media_type="video/mp4")


@router.get("/{camera_id}/events")
async def list_camera_events(
    request: Request,
    camera_id: str,
    hours: int = Query(default=24, ge=1, le=72),
    limit: int = Query(default=20, ge=1, le=50),
) -> Response:
    if not _SAFE_CAMERA_ID_RE.match(camera_id):
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid camera ID."})
    try:
        events = await _get_adapter(request).list_events(camera_id, hours=hours, limit=limit)
    except CameraNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"status": "not_configured", "detail": str(exc)})
    except CameraAuthError as exc:
        return JSONResponse(status_code=502, content={"status": "auth_error", "detail": str(exc)})
    except CameraConnectionError as exc:
        return JSONResponse(status_code=503, content={"status": "unreachable", "detail": str(exc)})
    except CameraNotFoundError as exc:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": str(exc)})

    return JSONResponse(
        content={
            "status": "ok",
            "camera_id": camera_id,
            "count": len(events),
            "events": [ev.model_dump() for ev in events],
        }
    )


@router.post("/{camera_id}/playback/prepare")
async def prepare_camera_playback(
    request: Request,
    camera_id: str,
    start_ms: int | None = Query(default=None),
    end_ms: int | None = Query(default=None),
    minutes_ago: int | None = Query(default=None, ge=1, le=4320),
    duration: int = Query(default=60, ge=10, le=180),
) -> Response:
    if not _SAFE_CAMERA_ID_RE.match(camera_id):
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid camera ID."})

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if minutes_ago is not None:
        clip_start_ms = now_ms - minutes_ago * 60 * 1000
        clip_end_ms = min(now_ms, clip_start_ms + duration * 1000)
    elif start_ms is not None:
        clip_start_ms = start_ms
        clip_end_ms = end_ms if (end_ms is not None and end_ms > start_ms) else start_ms + duration * 1000
    else:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Provide start_ms or minutes_ago."})

    clip_end_ms = min(clip_end_ms, now_ms)
    if clip_end_ms - clip_start_ms > 180000:
        clip_end_ms = clip_start_ms + 180000
    if clip_end_ms - clip_start_ms < 5000:
        clip_start_ms = max(0, clip_end_ms - 15000)

    try:
        raw_mp4 = await _get_adapter(request).get_recording_clip(camera_id, clip_start_ms, clip_end_ms)
        clip_id = await _get_clip_manager(request).prepare_clip(raw_mp4)
    except CameraNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"status": "not_configured", "detail": str(exc)})
    except CameraAuthError as exc:
        return JSONResponse(status_code=502, content={"status": "auth_error", "detail": str(exc)})
    except CameraNotFoundError as exc:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": str(exc)})
    except (SnapshotUnavailableError, ClipTranscodeError) as exc:
        return JSONResponse(status_code=404, content={"status": "clip_unavailable", "detail": str(exc)})

    local_start = datetime.fromtimestamp(clip_start_ms / 1000.0, tz=timezone.utc).astimezone()
    local_end = datetime.fromtimestamp(clip_end_ms / 1000.0, tz=timezone.utc).astimezone()
    label = (
        f"{local_start.strftime('%H:%M:%S')} - {local_end.strftime('%H:%M:%S')}"
        if local_start.date() == datetime.now().astimezone().date()
        else f"{local_start.strftime('%m-%d %H:%M')} - {local_end.strftime('%H:%M')}"
    )
    return JSONResponse(
        content={
            "status": "ok",
            "camera_id": camera_id,
            "clip_id": clip_id,
            "clip_url": f"/api/cameras/clips/{clip_id}.mp4",
            "start_ms": clip_start_ms,
            "end_ms": clip_end_ms,
            "duration_seconds": max(1, int(round((clip_end_ms - clip_start_ms) / 1000.0))),
            "time_label": label,
        }
    )


@router.get("/{camera_id}/snapshot")
async def get_camera_snapshot(request: Request, camera_id: str) -> Response:
    if not _SAFE_CAMERA_ID_RE.match(camera_id):
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid camera ID."})
    try:
        jpeg_bytes = await _get_adapter(request).get_snapshot(camera_id)
    except CameraNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"status": "not_configured", "detail": str(exc)})
    except CameraAuthError as exc:
        return JSONResponse(status_code=502, content={"status": "auth_error", "detail": str(exc)})
    except CameraConnectionError as exc:
        return JSONResponse(status_code=503, content={"status": "unreachable", "detail": str(exc)})
    except CameraNotFoundError as exc:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": str(exc)})
    except SnapshotUnavailableError as exc:
        return JSONResponse(status_code=503, content={"status": "snapshot_unavailable", "detail": str(exc)})

    return Response(
        content=jpeg_bytes,
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )
