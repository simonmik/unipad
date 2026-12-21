# UniPad

**Give your legacy iPad (iOS 5.1.1+) a second life as a fast, local smart-home camera monitor, weather & radar display, and internet radio.**

No App Store. No jailbreak required. No cloud accounts. One lightweight local server (Docker, macOS, Linux, or Raspberry Pi) does all modern TLS/HTTPS, camera proxying, and H.264 Baseline transcoding so even an original **2010 iPad 1st Generation (A4, 256 MB RAM, iOS 5.1.1)** runs smoothly over plain LAN HTTP.

## Screenshots (Captured on a Real 2010 iPad 1 — iOS 5.1.1)

| 2×2 Live Camera Dashboard *(feeds blurred for privacy)* | Weather, Icons & Live Precipitation Radar |
| :---: | :---: |
| ![UniPad Live Camera Dashboard](docs/screenshots/dashboard.png) | ![UniPad Weather and Radar](docs/screenshots/weather.png) |

| Internet Radio *(plays in background on Dashboard)* | iPad 1 Home Screen Web App |
| :---: | :---: |
| ![UniPad Internet Radio](docs/screenshots/radio.png) | ![UniPad Home Screen](docs/screenshots/homescreen.png) |

*(Shown with the built-in Slovenian locale; English `en` is the default and switchable live from the `?` Help panel.)*

---

## Features

- **2×2 Live Camera Dashboard** — Watch up to 3–4 cameras live simultaneously via low-latency, double-buffered JPEG snapshots (~2–3 fps) alongside a clean clock & weather tile.
- **Fullscreen Live HLS Video** — Tap any camera for edge-to-edge live video transcoded by FFmpeg to Apple A4-safe **H.264 Baseline 3.0 (`640×360`, MPEG-TS HLS v3)** with automatic recovery and snapshot fallback.
- **Touch-Native Controls** — Swipe left/right between cameras, pinch-to-zoom (`1×`–`4×`) + pan, and double-tap zoom.
- **UniFi Protect & Generic RTSP Support** — Works out of the box with **UniFi Protect** (including **24h Event History** with thumbnails and native MP4 clip scrubbing) OR **any standard RTSP camera** (Reolink, Frigate, Hikvision, Tapo, Axis, etc.).
- **Weather + Optional Live Radar** — Configurable locations via Open-Meteo (free, no API key), per-day hourly forecasts on tap, worldwide or country-filtered city search, custom crisp PNG weather icons, and optional fullscreen precipitation radar proxy.
- **Background Internet Radio** — Local HTTP proxy for modern HTTPS MP3/AAC radio stations (`config/radio_stations.json`). Keeps playing in the background while you watch the live camera dashboard.
- **Multilingual UI** — English (`en`) by default, Slovenian (`sl`) included, easily extensible in `frontend/js/i18n.js`.
- **Legacy-First & Hardened** — Strict ES5 JavaScript, CSS 2.1, strict CSP (`default-src 'self'`), zero external CDNs, optional IP/CIDR allowlist (`UNIPAD_ALLOWED_IPS`), zero camera secrets ever sent to the iPad.

---

## Quick Start (Docker — Recommended)

### 1. Clone and configure

```bash
git clone https://github.com/simonmik/unipad.git
cd unipad
cp .env.example .env
```

Edit `.env` for your camera source:

- **Option A — UniFi Protect (`CAMERA_SOURCE=protect`):**
  - Create a dedicated local **View-Only** UniFi OS user on your NVR/UDM (never use an Owner account).
  - Enable **Secure RTSPS (Low resolution)** on your cameras in the UniFi Protect web UI (*Share Livestream → Enable Secure RTSPS Output*).
  - Fill in `PROTECT_HOST`, `PROTECT_USERNAME`, and `PROTECT_PASSWORD` in `.env`.
- **Option B — Generic RTSP Cameras (`CAMERA_SOURCE=rtsp`):**
  - Copy `config/cameras.example.json` to `config/cameras.json` and enter your camera RTSP URLs (prefer sub-streams / Low resolution).

Optionally configure `WEATHER_LOCATIONS`, `WEATHER_RADAR_URL`, `UNIPAD_ALLOWED_IPS`, and customize `config/radio_stations.json` (from `config/radio_stations.example.json`).

### 2. Start the server

```bash
docker compose up -d --build
```

### 3. Open on your legacy iPad

1. Open **Safari** on your iPad and go to `http://<your-server-lan-ip>:8080`.
2. Tap the **Share** icon → **Add to Home Screen** → name it **UniPad**.
3. Open **UniPad** from the Home Screen for a borderless `1024 × 748` full-screen console!
4. Recommended iPad Settings for wall/desk mounting:
   - **Airplane Mode → ON**, then turn **Wi-Fi → ON** (disables unused cellular radio on 3G models).
   - **Settings → General → Auto-Lock → Never** and **Passcode Lock → Off**.
   - Disable **Notifications**, **Location Services**, **Bluetooth**, and **Mail Fetch**.

---

## Running Locally Without Docker (macOS / Linux)

Requires **Python 3.11+** and **FFmpeg** (`brew install ffmpeg` on macOS or `apt install ffmpeg` on Debian/Ubuntu):

```bash
cp .env.example .env
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
python -m backend.main
```

---

## Security & Network Quarantine

Legacy iPads running iOS 5–9 no longer receive Apple security updates. Because **all** cameras, recordings, weather, radar, and radio streams are proxied through the UniPad server:

1. **Lock the server to your iPad's IP** by setting `UNIPAD_ALLOWED_IPS=192.0.2.50` in `.env` (assign a fixed DHCP IP to the iPad in your router).
2. **Quarantine the iPad on your router firewall** (see [SECURITY.md](SECURITY.md)): allow the iPad to reach **only** `<unipad-server-ip>:8080`, and block all internet and other LAN traffic from the iPad.

---

## Tested Hardware & Browser Constraints

- **Verified client:** Original Apple iPad 1st Generation (`A1337`, Apple A4, 256 MB RAM, `1024 × 768`, **iOS 5.1.1 / WebKit 534.46**).
- Also works on iPad 2, iPad 3/4, iPad mini 1–4, and modern iPads/tablets.
- Guardrail tests (`tests/frontend/test_es5_compatibility.py`) enforce strict ES5 JavaScript and CSS 2.1 so modern syntax never accidentally breaks iOS 5 Safari.

---

## Running Tests

```bash
pip install -e ".[dev]"
pytest -v
```

## License

MIT License — see [LICENSE](LICENSE).  
*Disclaimer: UniPad is an independent open-source community project and is not affiliated with Apple Inc. or Ubiquiti Inc.*
