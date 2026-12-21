"""Static iOS 5.1.1 Safari (WebKit 534.46) compatibility & strict CSP checks."""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = PROJECT_ROOT / "frontend"


def _strip_js_comments(source: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    return re.sub(r"//.*", "", no_block)


def _strip_css_comments(source: str) -> str:
    return re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)


def test_frontend_js_is_strict_es5() -> None:
    js_files = list((FRONTEND_DIR / "js").glob("*.js"))
    assert js_files
    forbidden = [
        (r"\blet\s+", "ES6 let"),
        (r"\bconst\s+", "ES6 const"),
        (r"=>", "ES6 arrow function"),
        (r"`", "ES6 template literal"),
        (r"\bclass\s+[A-Za-z_$]", "ES6 class"),
        (r"\bfetch\s*\(", "fetch() API"),
        (r"\bPromise\b", "ES6 Promise"),
        (r"\basync\s+function\b", "async function"),
        (r"\bawait\s+", "await expression"),
        (r"\bObject\.assign\b", "Object.assign"),
        (r"\?\.", "optional chaining"),
        (r"\?\?", "nullish coalescing"),
    ]
    for js_file in js_files:
        cleaned = _strip_js_comments(js_file.read_text(encoding="utf-8"))
        for pattern, label in forbidden:
            assert re.search(pattern, cleaned) is None, f"{js_file.name} uses unsupported {label}"


def test_frontend_css_is_ios5_safe() -> None:
    css_files = list((FRONTEND_DIR / "css").glob("*.css"))
    assert css_files
    forbidden = [
        (r"display\s*:\s*grid\b", "CSS Grid"),
        (r"display\s*:\s*(inline-)?flex\b", "Modern Flexbox"),
        (r"\bvar\s*\(\s*--", "CSS custom properties"),
        (r"@supports\b", "@supports"),
        (r"\bbackdrop-filter\b", "backdrop-filter"),
        (r"(^|[\s;{])gap\s*:", "CSS gap"),
    ]
    for css_file in css_files:
        cleaned = _strip_css_comments(css_file.read_text(encoding="utf-8"))
        for pattern, label in forbidden:
            assert re.search(pattern, cleaned, flags=re.IGNORECASE) is None, f"{css_file.name} uses {label}"


def test_index_html_csp_and_assets() -> None:
    html = (FRONTEND_DIR / "views" / "index.html").read_text(encoding="utf-8")
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", html, flags=re.IGNORECASE)
    assert inline_scripts == []
    assert "style=" not in html.lower()

    refs = re.findall(r'(?:href|src)="(/(?:css|js|assets)/[^"]+)"', html)
    assert refs
    for ref in refs:
        asset_path = FRONTEND_DIR / ref.split("?", 1)[0].lstrip("/")
        assert asset_path.is_file(), f"Missing asset: {asset_path}"
