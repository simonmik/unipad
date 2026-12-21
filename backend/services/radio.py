"""JSON-driven allowlisted Internet Radio catalog for legacy iPad HTTP proxying.

Loads stations from `config/radio_stations.json` (falling back to
`config/radio_stations.example.json`). Proxies strictly by allowlisted station ID
so arbitrary URLs can never be requested (zero SSRF).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from backend.config import RadioSettings

logger = logging.getLogger("unipad.radio")

_SAFE_STATION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


@dataclass(frozen=True)
class RadioStationSpec:
    id: str
    name: str
    subtitle: str
    stream_url: str
    default_mime: str


class RadioStationInfo(BaseModel):
    """Sanitized station metadata returned to the frontend (no external URLs)."""

    id: str
    name: str
    subtitle: str
    stream_path: str


class RadioCatalog:
    """Loads and serves allowlisted radio station definitions."""

    def __init__(self, settings: RadioSettings) -> None:
        self._settings = settings
        self._stations: list[RadioStationSpec] = []
        self._by_id: dict[str, RadioStationSpec] = {}
        self.reload()

    def reload(self) -> None:
        self._stations = []
        self._by_id = {}
        if not self._settings.enabled:
            return
        source: Path | None = None
        if self._settings.stations_file.is_file():
            source = self._settings.stations_file
        elif self._settings.example_stations_file.is_file():
            source = self._settings.example_stations_file
        if source is None:
            return
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not load radio stations from %s: %s", source.name, type(exc).__name__)
            return
        if not isinstance(raw, list):
            return
        for item in raw:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            sub = str(item.get("subtitle") or "").strip()
            url = str(item.get("stream_url") or "").strip()
            mime = str(item.get("default_mime") or "audio/mpeg").strip().lower()
            if not sid or not name or not _SAFE_STATION_ID_RE.match(sid):
                continue
            if not (url.startswith("http://") or url.startswith("https://")):
                continue
            spec = RadioStationSpec(
                id=sid,
                name=name,
                subtitle=sub,
                stream_url=url,
                default_mime=mime,
            )
            self._stations.append(spec)
            self._by_id[sid] = spec

    def list_summaries(self) -> list[RadioStationInfo]:
        return [
            RadioStationInfo(
                id=s.id,
                name=s.name,
                subtitle=s.subtitle,
                stream_path=f"/api/radio/stream/{s.id}",
            )
            for s in self._stations
        ]

    def get_spec(self, station_id: str) -> RadioStationSpec | None:
        return self._by_id.get(station_id)
