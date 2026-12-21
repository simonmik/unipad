"""Allowlisted Internet Radio catalog and LAN HTTP audio proxy endpoints."""

from __future__ import annotations

import logging
from typing import AsyncIterator

import aiohttp
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from backend.services.radio import RadioCatalog

logger = logging.getLogger("unipad.radio")
router = APIRouter(prefix="/api/radio", tags=["radio"])


def _get_catalog(request: Request) -> RadioCatalog:
    return request.app.state.radio_catalog


@router.get("/stations")
async def get_radio_stations(request: Request) -> dict[str, object]:
    stations = _get_catalog(request).list_summaries()
    return {
        "status": "ok",
        "count": len(stations),
        "stations": [s.model_dump() for s in stations],
    }


@router.get("/stream/{station_id}")
async def proxy_radio_stream(request: Request, station_id: str) -> Response:
    spec = _get_catalog(request).get_spec(station_id)
    if spec is None:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": "Radio station not found."})

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=8, sock_read=15)
    headers = {"User-Agent": "UniPad/1.0", "Icy-MetaData": "0"}
    session = aiohttp.ClientSession(timeout=timeout, headers=headers)
    try:
        upstream = await session.get(spec.stream_url)
        if upstream.status >= 400:
            upstream.close()
            await session.close()
            return JSONResponse(
                status_code=502,
                content={"status": "upstream_error", "detail": f"Station returned HTTP {upstream.status}."},
            )
    except Exception as exc:
        await session.close()
        logger.warning("Radio station %s connect failed: %s", station_id, type(exc).__name__)
        return JSONResponse(
            status_code=502,
            content={"status": "upstream_error", "detail": "Radio station unreachable."},
        )

    raw_ct = (upstream.headers.get("Content-Type") or spec.default_mime).split(";", 1)[0].strip().lower()
    if raw_ct not in ("audio/mpeg", "audio/aac", "audio/aacp", "audio/mp4"):
        raw_ct = spec.default_mime

    async def audio_chunks() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.content.iter_chunked(8192):
                if await request.is_disconnected():
                    break
                if chunk:
                    yield chunk
        except Exception:
            pass
        finally:
            upstream.close()
            await session.close()

    return StreamingResponse(
        audio_chunks(),
        media_type=raw_ct,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )
