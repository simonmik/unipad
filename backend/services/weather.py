"""Configurable Weather (Open-Meteo) and optional Precipitation Radar proxy.

All locations, country search filters, and optional radar image URLs are loaded
strictly from environment settings (`WEATHER_*`), with zero hardcoded personal
locations.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urlparse

import aiohttp
from pydantic import BaseModel

from backend.config import WeatherSettings

logger = logging.getLogger("unipad.weather")

_WEEKDAYS_BY_LANG: dict[str, tuple[str, ...]] = {
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
    "sl": ("Pon", "Tor", "Sre", "Čet", "Pet", "Sob", "Ned"),
}

_TODAY_BY_LANG: dict[str, str] = {
    "en": "Today",
    "sl": "Danes",
}


def wmo_code_to_condition(code: int | None, lang: str = "en") -> tuple[str, str]:
    """Map WMO weather code to (localized label, icon key)."""
    sl = lang == "sl"
    if code is None:
        return ("Ni podatka" if sl else "Unavailable"), "cloud"
    if code == 0:
        return ("Jasno" if sl else "Clear"), "sun"
    if code in (1, 2):
        return ("Delno oblačno" if sl else "Partly Cloudy"), "partly"
    if code == 3:
        return ("Oblačno" if sl else "Overcast"), "cloud"
    if code in (45, 48):
        return ("Megla" if sl else "Fog"), "fog"
    if code in (51, 53, 55, 56, 57):
        return ("Rosenje" if sl else "Drizzle"), "rain"
    if code in (61, 63, 65, 66, 67):
        return ("Dež" if sl else "Rain"), "rain"
    if code in (71, 73, 75, 77):
        return ("Sneg" if sl else "Snow"), "snow"
    if code in (80, 81, 82):
        return ("Plohe" if sl else "Showers"), "rain"
    if code in (85, 86):
        return ("Snežne plohe" if sl else "Snow Showers"), "snow"
    if code in (95, 96, 99):
        return ("Nevihta" if sl else "Thunderstorm"), "storm"
    return ("Spremenljivo" if sl else "Cloudy"), "cloud"


class HourlyForecastItem(BaseModel):
    time_label: str
    temp_c: float
    precip_prob: int
    condition: str
    icon: str


class DailyForecastItem(BaseModel):
    day_label: str
    temp_min_c: float
    temp_max_c: float
    precip_mm: float
    condition: str
    icon: str
    hourly: list[HourlyForecastItem] = []


class LocationWeather(BaseModel):
    id: str
    name: str
    short_name: str
    elevation: str
    temp_c: float
    feels_like_c: float
    humidity_pct: int
    wind_kmh: float
    precip_mm: float
    condition: str
    icon: str
    hourly: list[HourlyForecastItem]
    daily: list[DailyForecastItem]


class WeatherBundle(BaseModel):
    status: str = "ok"
    updated_local: str
    radar_enabled: bool = False
    radar_label: str = "Live Precipitation Radar"
    country_code: str = ""
    locations: list[LocationWeather]


class WeatherServiceProtocol(Protocol):
    async def get_weather(self, *, lang: str = "en", force_refresh: bool = False) -> WeatherBundle: ...
    async def get_radar_image(self, *, force_refresh: bool = False) -> tuple[bytes, str]: ...
    async def search_weather(self, query: str, *, lang: str = "en") -> LocationWeather | None: ...


def _parse_open_meteo_entry(
    loc: dict[str, Any], raw: dict[str, Any], *, lang: str = "en"
) -> LocationWeather:
    cur = raw.get("current") or {}
    wcode = cur.get("weather_code")
    cond, icon = wmo_code_to_condition(
        int(wcode) if isinstance(wcode, (int, float)) else None, lang=lang
    )

    hourly_raw = raw.get("hourly") or {}
    h_times = hourly_raw.get("time") or []
    h_temps = hourly_raw.get("temperature_2m") or []
    h_probs = hourly_raw.get("precipitation_probability") or []
    h_codes = hourly_raw.get("weather_code") or []

    def make_hour(idx: int) -> HourlyForecastItem:
        t_val = str(h_times[idx])
        t_lbl = t_val[11:16] if len(t_val) >= 16 else t_val
        hc = h_codes[idx] if idx < len(h_codes) else None
        h_cond, h_icon = wmo_code_to_condition(
            int(hc) if isinstance(hc, (int, float)) else None, lang=lang
        )
        return HourlyForecastItem(
            time_label=t_lbl,
            temp_c=round(float(h_temps[idx]), 1) if idx < len(h_temps) and h_temps[idx] is not None else 0.0,
            precip_prob=int(h_probs[idx]) if idx < len(h_probs) and h_probs[idx] is not None else 0,
            condition=h_cond,
            icon=h_icon,
        )

    by_date: dict[str, list[int]] = {}
    for idx, t_str in enumerate(h_times):
        if isinstance(t_str, str) and len(t_str) >= 13:
            by_date.setdefault(t_str[:10], []).append(idx)

    cur_time_str = str(cur.get("time") or "")
    now_prefix = cur_time_str[:13] if len(cur_time_str) >= 13 else datetime.now().strftime("%Y-%m-%dT%H")
    start_idx = 0
    for idx, t_str in enumerate(h_times):
        if isinstance(t_str, str) and t_str >= now_prefix:
            start_idx = idx
            break

    hourly_items: list[HourlyForecastItem] = []
    for offset in range(0, 12, 2):
        i = start_idx + offset
        if i >= len(h_times):
            break
        hourly_items.append(make_hour(i))

    weekdays = _WEEKDAYS_BY_LANG.get(lang, _WEEKDAYS_BY_LANG["en"])
    today_word = _TODAY_BY_LANG.get(lang, "Today")

    daily_items: list[DailyForecastItem] = []
    daily_raw = raw.get("daily") or {}
    d_times = daily_raw.get("time") or []
    d_max = daily_raw.get("temperature_2m_max") or []
    d_min = daily_raw.get("temperature_2m_min") or []
    d_prec = daily_raw.get("precipitation_sum") or []
    d_codes = daily_raw.get("weather_code") or []

    for i, d_str in enumerate(d_times[:5]):
        date_key = str(d_str)
        day_lbl = date_key
        try:
            dt = datetime.strptime(date_key, "%Y-%m-%d")
            day_lbl = (
                today_word
                if i == 0
                else (
                    f"{weekdays[dt.weekday()]} {dt.day}.{dt.month}."
                    if lang == "sl"
                    else f"{weekdays[dt.weekday()]} {dt.month}/{dt.day}"
                )
            )
        except ValueError:
            pass
        dc = d_codes[i] if i < len(d_codes) else None
        d_cond, d_icon = wmo_code_to_condition(
            int(dc) if isinstance(dc, (int, float)) else None, lang=lang
        )
        if i == 0:
            day_hourly = list(hourly_items)
        else:
            day_indices = by_date.get(date_key, [])
            day_hourly = [
                make_hour(day_indices[hr])
                for hr in (3, 7, 11, 15, 19, 23)
                if hr < len(day_indices)
            ]

        daily_items.append(
            DailyForecastItem(
                day_label=day_lbl,
                temp_min_c=round(float(d_min[i]), 1) if i < len(d_min) and d_min[i] is not None else 0.0,
                temp_max_c=round(float(d_max[i]), 1) if i < len(d_max) and d_max[i] is not None else 0.0,
                precip_mm=round(float(d_prec[i]), 1) if i < len(d_prec) and d_prec[i] is not None else 0.0,
                condition=d_cond,
                icon=d_icon,
                hourly=day_hourly,
            )
        )

    return LocationWeather(
        id=str(loc["id"]),
        name=str(loc["name"]),
        short_name=str(loc["short_name"]),
        elevation=str(loc["elevation"]),
        temp_c=round(float(cur.get("temperature_2m", 0.0)), 1),
        feels_like_c=round(float(cur.get("apparent_temperature", cur.get("temperature_2m", 0.0))), 1),
        humidity_pct=int(cur.get("relative_humidity_2m", 0)),
        wind_kmh=round(float(cur.get("wind_speed_10m", 0.0)), 1),
        precip_mm=round(float(cur.get("precipitation", 0.0)), 1),
        condition=cond,
        icon=icon,
        hourly=hourly_items,
        daily=daily_items,
    )


def validate_public_radar_url(url: str) -> str:
    """Validate that a configured radar URL targets a public HTTP(S) host (blocks SSRF)."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("WEATHER_RADAR_URL must be an http:// or https:// URL.")
    host = parsed.hostname.strip().lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ValueError("WEATHER_RADAR_URL must not target loopback or local hostnames.")
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError("WEATHER_RADAR_URL must not target private or loopback IPs.")
        return parsed.geturl()
    except ValueError as exc:
        if "must not target" in str(exc):
            raise
    # Hostname: resolve DNS and ensure every resolved address is public
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Could not resolve WEATHER_RADAR_URL host: {host}") from exc
    for info in infos:
        addr_str = info[4][0]
        addr = ipaddress.ip_address(addr_str)
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_multicast
            or addr.is_reserved
            or addr.is_unspecified
        ):
            raise ValueError("WEATHER_RADAR_URL resolved to a non-public IP address.")
    return parsed.geturl()


class LiveWeatherService:
    """Fetches and caches Open-Meteo forecasts and optional configured radar image."""

    def __init__(self, settings: WeatherSettings) -> None:
        self._settings = settings
        self._weather_cache: dict[str, tuple[float, WeatherBundle]] = {}
        self._radar_cache: tuple[float, bytes, str] | None = None
        self._search_cache: dict[str, tuple[float, LocationWeather]] = {}
        self._weather_lock = asyncio.Lock()
        self._radar_lock = asyncio.Lock()

    async def get_weather(self, *, lang: str = "en", force_refresh: bool = False) -> WeatherBundle:
        norm_lang = lang if lang in ("en", "sl") else "en"
        now = time.monotonic()
        cached = self._weather_cache.get(norm_lang)
        if not force_refresh and cached is not None and (now - cached[0]) < self._settings.weather_ttl_seconds:
            return cached[1]

        async with self._weather_lock:
            now = time.monotonic()
            cached = self._weather_cache.get(norm_lang)
            if not force_refresh and cached is not None and (now - cached[0]) < self._settings.weather_ttl_seconds:
                return cached[1]

            locs = self._settings.parsed_locations()
            lats = ",".join(str(loc["lat"]) for loc in locs)
            lons = ",".join(str(loc["lon"]) for loc in locs)
            params = {
                "latitude": lats,
                "longitude": lons,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                "hourly": "temperature_2m,precipitation_probability,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "auto",
                "forecast_days": "5",
            }
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "UniPad/1.0"}) as session:
                async with session.get("https://api.open-meteo.com/v1/forecast", params=params) as resp:
                    resp.raise_for_status()
                    payload = await resp.json()

            entries = payload if isinstance(payload, list) else [payload]
            parsed = [
                _parse_open_meteo_entry(loc, entries[idx], lang=norm_lang)
                for idx, loc in enumerate(locs)
                if idx < len(entries) and isinstance(entries[idx], dict)
            ]
            bundle = WeatherBundle(
                status="ok",
                updated_local=datetime.now().strftime("%H:%M"),
                radar_enabled=bool(self._settings.radar_url.strip()),
                radar_label=self._settings.radar_label.strip() or "Live Precipitation Radar",
                country_code=self._settings.country_code.strip().upper(),
                locations=parsed,
            )
            self._weather_cache[norm_lang] = (time.monotonic(), bundle)
            return bundle

    async def get_radar_image(self, *, force_refresh: bool = False) -> tuple[bytes, str]:
        radar_url = self._settings.radar_url.strip()
        if not radar_url:
            raise RuntimeError("No WEATHER_RADAR_URL configured.")
        safe_url = validate_public_radar_url(radar_url)

        now = time.monotonic()
        if not force_refresh and self._radar_cache is not None and (now - self._radar_cache[0]) < self._settings.radar_ttl_seconds:
            return self._radar_cache[1], self._radar_cache[2]

        async with self._radar_lock:
            now = time.monotonic()
            if not force_refresh and self._radar_cache is not None and (now - self._radar_cache[0]) < self._settings.radar_ttl_seconds:
                return self._radar_cache[1], self._radar_cache[2]

            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "UniPad/1.0"}) as session:
                async with session.get(safe_url, allow_redirects=False) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"Radar upstream returned HTTP {resp.status}.")
                    data = await resp.content.read(10 * 1024 * 1024)
                    ct = (resp.headers.get("Content-Type") or "image/gif").split(";", 1)[0].strip().lower()
                    if ct not in ("image/gif", "image/png", "image/jpeg"):
                        ct = "image/gif" if data.startswith(b"GIF") else "image/png"
                    self._radar_cache = (time.monotonic(), data, ct)
                    return data, ct

    async def search_weather(self, query: str, *, lang: str = "en") -> LocationWeather | None:
        cleaned = " ".join(query.strip().split())
        if len(cleaned) < 2:
            return None
        norm_lang = lang if lang in ("en", "sl") else "en"
        cache_key = f"{norm_lang}:{cleaned.lower()}"
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached is not None and (now - cached[0]) < self._settings.weather_ttl_seconds:
            return cached[1]

        geo_params: dict[str, str] = {
            "name": cleaned,
            "count": "5",
            "language": norm_lang,
            "format": "json",
        }
        cc = self._settings.country_code.strip().upper()
        if cc:
            geo_params["countryCode"] = cc

        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "UniPad/1.0"}) as session:
            async with session.get("https://geocoding-api.open-meteo.com/v1/search", params=geo_params) as gresp:
                gresp.raise_for_status()
                gdata = await gresp.json()

            results = gdata.get("results") if isinstance(gdata, dict) else None
            if not isinstance(results, list) or not results:
                return None

            best = results[0]
            raw_name = str(best.get("name") or cleaned).strip()
            for prefix in ("Mestna občina ", "Občina "):
                if raw_name.startswith(prefix) and len(raw_name) > len(prefix):
                    raw_name = raw_name[len(prefix):].strip()
                    break
            elev_raw = best.get("elevation")
            country_name = str(best.get("country") or "").strip()
            elev_label = (
                f"{int(round(float(elev_raw)))} m"
                if isinstance(elev_raw, (int, float))
                else country_name
            )
            loc_meta = {
                "id": "custom",
                "name": raw_name,
                "short_name": raw_name,
                "elevation": elev_label,
                "lat": float(best["latitude"]),
                "lon": float(best["longitude"]),
            }
            fparams = {
                "latitude": str(loc_meta["lat"]),
                "longitude": str(loc_meta["lon"]),
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                "hourly": "temperature_2m,precipitation_probability,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum",
                "timezone": "auto",
                "forecast_days": "5",
            }
            async with session.get("https://api.open-meteo.com/v1/forecast", params=fparams) as fresp:
                fresp.raise_for_status()
                fdata = await fresp.json()

        if not isinstance(fdata, dict):
            return None
        parsed = _parse_open_meteo_entry(loc_meta, fdata, lang=norm_lang)
        if len(self._search_cache) > 25:
            self._search_cache.clear()
        self._search_cache[cache_key] = (time.monotonic(), parsed)
        return parsed
