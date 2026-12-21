"""On-demand MP4 playback clip transcoder for legacy iPads (iOS 5.1.1+)."""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from pathlib import Path

from backend.config import StreamSettings
from backend.streaming.manager import resolve_ffmpeg_binary

logger = logging.getLogger("unipad.clips")

_SAFE_CLIP_ID_RE = re.compile(r"^clip_[a-f0-9]{12}$")


class ClipTranscodeError(RuntimeError):
    """Raised when FFmpeg cannot prepare a playback clip."""


class PlaybackClipManager:
    """Manages short transcoded MP4 clips with bounded disk cleanup."""

    def __init__(self, settings: StreamSettings, *, max_clips: int = 4) -> None:
        self._settings = settings
        self._clips_dir = settings.output_dir / "clips"
        self._max_clips = max(1, max_clips)
        self._clip_order: list[str] = []
        self._lock = asyncio.Lock()

    def _prune_locked(self) -> None:
        while len(self._clip_order) > self._max_clips:
            oldest_id = self._clip_order.pop(0)
            try:
                (self._clips_dir / f"{oldest_id}.mp4").unlink(missing_ok=True)
            except OSError:
                pass

    def resolve_clip_path(self, clip_id: str) -> Path | None:
        if not _SAFE_CLIP_ID_RE.match(clip_id):
            return None
        candidate = (self._clips_dir / f"{clip_id}.mp4").resolve()
        try:
            candidate.relative_to(self._clips_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    async def prepare_clip(self, raw_mp4_bytes: bytes) -> str:
        if not raw_mp4_bytes:
            raise ClipTranscodeError("No recording data returned for this time range.")
        ffmpeg_bin = resolve_ffmpeg_binary(self._settings.ffmpeg_bin)
        if ffmpeg_bin is None:
            raise ClipTranscodeError("FFmpeg is not installed on the server.")

        clip_id = f"clip_{secrets.token_hex(6)}"
        async with self._lock:
            self._clips_dir.mkdir(parents=True, exist_ok=True)
            src_path = self._clips_dir / f"{clip_id}_raw.mp4"
            out_path = self._clips_dir / f"{clip_id}.mp4"
            try:
                src_path.write_bytes(raw_mp4_bytes)
                vf = (
                    f"scale={self._settings.width}:{self._settings.height}:"
                    "force_original_aspect_ratio=decrease,"
                    f"pad={self._settings.width}:{self._settings.height}:(ow-iw)/2:(oh-ih)/2"
                )
                args = [
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src_path),
                    "-an",
                    "-c:v",
                    "libx264",
                    "-profile:v",
                    "baseline",
                    "-level",
                    "3.0",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "ultrafast",
                    "-vf",
                    vf,
                    "-r",
                    "15",
                    "-b:v",
                    f"{max(self._settings.bitrate_kbps, 750)}k",
                    "-movflags",
                    "+faststart",
                    str(out_path),
                ]
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg_bin,
                    *args,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr_data = await asyncio.wait_for(proc.communicate(), timeout=25.0)
                if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                    logger.warning("Clip transcode failed: %s", stderr_data.decode("utf-8", "replace")[:200])
                    out_path.unlink(missing_ok=True)
                    raise ClipTranscodeError("Failed to transcode recording clip.")
            except asyncio.TimeoutError as exc:
                out_path.unlink(missing_ok=True)
                raise ClipTranscodeError("Timed out preparing recording clip.") from exc
            finally:
                src_path.unlink(missing_ok=True)

            self._clip_order.append(clip_id)
            self._prune_locked()
            return clip_id

    def cleanup(self) -> None:
        self._clip_order.clear()
        if self._clips_dir.is_dir():
            for child in self._clips_dir.iterdir():
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    continue
