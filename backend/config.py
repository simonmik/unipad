"""Environment-driven configuration for UniPad.

All secrets (Protect passwords, API keys, RTSP credentials) remain strictly in
backend configuration and are never serialized into API responses, frontend
assets, or logs.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
CONFIG_DIR = PROJECT_ROOT / "config"
HLS_OUTPUT_DIR = PROJECT_ROOT / "hls_output"


class Settings(BaseSettings):
    """Core runtime settings loaded from environment variables or root `.env`."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="UNIPAD_",
        extra="ignore",
    )

    host: str = "0.0.0.0"
    port: int = 8080
    env: str = "production"
    log_level: str = "INFO"
    app_name: str = "UniPad"
    app_version: str = "1.0.0"
    lang: str = "en"
    allowed_ips: str = ""

    def normalized_lang(self) -> str:
        code = self.lang.strip().lower()
        return code if code in ("en", "sl") else "en"

    def parsed_allowed_networks(
        self,
    ) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """Parse comma-separated `UNIPAD_ALLOWED_IPS` into IP/CIDR networks.

        When empty, all LAN clients are permitted. When non-empty, loopback
        (`127.0.0.1/32`, `::1/128`) is always included for local health checks.
        """
        raw = self.allowed_ips.strip()
        if not raw:
            return []
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [
            ipaddress.ip_network("127.0.0.1/32"),
            ipaddress.ip_network("::1/128"),
        ]
        for token in raw.split(","):
            entry = token.strip()
            if not entry:
                continue
            networks.append(ipaddress.ip_network(entry, strict=False))
        return networks


class CameraSourceSettings(BaseSettings):
    """Selects camera backend: `protect` (UniFi Protect) or `rtsp` (generic RTSP)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="CAMERA_",
        extra="ignore",
    )

    source: Literal["protect", "rtsp"] = "protect"


class ProtectSettings(BaseSettings):
    """UniFi Protect settings loaded from `PROTECT_*` environment variables."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="PROTECT_",
        extra="ignore",
    )

    host: str = ""
    port: int = 443
    rtsps_port: int = 7441
    username: str = ""
    password: SecretStr | None = None
    api_key: SecretStr | None = None
    verify_ssl: bool = False
    snapshot_width: int = 640
    snapshot_height: int = 360
    snapshot_cache_ttl: float = 0.35
    timeout_seconds: float = 10.0

    @property
    def auth_mode(self) -> str:
        if self.api_key and self.api_key.get_secret_value().strip():
            return "api_key"
        if (
            self.username.strip()
            and self.password
            and self.password.get_secret_value().strip()
        ):
            return "credentials"
        return "none"

    @property
    def is_configured(self) -> bool:
        return bool(self.host.strip()) and self.auth_mode != "none"


class RtspSettings(BaseSettings):
    """Generic RTSP camera source settings (`RTSP_*`)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="RTSP_",
        extra="ignore",
    )

    cameras_file: Path = CONFIG_DIR / "cameras.json"
    snapshot_width: int = 640
    snapshot_height: int = 360
    snapshot_cache_ttl: float = 1.0
    timeout_seconds: float = 8.0


class StreamSettings(BaseSettings):
    """Conservative iOS 5.1.1 / Apple A4 H.264 Baseline HLS transcoding settings."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="STREAM_",
        extra="ignore",
    )

    ffmpeg_bin: str = "ffmpeg"
    width: int = 640
    height: int = 360
    fps: int = 12
    bitrate_kbps: int = 700
    hls_time: int = 2
    hls_list_size: int = 4
    audio_enabled: bool = False
    max_restarts: int = 5
    stale_timeout_seconds: int = 20
    output_dir: Path = HLS_OUTPUT_DIR


class WeatherSettings(BaseSettings):
    """Weather forecast and optional precipitation radar settings (`WEATHER_*`)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="WEATHER_",
        extra="ignore",
    )

    enabled: bool = True
    locations: str = "London|London|25 m|51.5072|-0.1276;Zurich|Zurich|408 m|47.3769|8.5417"
    country_code: str = ""
    radar_url: str = ""
    radar_label: str = "Live Precipitation Radar"
    weather_ttl_seconds: float = 600.0
    radar_ttl_seconds: float = 180.0

    def parsed_locations(self) -> list[dict[str, object]]:
        """Parse `Name|Short|Elevation|Lat|Lon;...` into normalized location dicts."""
        result: list[dict[str, object]] = []
        for idx, entry in enumerate(self.locations.split(";")):
            raw = entry.strip()
            if not raw:
                continue
            parts = [p.strip() for p in raw.split("|")]
            if len(parts) < 5:
                continue
            try:
                lat = float(parts[3])
                lon = float(parts[4])
            except ValueError:
                continue
            result.append(
                {
                    "id": f"loc_{idx}",
                    "name": parts[0],
                    "short_name": parts[1] or parts[0],
                    "elevation": parts[2] or "",
                    "lat": lat,
                    "lon": lon,
                }
            )
        if not result:
            result.append(
                {
                    "id": "loc_0",
                    "name": "London",
                    "short_name": "London",
                    "elevation": "25 m",
                    "lat": 51.5072,
                    "lon": -0.1276,
                }
            )
        return result


class RadioSettings(BaseSettings):
    """Allowlisted internet radio proxy settings (`RADIO_*`)."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="RADIO_",
        extra="ignore",
    )

    enabled: bool = True
    stations_file: Path = CONFIG_DIR / "radio_stations.json"
    example_stations_file: Path = CONFIG_DIR / "radio_stations.example.json"


def get_settings() -> Settings:
    return Settings()


def get_camera_source_settings() -> CameraSourceSettings:
    return CameraSourceSettings()


def get_protect_settings() -> ProtectSettings:
    return ProtectSettings()


def get_rtsp_settings() -> RtspSettings:
    return RtspSettings()


def get_stream_settings() -> StreamSettings:
    return StreamSettings()


def get_weather_settings() -> WeatherSettings:
    return WeatherSettings()


def get_radio_settings() -> RadioSettings:
    return RadioSettings()
