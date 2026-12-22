/*
 * UniPad Minimalist Legacy iPad Console — Strict ES5 for iOS 5.1.1+ (WebKit 534.46)
 *
 * - Default view: 2x2 live camera dashboard + Clock / Weather / Radio / Help tile.
 * - Fullscreen Camera: Live HLS, swipe switching, pinch-to-zoom (1x-4x) + pan,
 *   and History events / MP4 playback when backed by UniFi Protect.
 * - Weather: configurable locations, city search, per-day hourly forecast, optional
 *   fullscreen live precipitation radar.
 * - Radio: allowlisted stations proxied locally; keeps playing on Dashboard.
 * - Strictly secret-free: never handles camera credentials or RTSP/RTSPS URLs.
 */
(function () {
  "use strict";

  var STORAGE_LANG_KEY = "unipad_lang_v1";
  var DASH_FRAME_DELAY_MS = 250;
  var DASH_ERROR_DELAY_MS = 2000;
  var DASH_STAGGER_MS = 120;
  var DASH_LOAD_TIMEOUT_MS = 10000;
  var FALLBACK_SNAP_DELAY_MS = 450;
  var WEATHER_REFRESH_MS = 600000;
  var RADAR_REFRESH_MS = 180000;

  var state = {
    lang: "en",
    activeView: "dashboard",
    cameras: [],
    selectedCameraId: null,
    supportsHistory: false,
    weatherEnabled: true,
    radarEnabled: false,
    radioEnabled: true,
    activePlaylistUrl: null,
    videoBound: false,
    switchingCamera: false,
    historyOpen: false,
    playbackActive: false,
    playbackStartMs: 0,
    playbackEndMs: 0,
    zoomScale: 1.0,
    zoomPanX: 0,
    zoomPanY: 0,
    dashRunToken: 0,
    dashTimers: {},
    streamPollTimerId: null,
    fallbackSnapTimerId: null,
    fallbackSnapInFlight: false,
    weatherData: null,
    selectedLocationId: null,
    customWeatherLocation: null,
    selectedDayIndex: 0,
    radarFullscreenOpen: false,
    radarTimerId: null,
    radioStations: [],
    activeRadioId: null,
    radioStateKey: "radio_ready",
    radioBound: false,
    serverOffline: false,
    healthFailures: 0,
    healthTimerId: null
  };

  function tr(key) {
    return window.UNIPAD_I18N ? window.UNIPAD_I18N.t(state.lang, key) : key;
  }

  function dict() {
    return window.UNIPAD_I18N ? window.UNIPAD_I18N.getDict(state.lang) : {};
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function setText(id, value) {
    var el = byId(id);
    if (el) {
      el.innerHTML = "";
      el.appendChild(document.createTextNode(String(value)));
    }
  }

  function hasClass(el, cls) {
    if (!el || !el.className) {
      return false;
    }
    return (" " + el.className + " ").indexOf(" " + cls + " ") !== -1;
  }

  function addClass(el, cls) {
    if (!el || hasClass(el, cls)) {
      return;
    }
    el.className = el.className ? el.className + " " + cls : cls;
  }

  function removeClass(el, cls) {
    if (!el || !el.className) {
      return;
    }
    var parts = el.className.split(" ");
    var kept = [];
    var i;
    for (i = 0; i < parts.length; i += 1) {
      if (parts[i] && parts[i] !== cls) {
        kept.push(parts[i]);
      }
    }
    el.className = kept.join(" ");
  }

  function pad2(num) {
    return num < 10 ? "0" + num : String(num);
  }

  function formatUptime(seconds) {
    var s = parseInt(seconds, 10);
    if (isNaN(s) || s < 0) {
      return "--";
    }
    var hrs = Math.floor(s / 3600);
    var mins = Math.floor((s % 3600) / 60);
    var rem = s % 60;
    if (hrs > 0) {
      return hrs + "h " + mins + "m";
    }
    if (mins > 0) {
      return mins + "m " + rem + "s";
    }
    return rem + "s";
  }

  function bindFastTap(el, handler) {
    if (!el) {
      return;
    }
    var touchStartX = 0;
    var touchStartY = 0;
    var touchMoved = false;
    var lastTouchTime = 0;

    if ("ontouchstart" in window) {
      el.addEventListener(
        "touchstart",
        function (ev) {
          if (ev.touches && ev.touches.length === 1) {
            touchStartX = ev.touches[0].clientX;
            touchStartY = ev.touches[0].clientY;
            touchMoved = false;
          }
        },
        false
      );
      el.addEventListener(
        "touchmove",
        function (ev) {
          if (ev.touches && ev.touches.length === 1) {
            var dx = Math.abs(ev.touches[0].clientX - touchStartX);
            var dy = Math.abs(ev.touches[0].clientY - touchStartY);
            if (dx > 14 || dy > 14) {
              touchMoved = true;
            }
          }
        },
        false
      );
      el.addEventListener(
        "touchend",
        function (ev) {
          if (touchMoved) {
            return;
          }
          lastTouchTime = new Date().getTime();
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          handler();
        },
        false
      );
    }

    el.onclick = function () {
      if (new Date().getTime() - lastTouchTime < 500) {
        return;
      }
      handler();
    };
  }

  function xhrRequestJson(method, url, onSuccess, onError, timeoutMs) {
    var xhr = new XMLHttpRequest();
    var startedAt = new Date().getTime();
    var sep = url.indexOf("?") === -1 ? "?" : "&";
    var bustUrl = url + sep + "_t=" + startedAt;
    var settled = false;
    var timeoutId = null;
    var limitMs = timeoutMs || 12000;

    function finishError(msg, parsedBody, httpStatus) {
      if (settled) {
        return;
      }
      settled = true;
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
      }
      onError(msg, new Date().getTime() - startedAt, parsedBody, httpStatus);
    }

    xhr.open(method, bustUrl, true);
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4 || settled) {
        return;
      }
      settled = true;
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId);
      }
      var elapsed = new Date().getTime() - startedAt;
      var parsed = null;
      if (xhr.responseText) {
        try {
          parsed = JSON.parse(xhr.responseText);
        } catch (err) {
          parsed = null;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        if (parsed !== null) {
          onSuccess(parsed, elapsed);
        } else {
          onError("Invalid JSON response", elapsed, null, xhr.status);
        }
      } else {
        var detail = parsed && parsed.detail ? parsed.detail : "HTTP " + (xhr.status || 0);
        onError(detail, elapsed, parsed, xhr.status);
      }
    };
    xhr.onerror = function () {
      finishError("Network error", null, 0);
    };
    timeoutId = window.setTimeout(function () {
      if (!settled) {
        try {
          xhr.abort();
        } catch (e) {
          // Ignore abort errors
        }
        finishError("Request timed out", null, 0);
      }
    }, limitMs);
    try {
      xhr.send(null);
    } catch (e) {
      finishError("Request failed", null, 0);
    }
  }

  function applyLanguageStrings() {
    setText("dash-init-title", tr("connecting_cameras"));
    setText("dash-init-desc", tr("loading_cameras"));
    setText("history-jump-label", tr("jump_back"));
    setText("lbl-fs-live", tr("live"));
    setText("lbl-fs-refresh", tr("refresh"));
    setText("lbl-fs-dashboard", tr("overview"));
    setText("weather-view-title", tr("weather"));
    setText("lbl-search-title", tr("search_title"));
    setText("lbl-search-sub", tr("search_sub"));
    setText("lbl-weather-search", tr("search"));
    var sInp = byId("weather-search-input");
    if (sInp) {
      sInp.placeholder = tr("search_placeholder");
    }
    setText("lbl-weather-refresh", tr("refresh"));
    setText("lbl-weather-dashboard", tr("overview"));
    setText("lbl-feels", tr("feels_like"));
    setText("lbl-wind", tr("wind"));
    setText("lbl-hum", tr("humidity"));
    setText("lbl-prec", tr("precip"));
    setText("w-daily-title", tr("forecast_5d"));
    setText("radar-card-title", tr("radar_title"));
    setText("radar-fs-title", tr("radar_fs_title"));
    setText("lbl-radar-fs-refresh", tr("refresh"));
    setText("btn-radar-fs-close", tr("close"));
    setText("radio-view-title", tr("radio_title"));
    setText("lbl-radio-dashboard", tr("overview"));
    setText("btn-radio-stop", tr("stop"));
    setText("help-view-title", tr("help_title"));
    setText("lbl-help-refresh", tr("help_refresh"));
    setText("lbl-help-dashboard", tr("overview"));
    setText("help-status-heading", tr("help_status_heading"));
    setText("help-k-server", tr("help_server"));
    setText("help-k-backend", tr("help_backend"));
    setText("help-k-cameras", tr("help_cameras"));
    setText("help-k-ffmpeg", tr("help_ffmpeg"));
    setText("help-k-allowlist", tr("help_allowlist"));
    setText("help-k-uptime", tr("help_uptime"));
    setText("help-lang-heading", tr("help_lang_label"));
    setText("help-req-heading", tr("help_req_heading"));
    setText("help-req-1-title", tr("help_req_1_title"));
    setText("help-req-1-body", tr("help_req_1_body"));
    setText("help-req-2-title", tr("help_req_2_title"));
    setText("help-req-2-body", tr("help_req_2_body"));
    setText("help-req-3-title", tr("help_req_3_title"));
    setText("help-req-3-body", tr("help_req_3_body"));
    setText("help-gestures-heading", tr("help_gestures_heading"));
    setText("help-g-cam", tr("help_g_cam"));
    setText("help-g-weather", tr("help_g_weather"));
    setText("help-g-radio", tr("help_g_radio"));
    setText("offline-title", tr("offline_title"));
    setText("offline-desc", tr("offline_desc"));
    setText("offline-status-msg", tr("offline_status_auto"));
    setText("lbl-offline-retry", tr("offline_retry"));

    var enBtn = byId("btn-lang-en");
    var slBtn = byId("btn-lang-sl");
    if (state.lang === "sl") {
      removeClass(enBtn, "loc-tab-active");
      addClass(slBtn, "loc-tab-active");
    } else {
      addClass(enBtn, "loc-tab-active");
      removeClass(slBtn, "loc-tab-active");
    }

    syncFullscreenChrome();
    syncRadioVisuals();
    updateClock();
  }

  function setLanguage(langCode, persist) {
    var norm = langCode === "sl" ? "sl" : "en";
    state.lang = norm;
    if (persist) {
      try {
        if (window.localStorage) {
          window.localStorage.setItem(STORAGE_LANG_KEY, norm);
        }
      } catch (e) {
        // Ignore storage errors
      }
    }
    applyLanguageStrings();
    if (state.activeView === "dashboard" && state.cameras.length > 0) {
      renderDashboardCameras();
    }
    if (state.weatherEnabled) {
      loadWeatherData(false);
    }
    if (state.activeView === "help") {
      loadHelpHealth();
    }
  }

  function findCameraById(cameraId) {
    var i;
    for (i = 0; i < state.cameras.length; i += 1) {
      if (state.cameras[i].id === cameraId) {
        return state.cameras[i];
      }
    }
    return null;
  }

  function getOnlineCameras() {
    var list = [];
    var i;
    for (i = 0; i < state.cameras.length; i += 1) {
      if (state.cameras[i].is_online) {
        list.push(state.cameras[i]);
      }
    }
    return list;
  }

  function findRadioStationById(stationId) {
    var i;
    for (i = 0; i < state.radioStations.length; i += 1) {
      if (state.radioStations[i].id === stationId) {
        return state.radioStations[i];
      }
    }
    return null;
  }

  function showLiveToast(text) {
    var toast = byId("cam-live-toast");
    if (!toast) {
      return;
    }
    setText("cam-live-toast", text);
    removeClass(toast, "ctrl-hidden");
  }

  function hideLiveToast() {
    addClass(byId("cam-live-toast"), "ctrl-hidden");
  }

  function stopStreamPollTimer() {
    if (state.streamPollTimerId !== null) {
      window.clearInterval(state.streamPollTimerId);
      state.streamPollTimerId = null;
    }
  }

  function stopFallbackSnapshotLoop() {
    if (state.fallbackSnapTimerId !== null) {
      window.clearTimeout(state.fallbackSnapTimerId);
      state.fallbackSnapTimerId = null;
    }
    state.fallbackSnapInFlight = false;
  }

  function stopRadarTimer() {
    if (state.radarTimerId !== null) {
      window.clearInterval(state.radarTimerId);
      state.radarTimerId = null;
    }
  }

  function syncFullscreenChrome() {
    var pill = byId("stage-playback-pill");
    var stepWrap = byId("fs-playback-step");
    var btnHistory = byId("btn-fs-history");
    var btnLive = byId("btn-fs-live");
    var btnRefresh = byId("btn-fs-refresh");

    if (state.playbackActive) {
      removeClass(pill, "ctrl-hidden");
      removeClass(stepWrap, "ctrl-hidden");
      if (state.supportsHistory) {
        removeClass(btnHistory, "ctrl-hidden");
      } else {
        addClass(btnHistory, "ctrl-hidden");
      }
      removeClass(btnLive, "ctrl-hidden");
      addClass(btnRefresh, "ctrl-hidden");
      setText("btn-fs-history", tr("events"));
    } else if (state.historyOpen) {
      addClass(pill, "ctrl-hidden");
      addClass(stepWrap, "ctrl-hidden");
      addClass(btnHistory, "ctrl-hidden");
      removeClass(btnLive, "ctrl-hidden");
      addClass(btnRefresh, "ctrl-hidden");
    } else {
      addClass(pill, "ctrl-hidden");
      addClass(stepWrap, "ctrl-hidden");
      if (state.supportsHistory) {
        removeClass(btnHistory, "ctrl-hidden");
      } else {
        addClass(btnHistory, "ctrl-hidden");
      }
      addClass(btnLive, "ctrl-hidden");
      removeClass(btnRefresh, "ctrl-hidden");
      setText("btn-fs-history", tr("history"));
    }
  }

  function closeHistoryPanel() {
    state.historyOpen = false;
    addClass(byId("cam-history-panel"), "ctrl-hidden");
    syncFullscreenChrome();
  }

  /* ---- Dashboard Live Camera Loops ---- */
  function stopDashboardLiveLoops() {
    state.dashRunToken += 1;
    var key;
    for (key in state.dashTimers) {
      if (state.dashTimers.hasOwnProperty(key)) {
        window.clearTimeout(state.dashTimers[key]);
      }
    }
    state.dashTimers = {};
  }

  function scheduleDashboardCameraFrame(cam, idx, token, delayMs) {
    if (state.activeView !== "dashboard" || token !== state.dashRunToken || !cam.is_online) {
      return;
    }
    state.dashTimers[idx] = window.setTimeout(function () {
      if (state.activeView !== "dashboard" || token !== state.dashRunToken) {
        return;
      }
      var imgEl = byId("dash-thumb-" + idx);
      if (!imgEl) {
        return;
      }
      var url = "/api/cameras/" + encodeURIComponent(cam.id) + "/snapshot?_t=" + new Date().getTime() + "_" + idx;
      var loader = new Image();
      var done = false;
      var guardTimer = null;

      function complete(nextDelay) {
        if (done) {
          return;
        }
        done = true;
        if (guardTimer !== null) {
          window.clearTimeout(guardTimer);
        }
        loader.onload = null;
        loader.onerror = null;
        scheduleDashboardCameraFrame(cam, idx, token, nextDelay);
      }

      loader.onload = function () {
        if (state.activeView === "dashboard" && token === state.dashRunToken) {
          imgEl.src = url;
        }
        complete(DASH_FRAME_DELAY_MS);
      };
      loader.onerror = function () {
        complete(DASH_ERROR_DELAY_MS);
      };
      guardTimer = window.setTimeout(function () {
        complete(DASH_ERROR_DELAY_MS);
      }, DASH_LOAD_TIMEOUT_MS);
      loader.src = url;
    }, delayMs);
  }

  function startDashboardLiveLoops() {
    stopDashboardLiveLoops();
    if (state.activeView !== "dashboard" || !state.cameras.length) {
      return;
    }
    var token = state.dashRunToken;
    var limit = state.cameras.length > 4 ? 4 : state.cameras.length;
    var i;
    for (i = 0; i < limit; i += 1) {
      if (state.cameras[i].is_online) {
        scheduleDashboardCameraFrame(state.cameras[i], i, token, i * DASH_STAGGER_MS);
      }
    }
  }

  /* ---- Radio Player ---- */
  function syncRadioVisuals() {
    var st = state.activeRadioId ? findRadioStationById(state.activeRadioId) : null;
    var eyebrow = byId("radio-status-eyebrow");
    var stopBtn = byId("btn-radio-stop");

    if (st) {
      setText("radio-status-eyebrow", tr(state.radioStateKey));
      addClass(eyebrow, "radio-now-playing");
      setText("radio-now-name", st.name);
      setText("radio-now-sub", st.subtitle + " · " + tr("radio_sub_active"));
      removeClass(stopBtn, "ctrl-hidden");
    } else {
      setText("radio-status-eyebrow", tr("radio_ready"));
      removeClass(eyebrow, "radio-now-playing");
      setText("radio-now-name", tr("radio_pick"));
      setText("radio-now-sub", tr("radio_sub_idle"));
      addClass(stopBtn, "ctrl-hidden");
    }

    var dashPill = byId("dash-radio-pill");
    var dashBtnRadio = byId("btn-dash-radio");
    if (dashPill) {
      if (st) {
        removeClass(dashPill, "ctrl-hidden");
        setText("dash-radio-text", "♪ " + st.name);
      } else {
        addClass(dashPill, "ctrl-hidden");
      }
    }
    if (dashBtnRadio) {
      if (st) {
        addClass(dashBtnRadio, "dash-action-btn-active");
      } else {
        removeClass(dashBtnRadio, "dash-action-btn-active");
      }
    }
    renderRadioStationsGrid();
  }

  function bindRadioAudioEvents() {
    var audio = byId("radio-audio");
    if (!audio || state.radioBound) {
      return;
    }
    state.radioBound = true;
    audio.addEventListener(
      "playing",
      function () {
        state.radioStateKey = "radio_live";
        syncRadioVisuals();
      },
      false
    );
    audio.addEventListener(
      "waiting",
      function () {
        if (state.activeRadioId) {
          state.radioStateKey = "radio_connecting";
          syncRadioVisuals();
        }
      },
      false
    );
    audio.addEventListener(
      "error",
      function () {
        if (state.activeRadioId) {
          state.radioStateKey = "radio_error";
          syncRadioVisuals();
        }
      },
      false
    );
  }

  function stopRadioPlayback() {
    var audio = byId("radio-audio");
    state.activeRadioId = null;
    state.radioStateKey = "radio_ready";
    if (audio) {
      try {
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      } catch (e) {
        // Ignore
      }
    }
    syncRadioVisuals();
  }

  function playRadioStation(stationId) {
    var st = findRadioStationById(stationId);
    var audio = byId("radio-audio");
    if (!st || !audio) {
      return;
    }
    if (state.activeRadioId === stationId) {
      stopRadioPlayback();
      return;
    }
    bindRadioAudioEvents();
    state.activeRadioId = stationId;
    state.radioStateKey = "radio_connecting";
    syncRadioVisuals();

    try {
      audio.pause();
    } catch (e) {
      // Ignore
    }
    audio.src = st.stream_path + "?_t=" + new Date().getTime();
    try {
      audio.load();
      audio.play();
    } catch (e2) {
      state.radioStateKey = "radio_tap_again";
      syncRadioVisuals();
    }
  }

  function stationMonogram(name) {
    var clean = String(name || "FM").replace(/[^A-Za-z0-9 ]/g, "").replace(/^\s+|\s+$/g, "");
    var parts = clean ? clean.split(/\s+/) : [];
    if (parts.length >= 2) {
      return (parts[0].charAt(0) + parts[1].charAt(0)).toUpperCase();
    }
    if (parts.length === 1 && parts[0].length >= 2) {
      return parts[0].substring(0, 2).toUpperCase();
    }
    return "FM";
  }

  function renderRadioStationsGrid() {
    var grid = byId("radio-stations-grid");
    if (!grid) {
      return;
    }
    grid.innerHTML = "";
    var i;
    for (i = 0; i < state.radioStations.length; i += 1) {
      (function (st, idx) {
        var isActive = st.id === state.activeRadioId;
        var card = document.createElement("button");
        card.type = "button";
        card.className =
          "radio-station-card" +
          ((idx + 1) % 3 === 0 ? " radio-station-last" : "") +
          (isActive ? " radio-station-active" : "");

        var tbl = document.createElement("span");
        tbl.className = "radio-st-table";

        var logoCell = document.createElement("span");
        logoCell.className = "radio-st-logo-cell";
        var mono = document.createElement("span");
        mono.className = "radio-st-monogram radio-pal-" + (idx % 6);
        var monoTxt = document.createElement("span");
        monoTxt.className = "radio-st-mono-text";
        monoTxt.appendChild(document.createTextNode(stationMonogram(st.name)));
        mono.appendChild(monoTxt);
        logoCell.appendChild(mono);

        var infoCell = document.createElement("span");
        infoCell.className = "radio-st-info-cell";

        var nm = document.createElement("span");
        nm.className = "radio-st-name";
        nm.appendChild(document.createTextNode(st.name));

        var sub = document.createElement("span");
        sub.className = "radio-st-sub";
        sub.appendChild(document.createTextNode(st.subtitle));

        var badge = document.createElement("span");
        badge.className = "radio-st-badge";
        badge.appendChild(document.createTextNode(isActive ? "■ " + tr("stop") : "▶ " + tr("radio_play_badge")));

        infoCell.appendChild(nm);
        infoCell.appendChild(sub);
        infoCell.appendChild(badge);
        tbl.appendChild(logoCell);
        tbl.appendChild(infoCell);
        card.appendChild(tbl);

        bindFastTap(card, function () {
          playRadioStation(st.id);
        });
        grid.appendChild(card);
      })(state.radioStations[i], i);
    }
  }

  function loadRadioStations() {
    if (!state.radioEnabled) {
      return;
    }
    if (state.radioStations.length > 0) {
      syncRadioVisuals();
      return;
    }
    xhrRequestJson(
      "GET",
      "/api/radio/stations",
      function (data) {
        state.radioStations = data.stations || [];
        syncRadioVisuals();
      },
      function () {
        setText("radio-now-sub", tr("radio_unavailable"));
      }
    );
  }

  /* ---- Weather & Optional Live Radar ---- */
  function weatherIconPath(iconKey) {
    var allowed = { sun: 1, partly: 1, cloud: 1, fog: 1, rain: 1, snow: 1, storm: 1 };
    var key = allowed[iconKey] ? iconKey : "cloud";
    return "/assets/weather/" + key + ".png?v=1.1";
  }

  function updateDashboardWeatherPill() {
    var strip = byId("dash-weather-strip");
    if (!strip) {
      return;
    }
    strip.innerHTML = "";

    var loc = null;
    if (state.selectedLocationId === "custom" && state.customWeatherLocation) {
      loc = state.customWeatherLocation;
    } else if (state.weatherData && state.weatherData.locations && state.weatherData.locations.length) {
      var i;
      loc = state.weatherData.locations[0];
      for (i = 0; i < state.weatherData.locations.length; i += 1) {
        if (state.weatherData.locations[i].id === state.selectedLocationId) {
          loc = state.weatherData.locations[i];
          break;
        }
      }
    }

    var iconCell = document.createElement("span");
    iconCell.className = "dash-wc-icon-cell";
    var ic = document.createElement("img");
    ic.className = "dash-wc-icon";
    ic.src = weatherIconPath(loc ? loc.icon : "cloud");
    ic.alt = loc ? loc.condition : tr("weather");
    iconCell.appendChild(ic);

    var textCell = document.createElement("span");
    textCell.className = "dash-wc-text-cell";
    var lbl = document.createElement("span");
    lbl.className = "dash-wc-label";
    var placeTitle = tr("current_weather");
    if (loc) {
      placeTitle = tr("current_weather") + " · " + (loc.short_name || loc.name);
    }
    lbl.appendChild(document.createTextNode(placeTitle));
    var cond = document.createElement("span");
    cond.className = "dash-wc-cond";
    cond.appendChild(document.createTextNode(loc ? loc.condition : tr("loading")));
    textCell.appendChild(lbl);
    textCell.appendChild(document.createElement("br"));
    textCell.appendChild(cond);

    var tempCell = document.createElement("span");
    tempCell.className = "dash-wc-temp-cell";
    var tempEl = document.createElement("span");
    tempEl.className = "dash-wc-temp";
    tempEl.appendChild(document.createTextNode(loc ? Math.round(loc.temp_c) + "°C" : "--°C"));
    tempCell.appendChild(tempEl);

    strip.appendChild(iconCell);
    strip.appendChild(textCell);
    strip.appendChild(tempCell);
  }

  function setWeatherSearchMsg(msgText) {
    var el = byId("weather-search-msg");
    if (!el) {
      return;
    }
    if (msgText) {
      setText("weather-search-msg", msgText);
      removeClass(el, "ctrl-hidden");
    } else {
      addClass(el, "ctrl-hidden");
    }
  }

  function refreshRadarImage(forceRefresh) {
    if (!state.radarEnabled) {
      return;
    }
    var suffix = forceRefresh ? "refresh=true&_t=" : "_t=";
    var url = "/api/weather/radar?" + suffix + new Date().getTime();
    var img = byId("radar-img");
    if (img) {
      img.src = url;
    }
    var fsImg = byId("radar-fs-img");
    if (fsImg && state.radarFullscreenOpen) {
      fsImg.src = url;
    }
  }

  function openRadarFullscreen() {
    if (!state.radarEnabled) {
      return;
    }
    state.radarFullscreenOpen = true;
    removeClass(byId("radar-fullscreen-modal"), "ctrl-hidden");
    var smallImg = byId("radar-img");
    var fsImg = byId("radar-fs-img");
    if (fsImg) {
      if (smallImg && smallImg.src) {
        fsImg.src = smallImg.src;
      } else {
        refreshRadarImage(false);
      }
    }
  }

  function closeRadarFullscreen() {
    state.radarFullscreenOpen = false;
    addClass(byId("radar-fullscreen-modal"), "ctrl-hidden");
  }

  function searchWeatherPlace(rawQuery) {
    var q = rawQuery ? String(rawQuery).replace(/^\s+|\s+$/g, "") : "";
    if (q.length < 2) {
      setWeatherSearchMsg(tr("search_min_chars"));
      return;
    }
    var inp = byId("weather-search-input");
    if (inp && inp.blur) {
      try {
        inp.blur();
      } catch (e) {
        // Ignore
      }
    }
    setWeatherSearchMsg(tr("searching_place") + ' "' + q + '"...');
    xhrRequestJson(
      "GET",
      "/api/weather/search?q=" + encodeURIComponent(q) + "&lang=" + encodeURIComponent(state.lang),
      function (data) {
        if (data && data.location) {
          state.customWeatherLocation = data.location;
          state.selectedLocationId = "custom";
          state.selectedDayIndex = 0;
          setWeatherSearchMsg("");
          renderWeatherView();
        } else {
          setWeatherSearchMsg(tr("place_not_found"));
        }
      },
      function () {
        setWeatherSearchMsg(tr("place_not_found"));
      }
    );
  }

  function renderWeatherHourlyForSelected(selected) {
    var hRow = byId("w-hourly-row");
    if (!hRow) {
      return;
    }
    hRow.innerHTML = "";
    var daily = selected.daily || [];
    var dayIdx = state.selectedDayIndex;
    if (dayIdx < 0 || dayIdx >= daily.length) {
      dayIdx = 0;
      state.selectedDayIndex = 0;
    }
    var activeDay = daily[dayIdx];
    var hourly = activeDay && activeDay.hourly && activeDay.hourly.length > 0 ? activeDay.hourly : selected.hourly || [];
    var titlePrefix = dayIdx === 0 ? tr("next_hours") + " · " : tr("hourly_for") + " · ";
    setText("w-hourly-title", titlePrefix + (activeDay ? activeDay.day_label : tr("today")));

    var i;
    for (i = 0; i < hourly.length; i += 1) {
      var h = hourly[i];
      var slot = document.createElement("div");
      slot.className = "hourly-slot" + (i === hourly.length - 1 ? " hourly-slot-last" : "");

      var tEl = document.createElement("div");
      tEl.className = "hourly-time";
      tEl.appendChild(document.createTextNode(h.time_label));

      var icEl = document.createElement("img");
      icEl.className = "hourly-icon";
      icEl.src = weatherIconPath(h.icon);
      icEl.alt = h.condition;

      var tmpEl = document.createElement("div");
      tmpEl.className = "hourly-temp";
      tmpEl.appendChild(document.createTextNode(Math.round(h.temp_c) + "°"));

      var rEl = document.createElement("div");
      rEl.className = "hourly-rain";
      rEl.appendChild(document.createTextNode(h.precip_prob + "%"));

      slot.appendChild(tEl);
      slot.appendChild(icEl);
      slot.appendChild(tmpEl);
      slot.appendChild(rEl);
      hRow.appendChild(slot);
    }
  }

  function renderWeatherView() {
    if (!state.weatherData || !state.weatherData.locations || !state.weatherData.locations.length) {
      return;
    }
    var locs = state.weatherData.locations;
    if (!state.selectedLocationId) {
      state.selectedLocationId = locs[0].id;
    }

    var selected = locs[0];
    var i;
    for (i = 0; i < locs.length; i += 1) {
      if (locs[i].id === state.selectedLocationId) {
        selected = locs[i];
      }
    }
    if (state.selectedLocationId === "custom" && state.customWeatherLocation) {
      selected = state.customWeatherLocation;
    }

    // Dynamic location tabs in top header
    var tabsHost = byId("weather-loc-tabs");
    if (tabsHost) {
      tabsHost.innerHTML = "";
      var tabLimit = locs.length > 3 ? 3 : locs.length;
      for (i = 0; i < tabLimit; i += 1) {
        (function (loc) {
          var btn = document.createElement("button");
          btn.type = "button";
          btn.className = "loc-tab-btn" + (loc.id === selected.id ? " loc-tab-active" : "");
          btn.appendChild(document.createTextNode(loc.short_name + " · " + Math.round(loc.temp_c) + "°C"));
          bindFastTap(btn, function () {
            state.selectedLocationId = loc.id;
            setWeatherSearchMsg("");
            renderWeatherView();
          });
          tabsHost.appendChild(btn);
        })(locs[i]);
      }
    }

    var radarCard = byId("radar-card");
    if (state.weatherData.radar_enabled) {
      state.radarEnabled = true;
      removeClass(radarCard, "ctrl-hidden");
      setText("radar-card-title", (state.weatherData.radar_label || tr("radar_title")));
      setText("radar-fs-title", (state.weatherData.radar_label || tr("radar_fs_title")));
    } else {
      state.radarEnabled = false;
      addClass(radarCard, "ctrl-hidden");
    }

    var mainIcon = byId("w-main-icon");
    if (mainIcon) {
      mainIcon.src = weatherIconPath(selected.icon);
      mainIcon.alt = selected.condition;
    }
    setText("w-loc-name", selected.name);
    setText("w-loc-elev", selected.elevation ? tr("elevation_prefix") + " " + selected.elevation : "");
    setText("w-cond", selected.condition);
    setText("w-temp", Math.round(selected.temp_c) + "°");
    setText("w-feels", Math.round(selected.feels_like_c) + "°");
    setText("w-wind", Math.round(selected.wind_kmh) + " km/h");
    setText("w-hum", selected.humidity_pct + "%");
    setText("w-prec", selected.precip_mm + " mm");
    setText("w-updated", tr("updated_prefix") + " " + (state.weatherData.updated_local || "--:--"));

    renderWeatherHourlyForSelected(selected);

    var dList = byId("w-daily-list");
    if (dList) {
      dList.innerHTML = "";
      var daily = selected.daily || [];
      for (i = 0; i < daily.length; i += 1) {
        (function (d, idx) {
          var row = document.createElement("button");
          row.type = "button";
          row.className =
            "daily-row" +
            (idx === daily.length - 1 ? " daily-row-last" : "") +
            (idx === state.selectedDayIndex ? " daily-row-active" : "");

          var dayEl = document.createElement("span");
          dayEl.className = "daily-day";
          dayEl.appendChild(document.createTextNode(d.day_label));

          var icCell = document.createElement("span");
          icCell.className = "daily-icon-cell";
          var icImg = document.createElement("img");
          icImg.className = "daily-icon";
          icImg.src = weatherIconPath(d.icon);
          icImg.alt = d.condition;
          icCell.appendChild(icImg);

          var condEl = document.createElement("span");
          condEl.className = "daily-cond";
          condEl.appendChild(document.createTextNode(d.condition));

          var rainEl = document.createElement("span");
          rainEl.className = "daily-rain";
          rainEl.appendChild(document.createTextNode(d.precip_mm > 0 ? d.precip_mm + " mm" : "-"));

          var tempsEl = document.createElement("span");
          tempsEl.className = "daily-temps";
          tempsEl.appendChild(document.createTextNode(Math.round(d.temp_min_c) + "° / " + Math.round(d.temp_max_c) + "°"));

          row.appendChild(dayEl);
          row.appendChild(icCell);
          row.appendChild(condEl);
          row.appendChild(rainEl);
          row.appendChild(tempsEl);

          bindFastTap(row, function () {
            state.selectedDayIndex = idx;
            renderWeatherView();
          });
          dList.appendChild(row);
        })(daily[i], i);
      }
    }

    var compRow = byId("w-compare-row");
    if (compRow) {
      compRow.innerHTML = "";
      var compLimit = locs.length > 2 ? 2 : locs.length;
      for (i = 0; i < compLimit; i += 1) {
        (function (loc, idx) {
          var cell = document.createElement("div");
          cell.className = "compare-cell " + (idx === 0 ? "compare-cell-left" : "compare-cell-right");
          var card = document.createElement("button");
          card.type = "button";
          card.className = "compare-card" + (loc.id === selected.id ? " compare-card-active" : "");

          var top = document.createElement("span");
          top.className = "compare-top";
          var tCol = document.createElement("span");
          tCol.className = "compare-title-col";
          var nm = document.createElement("span");
          nm.className = "compare-name";
          nm.appendChild(document.createTextNode(loc.name));
          var elv = document.createElement("span");
          elv.className = "compare-elev";
          elv.appendChild(document.createTextNode(loc.elevation || ""));
          tCol.appendChild(nm);
          tCol.appendChild(elv);

          var rCol = document.createElement("span");
          rCol.className = "compare-temp-col";
          var ic = document.createElement("img");
          ic.className = "compare-icon";
          ic.src = weatherIconPath(loc.icon);
          ic.alt = loc.condition;
          var tmp = document.createElement("span");
          tmp.className = "compare-temp";
          tmp.appendChild(document.createTextNode(Math.round(loc.temp_c) + "°"));
          rCol.appendChild(ic);
          rCol.appendChild(tmp);
          top.appendChild(tCol);
          top.appendChild(rCol);

          var sub = document.createElement("span");
          sub.className = "compare-sub";
          sub.appendChild(
            document.createTextNode(
              loc.condition + " · " + tr("wind") + " " + Math.round(loc.wind_kmh) + " km/h · " + tr("humidity") + " " + loc.humidity_pct + "%"
            )
          );

          card.appendChild(top);
          card.appendChild(sub);
          bindFastTap(card, function () {
            state.selectedLocationId = loc.id;
            setWeatherSearchMsg("");
            renderWeatherView();
          });
          cell.appendChild(card);
          compRow.appendChild(cell);
        })(locs[i], i);
      }
    }
  }

  function loadWeatherData(forceRefresh) {
    if (!state.weatherEnabled) {
      return;
    }
    var url = "/api/weather?lang=" + encodeURIComponent(state.lang) + (forceRefresh ? "&refresh=true" : "");
    xhrRequestJson(
      "GET",
      url,
      function (data) {
        state.weatherData = data;
        state.radarEnabled = Boolean(data.radar_enabled);
        updateDashboardWeatherPill();
        if (state.activeView === "weather") {
          renderWeatherView();
          if (state.radarEnabled) {
            refreshRadarImage(forceRefresh);
          }
        }
      },
      function () {
        if (state.activeView === "weather") {
          setText("w-cond", tr("weather_unavailable"));
        }
      }
    );
  }

  /* ---- Fullscreen Pinch-to-Zoom & Pan ---- */
  function clampPanForZoom(scale, px, py) {
    var vp = byId("cam-viewport");
    var w = vp ? vp.offsetWidth : 1004;
    var h = vp ? vp.offsetHeight : 640;
    var maxX = Math.max(0, (w * (scale - 1)) / 2);
    var maxY = Math.max(0, (h * (scale - 1)) / 2);
    var cx = px > maxX ? maxX : px < -maxX ? -maxX : px;
    var cy = py > maxY ? maxY : py < -maxY ? -maxY : py;
    return { x: cx, y: cy };
  }

  function applyStageZoom(scale, px, py) {
    var s = scale < 1.0 ? 1.0 : scale > 4.0 ? 4.0 : scale;
    var clamped = s <= 1.02 ? { x: 0, y: 0 } : clampPanForZoom(s, px, py);
    if (s <= 1.02) {
      s = 1.0;
    }
    state.zoomScale = s;
    state.zoomPanX = clamped.x;
    state.zoomPanY = clamped.y;

    var transformVal =
      s > 1.0
        ? "translate3d(" + Math.round(clamped.x) + "px, " + Math.round(clamped.y) + "px, 0) scale(" + s.toFixed(3) + ")"
        : "";
    var video = byId("cam-hls-video");
    var img = byId("cam-snapshot-img");
    if (video) {
      video.style.webkitTransform = transformVal;
      video.style.transform = transformVal;
    }
    if (img) {
      img.style.webkitTransform = transformVal;
      img.style.transform = transformVal;
    }

    var resetBtn = byId("btn-zoom-reset");
    if (resetBtn) {
      if (s > 1.02) {
        setText("btn-zoom-reset", s.toFixed(1) + "× · " + tr("zoom_reset_suffix"));
        removeClass(resetBtn, "ctrl-hidden");
      } else {
        addClass(resetBtn, "ctrl-hidden");
      }
    }
  }

  function resetStageZoom() {
    applyStageZoom(1.0, 0, 0);
  }

  /* ---- Fullscreen Video & History Playback ---- */
  function pauseVideoForSwitch(fullReset) {
    var video = byId("cam-hls-video");
    state.activePlaylistUrl = null;
    if (!video) {
      return;
    }
    try {
      video.pause();
    } catch (e) {
      // Ignore
    }
    if (fullReset) {
      try {
        video.removeAttribute("src");
        video.load();
      } catch (e2) {
        // Ignore
      }
    }
    addClass(video, "cam-video-hidden");
  }

  function stopLiveStreamOnBackend() {
    stopStreamPollTimer();
    stopFallbackSnapshotLoop();
    pauseVideoForSwitch(true);
    xhrRequestJson("POST", "/api/streams/stop", function () {}, function () {});
  }

  function showStageEmpty(titleText, descText) {
    hideLiveToast();
    removeClass(byId("cam-empty-state"), "cam-empty-hidden");
    addClass(byId("cam-snapshot-img"), "cam-img-hidden");
    addClass(byId("cam-hls-video"), "cam-video-hidden");
    addClass(byId("cam-swipe-overlay"), "ctrl-hidden");
    setText("protect-state-title", titleText);
    setText("protect-state-desc", descText);
  }

  function showStageImage(srcUrl) {
    addClass(byId("cam-empty-state"), "cam-empty-hidden");
    addClass(byId("cam-hls-video"), "cam-video-hidden");
    removeClass(byId("cam-snapshot-img"), "cam-img-hidden");
    removeClass(byId("cam-swipe-overlay"), "ctrl-hidden");
    byId("cam-snapshot-img").src = srcUrl;
  }

  function showInstantPreview(cam) {
    var targetId = cam.id;
    var snapUrl = "/api/cameras/" + encodeURIComponent(targetId) + "/snapshot?_t=" + new Date().getTime();
    showLiveToast(cam.name);
    var loader = new Image();
    loader.onload = function () {
      loader.onload = null;
      loader.onerror = null;
      if (
        state.activeView === "camera" &&
        !state.playbackActive &&
        !state.historyOpen &&
        state.selectedCameraId === targetId &&
        !state.activePlaylistUrl
      ) {
        showStageImage(snapUrl);
      }
    };
    loader.onerror = function () {
      loader.onload = null;
      loader.onerror = null;
    };
    loader.src = snapUrl;
  }

  function startFallbackLiveSnapshot(targetId) {
    stopFallbackSnapshotLoop();
    if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== targetId) {
      return;
    }
    function tick() {
      if (
        state.activeView !== "camera" ||
        state.playbackActive ||
        state.historyOpen ||
        state.selectedCameraId !== targetId ||
        state.fallbackSnapInFlight
      ) {
        return;
      }
      state.fallbackSnapInFlight = true;
      var snapUrl = "/api/cameras/" + encodeURIComponent(targetId) + "/snapshot?_t=" + new Date().getTime();
      var loader = new Image();
      loader.onload = function () {
        state.fallbackSnapInFlight = false;
        loader.onload = null;
        loader.onerror = null;
        if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== targetId) {
          return;
        }
        hideLiveToast();
        showStageImage(snapUrl);
        state.fallbackSnapTimerId = window.setTimeout(tick, FALLBACK_SNAP_DELAY_MS);
      };
      loader.onerror = function () {
        state.fallbackSnapInFlight = false;
        loader.onload = null;
        loader.onerror = null;
        if (state.activeView === "camera" && !state.playbackActive && !state.historyOpen && state.selectedCameraId === targetId) {
          state.fallbackSnapTimerId = window.setTimeout(tick, DASH_ERROR_DELAY_MS);
        }
      };
      loader.src = snapUrl;
    }
    tick();
  }

  function renderFullscreenCameraButtons() {
    var fsDock = byId("fs-camera-buttons");
    var camObj = findCameraById(state.selectedCameraId);
    setText("stage-cam-title", camObj ? camObj.name : "Camera");
    if (!fsDock) {
      return;
    }
    fsDock.innerHTML = "";
    var i;
    for (i = 0; i < state.cameras.length; i += 1) {
      (function (cam) {
        var b = document.createElement("button");
        b.type = "button";
        b.className = "fs-cam-btn" + (cam.id === state.selectedCameraId ? " fs-cam-btn-active" : "");
        var ic = document.createElement("img");
        ic.className = "btn-icon";
        ic.src = "/assets/icons/camera.png";
        ic.alt = "";
        b.appendChild(ic);
        b.appendChild(document.createTextNode(cam.name));
        bindFastTap(b, function () {
          if (state.historyOpen) {
            state.selectedCameraId = cam.id;
            renderFullscreenCameraButtons();
            loadHistoryEventsForSelected();
          } else {
            selectFullscreenCamera(cam.id, false);
          }
        });
        fsDock.appendChild(b);
      })(state.cameras[i]);
    }
  }

  function bindVideoElementEvents() {
    var video = byId("cam-hls-video");
    if (!video || state.videoBound) {
      return;
    }
    state.videoBound = true;
    function tryAutoPlay() {
      if (state.activeView === "camera" && state.activePlaylistUrl && !state.historyOpen) {
        try {
          video.play();
        } catch (e) {
          // Ignore
        }
      }
    }
    video.addEventListener("loadedmetadata", tryAutoPlay, false);
    video.addEventListener("canplay", tryAutoPlay, false);
    video.addEventListener(
      "playing",
      function () {
        state.switchingCamera = false;
        hideLiveToast();
      },
      false
    );
    video.addEventListener(
      "error",
      function () {
        if (state.switchingCamera || state.activeView !== "camera" || state.historyOpen) {
          return;
        }
        if (state.playbackActive) {
          showLiveToast(tr("clip_play_error"));
          return;
        }
        if (state.selectedCameraId) {
          pauseVideoForSwitch(false);
          startFallbackLiveSnapshot(state.selectedCameraId);
        }
      },
      false
    );
  }

  function attachAndPlayMedia(mediaUrl, enableSwipeOverlay) {
    var video = byId("cam-hls-video");
    if (!video) {
      return;
    }
    stopFallbackSnapshotLoop();
    bindVideoElementEvents();
    addClass(byId("cam-empty-state"), "cam-empty-hidden");
    addClass(byId("cam-snapshot-img"), "cam-img-hidden");
    removeClass(video, "cam-video-hidden");
    if (enableSwipeOverlay) {
      removeClass(byId("cam-swipe-overlay"), "ctrl-hidden");
    } else {
      addClass(byId("cam-swipe-overlay"), "ctrl-hidden");
    }
    hideLiveToast();

    if (state.activePlaylistUrl !== mediaUrl) {
      resetStageZoom();
      state.activePlaylistUrl = mediaUrl;
      video.src = mediaUrl;
      try {
        video.load();
      } catch (e) {
        // Ignore
      }
    }
    try {
      video.play();
    } catch (e2) {
      // Ignore
    }
  }

  function pollStreamStatus(expectedCamId) {
    if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== expectedCamId) {
      stopStreamPollTimer();
      return;
    }
    xhrRequestJson(
      "GET",
      "/api/streams/status",
      function (data) {
        if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== expectedCamId) {
          return;
        }
        if (data.active_camera_id && data.active_camera_id !== expectedCamId) {
          return;
        }
        if (data.state === "live" && data.ready && data.playlist_url) {
          stopStreamPollTimer();
          attachAndPlayMedia(data.playlist_url, true);
        } else if (data.state === "reconnecting") {
          showLiveToast(tr("reconnecting"));
        } else if (data.state === "error") {
          stopStreamPollTimer();
          pauseVideoForSwitch(true);
          startFallbackLiveSnapshot(expectedCamId);
        }
      },
      function () {}
    );
  }

  function startLiveStreamForSelected() {
    if (!state.selectedCameraId) {
      return;
    }
    var cam = findCameraById(state.selectedCameraId);
    if (!cam) {
      return;
    }

    state.playbackActive = false;
    closeHistoryPanel();
    stopStreamPollTimer();
    stopFallbackSnapshotLoop();
    state.switchingCamera = true;
    pauseVideoForSwitch(false);
    syncFullscreenChrome();

    if (!cam.is_online) {
      state.switchingCamera = false;
      showStageEmpty(cam.name + " " + tr("camera_offline"), tr("camera_offline_desc"));
      return;
    }

    showInstantPreview(cam);
    var targetId = cam.id;
    xhrRequestJson(
      "POST",
      "/api/streams/" + encodeURIComponent(targetId) + "/start",
      function (data) {
        if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== targetId) {
          return;
        }
        if (data.state === "error") {
          state.switchingCamera = false;
          startFallbackLiveSnapshot(targetId);
          return;
        }
        if (data.ready && data.playlist_url) {
          attachAndPlayMedia(data.playlist_url, true);
          return;
        }
        state.streamPollTimerId = window.setInterval(function () {
          pollStreamStatus(targetId);
        }, 1200);
        pollStreamStatus(targetId);
      },
      function () {
        if (state.activeView !== "camera" || state.playbackActive || state.historyOpen || state.selectedCameraId !== targetId) {
          return;
        }
        state.switchingCamera = false;
        startFallbackLiveSnapshot(targetId);
      }
    );
  }

  function translateSmartType(rawType) {
    var key = String(rawType || "").toLowerCase();
    if (key === "person") {
      return tr("ev_person");
    }
    if (key === "vehicle") {
      return tr("ev_vehicle");
    }
    if (key === "animal") {
      return tr("ev_animal");
    }
    if (key === "package") {
      return tr("ev_package");
    }
    return tr("ev_motion");
  }

  function formatEventLabel(ev) {
    var typeLabel = tr("ev_motion");
    if (ev.smart_types && ev.smart_types.length > 0) {
      typeLabel = translateSmartType(ev.smart_types[0]);
    }
    return typeLabel + " · " + ev.duration_seconds + "s";
  }

  function prepareAndPlayClip(queryParams, toastText) {
    if (!state.selectedCameraId) {
      return;
    }
    var targetId = state.selectedCameraId;
    stopStreamPollTimer();
    stopFallbackSnapshotLoop();
    state.playbackActive = true;
    state.switchingCamera = true;
    closeHistoryPanel();
    pauseVideoForSwitch(false);
    syncFullscreenChrome();
    setText("stage-playback-pill", tr("loading_clip"));
    showLiveToast(toastText || tr("preparing_clip"));

    xhrRequestJson(
      "POST",
      "/api/cameras/" + encodeURIComponent(targetId) + "/playback/prepare?" + queryParams,
      function (data) {
        if (state.activeView !== "camera" || !state.playbackActive || state.selectedCameraId !== targetId) {
          return;
        }
        state.playbackStartMs = data.start_ms || 0;
        state.playbackEndMs = data.end_ms || 0;
        setText("stage-playback-pill", tr("playback") + " · " + (data.time_label || ""));
        attachAndPlayMedia(data.clip_url, true);
      },
      function (errMsg) {
        if (state.activeView !== "camera" || state.selectedCameraId !== targetId) {
          return;
        }
        state.switchingCamera = false;
        setText("stage-playback-pill", tr("no_recording"));
        showStageEmpty(tr("no_recording_title"), errMsg || tr("no_recording_desc"));
      },
      30000
    );
  }

  function stepPlaybackMinutes(deltaMinutes) {
    if (!state.playbackActive || !state.playbackStartMs) {
      return;
    }
    var nowMs = new Date().getTime();
    var nextStart = state.playbackStartMs + deltaMinutes * 60000;
    if (nextStart >= nowMs - 10000) {
      startLiveStreamForSelected();
      return;
    }
    var nextEnd = Math.min(nowMs, nextStart + 60000);
    prepareAndPlayClip(
      "start_ms=" + nextStart + "&end_ms=" + nextEnd,
      deltaMinutes < 0 ? tr("loading_prev_min") : tr("loading_next_min")
    );
  }

  function eventBadgeClass(ev) {
    var raw = ev.smart_types && ev.smart_types.length > 0 ? String(ev.smart_types[0] || "").toLowerCase() : "motion";
    if (raw === "person") {
      return "event-pill event-pill-person";
    }
    if (raw === "animal") {
      return "event-pill event-pill-animal";
    }
    if (raw === "vehicle") {
      return "event-pill event-pill-vehicle";
    }
    if (raw === "package") {
      return "event-pill event-pill-package";
    }
    return "event-pill event-pill-motion";
  }

  function renderHistoryEvents(events) {
    var grid = byId("history-events-grid");
    if (!grid) {
      return;
    }
    grid.innerHTML = "";
    if (!events || events.length === 0) {
      setText("history-status-msg", tr("no_events_24h"));
      return;
    }
    var cam = findCameraById(state.selectedCameraId);
    var camLabel = cam ? cam.name : "Camera";
    setText("history-status-msg", camLabel + " - " + tr("events_header_suffix") + " (" + events.length + "). " + tr("events_tap_hint"));

    var i;
    for (i = 0; i < events.length; i += 1) {
      (function (ev, idx) {
        var card = document.createElement("button");
        card.type = "button";
        card.className = "event-card" + ((idx + 1) % 5 === 0 ? " event-card-last" : "");
        var tb = document.createElement("div");
        tb.className = "event-thumb-box";
        if (ev.has_thumbnail && ev.thumbnail_id) {
          var im = document.createElement("img");
          im.className = "event-thumb-img";
          im.alt = ev.time_label;
          im.src = "/api/cameras/events/thumbnail/" + encodeURIComponent(ev.thumbnail_id);
          tb.appendChild(im);
        }
        var playDot = document.createElement("span");
        playDot.className = "event-play-dot";
        playDot.appendChild(document.createTextNode("▶"));
        tb.appendChild(playDot);
        card.appendChild(tb);

        var meta = document.createElement("span");
        meta.className = "event-meta";
        var tm = document.createElement("span");
        tm.className = "event-time";
        tm.appendChild(document.createTextNode(ev.time_label));
        var badgeCell = document.createElement("span");
        badgeCell.className = "event-badge-cell";
        var pill = document.createElement("span");
        pill.className = eventBadgeClass(ev);
        pill.appendChild(document.createTextNode(formatEventLabel(ev)));
        badgeCell.appendChild(pill);
        meta.appendChild(tm);
        meta.appendChild(badgeCell);
        card.appendChild(meta);

        bindFastTap(card, function () {
          var padStart = Math.max(0, ev.start_ms - 5000);
          var padEnd = ev.end_ms + 5000;
          prepareAndPlayClip("start_ms=" + padStart + "&end_ms=" + padEnd, tr("loading") + " " + ev.time_label);
        });
        grid.appendChild(card);
      })(events[i], i);
    }
  }

  function loadHistoryEventsForSelected() {
    if (!state.selectedCameraId) {
      return;
    }
    var targetId = state.selectedCameraId;
    var grid = byId("history-events-grid");
    if (grid) {
      grid.innerHTML = "";
    }
    setText("history-status-msg", tr("loading_events"));
    xhrRequestJson(
      "GET",
      "/api/cameras/" + encodeURIComponent(targetId) + "/events?hours=24&limit=20",
      function (data) {
        if (!state.historyOpen || state.selectedCameraId !== targetId) {
          return;
        }
        renderHistoryEvents(data.events || []);
      },
      function () {
        if (!state.historyOpen || state.selectedCameraId !== targetId) {
          return;
        }
        setText("history-status-msg", tr("events_load_err"));
      }
    );
  }

  function openHistoryPanel() {
    if (state.activeView !== "camera" || !state.selectedCameraId || !state.supportsHistory) {
      return;
    }
    stopStreamPollTimer();
    stopFallbackSnapshotLoop();
    pauseVideoForSwitch(false);
    state.historyOpen = true;
    removeClass(byId("cam-history-panel"), "ctrl-hidden");
    syncFullscreenChrome();
    loadHistoryEventsForSelected();
  }

  function selectFullscreenCamera(cameraId, forceRestart) {
    if (
      !forceRestart &&
      !state.playbackActive &&
      !state.historyOpen &&
      state.selectedCameraId === cameraId &&
      state.activeView === "camera" &&
      state.activePlaylistUrl
    ) {
      return;
    }
    state.selectedCameraId = cameraId;
    renderFullscreenCameraButtons();
    startLiveStreamForSelected();
  }

  function advanceCameraBy(delta) {
    var pool = getOnlineCameras();
    if (pool.length === 0) {
      pool = state.cameras;
    }
    if (pool.length <= 1) {
      return;
    }
    var idx = 0;
    var i;
    for (i = 0; i < pool.length; i += 1) {
      if (pool[i].id === state.selectedCameraId) {
        idx = i;
        break;
      }
    }
    selectFullscreenCamera(pool[(idx + delta + pool.length) % pool.length].id, false);
  }

  function triggerLivePlayFromTap() {
    var video = byId("cam-hls-video");
    if (state.activePlaylistUrl && video) {
      try {
        video.play();
      } catch (e) {
        // Ignore
      }
    } else if (state.selectedCameraId && !state.playbackActive) {
      startLiveStreamForSelected();
    }
  }

  function bindSwipeNavigation(el) {
    if (!el || !("ontouchstart" in window)) {
      return;
    }
    var mode = "none";
    var startX = 0;
    var startY = 0;
    var lastX = 0;
    var lastY = 0;
    var startTime = 0;
    var lastTapTime = 0;
    var pinchStartDist = 0;
    var pinchStartScale = 1.0;
    var pinchStartPanX = 0;
    var pinchStartPanY = 0;
    var pinchStartMidX = 0;
    var pinchStartMidY = 0;
    var panStartX = 0;
    var panStartY = 0;

    function touchDist(t0, t1) {
      var dx = t1.clientX - t0.clientX;
      var dy = t1.clientY - t0.clientY;
      return Math.sqrt(dx * dx + dy * dy);
    }

    el.addEventListener("gesturestart", function (ev) { if (ev.preventDefault) { ev.preventDefault(); } }, false);
    el.addEventListener("gesturechange", function (ev) { if (ev.preventDefault) { ev.preventDefault(); } }, false);

    el.addEventListener(
      "touchstart",
      function (ev) {
        if (!ev.touches) {
          return;
        }
        if (ev.touches.length === 2) {
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          mode = "pinch";
          pinchStartDist = Math.max(10, touchDist(ev.touches[0], ev.touches[1]));
          pinchStartScale = state.zoomScale;
          pinchStartPanX = state.zoomPanX;
          pinchStartPanY = state.zoomPanY;
          pinchStartMidX = (ev.touches[0].clientX + ev.touches[1].clientX) / 2;
          pinchStartMidY = (ev.touches[0].clientY + ev.touches[1].clientY) / 2;
          return;
        }
        if (ev.touches.length === 1) {
          startX = ev.touches[0].clientX;
          startY = ev.touches[0].clientY;
          lastX = startX;
          lastY = startY;
          startTime = new Date().getTime();
          if (state.zoomScale > 1.02) {
            mode = "pan";
            panStartX = state.zoomPanX;
            panStartY = state.zoomPanY;
          } else {
            mode = "swipe";
          }
        } else {
          mode = "none";
        }
      },
      false
    );

    el.addEventListener(
      "touchmove",
      function (ev) {
        if (!ev.touches) {
          return;
        }
        if (mode === "pinch" && ev.touches.length === 2) {
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          var dist = touchDist(ev.touches[0], ev.touches[1]);
          var midX = (ev.touches[0].clientX + ev.touches[1].clientX) / 2;
          var midY = (ev.touches[0].clientY + ev.touches[1].clientY) / 2;
          applyStageZoom(
            pinchStartScale * (dist / pinchStartDist),
            pinchStartPanX + (midX - pinchStartMidX),
            pinchStartPanY + (midY - pinchStartMidY)
          );
          return;
        }
        if (ev.touches.length !== 1) {
          return;
        }
        lastX = ev.touches[0].clientX;
        lastY = ev.touches[0].clientY;
        var dx = lastX - startX;
        var dy = lastY - startY;
        if (mode === "pan") {
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          applyStageZoom(state.zoomScale, panStartX + dx, panStartY + dy);
          return;
        }
        if (mode === "swipe" && Math.abs(dx) > 18 && Math.abs(dx) > Math.abs(dy) * 1.2 && ev.preventDefault) {
          ev.preventDefault();
        }
      },
      false
    );

    el.addEventListener(
      "touchend",
      function (ev) {
        if (mode === "pinch") {
          if (!ev.touches || ev.touches.length === 0) {
            mode = "none";
          }
          return;
        }
        if (mode === "none") {
          return;
        }
        var activeMode = mode;
        mode = "none";
        var dx = lastX - startX;
        var dy = lastY - startY;
        var elapsed = new Date().getTime() - startTime;

        if (activeMode === "swipe" && !state.playbackActive && Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.2 && elapsed < 900) {
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          advanceCameraBy(dx < 0 ? 1 : -1);
          return;
        }
        if (Math.abs(dx) < 14 && Math.abs(dy) < 14 && elapsed < 400) {
          if (ev.preventDefault) {
            ev.preventDefault();
          }
          var nowMs = new Date().getTime();
          if (nowMs - lastTapTime < 340) {
            lastTapTime = 0;
            if (state.zoomScale > 1.05) {
              resetStageZoom();
            } else {
              applyStageZoom(2.4, 0, 0);
            }
            return;
          }
          lastTapTime = nowMs;
          if (state.activeView === "camera") {
            triggerLivePlayFromTap();
          }
        }
      },
      false
    );
  }

  /* ---- Dynamic Help Health Fetch ---- */
  function loadHelpHealth(isInitialBoot) {
    xhrRequestJson(
      "GET",
      "/api/health",
      function (data, elapsedMs) {
        state.supportsHistory = Boolean(data.supports_history);
        state.weatherEnabled = data.weather_enabled !== false;
        state.radarEnabled = Boolean(data.radar_enabled);
        state.radioEnabled = data.radio_enabled !== false;

        if (isInitialBoot) {
          var savedLang = null;
          try {
            savedLang = window.localStorage ? window.localStorage.getItem(STORAGE_LANG_KEY) : null;
          } catch (e) {
            savedLang = null;
          }
          state.lang = savedLang === "sl" || savedLang === "en" ? savedLang : data.lang || "en";
          applyLanguageStrings();
          if (state.weatherEnabled) {
            loadWeatherData(false);
          }
          if (state.radioEnabled) {
            loadRadioStations();
          }
        }

        setText("help-server-val", data.server_url || window.location.host);
        setText("help-backend-val", tr("status_ok") + " (" + elapsedMs + " ms)");
        var srcLabel = data.camera_source === "rtsp" ? "Generic RTSP" : "UniFi Protect";
        setText("help-cameras-val", srcLabel + " (" + (data.camera_count || 0) + ")");
        setText("help-ffmpeg-val", data.ffmpeg_available ? tr("status_ready") : tr("status_missing"));
        setText("help-allowlist-val", data.allowlist_enabled ? tr("allowlist_on") : tr("allowlist_off"));
        setText("help-uptime-val", formatUptime(data.uptime_seconds));
      },
      function () {
        setText("help-backend-val", tr("status_offline"));
      }
    );
  }

  /* ---- Navigation ---- */
  function switchView(viewName) {
    var views = ["dashboard", "camera", "weather", "radio", "help"];
    var i;
    var previousView = state.activeView;
    state.activeView = viewName;

    if (viewName === "camera") {
      addClass(document.body, "protect-fullscreen");
    } else {
      removeClass(document.body, "protect-fullscreen");
    }

    for (i = 0; i < views.length; i += 1) {
      var panel = byId("view-" + views[i]);
      if (views[i] === viewName) {
        addClass(panel, "view-active");
      } else {
        removeClass(panel, "view-active");
      }
    }

    if (previousView === "camera" && viewName !== "camera") {
      state.playbackActive = false;
      resetStageZoom();
      closeHistoryPanel();
      stopLiveStreamOnBackend();
    }
    if (viewName !== "weather") {
      stopRadarTimer();
      closeRadarFullscreen();
    }
    if (viewName === "dashboard") {
      loadDashboardData(false);
    } else {
      stopDashboardLiveLoops();
    }
    if (viewName === "camera") {
      if (state.activeRadioId) {
        stopRadioPlayback();
      }
      renderFullscreenCameraButtons();
      startLiveStreamForSelected();
    }
    if (viewName === "weather") {
      if (state.weatherData) {
        renderWeatherView();
      } else {
        loadWeatherData(false);
      }
      if (state.radarEnabled) {
        refreshRadarImage(false);
        stopRadarTimer();
        state.radarTimerId = window.setInterval(function () {
          refreshRadarImage(false);
        }, RADAR_REFRESH_MS);
      }
    }
    if (viewName === "radio") {
      loadRadioStations();
    }
    if (viewName === "help") {
      loadHelpHealth(false);
    }
  }

  function openCameraFullscreen(cameraId) {
    if (cameraId) {
      state.selectedCameraId = cameraId;
    } else if (!state.selectedCameraId && state.cameras.length > 0) {
      state.selectedCameraId = state.cameras[0].id;
    }
    switchView("camera");
  }

  function makeDashActionCell(iconPath, labelText, btnId, extraClass, onTap) {
    var cell = document.createElement("div");
    cell.className = "dash-action-cell" + (extraClass ? " " + extraClass : "");
    var btn = document.createElement("button");
    btn.type = "button";
    if (btnId) {
      btn.id = btnId;
    }
    btn.className = "dash-action-btn" + (btnId === "btn-dash-radio" && state.activeRadioId ? " dash-action-btn-active" : "");
    var ic = document.createElement("img");
    ic.className = "dash-act-icon";
    ic.src = iconPath;
    ic.alt = "";
    btn.appendChild(ic);
    btn.appendChild(document.createTextNode(labelText));
    bindFastTap(btn, onTap);
    cell.appendChild(btn);
    return cell;
  }

  function buildDashboardClockCard() {
    var card = document.createElement("div");
    card.className = "card dash-clock-card";
    var inner = document.createElement("div");
    inner.className = "dash-clock-inner";

    var clk = document.createElement("div");
    clk.id = "dash-clock-time";
    clk.className = "dash-clock-big";
    clk.appendChild(document.createTextNode("--:--:--"));
    inner.appendChild(clk);

    var dt = document.createElement("div");
    dt.id = "dash-clock-date";
    dt.className = "dash-date-big";
    dt.appendChild(document.createTextNode("---"));
    inner.appendChild(dt);

    if (state.weatherEnabled) {
      var wCard = document.createElement("div");
      wCard.id = "dash-weather-strip";
      wCard.className = "dash-weather-card";
      bindFastTap(wCard, function () {
        switchView("weather");
      });
      inner.appendChild(wCard);
    }

    var rWrap = document.createElement("div");
    var rPill = document.createElement("span");
    rPill.id = "dash-radio-pill";
    rPill.className = "dash-radio-pill" + (state.activeRadioId ? "" : " ctrl-hidden");
    var rText = document.createElement("span");
    rText.id = "dash-radio-text";
    var activeSt = state.activeRadioId ? findRadioStationById(state.activeRadioId) : null;
    rText.appendChild(document.createTextNode(activeSt ? "♪ " + activeSt.name : ""));
    var rStop = document.createElement("span");
    rStop.className = "dash-radio-stop";
    rStop.appendChild(document.createTextNode(tr("stop")));
    bindFastTap(rStop, function () {
      stopRadioPlayback();
    });
    rPill.appendChild(rText);
    rPill.appendChild(rStop);
    rWrap.appendChild(rPill);
    inner.appendChild(rWrap);

    var act = document.createElement("div");
    act.className = "dash-tile-actions";
    var actionCount = 0;

    if (state.weatherEnabled) {
      act.appendChild(
        makeDashActionCell("/assets/icons/weather.png", tr("weather"), null, actionCount === 0 ? "dash-action-cell-first" : "", function () {
          switchView("weather");
        })
      );
      actionCount += 1;
    }

    if (state.radioEnabled) {
      act.appendChild(
        makeDashActionCell("/assets/icons/radio.png", tr("radio"), "btn-dash-radio", actionCount === 0 ? "dash-action-cell-first" : "", function () {
          switchView("radio");
        })
      );
      actionCount += 1;
    }

    act.appendChild(
      makeDashActionCell("/assets/icons/refresh.png", tr("refresh"), null, actionCount === 0 ? "dash-action-cell-first" : "", function () {
        loadDashboardData(true);
        loadWeatherData(true);
      })
    );
    actionCount += 1;

    act.appendChild(
      makeDashActionCell("/assets/icons/help.png", "?", null, "dash-action-cell-last", function () {
        switchView("help");
      })
    );

    inner.appendChild(act);
    card.appendChild(inner);
    return card;
  }

  function buildDashboardCamCard(cam, idx) {
    var cardBtn = document.createElement("button");
    cardBtn.type = "button";
    cardBtn.className = "dash-cam-card";

    var thumbBox = document.createElement("div");
    thumbBox.className = "dash-cam-thumb-box";
    var thumbCell = document.createElement("div");
    thumbCell.className = "dash-cam-thumb-cell";
    var img = document.createElement("img");
    img.id = "dash-thumb-" + idx;
    img.className = "dash-cam-thumb";
    img.alt = cam.name;
    thumbCell.appendChild(img);
    thumbBox.appendChild(thumbCell);

    var pill = document.createElement("span");
    pill.className = "dash-cam-pill";
    var dot = document.createElement("span");
    dot.className = "cam-dot " + (cam.is_online ? "cam-dot-online" : "cam-dot-offline");
    var nm = document.createElement("span");
    nm.className = "dash-cam-name";
    nm.appendChild(document.createTextNode(cam.name));
    pill.appendChild(dot);
    pill.appendChild(nm);
    thumbBox.appendChild(pill);

    cardBtn.appendChild(thumbBox);
    bindFastTap(cardBtn, function () {
      openCameraFullscreen(cam.id);
    });
    return cardBtn;
  }

  function renderDashboardCameras() {
    var grid = byId("dash-cam-grid");
    if (!grid) {
      return;
    }
    grid.innerHTML = "";

    var tiles = [];
    var limit = state.cameras.length > 4 ? 4 : state.cameras.length;
    var i;
    for (i = 0; i < limit; i += 1) {
      tiles.push(buildDashboardCamCard(state.cameras[i], i));
    }
    if (tiles.length < 4) {
      tiles.push(buildDashboardClockCard());
    }

    var r;
    for (r = 0; r < tiles.length; r += 2) {
      var row = document.createElement("div");
      row.className = "dash-row";
      var c1 = document.createElement("div");
      c1.className = "dash-cell dash-cell-left";
      c1.appendChild(tiles[r]);
      row.appendChild(c1);
      var c2 = document.createElement("div");
      c2.className = "dash-cell dash-cell-right";
      if (r + 1 < tiles.length) {
        c2.appendChild(tiles[r + 1]);
      }
      row.appendChild(c2);
      grid.appendChild(row);
    }

    updateClock();
    updateDashboardWeatherPill();
    startDashboardLiveLoops();
  }

  function showOfflineOverlay(statusText) {
    var ov = byId("offline-overlay");
    if (!ov) {
      return;
    }
    state.serverOffline = true;
    stopDashboardLiveLoops();
    stopStreamPollTimer();
    stopFallbackSnapshotLoop();
    if (statusText) {
      setText("offline-status-msg", statusText);
    }
    removeClass(ov, "ctrl-hidden");
    scheduleHealthCheck(5000);
  }

  function hideOfflineOverlay() {
    var wasOffline = state.serverOffline;
    state.serverOffline = false;
    state.healthFailures = 0;
    addClass(byId("offline-overlay"), "ctrl-hidden");
    scheduleHealthCheck(10000);
    if (wasOffline) {
      loadHelpHealth(false);
      if (state.weatherEnabled) {
        loadWeatherData(false);
      }
      if (state.radioEnabled) {
        loadRadioStations();
      }
      if (state.activeView === "dashboard") {
        loadDashboardData(false);
      } else if (state.activeView === "camera" && state.selectedCameraId) {
        startLiveStreamForSelected();
      }
    }
  }

  function scheduleHealthCheck(delayMs) {
    if (state.healthTimerId !== null) {
      window.clearTimeout(state.healthTimerId);
      state.healthTimerId = null;
    }
    state.healthTimerId = window.setTimeout(function () {
      checkServerHealth(false);
    }, delayMs);
  }

  function checkServerHealth(manualRetry) {
    if (manualRetry) {
      setText("offline-status-msg", tr("offline_status_checking"));
    }
    xhrRequestJson(
      "GET",
      "/api/health",
      function () {
        hideOfflineOverlay();
      },
      function () {
        state.healthFailures += 1;
        if (manualRetry || state.serverOffline || state.healthFailures >= 2 || state.cameras.length === 0) {
          showOfflineOverlay(tr("offline_status_auto"));
        } else {
          scheduleHealthCheck(5000);
        }
      },
      4500
    );
  }

  function bindAppCacheAutoUpdate() {
    if (!window.applicationCache) {
      return;
    }
    try {
      window.applicationCache.addEventListener(
        "updateready",
        function () {
          try {
            if (window.applicationCache.status === window.applicationCache.UPDATEREADY) {
              window.applicationCache.swapCache();
              window.location.reload();
            }
          } catch (e) {
            // Ignore swap errors
          }
        },
        false
      );
    } catch (e2) {
      // Ignore AppCache listener errors
    }
  }

  function loadDashboardData(forceRefresh) {
    var method = forceRefresh ? "POST" : "GET";
    var url = forceRefresh ? "/api/cameras/refresh" : "/api/cameras";
    xhrRequestJson(
      method,
      url,
      function (data) {
        state.cameras = data.cameras || [];
        state.supportsHistory = Boolean(data.supports_history);
        if (!state.selectedCameraId && state.cameras.length > 0) {
          state.selectedCameraId = state.cameras[0].id;
        }
        if (state.activeView === "dashboard") {
          renderDashboardCameras();
        }
      },
      function () {
        if (state.activeView === "dashboard") {
          renderDashboardCameras();
        }
        checkServerHealth(false);
      }
    );
  }

  function updateClock() {
    var now = new Date();
    var hours = pad2(now.getHours());
    var mins = pad2(now.getMinutes());
    var secs = pad2(now.getSeconds());
    var d = dict();
    var daysShort = d.days_short || ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    var daysFull = d.days_full || ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
    var monthsFull = d.months_full || [
      "January", "February", "March", "April", "May", "June",
      "July", "August", "September", "October", "November", "December"
    ];

    var shortDate =
      state.lang === "sl"
        ? daysShort[now.getDay()] + ", " + now.getDate() + ". " + (now.getMonth() + 1) + "."
        : daysShort[now.getDay()] + ", " + monthsFull[now.getMonth()].slice(0, 3) + " " + now.getDate();
    var fullDate =
      state.lang === "sl"
        ? daysFull[now.getDay()] + ", " + now.getDate() + ". " + monthsFull[now.getMonth()] + " " + now.getFullYear()
        : daysFull[now.getDay()] + ", " + monthsFull[now.getMonth()] + " " + now.getDate() + ", " + now.getFullYear();

    setText("stage-fs-clock", hours + ":" + mins + " · " + shortDate);
    setText("weather-clock", hours + ":" + mins);
    setText("radar-fs-clock", hours + ":" + mins);
    setText("radio-clock", hours + ":" + mins);
    setText("help-clock", hours + ":" + mins);
    setText("dash-clock-time", hours + ":" + mins + ":" + secs);
    setText("dash-clock-date", fullDate);
    setText("offline-clock", hours + ":" + mins + ":" + secs);
  }

  function bindEvents() {
    bindFastTap(byId("btn-fs-history"), function () {
      if (state.historyOpen) {
        startLiveStreamForSelected();
      } else {
        openHistoryPanel();
      }
    });
    bindFastTap(byId("btn-fs-live"), startLiveStreamForSelected);
    bindFastTap(byId("btn-pb-prev"), function () { stepPlaybackMinutes(-1); });
    bindFastTap(byId("btn-pb-next"), function () { stepPlaybackMinutes(1); });
    bindFastTap(byId("btn-fs-refresh"), function () {
      if (state.selectedCameraId) {
        pauseVideoForSwitch(true);
        selectFullscreenCamera(state.selectedCameraId, true);
      }
    });
    bindFastTap(byId("btn-fs-dashboard"), function () { switchView("dashboard"); });
    bindFastTap(byId("btn-zoom-reset"), resetStageZoom);

    var searchForm = byId("weather-search-form");
    if (searchForm) {
      searchForm.onsubmit = function (ev) {
        if (ev && ev.preventDefault) {
          ev.preventDefault();
        }
        var inp = byId("weather-search-input");
        searchWeatherPlace(inp ? inp.value : "");
        return false;
      };
    }
    bindFastTap(byId("btn-weather-search"), function () {
      var inp = byId("weather-search-input");
      searchWeatherPlace(inp ? inp.value : "");
    });
    bindFastTap(byId("btn-weather-refresh"), function () {
      loadWeatherData(true);
      refreshRadarImage(true);
    });
    bindFastTap(byId("btn-weather-dashboard"), function () { switchView("dashboard"); });
    bindFastTap(byId("radar-open-trigger"), openRadarFullscreen);
    bindFastTap(byId("btn-radar-fs-close"), closeRadarFullscreen);
    bindFastTap(byId("radar-fs-body"), closeRadarFullscreen);
    bindFastTap(byId("btn-radar-fs-refresh"), function () { refreshRadarImage(true); });

    bindFastTap(byId("btn-radio-stop"), stopRadioPlayback);
    bindFastTap(byId("btn-radio-dashboard"), function () { switchView("dashboard"); });

    bindFastTap(byId("btn-help-refresh"), function () { loadHelpHealth(false); });
    bindFastTap(byId("btn-help-dashboard"), function () { switchView("dashboard"); });
    bindFastTap(byId("btn-lang-en"), function () { setLanguage("en", true); });
    bindFastTap(byId("btn-lang-sl"), function () { setLanguage("sl", true); });
    bindFastTap(byId("btn-offline-retry"), function () { checkServerHealth(true); });

    var buttons = document.getElementsByTagName("button");
    var i;
    for (i = 0; i < buttons.length; i += 1) {
      (function (btn) {
        var minsAttr = btn.getAttribute("data-jump-min");
        if (!minsAttr) {
          return;
        }
        bindFastTap(btn, function () {
          var mins = parseInt(minsAttr, 10);
          if (!isNaN(mins) && mins > 0) {
            prepareAndPlayClip("minutes_ago=" + mins + "&duration=60", tr("jumping_back_prefix") + " " + mins + "m...");
          }
        });
      })(buttons[i]);
    }
    bindSwipeNavigation(byId("cam-swipe-overlay"));
  }

  function detectStandaloneLayout() {
    var isStandalone = Boolean(window.navigator && window.navigator.standalone);
    var tallViewport = window.innerHeight && window.innerHeight >= 700;
    if (isStandalone || tallViewport) {
      addClass(document.body, "standalone-app");
      var video = byId("cam-hls-video");
      if (video) {
        video.setAttribute("width", "1004");
        video.setAttribute("height", "642");
      }
    }
  }

  function init() {
    detectStandaloneLayout();
    bindAppCacheAutoUpdate();
    bindEvents();
    applyLanguageStrings();
    loadHelpHealth(true);
    loadDashboardData(false);
    scheduleHealthCheck(8000);
    window.setInterval(updateClock, 1000);
    window.setInterval(function () {
      loadWeatherData(false);
    }, WEATHER_REFRESH_MS);
  }

  if (document.readyState === "complete" || document.readyState === "interactive") {
    init();
  } else {
    window.onload = init;
  }
})();
