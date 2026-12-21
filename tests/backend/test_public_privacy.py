"""Automated privacy & secret hygiene audit for public open-source releases.

Scans every text file in the repository to ensure no developer home paths,
private LAN IPs (outside RFC 5737 documentation ranges), real `.env` files,
or populated credentials ever enter the public repository.
"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_TEXT_EXTENSIONS = {
    ".py", ".js", ".css", ".html", ".md", ".toml", ".yml", ".yaml",
    ".json", ".example", ".sh", ".txt", "",
}

_FORBIDDEN_PATTERNS = [
    (re.compile(r"/Users/[A-Za-z0-9._-]+"), "macOS developer home path"),
    (re.compile(r"/home/[A-Za-z0-9._-]+"), "Linux developer home path"),
    (re.compile(r"192\.168\.\d+\.\d+"), "private RFC 1918 LAN IP (use RFC 5737 192.0.2.x)"),
    (re.compile(r"gui/\d+/"), "machine-specific macOS launchctl UID"),
    (re.compile(r"PROTECT_PASSWORD=\S+"), "non-empty Protect password"),
    (re.compile(r"PROTECT_API_KEY=\S+"), "non-empty Protect API key"),
]


def test_public_repo_contains_no_personal_data_or_secrets() -> None:
    this_file = Path(__file__).resolve()
    for path in PROJECT_ROOT.rglob("*"):
        if not path.is_file() or path.resolve() == this_file:
            continue
        if any(part in {".git", ".venv", "__pycache__", ".pytest_cache", "hls_output"} for part in path.parts):
            continue
        if path.suffix.lower() not in _TEXT_EXTENSIONS:
            continue
        if path.name == ".env":
            raise AssertionError("Real .env file must never exist in the public release tree")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(PROJECT_ROOT)
        for regex, label in _FORBIDDEN_PATTERNS:
            m = regex.search(text)
            assert m is None, f"Privacy leak ({label}) in {rel}: matched {m.group(0)!r}"
