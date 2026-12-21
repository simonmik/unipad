"""Backend API, streaming, weather, radio, and security test suite for UniPad."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.camera.models import CameraBackendStatus, CameraEventSummary, CameraSummary
from backend.config import (
    ProtectSettings,
    RadioSettings,
    RtspSettings,
    Settings,
    StreamSettings,
    WeatherSettings,
)
from backend.main import _is_ip_allowed, create_app
from backend.protect.adapter import GenericRtspAdapter, UiProtectAdapter
from backend.protect.errors import (
    CameraNotFoundError,
    SnapshotUnavailableError,
    StreamNotEnabledError,
)
from backend.services.radio import RadioCatalog
from backend.services.weather import (
    DailyForecastItem,
    HourlyForecastItem,
    LocationWeather,
    WeatherBundle,
    _parse_open_meteo_entry,
    validate_public_radar_url,
    wmo_code_to_condition,
)
from backend.streaming.manager import (
    FFmpegHLSManager,
    StreamProfileInfo,
    StreamStatusInfo,
    build_ffmpeg_hls_args,
    sanitize_log_line,
)

FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
FAKE_GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"


class FakeCameraAdapter:
    def __init__(self) -> None:
        self.cameras = [
            CameraSummary(id="cam01", name="Front Door", status="online", is_online=True, model="G4 Bullet", supports_history=True),
            CameraSummary(id="cam02", name="Garden", status="online", is_online=True, model="G5 Turret", supports_history=True),
        ]

    def get_status(self) -> CameraBackendStatus:
        return CameraBackendStatus(
            source="protect",
            configured=True,
            connected=True,
            status="connected",
            auth_mode="credentials",
            camera_count=len(self.cameras),
            supports_history=True,
        )

    async def list_cameras(self, force_refresh: bool = False) -> list[CameraSummary]:
        return list(self.cameras)

    async def get_snapshot(self, camera_id: str) -> bytes:
        if camera_id not in ("cam01", "cam02"):
            raise CameraNotFoundError("Camera not found.")
        return FAKE_JPEG

    async def get_stream_url(self, camera_id: str) -> str:
        if camera_id == "cam02":
            raise StreamNotEnabledError("RTSPS disabled.")
        if camera_id != "cam01":
            raise CameraNotFoundError("Camera not found.")
        return "rtsps://192.0.2.1:7441/secret_token"

    async def list_events(self, camera_id: str, *, hours: int = 24, limit: int = 20) -> list[CameraEventSummary]:
        return [
            CameraEventSummary(
                id="ev01",
                camera_id=camera_id,
                event_type="smart",
                smart_types=["person"],
                start_ms=1700000000000,
                end_ms=1700000015000,
                duration_seconds=15,
                time_label="12:00:00",
                has_thumbnail=True,
                thumbnail_id="e-ev01",
            )
        ]

    async def get_event_thumbnail(self, thumbnail_id: str) -> bytes:
        if thumbnail_id != "e-ev01":
            raise SnapshotUnavailableError("Not found.")
        return FAKE_JPEG

    async def get_recording_clip(self, camera_id: str, start_ms: int, end_ms: int) -> bytes:
        return b"FAKE_MP4"

    async def close(self) -> None:
        pass


class FakeStreamManager:
    def __init__(self, tmp_dir: Path, adapter: FakeCameraAdapter) -> None:
        self._dir = tmp_dir
        self._adapter = adapter
        self._session_id: str | None = None
        self._state = "stopped"

    def get_status(self) -> StreamStatusInfo:
        return StreamStatusInfo(
            state=self._state,  # type: ignore[arg-type]
            active_camera_id="cam01" if self._state == "live" else None,
            session_id=self._session_id,
            playlist_url=f"/streams/{self._session_id}/index.m3u8" if self._session_id else None,
            ready=self._state == "live",
            profile=StreamProfileInfo(width=640, height=360, fps=12, bitrate_kbps=700, hls_time=2, audio_enabled=False),
        )

    async def start_stream(self, camera_id: str, camera_name: str | None = None) -> StreamStatusInfo:
        _ = await self._adapter.get_stream_url(camera_id)
        self._session_id = "s_a1b2c3d4"
        self._state = "live"
        sd = self._dir / self._session_id
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "index.m3u8").write_text("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:2.0,\nseg_00000.ts\n", encoding="utf-8")
        (sd / "seg_00000.ts").write_bytes(b"\x47" * 188)
        return self.get_status()

    async def stop_stream(self) -> StreamStatusInfo:
        self._state = "stopped"
        self._session_id = None
        return self.get_status()

    def resolve_segment_path(self, session_id: str, filename: str) -> Path | None:
        if session_id != self._session_id:
            return None
        p = self._dir / session_id / filename
        return p if p.is_file() else None

    async def close(self) -> None:
        await self.stop_stream()


class FakeClipManager:
    def __init__(self, tmp_dir: Path) -> None:
        self._dir = tmp_dir
        self._clip_id = "clip_0123456789ab"

    async def prepare_clip(self, raw_mp4_bytes: bytes) -> str:
        (self._dir / f"{self._clip_id}.mp4").write_bytes(b"0123456789abcdef")
        return self._clip_id

    def resolve_clip_path(self, clip_id: str) -> Path | None:
        p = self._dir / f"{clip_id}.mp4"
        return p if clip_id == self._clip_id and p.is_file() else None

    def cleanup(self) -> None:
        pass


class FakeWeatherService:
    async def get_weather(self, *, lang: str = "en", force_refresh: bool = False) -> WeatherBundle:
        return WeatherBundle(
            status="ok",
            updated_local="12:00",
            radar_enabled=True,
            radar_label="Live Radar",
            locations=[
                LocationWeather(
                    id="loc_0",
                    name="London",
                    short_name="London",
                    elevation="25 m",
                    temp_c=12.0,
                    feels_like_c=10.5,
                    humidity_pct=70,
                    wind_kmh=12.0,
                    precip_mm=0.0,
                    condition="Partly Cloudy",
                    icon="partly",
                    hourly=[HourlyForecastItem(time_label="12:00", temp_c=12.0, precip_prob=10, condition="Partly Cloudy", icon="partly")],
                    daily=[DailyForecastItem(day_label="Today", temp_min_c=8.0, temp_max_c=14.0, precip_mm=0.0, condition="Partly Cloudy", icon="partly")],
                )
            ],
        )

    async def get_radar_image(self, *, force_refresh: bool = False) -> tuple[bytes, str]:
        return FAKE_GIF, "image/gif"

    async def search_weather(self, query: str, *, lang: str = "en") -> LocationWeather | None:
        if query.strip().lower() == "zurich":
            return LocationWeather(
                id="custom",
                name="Zurich",
                short_name="Zurich",
                elevation="408 m",
                temp_c=9.0,
                feels_like_c=8.0,
                humidity_pct=65,
                wind_kmh=7.0,
                precip_mm=0.0,
                condition="Clear",
                icon="sun",
                hourly=[],
                daily=[],
            )
        return None


def _build_test_client(tmp_path: Path, allowed_ips: str = "") -> TestClient:
    adapter = FakeCameraAdapter()
    app = create_app(
        settings=Settings(_env_file=None, host="127.0.0.1", port=8080, env="test", lang="en", allowed_ips=allowed_ips),
        protect_settings=ProtectSettings(_env_file=None, host=""),
        weather_settings=WeatherSettings(_env_file=None, enabled=True, radar_url="https://example.org/radar.gif"),
        radio_settings=RadioSettings(_env_file=None, enabled=True),
        camera_adapter=adapter,
        stream_manager=FakeStreamManager(tmp_path, adapter),
        clip_manager=FakeClipManager(tmp_path),
        weather_service=FakeWeatherService(),
    )
    return TestClient(app)


def test_core_health_ui_csp_and_ip_allowlist(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)
    home = client.get("/")
    assert home.status_code == 200
    assert "UniPad" in home.text
    assert "default-src 'self'" in home.headers.get("content-security-policy", "")
    assert "unsafe-inline" not in home.headers.get("content-security-policy", "")

    h = client.get("/api/health").json()
    assert h["status"] == "ok"
    assert h["service"] == "UniPad"
    assert h["lang"] == "en"
    assert h["camera_count"] == 2
    assert h["supports_history"] is True

    # IP allowlist enforcement
    nets = Settings(_env_file=None, allowed_ips="192.0.2.50").parsed_allowed_networks()
    assert _is_ip_allowed("127.0.0.1", nets) is True
    assert _is_ip_allowed("192.0.2.50", nets) is True
    assert _is_ip_allowed("192.0.2.99", nets) is False

    restricted_app = create_app(
        settings=Settings(_env_file=None, allowed_ips="192.0.2.50"),
        protect_settings=ProtectSettings(_env_file=None, host=""),
        weather_service=FakeWeatherService(),
    )
    blocked = TestClient(restricted_app, client=("192.0.2.99", 50000))
    assert blocked.get("/api/health").status_code == 403


def test_cameras_streams_events_and_mp4_range_playback(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    cams = client.get("/api/cameras")
    assert cams.status_code == 200
    assert cams.json()["count"] == 2
    assert "rtsps://" not in cams.text

    snap = client.get("/api/cameras/cam01/snapshot")
    assert snap.status_code == 200
    assert snap.content == FAKE_JPEG

    started = client.post("/api/streams/cam01/start")
    assert started.status_code == 200
    assert "secret_token" not in started.text
    assert client.get("/streams/s_a1b2c3d4/index.m3u8").status_code == 200
    assert client.get("/streams/s_a1b2c3d4/seg_00000.ts").status_code == 200
    assert client.post("/api/streams/cam02/start").status_code == 422

    # Stop stream -> retired playlist returns clean #EXT-X-ENDLIST
    assert client.post("/api/streams/stop").status_code == 200
    retired = client.get("/streams/s_a1b2c3d4/index.m3u8")
    assert retired.status_code == 200
    assert "#EXT-X-ENDLIST" in retired.text

    # Events + thumbnail + MP4 byte-range (206)
    evs = client.get("/api/cameras/cam01/events")
    assert evs.status_code == 200 and evs.json()["count"] == 1
    assert client.get("/api/cameras/events/thumbnail/e-ev01").content == FAKE_JPEG
    prep = client.post("/api/cameras/cam01/playback/prepare?minutes_ago=10&duration=30")
    assert prep.status_code == 200
    clip_url = prep.json()["clip_url"]
    rng = client.get(clip_url, headers={"Range": "bytes=0-3"})
    assert rng.status_code == 206 and rng.content == b"0123"


def test_weather_radar_radio_and_rtsp_adapter(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    w = client.get("/api/weather")
    assert w.status_code == 200
    assert w.json()["locations"][0]["name"] == "London"

    assert client.get("/api/weather/search?q=Zurich").status_code == 200
    assert client.get("/api/weather/search?q=UnknownPlaceXYZ").status_code == 404
    assert client.get("/api/weather/radar").content == FAKE_GIF

    # Radio catalog loads from example JSON and never leaks external URLs
    sts = client.get("/api/radio/stations")
    assert sts.status_code == 200
    assert sts.json()["count"] >= 6
    assert "http://" not in sts.text and "https://" not in sts.text
    assert client.get("/api/radio/stream/not-allowed").status_code == 404

    # Generic RTSP adapter loads sanitized cameras without leaking rtsp_url
    cam_file = tmp_path / "cameras.json"
    cam_file.write_text(
        json.dumps([{"id": "front", "name": "Front", "rtsp_url": "rtsp://user:pass@192.0.2.20:554/ch2"}]),
        encoding="utf-8",
    )
    rtsp_adapter = GenericRtspAdapter(RtspSettings(_env_file=None, cameras_file=cam_file))
    st = rtsp_adapter.get_status()
    assert st.source == "rtsp" and st.configured is True and st.camera_count == 1
    assert st.supports_history is False

    # FFmpeg args & log redaction & retired session retention
    cfg = StreamSettings(_env_file=None, output_dir=tmp_path)
    args = build_ffmpeg_hls_args("rtsps://192.0.2.1:7441/tok", tmp_path, cfg, verify_ssl=False)
    assert "-tls_verify" in args and args[args.index("-profile:v") + 1] == "baseline"
    assert "tok" not in sanitize_log_line("err rtsps://192.0.2.1:7441/tok failed")

    mgr = FFmpegHLSManager(FakeCameraAdapter(), cfg)
    s1 = tmp_path / "s_11111111"
    s1.mkdir(parents=True, exist_ok=True)
    (s1 / "index.m3u8").write_text("#EXTM3U\n#EXTINF:2.0,\nseg_00000.ts\n", encoding="utf-8")
    mgr._session_id = "s_11111111"
    mgr._session_dir = s1
    mgr._retire_current_session_locked()
    mgr._session_id = None
    mgr._session_dir = None
    m3u8 = mgr.resolve_segment_path("s_11111111", "index.m3u8")
    assert m3u8 is not None and "#EXT-X-ENDLIST" in m3u8.read_text(encoding="utf-8")

    # Weather WMO & per-day hourly parser
    assert wmo_code_to_condition(0, lang="en") == ("Clear", "sun")
    assert wmo_code_to_condition(0, lang="sl") == ("Jasno", "sun")
    loc_cfg = WeatherSettings(_env_file=None).parsed_locations()[0]
    times = [f"2026-01-01T{h:02d}:00" for h in range(24)] + [f"2026-01-02T{h:02d}:00" for h in range(24)]
    parsed = _parse_open_meteo_entry(
        loc_cfg,
        {
            "current": {"time": "2026-01-01T12:00", "temperature_2m": 10.0, "apparent_temperature": 9.0, "relative_humidity_2m": 60, "wind_speed_10m": 5.0, "precipitation": 0.0, "weather_code": 0},
            "hourly": {"time": times, "temperature_2m": [10.0] * 48, "precipitation_probability": [5] * 48, "weather_code": [0] * 48},
            "daily": {"time": ["2026-01-01", "2026-01-02"], "temperature_2m_min": [5.0, 6.0], "temperature_2m_max": [12.0, 13.0], "precipitation_sum": [0.0, 0.5], "weather_code": [0, 61]},
        },
        lang="en",
    )
    assert len(parsed.daily[1].hourly) == 6
    assert UiProtectAdapter._pick_private_rtsp_alias({"channels": [{"id": 0, "isRtspEnabled": True, "rtspAlias": "hi"}, {"id": 2, "isRtspEnabled": True, "rtspAlias": "lo"}]}) == "lo"
    assert RadioCatalog(RadioSettings(_env_file=None)).list_summaries()

    # SSRF guard on WEATHER_RADAR_URL blocks loopback, link-local, and private IPs
    import pytest
    for bad_url in (
        "http://127.0.0.1:8080/api/health",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/radar.gif",
        "file:///etc/passwd",
    ):
        with pytest.raises(ValueError):
            validate_public_radar_url(bad_url)
