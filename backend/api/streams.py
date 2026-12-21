"""Single-stream HLS control API and MPEG-TS media serving routes."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from backend.protect.errors import (
    CameraAuthError,
    CameraConnectionError,
    CameraNotConfiguredError,
    CameraNotFoundError,
    StreamNotEnabledError,
)
from backend.streaming.manager import StreamManagerProtocol

api_router = APIRouter(prefix="/api/streams", tags=["streams"])
media_router = APIRouter(prefix="/streams", tags=["hls-media"])

_SAFE_CAMERA_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_SESSION_ID_RE = re.compile(r"^s_[a-f0-9]{8}$")
_SAFE_HLS_FILE_RE = re.compile(r"^(index\.m3u8|seg_[0-9]{5}\.ts)$")

_ENDED_PLAYLIST_BODY = (
    "#EXTM3U\n"
    "#EXT-X-VERSION:3\n"
    "#EXT-X-TARGETDURATION:2\n"
    "#EXT-X-MEDIA-SEQUENCE:0\n"
    "#EXT-X-ENDLIST\n"
)


def _get_manager(request: Request) -> StreamManagerProtocol:
    return request.app.state.stream_manager


@api_router.get("/status")
def get_stream_status(request: Request) -> dict[str, object]:
    return _get_manager(request).get_status().model_dump()


@api_router.post("/{camera_id}/start")
async def start_camera_stream(request: Request, camera_id: str) -> Response:
    if not _SAFE_CAMERA_ID_RE.match(camera_id):
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid camera ID."})

    adapter = request.app.state.camera_adapter
    cam_name = camera_id
    try:
        cams = await adapter.list_cameras(force_refresh=False)
        for cam in cams:
            if cam.id == camera_id:
                cam_name = cam.name
                break
    except Exception:
        pass

    try:
        status_info = await _get_manager(request).start_stream(camera_id, camera_name=cam_name)
        return JSONResponse(status_code=200, content=status_info.model_dump())
    except CameraNotConfiguredError as exc:
        return JSONResponse(status_code=503, content={"status": "not_configured", "detail": str(exc)})
    except CameraAuthError as exc:
        return JSONResponse(status_code=502, content={"status": "auth_error", "detail": str(exc)})
    except CameraConnectionError as exc:
        return JSONResponse(status_code=503, content={"status": "unreachable", "detail": str(exc)})
    except CameraNotFoundError as exc:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": str(exc)})
    except StreamNotEnabledError as exc:
        return JSONResponse(status_code=422, content={"status": "stream_not_enabled", "detail": str(exc)})


@api_router.post("/stop")
async def stop_camera_stream(request: Request) -> dict[str, object]:
    return (await _get_manager(request).stop_stream()).model_dump()


@media_router.get("/{session_id}/{filename}")
def serve_hls_file(request: Request, session_id: str, filename: str) -> Response:
    if not _SAFE_SESSION_ID_RE.match(session_id) or not _SAFE_HLS_FILE_RE.match(filename):
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": "Invalid HLS path."})

    path = _get_manager(request).resolve_segment_path(session_id, filename)
    if path is None:
        if filename == "index.m3u8":
            return Response(
                content=_ENDED_PLAYLIST_BODY,
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
            )
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": "HLS segment expired."})

    if filename.endswith(".m3u8"):
        try:
            body = path.read_bytes()
        except OSError:
            body = _ENDED_PLAYLIST_BODY.encode("utf-8")
        return Response(
            content=body,
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    return FileResponse(
        path=str(path),
        media_type="video/mp2t",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )
