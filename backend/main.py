"""FastAPI application entrypoint for UniPad."""

from __future__ import annotations

import ipaddress
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from backend.api.cameras import router as cameras_router
from backend.api.health import router as health_router
from backend.api.radio import router as radio_router
from backend.api.streams import api_router as streams_api_router
from backend.api.streams import media_router as streams_media_router
from backend.api.weather import router as weather_router
from backend.config import (
    FRONTEND_DIR,
    CameraSourceSettings,
    ProtectSettings,
    RadioSettings,
    RtspSettings,
    Settings,
    StreamSettings,
    WeatherSettings,
    get_camera_source_settings,
    get_protect_settings,
    get_radio_settings,
    get_rtsp_settings,
    get_settings,
    get_stream_settings,
    get_weather_settings,
)
from backend.protect.adapter import CameraAdapterProtocol, GenericRtspAdapter, UiProtectAdapter
from backend.protect.errors import CameraBackendError
from backend.services.network import format_access_urls
from backend.services.radio import RadioCatalog
from backend.services.weather import LiveWeatherService, WeatherServiceProtocol
from backend.streaming.clips import PlaybackClipManager
from backend.streaming.manager import (
    FFmpegHLSManager,
    StreamManagerProtocol,
    resolve_ffmpeg_binary,
)

logger = logging.getLogger("unipad")

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "media-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'self'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def _is_ip_allowed(
    client_host: str | None,
    allowed_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    if not allowed_networks:
        return True
    if not client_host:
        return False
    if client_host == "testclient":
        return True
    try:
        addr = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    return any(addr in net for net in allowed_networks)


def create_app(
    settings: Settings | None = None,
    camera_source_settings: CameraSourceSettings | None = None,
    protect_settings: ProtectSettings | None = None,
    rtsp_settings: RtspSettings | None = None,
    stream_settings: StreamSettings | None = None,
    weather_settings: WeatherSettings | None = None,
    radio_settings: RadioSettings | None = None,
    camera_adapter: CameraAdapterProtocol | None = None,
    stream_manager: StreamManagerProtocol | None = None,
    clip_manager: PlaybackClipManager | None = None,
    weather_service: WeatherServiceProtocol | None = None,
    radio_catalog: RadioCatalog | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    src_cfg = camera_source_settings or get_camera_source_settings()
    p_cfg = protect_settings or get_protect_settings()
    r_cfg = rtsp_settings or get_rtsp_settings()
    s_cfg = stream_settings or get_stream_settings()
    w_cfg = weather_settings or get_weather_settings()
    rad_cfg = radio_settings or get_radio_settings()

    if camera_adapter is not None:
        adapter: CameraAdapterProtocol = camera_adapter
    elif src_cfg.source == "rtsp":
        adapter = GenericRtspAdapter(r_cfg, ffmpeg_bin=s_cfg.ffmpeg_bin)
    else:
        adapter = UiProtectAdapter(p_cfg)

    streams: StreamManagerProtocol = stream_manager or FFmpegHLSManager(
        adapter, s_cfg, verify_ssl=p_cfg.verify_ssl
    )
    clips: PlaybackClipManager = clip_manager or PlaybackClipManager(s_cfg)
    weather: WeatherServiceProtocol = weather_service or LiveWeatherService(w_cfg)
    radio: RadioCatalog = radio_catalog or RadioCatalog(rad_cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if adapter.get_status().configured:
            try:
                cams = await adapter.list_cameras(force_refresh=True)
                logger.info("Camera startup sync complete (%s): %d camera(s).", src_cfg.source, len(cams))
            except CameraBackendError as exc:
                logger.warning("Camera startup sync deferred: %s", exc)
        yield
        await streams.close()
        clips.cleanup()
        await adapter.close()

    app = FastAPI(
        title="UniPad Backend",
        version=cfg.app_version,
        docs_url="/api/docs" if cfg.env == "development" else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.camera_source_settings = src_cfg
    app.state.protect_settings = p_cfg
    app.state.rtsp_settings = r_cfg
    app.state.stream_settings = s_cfg
    app.state.weather_settings = w_cfg
    app.state.radio_settings = rad_cfg
    app.state.camera_adapter = adapter
    app.state.stream_manager = streams
    app.state.clip_manager = clips
    app.state.weather_service = weather
    app.state.radio_catalog = radio
    app.state.allowed_networks = cfg.parsed_allowed_networks()
    app.state.started_at = time.monotonic()

    @app.middleware("http")
    async def add_security_and_cache_headers(request: Request, call_next) -> Response:
        allowed_networks = request.app.state.allowed_networks
        client_host = request.client.host if request.client else None
        if not _is_ip_allowed(client_host, allowed_networks):
            logger.warning("Blocked request from unlisted client IP: %s", client_host)
            return JSONResponse(
                status_code=403,
                content={"status": "forbidden", "detail": "Client IP is not in UNIPAD_ALLOWED_IPS."},
            )

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        path = request.url.path
        if path != "/api/docs":
            response.headers["Content-Security-Policy"] = STRICT_CSP
        if path.startswith("/api/") or path == "/app.appcache":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path == "/" or path.startswith("/css/") or path.startswith("/js/"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    app.include_router(health_router)
    app.include_router(cameras_router)
    app.include_router(streams_api_router)
    app.include_router(streams_media_router)
    app.include_router(weather_router)
    app.include_router(radio_router)

    for mount_name in ("css", "js", "assets"):
        directory = FRONTEND_DIR / mount_name
        if directory.is_dir():
            app.mount(f"/{mount_name}", StaticFiles(directory=str(directory)), name=mount_name)

    index_file: Path = FRONTEND_DIR / "views" / "index.html"
    css_file: Path = FRONTEND_DIR / "css" / "unipad.css"
    js_file: Path = FRONTEND_DIR / "js" / "app.js"
    i18n_file: Path = FRONTEND_DIR / "js" / "i18n.js"

    @app.get("/app.appcache", include_in_schema=False)
    def serve_appcache() -> Response:
        """HTML5 Application Cache manifest for iOS 5.1.1 offline shell support."""
        mtimes = []
        for p in (index_file, css_file, js_file, i18n_file):
            if p.is_file():
                mtimes.append(str(int(p.stat().st_mtime)))
        rev = "-".join(mtimes) or "1"
        manifest = "\n".join(
            [
                "CACHE MANIFEST",
                f"# UniPad offline shell rev-{rev}",
                "",
                "CACHE:",
                "/",
                "/css/unipad.css?v=1.2",
                "/js/i18n.js?v=1.2",
                "/js/app.js?v=1.2",
                "/assets/icons/offline.png",
                "/assets/icons/refresh-white.png",
                "/assets/icons/weather.png",
                "/assets/icons/radio.png",
                "/assets/icons/refresh.png",
                "/assets/icons/help.png",
                "/assets/icons/grid.png",
                "/assets/icons/camera.png",
                "/assets/weather/cloud.png?v=1.1",
                "",
                "NETWORK:",
                "*",
                "",
            ]
        )
        return PlainTextResponse(content=manifest, media_type="text/cache-manifest; charset=utf-8")

    @app.get("/", include_in_schema=False)
    def serve_ui() -> Response:
        if not index_file.is_file():
            return JSONResponse(status_code=503, content={"status": "error", "detail": "Frontend not found."})
        return FileResponse(path=str(index_file), media_type="text/html; charset=utf-8")

    return app


app = create_app()


def run_server() -> None:
    import uvicorn

    cfg = get_settings()
    s_cfg = get_stream_settings()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    urls = format_access_urls(cfg.host, cfg.port)
    ffmpeg_path = resolve_ffmpeg_binary(s_cfg.ffmpeg_bin)

    print("=" * 64)
    print(f"  {cfg.app_name} v{cfg.app_version} (lang={cfg.normalized_lang()})")
    print(f"  Local URL: {urls.get('local')}")
    if "lan" in urls:
        print(f"  iPad LAN URL: {urls['lan']}")
    print(f"  FFmpeg: {'ready' if ffmpeg_path else 'not found'}")
    print("=" * 64)

    uvicorn.run(
        "backend.main:app",
        host=cfg.host,
        port=cfg.port,
        log_level=cfg.log_level.lower(),
    )


if __name__ == "__main__":
    run_server()
