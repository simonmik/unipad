"""Weather forecast, place search, and optional precipitation radar API routes."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from backend.services.weather import WeatherServiceProtocol

logger = logging.getLogger("unipad.weather")
router = APIRouter(prefix="/api/weather", tags=["weather"])


def _get_weather_service(request: Request) -> WeatherServiceProtocol:
    return request.app.state.weather_service


@router.get("")
async def get_weather_forecast(
    request: Request,
    lang: str | None = Query(default=None),
    refresh: bool = Query(default=False),
) -> Response:
    if not request.app.state.weather_settings.enabled:
        return JSONResponse(status_code=404, content={"status": "disabled", "detail": "Weather is disabled."})
    use_lang = (lang or request.app.state.settings.normalized_lang()).strip().lower()
    try:
        bundle = await _get_weather_service(request).get_weather(lang=use_lang, force_refresh=refresh)
        return JSONResponse(content=bundle.model_dump())
    except Exception as exc:
        logger.warning("Weather fetch failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable", "detail": "Weather data unavailable."})


@router.get("/search")
async def search_weather_location(
    request: Request,
    q: str = Query(min_length=2, max_length=60),
    lang: str | None = Query(default=None),
) -> Response:
    if not request.app.state.weather_settings.enabled:
        return JSONResponse(status_code=404, content={"status": "disabled", "detail": "Weather is disabled."})
    use_lang = (lang or request.app.state.settings.normalized_lang()).strip().lower()
    try:
        loc = await _get_weather_service(request).search_weather(q, lang=use_lang)
    except Exception as exc:
        logger.warning("Weather search failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable", "detail": "Weather search unavailable."})
    if loc is None:
        return JSONResponse(status_code=404, content={"status": "not_found", "detail": "Location not found."})
    return JSONResponse(content={"status": "ok", "location": loc.model_dump()})


@router.get("/radar")
async def get_radar_image(
    request: Request,
    refresh: bool = Query(default=False),
) -> Response:
    if not request.app.state.weather_settings.enabled or not request.app.state.weather_settings.radar_url.strip():
        return JSONResponse(status_code=404, content={"status": "not_configured", "detail": "Radar URL not configured."})
    try:
        img_bytes, content_type = await _get_weather_service(request).get_radar_image(force_refresh=refresh)
    except Exception as exc:
        logger.warning("Radar proxy failed: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "unavailable", "detail": "Radar image unavailable."})

    return Response(
        content=img_bytes,
        media_type=content_type,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )
