"""Controlled single-stream FFmpeg HLS session manager for legacy iPads.

Enforces strictly ONE active transcoding stream at a time (Apple A4 / 256 MB RAM
constraint), transcodes RTSP/RTSPS to H.264 Baseline 3.0 MPEG-TS HLS v3, retains
retired session playlists with `#EXT-X-ENDLIST` across switches, and never logs
or exposes private camera URLs or credentials.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import shutil
import time
from collections import deque
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

from backend.config import StreamSettings
from backend.protect.adapter import CameraAdapterProtocol
from backend.protect.errors import CameraBackendError

logger = logging.getLogger("unipad.streaming")

StreamState = Literal["stopped", "starting", "live", "reconnecting", "error"]

_SECRET_URL_RE = re.compile(r"rtsps?://\S+", flags=re.IGNORECASE)


def sanitize_log_line(line: str) -> str:
    """Redact any RTSP/RTSPS URL or credentials before logging or displaying."""
    return _SECRET_URL_RE.sub("rtsp://<redacted>", line).strip()


class StreamProfileInfo(BaseModel):
    codec: str = "H.264 Baseline 3.0"
    container: str = "MPEG-TS HLS (v3)"
    width: int
    height: int
    fps: int
    bitrate_kbps: int
    hls_time: int
    audio_enabled: bool


class StreamStatusInfo(BaseModel):
    state: StreamState
    active_camera_id: str | None = None
    active_camera_name: str | None = None
    session_id: str | None = None
    playlist_url: str | None = None
    ready: bool = False
    restart_count: int = 0
    uptime_seconds: int = 0
    ffmpeg_available: bool = True
    message: str = "No active stream."
    profile: StreamProfileInfo


class StreamManagerProtocol(Protocol):
    def get_status(self) -> StreamStatusInfo: ...
    async def start_stream(self, camera_id: str, camera_name: str | None = None) -> StreamStatusInfo: ...
    async def stop_stream(self) -> StreamStatusInfo: ...
    def resolve_segment_path(self, session_id: str, filename: str) -> Path | None: ...
    async def close(self) -> None: ...


def resolve_ffmpeg_binary(configured_bin: str) -> str | None:
    found = shutil.which(configured_bin)
    if found:
        return found
    for fallback in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if Path(fallback).is_file():
            return fallback
    return None


def build_ffmpeg_hls_args(
    source_url: str,
    session_dir: Path,
    settings: StreamSettings,
    *,
    verify_ssl: bool = False,
) -> list[str]:
    gop = max(settings.fps * settings.hls_time, settings.fps)
    maxrate = int(settings.bitrate_kbps * 1.3)
    bufsize = settings.bitrate_kbps * 2
    vf = (
        f"scale={settings.width}:{settings.height}:"
        "force_original_aspect_ratio=decrease,"
        f"pad={settings.width}:{settings.height}:(ow-iw)/2:(oh-ih)/2"
    )

    args: list[str] = [
        "-hide_banner",
        "-loglevel",
        "warning",
        "-rtsp_transport",
        "tcp",
    ]
    if source_url.lower().startswith("rtsps://"):
        args.extend(["-tls_verify", "1" if verify_ssl else "0"])
    if not settings.audio_enabled:
        args.extend(["-allowed_media_types", "video"])

    args.extend(
        [
            "-fflags",
            "nobuffer",
            "-analyzeduration",
            "2000000",
            "-probesize",
            "2000000",
            "-i",
            source_url,
        ]
    )

    if settings.audio_enabled:
        args.extend(["-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "44100"])
    else:
        args.append("-an")

    args.extend(
        [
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
            "-tune",
            "zerolatency",
            "-vf",
            vf,
            "-r",
            str(settings.fps),
            "-g",
            str(gop),
            "-keyint_min",
            str(gop),
            "-sc_threshold",
            "0",
            "-b:v",
            f"{settings.bitrate_kbps}k",
            "-maxrate",
            f"{maxrate}k",
            "-bufsize",
            f"{bufsize}k",
            "-f",
            "hls",
            "-hls_time",
            str(settings.hls_time),
            "-hls_list_size",
            str(settings.hls_list_size),
            "-hls_flags",
            "delete_segments+omit_endlist+temp_file",
            "-hls_segment_filename",
            str(session_dir / "seg_%05d.ts"),
            str(session_dir / "index.m3u8"),
        ]
    )
    return args


def _playlist_has_segments(playlist_path: Path, min_segments: int = 2) -> bool:
    if not playlist_path.is_file():
        return False
    try:
        text = playlist_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return text.count("#EXTINF:") >= min_segments and ".ts" in text


def playlist_age_seconds(playlist_path: Path, now_epoch: float | None = None) -> float | None:
    if not playlist_path.is_file():
        return None
    try:
        mtime = playlist_path.stat().st_mtime
    except OSError:
        return None
    now = time.time() if now_epoch is None else now_epoch
    return max(0.0, now - mtime)


class FFmpegHLSManager:
    """Manages a single FFmpeg HLS transcoding worker with watchdog recovery."""

    def __init__(
        self,
        camera_adapter: CameraAdapterProtocol,
        settings: StreamSettings,
        *,
        verify_ssl: bool = False,
    ) -> None:
        self._adapter = camera_adapter
        self._settings = settings
        self._verify_ssl = verify_ssl
        self._lock = asyncio.Lock()
        self._process: asyncio.subprocess.Process | None = None
        self._monitor_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[str] = deque(maxlen=10)

        self._state: StreamState = "stopped"
        self._camera_id: str | None = None
        self._camera_name: str | None = None
        self._session_id: str | None = None
        self._session_dir: Path | None = None
        self._retired_sessions: dict[str, Path] = {}
        self._started_at: float | None = None
        self._restart_count: int = 0
        self._stop_requested: bool = False
        self._message: str = "No active stream."

    def _profile_info(self) -> StreamProfileInfo:
        s = self._settings
        return StreamProfileInfo(
            width=s.width,
            height=s.height,
            fps=s.fps,
            bitrate_kbps=s.bitrate_kbps,
            hls_time=s.hls_time,
            audio_enabled=s.audio_enabled,
        )

    def _is_ready(self) -> bool:
        if self._session_dir is None or self._state not in ("starting", "live"):
            return False
        return _playlist_has_segments(self._session_dir / "index.m3u8")

    def get_status(self) -> StreamStatusInfo:
        ready = self._is_ready()
        if ready and self._state == "starting":
            self._state = "live"
            self._message = "Live HLS stream active."
        uptime = (
            max(0, int(time.monotonic() - self._started_at))
            if self._started_at is not None and self._state in ("starting", "live", "reconnecting")
            else 0
        )
        playlist_url = (
            f"/streams/{self._session_id}/index.m3u8"
            if self._session_id and self._state in ("starting", "live", "reconnecting")
            else None
        )
        return StreamStatusInfo(
            state=self._state,
            active_camera_id=self._camera_id,
            active_camera_name=self._camera_name,
            session_id=self._session_id,
            playlist_url=playlist_url,
            ready=ready,
            restart_count=self._restart_count,
            uptime_seconds=uptime,
            ffmpeg_available=resolve_ffmpeg_binary(self._settings.ffmpeg_bin) is not None,
            message=self._message,
            profile=self._profile_info(),
        )

    def resolve_segment_path(self, session_id: str, filename: str) -> Path | None:
        target_dir: Path | None = None
        if self._session_id and session_id == self._session_id and self._session_dir is not None:
            target_dir = self._session_dir
        elif session_id in self._retired_sessions:
            target_dir = self._retired_sessions[session_id]
        if target_dir is None:
            return None
        candidate = (target_dir / filename).resolve()
        try:
            candidate.relative_to(target_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def _retire_current_session_locked(self) -> None:
        if not self._session_id or self._session_dir is None:
            return
        old_id = self._session_id
        old_dir = self._session_dir
        playlist = old_dir / "index.m3u8"
        if playlist.is_file():
            try:
                text = playlist.read_text(encoding="utf-8", errors="ignore")
                if "#EXT-X-ENDLIST" not in text:
                    playlist.write_text(text.rstrip() + "\n#EXT-X-ENDLIST\n", encoding="utf-8")
            except OSError:
                pass
        for stale_id, stale_dir in list(self._retired_sessions.items()):
            if stale_id != old_id:
                shutil.rmtree(stale_dir, ignore_errors=True)
                self._retired_sessions.pop(stale_id, None)
        if old_dir.is_dir():
            self._retired_sessions[old_id] = old_dir

    def _cleanup_output_dir(self) -> None:
        self._retired_sessions.clear()
        root = self._settings.output_dir
        if root.is_dir():
            for child in root.iterdir():
                if child.name == "clips":
                    continue
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                except OSError:
                    continue

    async def _terminate_process(self) -> None:
        proc = self._process
        self._process = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
            except ProcessLookupError:
                pass
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            try:
                await self._stderr_task
            except (asyncio.CancelledError, Exception):
                pass
            self._stderr_task = None

    async def _stop_locked(self, *, keep_retired: bool = False) -> None:
        self._stop_requested = True
        monitor = self._monitor_task
        self._monitor_task = None
        if monitor is not None and monitor is not asyncio.current_task():
            monitor.cancel()
            try:
                await monitor
            except (asyncio.CancelledError, Exception):
                pass
        await self._terminate_process()
        if keep_retired:
            self._retire_current_session_locked()
        else:
            self._cleanup_output_dir()
        self._state = "stopped"
        self._camera_id = None
        self._camera_name = None
        self._session_id = None
        self._session_dir = None
        self._started_at = None
        self._restart_count = 0
        self._stderr_tail.clear()
        self._message = "Stream stopped."

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        if proc.stderr is None:
            return
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            cleaned = sanitize_log_line(raw.decode("utf-8", errors="replace"))
            if cleaned:
                self._stderr_tail.append(cleaned)

    async def _spawn_ffmpeg_locked(self, ffmpeg_bin: str, source_url: str) -> None:
        assert self._session_dir is not None
        self._session_dir.mkdir(parents=True, exist_ok=True)
        args = build_ffmpeg_hls_args(
            source_url, self._session_dir, self._settings, verify_ssl=self._verify_ssl
        )
        self._stderr_tail.clear()
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_bin,
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._process = proc
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc))

    async def _wait_for_exit_or_stale(
        self, proc: asyncio.subprocess.Process, session_id: str
    ) -> tuple[int | None, str]:
        stale_limit = max(10, self._settings.stale_timeout_seconds)
        startup_grace = max(15, stale_limit)
        spawned_at = time.monotonic()

        while True:
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
                return rc, "exited"
            except asyncio.TimeoutError:
                if self._stop_requested or self._session_id != session_id:
                    return None, "stopped"
                if self._session_dir is None:
                    continue
                age = playlist_age_seconds(self._session_dir / "index.m3u8")
                elapsed = time.monotonic() - spawned_at
                if age is not None and age > stale_limit:
                    await self._terminate_process()
                    return -1, f"stalled ({int(age)}s)"
                if age is None and elapsed > startup_grace:
                    await self._terminate_process()
                    return -1, f"startup timeout ({int(elapsed)}s)"

    async def _watchdog_loop(self, camera_id: str, session_id: str, ffmpeg_bin: str) -> None:
        while True:
            proc = self._process
            if proc is None:
                return
            rc, reason = await self._wait_for_exit_or_stale(proc, session_id)
            async with self._lock:
                if self._stop_requested or self._session_id != session_id:
                    return
                last_err = (
                    reason
                    if reason != "exited"
                    else (" | ".join(list(self._stderr_tail)[-3:]) if self._stderr_tail else f"exit {rc}")
                )
                await self._terminate_process()
                if self._restart_count >= self._settings.max_restarts:
                    self._state = "error"
                    self._message = f"Stream stopped after {self._restart_count} retries ({last_err})."
                    return
                self._restart_count += 1
                backoff = min(2 * self._restart_count, 10)
                self._state = "reconnecting"
                self._message = f"Reconnecting ({self._restart_count}/{self._settings.max_restarts})..."

            await asyncio.sleep(backoff)

            async with self._lock:
                if self._stop_requested or self._session_id != session_id:
                    return
                try:
                    fresh_url = await self._adapter.get_stream_url(camera_id)
                    if self._session_dir is not None:
                        shutil.rmtree(self._session_dir, ignore_errors=True)
                        self._session_dir.mkdir(parents=True, exist_ok=True)
                    await self._spawn_ffmpeg_locked(ffmpeg_bin, fresh_url)
                    self._state = "starting"
                    self._message = "Reconnected; buffering HLS segments..."
                except CameraBackendError as exc:
                    self._state = "error"
                    self._message = str(exc)
                    return
                except Exception as exc:
                    self._state = "error"
                    self._message = f"Failed to restart FFmpeg: {type(exc).__name__}"
                    return

    async def start_stream(
        self, camera_id: str, camera_name: str | None = None
    ) -> StreamStatusInfo:
        ffmpeg_bin = resolve_ffmpeg_binary(self._settings.ffmpeg_bin)
        if ffmpeg_bin is None:
            async with self._lock:
                self._state = "error"
                self._message = "FFmpeg is not installed on the server."
                return self.get_status()

        async with self._lock:
            if (
                self._camera_id == camera_id
                and self._state in ("starting", "live")
                and self._process is not None
                and self._process.returncode is None
            ):
                return self.get_status()

            await self._stop_locked(keep_retired=True)
            source_url = await self._adapter.get_stream_url(camera_id)

            session_id = f"s_{secrets.token_hex(4)}"
            session_dir = self._settings.output_dir / session_id
            self._settings.output_dir.mkdir(parents=True, exist_ok=True)

            self._stop_requested = False
            self._camera_id = camera_id
            self._camera_name = camera_name or camera_id
            self._session_id = session_id
            self._session_dir = session_dir
            self._started_at = time.monotonic()
            self._restart_count = 0
            self._state = "starting"
            self._message = "Starting FFmpeg HLS transcode..."

            await self._spawn_ffmpeg_locked(ffmpeg_bin, source_url)
            self._monitor_task = asyncio.create_task(
                self._watchdog_loop(camera_id, session_id, ffmpeg_bin)
            )
            return self.get_status()

    async def stop_stream(self) -> StreamStatusInfo:
        async with self._lock:
            await self._stop_locked()
            return self.get_status()

    async def close(self) -> None:
        await self.stop_stream()
