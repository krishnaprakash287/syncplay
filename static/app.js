(() => {
  "use strict";

  const dom = {
    searchForm: document.getElementById("search-form"),
    searchInput: document.getElementById("search-input"),
    searchBtn: document.getElementById("search-btn"),
    globalError: document.getElementById("global-error"),
    globalErrorText: document.getElementById("global-error-text"),
    globalErrorDismiss: document.getElementById("global-error-dismiss"),
    tabResults: document.getElementById("tab-results"),
    tabQueue: document.getElementById("tab-queue"),
    panelResults: document.getElementById("panel-results"),
    panelQueue: document.getElementById("panel-queue"),
    resultsCount: document.getElementById("results-count"),
    queueCount: document.getElementById("queue-count"),
    resultsList: document.getElementById("results-list"),
    queueList: document.getElementById("queue-list"),
    showAllApis: document.getElementById("show-all-apis"),
    refreshBtn: document.getElementById("refresh-btn"),
    resyncBtn: document.getElementById("resync-btn"),
    autoSyncBtn: document.getElementById("auto-sync-btn"),
    micSelect: document.getElementById("mic-select"),
    syncReport: document.getElementById("sync-report"),
    devicesList: document.getElementById("devices-list"),
    nowTitle: document.getElementById("now-title"),
    nowArtists: document.getElementById("now-artists"),
    activeOutputsBadge: document.getElementById("active-outputs-badge"),
    timePos: document.getElementById("time-pos"),
    timeDur: document.getElementById("time-dur"),
    seekSlider: document.getElementById("seek-slider"),
    prevBtn: document.getElementById("prev-btn"),
    toggleBtn: document.getElementById("toggle-btn"),
    iconPlay: document.getElementById("toggle-icon-play"),
    iconPause: document.getElementById("toggle-icon-pause"),
    stopBtn: document.getElementById("stop-btn"),
    nextBtn: document.getElementById("next-btn"),
    statusText: document.getElementById("status-text"),
    masterVolSlider: document.getElementById("master-vol-slider"),
    masterVolLabel: document.getElementById("master-vol-label"),
  };

  const maxDelayMs = Number(dom.devicesList.dataset.maxDelay || 1000);
  const state = {
    isSeeking: false,
    isDraggingMaster: false,
    lastQueueKey: "",
    duration: 0,
    deviceEls: new Map(),
    delayTimers: new Map(),
    volumeTimers: new Map(),
    masterTimer: null,
  };

  const cloud = {
    enabled: false,
    player: null,
    ready: false,
    pendingVideoId: null,
    queue: [],
    index: -1,
    volume: 85,
  };

  function getBrowserDeviceName() {
    const ua = navigator.userAgent || "";
    const os = /Android/i.test(ua)
      ? "Android"
      : /iPhone/i.test(ua)
        ? "iPhone"
        : /iPad/i.test(ua)
          ? "iPad"
          : /Windows/i.test(ua)
            ? "Windows"
            : /Macintosh|Mac OS/i.test(ua)
              ? "macOS"
              : /Linux/i.test(ua)
                ? "Linux"
                : "Device";

    const browser = /Edg\//i.test(ua)
      ? "Edge"
      : /Chrome|CriOS/i.test(ua)
        ? "Chrome"
        : /Firefox|FxiOS/i.test(ua)
          ? "Firefox"
          : /Safari/i.test(ua)
            ? "Safari"
            : "Web Browser";

    return `This Web Browser (${browser} on ${os})`;
  }

  function updateMediaSession(track, isPlaying) {
    if (!("mediaSession" in navigator)) return;
    if (track) {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title || "Untitled",
        artist: track.artists || "Unknown Artist",
        album: track.album || "SyncPlay",
      });
      navigator.mediaSession.playbackState = isPlaying ? "playing" : "paused";
    } else {
      navigator.mediaSession.playbackState = "none";
    }
  }

  function bindMediaSessionControls() {
    if (!("mediaSession" in navigator)) return;
    const safeHandler = (action, fn) => {
      try {
        navigator.mediaSession.setActionHandler(action, fn);
      } catch {
        // Unsupported action on this browser
      }
    };
    safeHandler("play", () => {
      if (cloud.player && cloud.ready) {
        cloud.player.playVideo();
        syncCloudUi();
      }
    });
    safeHandler("pause", () => {
      if (cloud.player && cloud.ready) {
        cloud.player.pauseVideo();
        syncCloudUi();
      }
    });
    safeHandler("previoustrack", () => {
      if (cloud.queue.length) cloudPlayIndex(Math.max(0, cloud.index - 1));
    });
    safeHandler("nexttrack", () => {
      if (cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
    });
    safeHandler("seekto", (details) => {
      if (cloud.player && cloud.ready && typeof details.seekTime === "number") {
        cloud.player.seekTo(details.seekTime, true);
        syncCloudUi();
      }
    });
  }

  function renderCurrentBrowserCard() {
    dom.devicesList.replaceChildren();
    const card = document.createElement("article");
    card.className = "device-card is-enabled";

    const head = document.createElement("div");
    head.className = "device-head";

    const nameSpan = document.createElement("span");
    nameSpan.className = "body-4 truncate";
    nameSpan.textContent = getBrowserDeviceName();

    const badges = document.createElement("div");
    badges.className = "device-badges";

    const activeBadge = document.createElement("span");
    activeBadge.className = "badge badge-accent caption-4";
    activeBadge.textContent = "Listening on";

    const sysBadge = document.createElement("span");
    sysBadge.className = "badge caption-4";
    sysBadge.textContent = "System earbuds / speaker";

    badges.append(activeBadge, sysBadge);
    head.append(nameSpan, badges);
    card.append(head);
    dom.devicesList.appendChild(card);
  }

  async function loadBrowserDevices(askPermission = false) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      renderCurrentBrowserCard();
      return;
    }

    try {
      if (askPermission && navigator.mediaDevices.getUserMedia) {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((t) => t.stop());
      }

      const all = await navigator.mediaDevices.enumerateDevices();
      const outputs = all.filter((d) => d.kind === "audiooutput");
      const hasLabels = outputs.some((d) => Boolean(d.label));

      if (!outputs.length || !hasLabels) {
        renderCurrentBrowserCard();
        return;
      }

      dom.devicesList.replaceChildren();
      const frag = document.createDocumentFragment();
      outputs.forEach((dev, idx) => {
        const isDefault = dev.deviceId === "default" || idx === 0;
        const card = document.createElement("article");
        card.className = isDefault ? "device-card is-enabled" : "device-card";

        const head = document.createElement("div");
        head.className = "device-head";

        const nameSpan = document.createElement("span");
        nameSpan.className = "body-4 truncate";
        nameSpan.textContent = dev.label || `Audio Output ${idx + 1}`;

        const badges = document.createElement("div");
        badges.className = "device-badges";

        if (isDefault) {
          const b = document.createElement("span");
          b.className = "badge badge-accent caption-4";
          b.textContent = "Listening on";
          badges.appendChild(b);
        }

        const apiBadge = document.createElement("span");
        apiBadge.className = "badge caption-4";
        apiBadge.textContent = "Browser";
        badges.appendChild(apiBadge);

        head.append(nameSpan, badges);
        card.append(head);
        frag.appendChild(card);
      });
      dom.devicesList.appendChild(frag);
    } catch {
      renderCurrentBrowserCard();
    }
  }

  function initCloudPlayer() {
    if (cloud.player || !window.YT || !window.YT.Player) {
      return;
    }
    cloud.player = new window.YT.Player("yt-cloud-player", {
      height: "0",
      width: "0",
      playerVars: { autoplay: 1, controls: 0, playsinline: 1 },
      events: {
        onReady: () => {
          cloud.ready = true;
          cloud.player.setVolume(cloud.volume);
          if (cloud.pendingVideoId) {
            cloud.player.loadVideoById(cloud.pendingVideoId);
            cloud.pendingVideoId = null;
          }
        },
        onStateChange: (ev) => {
          if (!cloud.enabled) return;
          if (ev.data === window.YT.PlayerState.ENDED) {
            cloudPlayIndex(cloud.index + 1);
          }
          syncCloudUi();
        },
        onError: () => {
          if (!cloud.enabled) return;
          showError("This track is blocked from browser embed playback. Skipping to next...");
          cloudPlayIndex(cloud.index + 1);
        },
      },
    });
  }

  window.onYouTubeIframeAPIReady = () => {
    if (cloud.enabled) {
      initCloudPlayer();
    }
  };

  function cloudPlayIndex(idx) {
    if (idx < 0 || idx >= cloud.queue.length) return;
    cloud.index = idx;
    const track = cloud.queue[idx];
    initCloudPlayer();
    if (cloud.player && cloud.ready) {
      cloud.player.loadVideoById(track.video_id);
      cloud.player.setVolume(cloud.volume);
    } else {
      cloud.pendingVideoId = track.video_id;
    }
    syncCloudUi();
  }

  async function cloudPlayTrack(track) {
    cloud.queue = [track];
    cloud.index = 0;
    switchTab("queue");
    cloudPlayIndex(0);
    try {
      const radio = await apiJson(`/api/radio?video_id=${encodeURIComponent(track.video_id)}`);
      if (cloud.queue[0] && cloud.queue[0].video_id === track.video_id) {
        cloud.queue = [track, ...(radio.tracks || [])];
        syncCloudUi();
      }
    } catch {
      // Keep playing single track if radio fails
    }
  }

  function syncCloudUi() {
    if (!cloud.enabled) return;
    const track = cloud.queue[cloud.index] || null;
    let pos = 0;
    let dur = track ? Number(track.duration_seconds) || 0 : 0;
    let playing = false;
    if (cloud.player && cloud.ready) {
      pos = Number(cloud.player.getCurrentTime?.() || 0);
      const ytDur = Number(cloud.player.getDuration?.() || 0);
      if (ytDur > 0) dur = ytDur;
      playing = cloud.player.getPlayerState?.() === window.YT?.PlayerState?.PLAYING;
    }
    applyState({
      status: track
        ? playing
          ? `Playing '${track.title}' (Online)`
          : `Paused '${track.title}'`
        : "Online player ready",
      error: "",
      is_active: Boolean(track),
      is_playing: playing,
      current_track: track,
      current_index: cloud.index,
      queue: cloud.queue,
      position: pos,
      duration: dur,
      master_volume: cloud.volume / 100,
      enabled_devices: [0],
      device_errors: {},
    });
    updateMediaSession(track, playing);
  }

  function enableCloudMode() {
    if (cloud.enabled) return;
    cloud.enabled = true;
    initCloudPlayer();
    bindMediaSessionControls();
    if (dom.refreshBtn) dom.refreshBtn.disabled = false;
    if (dom.resyncBtn) dom.resyncBtn.disabled = true;
    if (dom.autoSyncBtn) dom.autoSyncBtn.disabled = true;
    renderCurrentBrowserCard();
    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
      navigator.mediaDevices.addEventListener("devicechange", () => {
        if (cloud.enabled) loadBrowserDevices(false);
      });
    }
    syncCloudUi();
  }

  function fmtTime(seconds) {
    const sec = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const ss = String(s).padStart(2, "0");
    if (h > 0) {
      return `${h}:${String(m).padStart(2, "0")}:${ss}`;
    }
    return `${m}:${ss}`;
  }

  function showError(message) {
    if (!message) {
      dom.globalError.classList.add("is-hidden");
      dom.globalErrorText.textContent = "";
      return;
    }
    dom.globalErrorText.textContent = message;
    dom.globalError.classList.remove("is-hidden");
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function switchTab(target) {
    const isResults = target === "results";
    dom.tabResults.classList.toggle("is-active", isResults);
    dom.tabResults.setAttribute("aria-selected", String(isResults));
    dom.panelResults.classList.toggle("is-hidden", !isResults);

    dom.tabQueue.classList.toggle("is-active", !isResults);
    dom.tabQueue.setAttribute("aria-selected", String(!isResults));
    dom.panelQueue.classList.toggle("is-hidden", isResults);
  }

  function makeEmptyState(title, detail) {
    const wrap = document.createElement("div");
    wrap.className = "empty-state";
    const h = document.createElement("p");
    h.className = "title-3";
    h.textContent = title;
    const p = document.createElement("p");
    p.className = "caption-2 muted";
    p.textContent = detail;
    wrap.append(h, p);
    return wrap;
  }

  function renderSkeletons(container, count = 5) {
    container.replaceChildren();
    for (let i = 0; i < count; i += 1) {
      const sk = document.createElement("div");
      sk.className = "skeleton-row";
      container.appendChild(sk);
    }
  }

  function buildTrackRow(track, isActive, onClick) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = isActive ? "track-row is-active" : "track-row";

    const meta = document.createElement("div");
    meta.className = "track-meta";

    const title = document.createElement("span");
    title.className = "body-4 track-title truncate";
    title.textContent = track.title || "Untitled";

    const artist = document.createElement("span");
    artist.className = "caption-5 muted truncate";
    artist.textContent = track.album ? `${track.artists} · ${track.album}` : track.artists;

    const dur = document.createElement("span");
    dur.className = "caption-4 mono track-duration";
    dur.textContent = track.duration || "0:00";

    meta.append(title, artist);
    btn.append(meta, dur);
    btn.addEventListener("click", onClick);
    return btn;
  }

  function renderSearchResults(tracks) {
    dom.resultsCount.textContent = String(tracks.length);
    dom.resultsList.replaceChildren();

    if (!tracks.length) {
      dom.resultsList.appendChild(
        makeEmptyState("No matches found", "Try another song title, artist name, or album.")
      );
      return;
    }

    const frag = document.createDocumentFragment();
    tracks.forEach((track) => {
      frag.appendChild(
        buildTrackRow(track, false, async () => {
          showError("");
          if (cloud.enabled) {
            await cloudPlayTrack(track);
            return;
          }
          try {
            const snapshot = await apiJson("/api/play", {
              method: "POST",
              body: JSON.stringify({ track }),
            });
            switchTab("queue");
            applyState(snapshot);
          } catch (err) {
            showError(err.message);
          }
        })
      );
    });
    dom.resultsList.appendChild(frag);
  }

  function renderQueue(queue, currentIndex) {
    const key = `${currentIndex}|${queue.map((t) => t.video_id).join(",")}`;
    if (key === state.lastQueueKey) {
      return;
    }
    state.lastQueueKey = key;
    dom.queueCount.textContent = String(queue.length);
    dom.queueList.replaceChildren();

    if (!queue.length) {
      dom.queueList.appendChild(
        makeEmptyState(
          "Queue is empty",
          "Play a search result to load the track and its YouTube Music radio queue."
        )
      );
      return;
    }

    const frag = document.createDocumentFragment();
    queue.forEach((track, idx) => {
      frag.appendChild(
        buildTrackRow(track, idx === currentIndex, async () => {
          showError("");
          if (cloud.enabled) {
            cloudPlayIndex(idx);
            return;
          }
          try {
            const snapshot = await apiJson("/api/queue/play", {
              method: "POST",
              body: JSON.stringify({ index: idx }),
            });
            applyState(snapshot);
          } catch (err) {
            showError(err.message);
          }
        })
      );
    });
    dom.queueList.appendChild(frag);
  }

  function scheduleDeviceUpdate(mapRef, key, fn, waitMs = 60) {
    if (mapRef.has(key)) {
      clearTimeout(mapRef.get(key));
    }
    const timer = setTimeout(() => {
      mapRef.delete(key);
      fn();
    }, waitMs);
    mapRef.set(key, timer);
  }

  function clearTimers(mapRef) {
    mapRef.forEach((timer) => clearTimeout(timer));
    mapRef.clear();
  }

  function renderDevices(devices) {
    if (cloud.enabled) {
      return;
    }
    state.deviceEls.clear();
    dom.devicesList.replaceChildren();

    if (!devices.length) {
      dom.devicesList.appendChild(
        makeEmptyState(
          "No output devices detected",
          "Connect your Bluetooth buds, wired earphones, or speaker and select Refresh."
        )
      );
      return;
    }

    const frag = document.createDocumentFragment();
    devices.forEach((dev) => {
      const card = document.createElement("article");
      card.className = dev.enabled ? "device-card is-enabled" : "device-card";

      const head = document.createElement("div");
      head.className = "device-head";

      const checkLabel = document.createElement("label");
      checkLabel.className = "device-check";

      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = Boolean(dev.enabled);

      const nameSpan = document.createElement("span");
      nameSpan.className = "body-4 truncate";
      nameSpan.textContent = dev.name;

      checkLabel.append(checkbox, nameSpan);

      const badges = document.createElement("div");
      badges.className = "device-badges";

      if (dev.is_default) {
        const b = document.createElement("span");
        b.className = "badge badge-accent caption-4";
        b.textContent = "Default";
        badges.appendChild(b);
      }
      if (dev.is_handsfree) {
        const b = document.createElement("span");
        b.className = "badge badge-warn caption-4";
        b.textContent = "Low quality HFP";
        badges.appendChild(b);
      }
      const apiBadge = document.createElement("span");
      apiBadge.className = "badge caption-4";
      apiBadge.textContent = dev.hostapi;
      badges.appendChild(apiBadge);

      const rateBadge = document.createElement("span");
      rateBadge.className = "badge caption-4 mono";
      rateBadge.textContent = `${Math.round(dev.default_samplerate / 100) / 10} kHz`;
      badges.appendChild(rateBadge);

      head.append(checkLabel, badges);

      const controls = document.createElement("div");
      controls.className = "device-controls";

      // Per-device volume
      const volGroup = document.createElement("div");
      volGroup.className = "slider-group";
      const volHeader = document.createElement("div");
      volHeader.className = "slider-header";
      const volTitle = document.createElement("label");
      volTitle.className = "caption-4 muted";
      volTitle.textContent = "Volume";
      const volVal = document.createElement("span");
      volVal.className = "caption-4 mono";
      const parsedVol =
        dev.volume === null || dev.volume === undefined || Number.isNaN(Number(dev.volume))
          ? 1
          : Number(dev.volume);
      const initialVolPct = Math.round(parsedVol * 100);
      volVal.textContent = `${initialVolPct}%`;
      volHeader.append(volTitle, volVal);

      const volSlider = document.createElement("input");
      volSlider.type = "range";
      volSlid