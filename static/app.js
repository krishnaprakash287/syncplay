(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const dom = {
    searchForm: $("search-form"),
    searchInput: $("search-input"),
    searchBtn: $("search-btn"),
    globalError: $("global-error"),
    globalErrorText: $("global-error-text"),
    globalErrorDismiss: $("global-error-dismiss"),
    tabResults: $("tab-results"),
    tabQueue: $("tab-queue"),
    panelResults: $("panel-results"),
    panelQueue: $("panel-queue"),
    resultsCount: $("results-count"),
    queueCount: $("queue-count"),
    resultsList: $("results-list"),
    queueList: $("queue-list"),
    devicesSubtitle: $("devices-subtitle"),
    localDeviceToolbar: $("local-device-toolbar"),
    showAllApis: $("show-all-apis"),
    refreshBtn: $("refresh-btn"),
    resyncBtn: $("resync-btn"),
    autoSyncBtn: $("auto-sync-btn"),
    micSelect: $("mic-select"),
    syncReport: $("sync-report"),
    devicesList: $("devices-list"),
    roomPanel: $("room-panel"),
    roomIdleControls: $("room-idle-controls"),
    roomActiveControls: $("room-active-controls"),
    createRoomBtn: $("create-room-btn"),
    roomCodeInput: $("room-code-input"),
    joinRoomBtn: $("join-room-btn"),
    roomBadge: $("room-badge"),
    roomRoleBadge: $("room-role-badge"),
    copyRoomBtn: $("copy-room-btn"),
    leaveRoomBtn: $("leave-room-btn"),
    guestUnmuteBtn: $("guest-unmute-btn"),
    guestDelayWrap: $("guest-delay-wrap"),
    guestDelaySlider: $("guest-delay-slider"),
    guestDelayVal: $("guest-delay-val"),
    roomStatusText: $("room-status-text"),
    cloudAudio: $("cloud-audio-player"),
    nowTitle: $("now-title"),
    nowArtists: $("now-artists"),
    activeOutputsBadge: $("active-outputs-badge"),
    timePos: $("time-pos"),
    timeDur: $("time-dur"),
    seekSlider: $("seek-slider"),
    prevBtn: $("prev-btn"),
    toggleBtn: $("toggle-btn"),
    iconPlay: $("toggle-icon-play"),
    iconPause: $("toggle-icon-pause"),
    stopBtn: $("stop-btn"),
    nextBtn: $("next-btn"),
    statusText: $("status-text"),
    masterVolSlider: $("master-vol-slider"),
    masterVolLabel: $("master-vol-label"),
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
    audio: null,
    currentTrackId: "",
    wantPlaying: false,
    queue: [],
    index: -1,
    volume: 85,
    wakeLock: null,
    lastMediaTrackId: "",
    pendingMetaHandler: null,
    triedFallbackForTrackId: "",
  };

  const room = {
    role: null, // "host" | "guest" | null
    code: "",
    peer: null,
    hostConn: null,
    guests: new Map(),
    peerList: [],
    delayMs: 0,
    clockOffsetMs: 0,
    rttMs: 0,
    pingSamples: [],
    clockSyncTimer: null,
    lastSyncMsg: null,
    heartbeatTimer: null,
  };

  function getBrowserDeviceName() {
    const ua = navigator.userAgent || "";
    const os = /Android/i.test(ua) ? "Android"
      : /iPhone/i.test(ua) ? "iPhone"
      : /iPad/i.test(ua) ? "iPad"
      : /Windows/i.test(ua) ? "Windows"
      : /Macintosh|Mac OS/i.test(ua) ? "macOS"
      : /Linux/i.test(ua) ? "Linux"
      : "Device";
    const browser = /Edg\//i.test(ua) ? "Edge"
      : /Chrome|CriOS/i.test(ua) ? "Chrome"
      : /Firefox|FxiOS/i.test(ua) ? "Firefox"
      : /Safari/i.test(ua) ? "Safari"
      : "Web Browser";
    return `${browser} on ${os}`;
  }

  // ---- MediaSession (Android Notification & Lock-Screen Controls) ----
  function updateMediaSession(track, isPlaying, posSec = 0, durSec = 0) {
    if (!("mediaSession" in navigator)) return;
    if (!track) {
      cloud.lastMediaTrackId = "";
      navigator.mediaSession.playbackState = "none";
      return;
    }
    if (cloud.lastMediaTrackId !== track.video_id) {
      cloud.lastMediaTrackId = track.video_id;
      const artwork = track.thumbnail
        ? [{ src: track.thumbnail, sizes: "500x500", type: "image/jpeg" }]
        : [];
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: track.title || "Untitled",
          artist: track.artists || "Unknown Artist",
          album: track.album || "SyncPlay",
          artwork,
        });
      } catch {}
    }
    navigator.mediaSession.playbackState = isPlaying ? "playing" : "paused";
    if (typeof navigator.mediaSession.setPositionState === "function" && Number.isFinite(durSec) && durSec > 0) {
      try {
        navigator.mediaSession.setPositionState({
          duration: durSec,
          playbackRate: cloud.audio ? cloud.audio.playbackRate || 1 : 1,
          position: Math.min(Math.max(0, posSec), durSec),
        });
      } catch {}
    }
  }

  function bindMediaSessionControls() {
    if (!("mediaSession" in navigator)) return;
    const on = (action, fn) => {
      try { navigator.mediaSession.setActionHandler(action, fn); } catch {}
    };
    on("play", () => {
      if (!cloud.audio) return;
      cloud.wantPlaying = true;
      cloud.audio.play().catch(() => {});
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
    on("pause", () => {
      if (!cloud.audio) return;
      cloud.wantPlaying = false;
      cloud.audio.pause();
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
    on("previoustrack", () => {
      if (room.role !== "guest" && cloud.queue.length) cloudPlayIndex(Math.max(0, cloud.index - 1));
    });
    on("nexttrack", () => {
      if (room.role !== "guest" && cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
    });
    on("seekto", (d) => {
      if (room.role === "guest" || !cloud.audio) return;
      if (typeof d.seekTime === "number" && Number.isFinite(d.seekTime)) {
        cloud.audio.currentTime = Math.max(0, d.seekTime);
        syncCloudUi();
        if (room.role === "host") broadcastRoomState();
      }
    });
    on("seekbackward", (d) => {
      if (room.role === "guest" || !cloud.audio) return;
      cloud.audio.currentTime = Math.max(0, cloud.audio.currentTime - (d.seekOffset || 10));
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
    on("seekforward", (d) => {
      if (room.role === "guest" || !cloud.audio) return;
      const off = d.seekOffset || 10;
      const dur = Number.isFinite(cloud.audio.duration) ? cloud.audio.duration : cloud.audio.currentTime + off;
      cloud.audio.currentTime = Math.min(dur, cloud.audio.currentTime + off);
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
  }

  function requestWakeLock() {
    if ("wakeLock" in navigator && !cloud.wakeLock && !document.hidden) {
      navigator.wakeLock.request("screen").then((lock) => {
        cloud.wakeLock = lock;
        lock.addEventListener("release", () => { cloud.wakeLock = null; });
      }).catch(() => {});
    }
  }

  function releaseWakeLock() {
    if (cloud.wakeLock) {
      cloud.wakeLock.release().catch(() => {});
      cloud.wakeLock = null;
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (cloud.enabled && !document.hidden && cloud.wantPlaying) requestWakeLock();
  });

  // ---- Cloud Output Device Cards ----
  function makeDeviceBadgeCard(title, primaryBadge, secondaryBadge, isActive) {
    const card = document.createElement("article");
    card.className = isActive ? "device-card is-enabled" : "device-card";
    const head = document.createElement("div");
    head.className = "device-head";
    const nameSpan = document.createElement("span");
    nameSpan.className = "body-4 truncate";
    nameSpan.textContent = title;
    const badges = document.createElement("div");
    badges.className = "device-badges";
    if (primaryBadge) {
      const b1 = document.createElement("span");
      b1.className = "badge badge-accent caption-4";
      b1.textContent = primaryBadge;
      badges.appendChild(b1);
    }
    if (secondaryBadge) {
      const b2 = document.createElement("span");
      b2.className = "badge caption-4";
      b2.textContent = secondaryBadge;
      badges.appendChild(b2);
    }
    head.append(nameSpan, badges);
    card.append(head);
    return card;
  }

  function renderCloudDevicesList() {
    if (!cloud.enabled) return;
    dom.devicesList.replaceChildren();
    const frag = document.createDocumentFragment();
    if (room.role && room.peerList.length) {
      room.peerList.forEach((p) => {
        frag.appendChild(
          makeDeviceBadgeCard(
            p.isSelf ? `${p.name} (This device)` : p.name,
            p.role === "host" ? "Host" : "Synced",
            p.isSelf ? "Earbuds / Speaker" : "Live room",
            true
          )
        );
      });
    } else {
      frag.appendChild(
        makeDeviceBadgeCard(
          `This Web Browser (${getBrowserDeviceName()})`,
          "Listening on",
          "Background audio ready",
          true
        )
      );
    }
    dom.devicesList.appendChild(frag);
  }

  async function loadBrowserDevices(askPermission = false) {
    if (room.role || !navigator.mediaDevices?.enumerateDevices) {
      renderCloudDevicesList();
      return;
    }
    try {
      if (askPermission && navigator.mediaDevices.getUserMedia) {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((t) => t.stop());
      }
      const outputs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audiooutput");
      if (!outputs.length || !outputs.some((d) => Boolean(d.label))) {
        renderCloudDevicesList();
        return;
      }
      dom.devicesList.replaceChildren();
      const frag = document.createDocumentFragment();
      outputs.forEach((dev, idx) => {
        const isDef = dev.deviceId === "default" || idx === 0;
        frag.appendChild(
          makeDeviceBadgeCard(dev.label || `Audio Output ${idx + 1}`, isDef ? "Listening on" : "", "Browser", isDef)
        );
      });
      dom.devicesList.appendChild(frag);
    } catch {
      renderCloudDevicesList();
    }
  }

  // ---- Website Sync Rooms (MQTT over Secure WebSockets + Automatic NTP Sync) ----
  const MQTT_BROKERS = [
    "wss://broker.emqx.io:8084/mqtt",
    "wss://broker.hivemq.com:8884/mqtt",
  ];

  function roomTopic(suffix) {
    return `syncplay/v2/room/${room.code}/${suffix}`;
  }

  function mqttPublish(suffix, obj, retain = false) {
    if (!room.mqttClient || !room.mqttClient.connected) return;
    try {
      const payload = obj === null ? "" : JSON.stringify(obj);
      room.mqttClient.publish(roomTopic(suffix), payload, { qos: 0, retain });
    } catch {}
  }

  function runAutoClockSync() {
    if (room.role !== "guest" || !room.mqttClient?.connected) return;
    room.pingSamples = [];
    for (let i = 0; i < 6; i += 1) {
      setTimeout(() => {
        if (room.role === "guest" && room.mqttClient?.connected) {
          mqttPublish("control", { type: "ping", from: room.clientId, t0: Date.now() });
        }
      }, i * 150);
    }
  }

  function handleClockPong(data) {
    if (!data || data.to !== room.clientId) return;
    if (typeof data.t0 !== "number" || typeof data.hostTime !== "number") return;
    const rtt = Math.max(0, Date.now() - data.t0);
    const offset = data.hostTime - (data.t0 + rtt / 2);
    room.pingSamples.push({ rtt, offset });
    if (room.pingSamples.length >= 3) {
      const best = [...room.pingSamples].sort((a, b) => a.rtt - b.rtt).slice(0, 3);
      const offsets = best.map((s) => s.offset).sort((a, b) => a - b);
      room.clockOffsetMs = Math.round(offsets[Math.floor(offsets.length / 2)]);
      room.rttMs = Math.round(best[0].rtt);
      if (dom.roomStatusText && room.role === "guest") {
        dom.roomStatusText.textContent = `Auto-synced to Room ${room.code} (ping ${room.rttMs} ms).`;
      }
      if (room.lastSyncMsg) applyGuestSync(room.lastSyncMsg);
    }
  }

  function updateRoomUi(statusMsg) {
    if (!dom.roomPanel) return;
    const inRoom = Boolean(room.role);
    if (dom.roomIdleControls) dom.roomIdleControls.classList.toggle("is-hidden", inRoom);
    if (dom.roomActiveControls) dom.roomActiveControls.classList.toggle("is-hidden", !inRoom);
    if (dom.roomBadge) dom.roomBadge.textContent = `Room ${room.code || "----"}`;
    if (dom.roomRoleBadge) {
      dom.roomRoleBadge.textContent = room.role === "host"
        ? `Host · ${room.guests.size + 1} device${room.guests.size ? "s" : ""}`
        : "Guest (Synced)";
    }
    if (dom.guestDelayWrap) dom.guestDelayWrap.classList.toggle("is-hidden", room.role !== "guest");
    if (dom.guestUnmuteBtn && room.role !== "guest") dom.guestUnmuteBtn.classList.add("is-hidden");
    if (statusMsg && dom.roomStatusText) dom.roomStatusText.textContent = statusMsg;
    syncGuestTransportLocks();
    renderCloudDevicesList();
  }

  function syncGuestTransportLocks() {
    const isGuest = cloud.enabled && room.role === "guest";
    if (dom.prevBtn) dom.prevBtn.disabled = isGuest;
    if (dom.nextBtn) dom.nextBtn.disabled = isGuest;
    if (dom.stopBtn) dom.stopBtn.disabled = isGuest;
    if (dom.seekSlider) dom.seekSlider.disabled = isGuest;
  }

  function buildRoomSnapshot() {
    const track = cloud.queue[cloud.index] || null;
    const pos = cloud.audio ? Number(cloud.audio.currentTime || 0) : 0;
    const audioPlaying = cloud.audio ? !cloud.audio.paused && !cloud.audio.ended : false;
    const playing = Boolean(track) && (cloud.wantPlaying || audioPlaying);
    return {
      type: "sync",
      hostId: room.clientId,
      track,
      queue: cloud.queue.slice(0, 25),
      index: cloud.index,
      isPlaying: playing,
      position: pos,
      sentAt: Date.now(),
    };
  }

  function rebuildAndBroadcastPeers() {
    if (room.role !== "host") return;
    const rawPeers = [{ id: room.clientId, name: getBrowserDeviceName(), role: "host" }];
    room.guests.forEach((info, id) => rawPeers.push({ id, name: info.deviceName, role: "guest" }));
    room.peerList = rawPeers.map((p) => ({ name: p.name, role: p.role, isSelf: p.id === room.clientId }));
    mqttPublish("control", { type: "peers", peers: rawPeers });
    updateRoomUi(
      room.guests.size
        ? `${room.guests.size + 1} devices connected in Room ${room.code}. Play any song to listen together.`
        : `Room ${room.code} ready. Share the invite link or code with Phone 2.`
    );
  }

  function broadcastRoomState() {
    if (room.role !== "host") return;
    mqttPublish("state", buildRoomSnapshot(), true);
  }

  async function ensureTrackStreamUrl(track) {
    if (!track) return "";
    if (track.stream_url) return track.stream_url;
    try {
      const data = await apiJson(`/api/song?id=${encodeURIComponent(track.video_id)}`);
      if (data.track?.stream_url) {
        track.stream_url = data.track.stream_url;
        return track.stream_url;
      }
    } catch {}
    return "";
  }

  async function applyGuestSync(msg) {
    if (room.role !== "guest" || !msg) return;
    room.lastSyncMsg = msg;
    if (Array.isArray(msg.queue)) {
      cloud.queue = msg.queue;
      cloud.index = typeof msg.index === "number" ? msg.index : -1;
    }

    const track = msg.track || cloud.queue[cloud.index] || null;
    initCloudPlayer();
    if (!track) {
      if (cloud.audio) {
        if (cloud.pendingMetaHandler) {
          cloud.audio.removeEventListener("loadedmetadata", cloud.pendingMetaHandler);
          cloud.pendingMetaHandler = null;
        }
        cloud.audio.pause();
        cloud.audio.removeAttribute("src");
        cloud.audio.load();
      }
      cloud.currentTrackId = "";
      cloud.wantPlaying = false;
      syncCloudUi();
      return;
    }

    cloud.wantPlaying = Boolean(msg.isPlaying);
    if (cloud.wantPlaying) requestWakeLock();
    const estHostNow = Date.now() + room.clockOffsetMs;
    const elapsedSec = msg.isPlaying ? Math.max(0, (estHostNow - Number(msg.sentAt || estHostNow)) / 1000) : 0;
    const targetSec = Math.max(0, Number(msg.position || 0) + elapsedSec + room.delayMs / 1000);

    const streamUrl = await ensureTrackStreamUrl(track);
    if (!streamUrl || !cloud.audio || room.role !== "guest") return;

    if (cloud.currentTrackId !== track.video_id) {
      cloud.currentTrackId = track.video_id;
      cloud.triedFallbackForTrackId = "";
      if (cloud.pendingMetaHandler) {
        cloud.audio.removeEventListener("loadedmetadata", cloud.pendingMetaHandler);
        cloud.pendingMetaHandler = null;
      }
      cloud.audio.playbackRate = 1.0;
      cloud.audio.volume = Math.min(1, Math.max(0, cloud.volume / 100));
      cloud.audio.src = streamUrl;
      cloud.audio.load();

      const seekAndPlay = () => {
        cloud.pendingMetaHandler = null;
        if (!cloud.audio || room.role !== "guest") return;
        const latest = room.lastSyncMsg || msg;
        if ((latest.track?.video_id || "") !== track.video_id) return;
        const nowHost = Date.now() + room.clockOffsetMs;
        const freshElapsed = latest.isPlaying ? Math.max(0, (nowHost - Number(latest.sentAt || nowHost)) / 1000) : 0;
        const freshTarget = Math.max(0, Number(latest.position || 0) + freshElapsed + room.delayMs / 1000);
        try { cloud.audio.currentTime = freshTarget; } catch {}
        if (latest.isPlaying) {
          cloud.audio.play()
            .then(() => dom.guestUnmuteBtn?.classList.add("is-hidden"))
            .catch(() => dom.guestUnmuteBtn?.classList.remove("is-hidden"));
        }
      };
      cloud.pendingMetaHandler = seekAndPlay;
      if (cloud.audio.readyState >= 1) seekAndPlay();
      else cloud.audio.addEventListener("loadedmetadata", seekAndPlay, { once: true });
    } else {
      const drift = targetSec - Number(cloud.audio.currentTime || 0);
      if (Math.abs(drift) > 0.45) {
        try { cloud.audio.currentTime = targetSec; } catch {}
        cloud.audio.playbackRate = 1.0;
      } else if (msg.isPlaying && Math.abs(drift) > 0.08) {
        cloud.audio.playbackRate = drift > 0 ? 1.04 : 0.96;
      } else {
        cloud.audio.playbackRate = 1.0;
      }

      if (msg.isPlaying && (cloud.audio.paused || cloud.audio.ended)) {
        cloud.audio.play()
          .then(() => dom.guestUnmuteBtn?.classList.add("is-hidden"))
          .catch(() => dom.guestUnmuteBtn?.classList.remove("is-hidden"));
      } else if (!msg.isPlaying && !cloud.audio.paused) {
        cloud.audio.pause();
        cloud.audio.playbackRate = 1.0;
      }
    }
    syncCloudUi();
  }

  function leaveRoom(message = "Left Sync Room.") {
    if (room.heartbeatTimer) { clearInterval(room.heartbeatTimer); room.heartbeatTimer = null; }
    if (room.clockSyncTimer) { clearInterval(room.clockSyncTimer); room.clockSyncTimer = null; }
    if (room.connectTimer) { clearTimeout(room.connectTimer); room.connectTimer = null; }
    if (cloud.audio) cloud.audio.playbackRate = 1.0;

    if (room.mqttClient?.connected && room.code) {
      if (room.role === "host") {
        mqttPublish("control", { type: "closed", from: room.clientId });
        mqttPublish("state", null, true);
      } else if (room.role === "guest") {
        mqttPublish("control", { type: "bye", from: room.clientId });
      }
    }
    if (room.mqttClient) {
      try { room.mqttClient.end(true); } catch {}
      room.mqttClient = null;
    }

    room.clockOffsetMs = 0;
    room.rttMs = 0;
    room.pingSamples = [];
    room.guests.clear();
    room.role = null;
    room.code = "";
    room.clientId = "";
    room.peerList = [];
    room.lastSyncMsg = null;
    const url = new URL(window.location.href);
    url.searchParams.delete("room");
    window.history.replaceState({}, "", url.toString());
    updateRoomUi(message);
    syncCloudUi();
  }

  function connectRoomBroker(brokerIndex = 0) {
    if (typeof window.mqtt?.connect !== "function") {
      showError("Sync Room library is still loading. Please try again in a second.");
      leaveRoom("Could not start Sync Room.");
      return;
    }
    const brokerUrl = MQTT_BROKERS[brokerIndex];
    if (!brokerUrl) {
      showError("Could not reach Sync Room relay servers. Check your internet connection.");
      leaveRoom("Connection failed. Try again.");
      return;
    }

    const clientId = `syncplay_${room.role}_${room.code}_${Math.random().toString(16).slice(2, 8)}`;
    room.clientId = clientId;
    const connectOpts = {
      clientId,
      clean: true,
      connectTimeout: 6000,
      reconnectPeriod: 2000,
      keepalive: 60,
    };
    if (room.role === "guest") {
      connectOpts.will = {
        topic: roomTopic("control"),
        payload: JSON.stringify({ type: "bye", from: clientId }),
        qos: 0,
        retain: false,
      };
    }
    const client = window.mqtt.connect(brokerUrl, connectOpts);
    room.mqttClient = client;

    let connectedOnce = false;
    room.connectTimer = setTimeout(() => {
      if (!connectedOnce && room.mqttClient === client) {
        try { client.end(true); } catch {}
        connectRoomBroker(brokerIndex + 1);
      }
    }, 5500);

    client.on("connect", () => {
      connectedOnce = true;
      if (room.connectTimer) { clearTimeout(room.connectTimer); room.connectTimer = null; }
      client.subscribe([roomTopic("state"), roomTopic("control")]);

      if (room.role === "host") {
        const url = new URL(window.location.href);
        url.searchParams.set("room", room.code);
        window.history.replaceState({}, "", url.toString());
        rebuildAndBroadcastPeers();
        broadcastRoomState();
        if (room.heartbeatTimer) clearInterval(room.heartbeatTimer);
        room.heartbeatTimer = setInterval(() => {
          if (room.role === "host" && room.mqttClient?.connected) broadcastRoomState();
        }, 2000);
      } else if (room.role === "guest") {
        mqttPublish("control", { type: "hello", from: clientId, deviceName: getBrowserDeviceName() });
        updateRoomUi(`Connected to Room ${room.code}. Auto-syncing clock...`);
        runAutoClockSync();
        if (room.clockSyncTimer) clearInterval(room.clockSyncTimer);
        room.clockSyncTimer = setInterval(runAutoClockSync, 15000);
      }
    });

    client.on("message", (topic, rawPayload) => {
      const text = rawPayload ? rawPayload.toString() : "";
      if (!text) return;
      let data;
      try { data = JSON.parse(text); } catch { return; }
      if (!data || typeof data !== "object") return;

      if (topic === roomTopic("state")) {
        if (room.role === "guest" && data.type === "sync") {
          applyGuestSync(data);
        }
        return;
      }

      if (topic === roomTopic("control")) {
        if (room.role === "host") {
          if (data.type === "hello" && data.from) {
            room.guests.set(data.from, { deviceName: String(data.deviceName || "Connected Device") });
            rebuildAndBroadcastPeers();
            broadcastRoomState();
          } else if (data.type === "bye" && data.from) {
            room.guests.delete(data.from);
            rebuildAndBroadcastPeers();
          } else if (data.type === "ping" && data.from) {
            mqttPublish("control", { type: "pong", to: data.from, t0: data.t0, hostTime: Date.now() });
          }
        } else if (room.role === "guest") {
          if (data.type === "pong") {
            handleClockPong(data);
          } else if (data.type === "peers" && Array.isArray(data.peers)) {
            room.peerList = data.peers.map((p) => ({
              name: p.name,
              role: p.role,
              isSelf: p.id === room.clientId,
            }));
            renderCloudDevicesList();
          } else if (data.type === "closed") {
            leaveRoom("Host ended the Sync Room.");
          }
        }
      }
    });

    client.on("error", () => {
      if (!connectedOnce && room.mqttClient === client) {
        if (room.connectTimer) { clearTimeout(room.connectTimer); room.connectTimer = null; }
        try { client.end(true); } catch {}
        connectRoomBroker(brokerIndex + 1);
      }
    });
  }

  function createSyncRoom() {
    showError("");
    leaveRoom("");
    const code = String(Math.floor(1000 + Math.random() * 9000));
    room.role = "host";
    room.code = code;
    room.peerList = [{ name: getBrowserDeviceName(), role: "host", isSelf: true }];
    updateRoomUi(`Creating Room ${code}...`);
    connectRoomBroker(0);
  }

  function joinSyncRoom(rawCode) {
    const code = String(rawCode || "").replace(/\D/g, "").slice(0, 6);
    if (!code) { showError("Enter the 4-digit Room code shown on Phone 1."); return; }
    showError("");
    leaveRoom("");
    initCloudPlayer();
    room.role = "guest";
    room.code = code;
    room.peerList = [{ name: getBrowserDeviceName(), role: "guest", isSelf: true }];
    updateRoomUi(`Connecting to Room ${code}...`);
    connectRoomBroker(0);
  }

  // ---- Native HTML5 Cloud Audio Player ----
  function initCloudPlayer() {
    if (cloud.audio) return;
    const audio = dom.cloudAudio || document.createElement("audio");
    audio.preload = "auto";
    audio.setAttribute("playsinline", "");
    audio.volume = Math.min(1, Math.max(0, cloud.volume / 100));
    cloud.audio = audio;

    audio.addEventListener("play", () => {
      if (!cloud.enabled) return;
      dom.guestUnmuteBtn?.classList.add("is-hidden");
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
    audio.addEventListener("pause", () => {
      if (!cloud.enabled) return;
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
    });
    audio.addEventListener("ended", () => {
      if (!cloud.enabled) return;
      if (room.role !== "guest" && cloud.index + 1 < cloud.queue.length) {
        cloudPlayIndex(cloud.index + 1);
      } else {
        if (room.role !== "guest") cloud.wantPlaying = false;
        syncCloudUi();
        if (room.role === "host") broadcastRoomState();
      }
    });
    audio.addEventListener("loadedmetadata", () => { if (cloud.enabled) syncCloudUi(); });
    audio.addEventListener("timeupdate", () => { if (cloud.enabled) syncCloudUi(); });
    audio.addEventListener("error", () => {
      if (!cloud.enabled || !cloud.currentTrackId) return;
      const track = cloud.queue[cloud.index];
      if (
        track &&
        track.fallback_stream_url &&
        track.fallback_stream_url !== audio.src &&
        cloud.triedFallbackForTrackId !== track.video_id
      ) {
        cloud.triedFallbackForTrackId = track.video_id;
        audio.src = track.fallback_stream_url;
        audio.load();
        if (cloud.wantPlaying) audio.play().catch(() => {});
        return;
      }
      showError("Audio stream failed to load. Skipping to next track...");
      if (room.role !== "guest" && cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
    });
  }

  async function cloudPlayIndex(idx) {
    if (idx < 0 || idx >= cloud.queue.length) return;
    cloud.index = idx;
    cloud.wantPlaying = true;
    requestWakeLock();
    const track = cloud.queue[idx];
    initCloudPlayer();

    const streamUrl = await ensureTrackStreamUrl(track);
    if (!streamUrl) {
      showError("Could not get audio stream for this track.");
      return;
    }

    cloud.currentTrackId = track.video_id;
    cloud.triedFallbackForTrackId = "";
    cloud.audio.playbackRate = 1.0;
    cloud.audio.src = streamUrl;
    cloud.audio.volume = Math.min(1, Math.max(0, cloud.volume / 100));
    cloud.audio.play().catch((err) => {
      showError(`Playback blocked by browser: ${err.message || "Tap Play to start"}`);
    });

    syncCloudUi();
    if (room.role === "host") broadcastRoomState();
  }

  async function cloudPlayTrack(track) {
    if (room.role === "guest") {
      showError("You are in Guest mode. Leave the room or ask the Host to change the song.");
      return;
    }
    cloud.queue = [track];
    cloud.index = 0;
    switchTab("queue");
    await cloudPlayIndex(0);
    try {
      const radio = await apiJson(`/api/radio?video_id=${encodeURIComponent(track.video_id)}`);
      if (cloud.queue[0]?.video_id === track.video_id) {
        cloud.queue = [track, ...(radio.tracks || [])];
        syncCloudUi();
        if (room.role === "host") broadcastRoomState();
      }
    } catch {}
  }

  function syncCloudUi() {
    if (!cloud.enabled) return;
    const track = cloud.queue[cloud.index] || null;
    const pos = cloud.audio ? Number(cloud.audio.currentTime || 0) : 0;
    let dur = track ? Number(track.duration_seconds) || 0 : 0;
    if (cloud.audio && Number.isFinite(cloud.audio.duration) && cloud.audio.duration > 0) {
      dur = cloud.audio.duration;
    }
    const playing = cloud.audio ? !cloud.audio.paused && !cloud.audio.ended : false;
    const modeTag = room.role === "host" ? `Room ${room.code} Host`
      : room.role === "guest" ? `Room ${room.code} Guest`
      : "Online";
    applyState({
      status: track
        ? playing ? `Playing '${track.title}' (${modeTag})` : `Paused '${track.title}' (${modeTag})`
        : room.role ? `Connected to Room ${room.code}` : "Online player ready",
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
    updateMediaSession(track, playing, pos, dur);
  }

  function enableCloudMode() {
    if (cloud.enabled) return;
    cloud.enabled = true;
    initCloudPlayer();
    bindMediaSessionControls();
    dom.localDeviceToolbar?.classList.add("is-hidden");
    dom.roomPanel?.classList.remove("is-hidden");
    if (dom.devicesSubtitle) dom.devicesSubtitle.textContent = "Sync multiple phones & laptops over the web";
    if (dom.refreshBtn) dom.refreshBtn.disabled = false;
    if (dom.resyncBtn) dom.resyncBtn.disabled = true;
    dom.autoSyncBtn?.classList.add("is-hidden");
    syncGuestTransportLocks();
    renderCloudDevicesList();

    navigator.mediaDevices?.addEventListener?.("devicechange", () => {
      if (cloud.enabled && !room.role) loadBrowserDevices(false);
    });

    const inviteCode = new URLSearchParams(window.location.search).get("room");
    if (inviteCode && dom.roomCodeInput) {
      dom.roomCodeInput.value = inviteCode.replace(/\D/g, "").slice(0, 6);
      if (dom.roomStatusText) {
        dom.roomStatusText.textContent = `Invite detected for Room ${dom.roomCodeInput.value}. Tap Join Room to connect and sync audio.`;
      }
    }
    syncCloudUi();
  }

  // ---- Shared UI Helpers ----
  function fmtTime(seconds) {
    const sec = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const ss = String(sec % 60).padStart(2, "0");
    return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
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
    const res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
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
      dom.resultsList.appendChild(makeEmptyState("No matches found", "Try another song title, artist name, or album."));
      return;
    }
    const frag = document.createDocumentFragment();
    tracks.forEach((track) => {
      frag.appendChild(
        buildTrackRow(track, false, async () => {
          showError("");
          if (cloud.enabled) { await cloudPlayTrack(track); return; }
          try {
            const snapshot = await apiJson("/api/play", { method: "POST", body: JSON.stringify({ track }) });
            switchTab("queue");
            applyState(snapshot);
          } catch (err) { showError(err.message); }
        })
      );
    });
    dom.resultsList.appendChild(frag);
  }

  function renderQueue(queue, currentIndex) {
    const key = `${currentIndex}|${queue.map((t) => t.video_id).join(",")}`;
    if (key === state.lastQueueKey) return;
    state.lastQueueKey = key;
    dom.queueCount.textContent = String(queue.length);
    dom.queueList.replaceChildren();
    if (!queue.length) {
      dom.queueList.appendChild(makeEmptyState("Queue is empty", "Play a search result to load the track and its radio queue."));
      return;
    }
    const frag = document.createDocumentFragment();
    queue.forEach((track, idx) => {
      frag.appendChild(
        buildTrackRow(track, idx === currentIndex, async () => {
          showError("");
          if (cloud.enabled) {
            if (room.role === "guest") { showError("Only the Room Host can change tracks."); return; }
            cloudPlayIndex(idx);
            return;
          }
          try {
            const snapshot = await apiJson("/api/queue/play", { method: "POST", body: JSON.stringify({ index: idx }) });
            applyState(snapshot);
          } catch (err) { showError(err.message); }
        })
      );
    });
    dom.queueList.appendChild(frag);
  }

  function scheduleDeviceUpdate(mapRef, key, fn, waitMs = 60) {
    if (mapRef.has(key)) clearTimeout(mapRef.get(key));
    mapRef.set(key, setTimeout(() => { mapRef.delete(key); fn(); }, waitMs));
  }

  function clearTimers(mapRef) {
    mapRef.forEach((t) => clearTimeout(t));
    mapRef.clear();
  }

  function renderDevices(devices) {
    if (cloud.enabled) return;
    state.deviceEls.clear();
    dom.devicesList.replaceChildren();
    if (!devices.length) {
      dom.devicesList.appendChild(
        makeEmptyState("No output devices detected", "Connect your Bluetooth buds, wired earphones, or speaker and select Refresh.")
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
      const addBadge = (txt, cls = "badge caption-4") => {
        const b = document.createElement("span");
        b.className = cls;
        b.textContent = txt;
        badges.appendChild(b);
      };
      if (dev.is_default) addBadge("Default", "badge badge-accent caption-4");
      if (dev.is_handsfree) addBadge("Low quality HFP", "badge badge-warn caption-4");
      addBadge(dev.hostapi);
      addBadge(`${Math.round(dev.default_samplerate / 100) / 10} kHz`, "badge caption-4 mono");
      head.append(checkLabel, badges);

      const controls = document.createElement("div");
      controls.className = "device-controls";

      const makeSlider = (labelTxt, valTxt, min, max, val, id) => {
        const grp = document.createElement("div");
        grp.className = "slider-group";
        const hdr = document.createElement("div");
        hdr.className = "slider-header";
        const lbl = document.createElement("label");
        lbl.className = "caption-4 muted";
        lbl.textContent = labelTxt;
        lbl.htmlFor = id;
        const valEl = document.createElement("span");
        valEl.className = "caption-4 mono";
        valEl.textContent = valTxt;
        hdr.append(lbl, valEl);
        const inp = document.createElement("input");
        inp.type = "range";
        inp.className = "range";
        inp.min = String(min);
        inp.max = String(max);
        inp.step = "1";
        inp.value = String(val);
        inp.id = id;
        grp.append(hdr, inp);
        return { grp, inp, valEl };
      };

      const initVol = Math.round((dev.volume == null || Number.isNaN(Number(dev.volume)) ? 1 : Number(dev.volume)) * 100);
      const initDelay = Math.round(Number(dev.delay_ms) || 0);
      const vol = makeSlider("Volume", `${initVol}%`, 0, 150, initVol, `dev-vol-${dev.index}`);
      const del = makeSlider("Delay offset", `${initDelay} ms`, 0, maxDelayMs, initDelay, `dev-delay-${dev.index}`);
      controls.append(vol.grp, del.grp);

      const errBox = document.createElement("p");
      errBox.className = dev.error ? "device-error caption-5" : "device-error caption-5 is-hidden";
      errBox.textContent = dev.error ? `Disconnected: ${dev.error}` : "";

      checkbox.addEventListener("change", async () => {
        showError("");
        const enabled = checkbox.checked;
        card.classList.toggle("is-enabled", enabled);
        try {
          applyState(await apiJson(`/api/devices/${dev.index}/toggle`, { method: "POST", body: JSON.stringify({ enabled }) }));
        } catch (err) {
          checkbox.checked = !enabled;
          card.classList.toggle("is-enabled", !enabled);
          showError(err.message);
        }
      });
      vol.inp.addEventListener("input", () => {
        const pct = Number(vol.inp.value);
        vol.valEl.textContent = `${pct}%`;
        scheduleDeviceUpdate(state.volumeTimers, dev.index, () => {
          apiJson(`/api/devices/${dev.index}/volume`, { method: "POST", body: JSON.stringify({ volume: pct / 100 }) }).catch((e) => showError(e.message));
        });
      });
      del.inp.addEventListener("input", () => {
        const ms = Number(del.inp.value);
        del.valEl.textContent = `${ms} ms`;
        scheduleDeviceUpdate(state.delayTimers, dev.index, () => {
          apiJson(`/api/devices/${dev.index}/delay`, { method: "POST", body: JSON.stringify({ delay_ms: ms }) }).catch((e) => showError(e.message));
        });
      });

      card.append(head, controls, errBox);
      frag.appendChild(card);
      state.deviceEls.set(dev.index, { card, checkbox, errBox });
    });
    dom.devicesList.appendChild(frag);
  }

  function renderMicrophones(mics) {
    if (!dom.micSelect) return;
    const prev = dom.micSelect.value;
    dom.micSelect.replaceChildren();
    if (!mics.length) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = cloud.enabled ? "Local mode only" : "No mic found";
      dom.micSelect.appendChild(opt);
      return;
    }
    mics.forEach((mic) => {
      const opt = document.createElement("option");
      opt.value = String(mic.index);
      opt.textContent = mic.is_handsfree ? `${mic.name} (HFP)` : mic.name;
      dom.micSelect.appendChild(opt);
    });
    if (prev && mics.some((m) => String(m.index) === prev)) dom.micSelect.value = prev;
  }

  async function loadMicrophones() {
    if (!dom.micSelect) return;
    try { renderMicrophones((await apiJson("/api/microphones")).microphones || []); } catch { renderMicrophones([]); }
  }

  function renderSyncReport(payload, isOk) {
    if (!dom.syncReport) return;
    dom.syncReport.replaceChildren();
    dom.syncReport.classList.remove("is-hidden", "is-ok", "is-error");
    dom.syncReport.classList.add(isOk ? "is-ok" : "is-error");
    const summary = document.createElement("p");
    summary.className = "caption-4";
    summary.textContent = isOk ? "Measured offsets applied and saved" : payload.error || "Auto sync could not complete";
    dom.syncReport.appendChild(summary);
    (payload.results || []).forEach((item) => {
      const row = document.createElement("div");
      row.className = "sync-report-line caption-5 muted";
      const name = document.createElement("span");
      name.textContent = item.name;
      const detail = document.createElement("span");
      detail.className = "mono";
      detail.textContent = item.ok && typeof item.delay_ms === "number"
        ? `${item.raw_ms} ms raw -> ${item.delay_ms} ms delay`
        : item.ok ? `${item.raw_ms} ms raw (SNR ${item.snr})` : item.error || "No sweep detected";
      row.append(name, detail);
      dom.syncReport.appendChild(row);
    });
  }

  function applyState(snapshot) {
    if (!snapshot) return;
    dom.nowTitle.textContent = snapshot.current_track ? snapshot.current_track.title : "No track selected";
    dom.nowArtists.textContent = snapshot.current_track ? snapshot.current_track.artists : "Select a song from search results";

    const enabledList = snapshot.enabled_devices || [];
    if (cloud.enabled) {
      const total = room.role ? Math.max(1, room.peerList.length) : 1;
      dom.activeOutputsBadge.textContent = room.role ? `${total} synced` : "Online audio";
    } else {
      dom.activeOutputsBadge.textContent = enabledList.length === 1 ? "1 output" : `${enabledList.length} outputs`;
    }

    dom.statusText.textContent = snapshot.status || "Ready";
    if (snapshot.error) showError(snapshot.error);

    const isPlaying = Boolean(snapshot.is_playing);
    dom.iconPlay.classList.toggle("is-hidden", isPlaying);
    dom.iconPause.classList.toggle("is-hidden", !isPlaying);
    dom.toggleBtn.setAttribute("aria-label", isPlaying ? "Pause playback" : "Play playback");

    const dur = Math.max(0, Number(snapshot.duration) || 0);
    state.duration = dur;
    dom.seekSlider.max = String(Math.max(1, dur));
    dom.timeDur.textContent = fmtTime(dur);

    if (!state.isSeeking) {
      const rawPos = Math.max(0, Number(snapshot.position) || 0);
      const pos = dur > 0 ? Math.min(rawPos, dur) : rawPos;
      dom.seekSlider.value = String(pos);
      dom.timePos.textContent = fmtTime(pos);
    }

    if (!state.isDraggingMaster && typeof snapshot.master_volume === "number") {
      const pct = Math.round(snapshot.master_volume * 100);
      dom.masterVolSlider.value = String(pct);
      dom.masterVolLabel.textContent = `${pct}%`;
    }

    renderQueue(snapshot.queue || [], Number(snapshot.current_index ?? -1));

    const enabledSet = new Set(enabledList);
    const errors = snapshot.device_errors || {};
    state.deviceEls.forEach((refs, devIdx) => {
      const enabled = enabledSet.has(devIdx);
      refs.checkbox.checked = enabled;
      refs.card.classList.toggle("is-enabled", enabled);
      const errMsg = errors[String(devIdx)] || "";
      refs.errBox.textContent = errMsg ? `Disconnected: ${errMsg}` : "";
      refs.errBox.classList.toggle("is-hidden", !errMsg);
    });
  }

  async function loadDevices(forceRefresh = false) {
    if (cloud.enabled) return;
    showError("");
    const showAll = dom.showAllApis ? dom.showAllApis.checked : false;
    try {
      if (forceRefresh) {
        clearTimers(state.delayTimers);
        clearTimers(state.volumeTimers);
        dom.refreshBtn.disabled = true;
        dom.statusText.textContent = "Refreshing devices";
        const data = await apiJson("/api/devices/refresh", { method: "POST", body: JSON.stringify({ all: showAll }) });
        renderDevices(data.devices || []);
        if (Array.isArray(data.microphones)) renderMicrophones(data.microphones);
        else await loadMicrophones();
        applyState(data.state);
      } else {
        const data = await apiJson(`/api/devices?all=${showAll ? "1" : "0"}`);
        if (data.mode === "cloud") { enableCloudMode(); return; }
        renderDevices(data.devices || []);
      }
    } catch (err) {
      showError(err.message);
    } finally {
      if (!cloud.enabled) dom.refreshBtn.disabled = false;
    }
  }

  async function pollState() {
    if (cloud.enabled) { syncCloudUi(); return; }
    try {
      const snapshot = await apiJson("/api/state");
      if (snapshot.mode === "cloud") { enableCloudMode(); return; }
      applyState(snapshot);
    } catch {
      dom.statusText.textContent = "Reconnecting to local audio server";
    }
  }

  // ---- Event Bindings ----
  dom.searchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const query = dom.searchInput.value.trim();
    if (!query) { showError("Enter a song title, artist, or album to search."); dom.searchInput.focus(); return; }
    showError("");
    switchTab("results");
    renderSkeletons(dom.resultsList);
    dom.searchBtn.disabled = true;
    dom.statusText.textContent = `Searching for ${query}`;
    try {
      const data = await apiJson(`/api/search?q=${encodeURIComponent(query)}`);
      renderSearchResults(data.tracks || []);
      dom.statusText.textContent = `Found ${(data.tracks || []).length} songs`;
    } catch (err) {
      dom.resultsList.replaceChildren(makeEmptyState("Search unavailable", err.message));
      showError(err.message);
    } finally {
      dom.searchBtn.disabled = false;
    }
  });

  dom.globalErrorDismiss.addEventListener("click", () => showError(""));
  dom.tabResults.addEventListener("click", () => switchTab("results"));
  dom.tabQueue.addEventListener("click", () => switchTab("queue"));
  dom.showAllApis?.addEventListener("change", () => loadDevices(false));
  dom.createRoomBtn?.addEventListener("click", () => createSyncRoom());
  dom.joinRoomBtn?.addEventListener("click", () => joinSyncRoom(dom.roomCodeInput?.value || ""));
  dom.leaveRoomBtn?.addEventListener("click", () => leaveRoom("Left Sync Room."));

  dom.copyRoomBtn?.addEventListener("click", async () => {
    const link = `${window.location.origin}${window.location.pathname}?room=${room.code}`;
    try {
      await navigator.clipboard.writeText(link);
      const old = dom.copyRoomBtn.textContent;
      dom.copyRoomBtn.textContent = "Copied!";
      setTimeout(() => { dom.copyRoomBtn.textContent = old; }, 1500);
    } catch {
      window.prompt("Copy this Sync Room invite link:", link);
    }
  });

  dom.guestUnmuteBtn?.addEventListener("click", () => {
    dom.guestUnmuteBtn.classList.add("is-hidden");
    if (room.lastSyncMsg) applyGuestSync(room.lastSyncMsg);
    cloud.audio?.play().catch(() => {});
  });

  dom.guestDelaySlider?.addEventListener("input", () => {
    room.delayMs = Number(dom.guestDelaySlider.value) || 0;
    if (dom.guestDelayVal) dom.guestDelayVal.textContent = `${room.delayMs > 0 ? "+" : ""}${room.delayMs} ms`;
    if (room.role === "guest" && room.lastSyncMsg) applyGuestSync(room.lastSyncMsg);
  });

  dom.refreshBtn?.addEventListener("click", () => (cloud.enabled ? loadBrowserDevices(true) : loadDevices(true)));

  dom.resyncBtn?.addEventListener("click", async () => {
    if (cloud.enabled) return;
    try { applyState(await apiJson("/api/devices/resync", { method: "POST" })); } catch (err) { showError(err.message); }
  });

  dom.autoSyncBtn?.addEventListener("click", async () => {
    if (cloud.enabled) return;
    showError("");
    clearTimers(state.delayTimers);
    dom.autoSyncBtn.disabled = true;
    dom.autoSyncBtn.textContent = "Measuring...";
    if (dom.syncReport) {
      dom.syncReport.replaceChildren();
      dom.syncReport.classList.remove("is-hidden", "is-ok", "is-error");
      dom.syncReport.textContent = "Playing quiet test sweeps on each checked output...";
    }
    try {
      const micVal = dom.micSelect ? dom.micSelect.value : "";
      const res = await fetch("/api/devices/auto-sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mic_index: micVal !== "" ? Number(micVal) : null }),
      });
      const data = await res.json().catch(() => ({}));
      renderSyncReport(data, Boolean(data.ok));
      if (data.state) applyState(data.state);
      if (data.ok) await loadDevices(false);
    } catch (err) {
      renderSyncReport({ error: err.message, results: [] }, false);
    } finally {
      dom.autoSyncBtn.disabled = false;
      dom.autoSyncBtn.textContent = "Auto sync";
    }
  });

  dom.toggleBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (!cloud.audio || !cloud.currentTrackId) return;
      if (!cloud.audio.paused) {
        cloud.wantPlaying = false;
        releaseWakeLock();
        cloud.audio.pause();
      } else {
        cloud.wantPlaying = true;
        requestWakeLock();
        cloud.audio.play().catch(() => {});
      }
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try { applyState(await apiJson("/api/playback/toggle", { method: "POST" })); } catch (err) { showError(err.message); }
  });

  dom.stopBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role === "guest") return;
      cloud.wantPlaying = false;
      releaseWakeLock();
      if (cloud.audio) {
        cloud.audio.pause();
        cloud.audio.currentTime = 0;
        cloud.audio.removeAttribute("src");
        cloud.audio.load();
      }
      cloud.currentTrackId = "";
      cloud.index = -1;
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try { applyState(await apiJson("/api/playback/stop", { method: "POST" })); } catch (err) { showError(err.message); }
  });

  dom.prevBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role !== "guest" && cloud.queue.length) cloudPlayIndex(Math.max(0, cloud.index - 1));
      return;
    }
    try { applyState(await apiJson("/api/playback/prev", { method: "POST" })); } catch (err) { showError(err.message); }
  });

  dom.nextBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role !== "guest" && cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
      return;
    }
    try { applyState(await apiJson("/api/playback/next", { method: "POST" })); } catch (err) { showError(err.message); }
  });

  dom.seekSlider.addEventListener("pointerdown", () => { state.isSeeking = true; });
  dom.seekSlider.addEventListener("pointercancel", () => { state.isSeeking = false; });
  dom.seekSlider.addEventListener("input", () => {
    state.isSeeking = true;
    dom.timePos.textContent = fmtTime(dom.seekSlider.value);
  });
  dom.seekSlider.addEventListener("change", async () => {
    const seconds = Number(dom.seekSlider.value);
    state.isSeeking = false;
    if (cloud.enabled) {
      if (room.role === "guest") return;
      if (cloud.audio && cloud.currentTrackId) cloud.audio.currentTime = seconds;
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try {
      applyState(await apiJson("/api/playback/seek", { method: "POST", body: JSON.stringify({ seconds }) }));
    } catch (err) { showError(err.message); }
  });

  dom.masterVolSlider.addEventListener("pointerdown", () => { state.isDraggingMaster = true; });
  const endMasterDrag = () => { state.isDraggingMaster = false; };
  dom.masterVolSlider.addEventListener("pointerup", endMasterDrag);
  dom.masterVolSlider.addEventListener("pointercancel", endMasterDrag);
  dom.masterVolSlider.addEventListener("change", endMasterDrag);

  dom.masterVolSlider.addEventListener("input", () => {
    const pct = Number(dom.masterVolSlider.value);
    dom.masterVolLabel.textContent = `${pct}%`;
    if (cloud.enabled) {
      cloud.volume = Math.min(100, Math.max(0, pct));
      if (cloud.audio) cloud.audio.volume = cloud.volume / 100;
      return;
    }
    if (state.masterTimer) clearTimeout(state.masterTimer);
    state.masterTimer = setTimeout(() => {
      apiJson("/api/playback/master-volume", { method: "POST", body: JSON.stringify({ volume: pct / 100 }) }).catch((e) => showError(e.message));
    }, 60);
  });

  // Boot
  Promise.all([loadDevices(false), loadMicrophones()]).then(pollState);
  setInterval(() => {
    if (!cloud.enabled && !document.hidden) pollState();
  }, 500);
})();
