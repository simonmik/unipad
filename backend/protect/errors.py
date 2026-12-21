"""Domain-specific exceptions for camera backends (Protect & RTSP)."""

from __future__ import annotations


class CameraBackendError(Exception):
    """Base exception for camera backend failures."""


class CameraNotConfiguredError(CameraBackendError):
    """Raised when no camera credentials or RTSP file are configured."""


class CameraAuthError(CameraBackendError):
    """Raised when camera backend authentication fails."""


class CameraConnectionError(CameraBackendError):
    """Raised when the camera server or NVR is unreachable."""


class CameraNotFoundError(CameraBackendError):
    """Raised when a requested camera ID does not exist."""


class SnapshotUnavailableError(CameraBackendError):
    """Raised when a snapshot, thumbnail, or clip is unavailable."""


class StreamNotEnabledError(CameraBackendError):
    """Raised when a camera has no enabled RTSP/RTSPS stream."""
