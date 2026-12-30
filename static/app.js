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
    devicesSubtitle: document.getElementById("devices-subtitle"),
    localDeviceToolbar: document.getElementById("local-device-toolbar"),
    showAllApis: document.getElementById("show-all-apis"),
    refreshBtn: document.getElementById("refresh-btn"),
    resyncBtn: document.getElementById("resync-btn"),
    autoSyncBtn: document.getElementById("auto-sync-btn"),
    micSelect: document.getElementById("mic-select"),
    syncReport: document.getElementById("sync-report"),
    devicesList: document.getElementById("devices-list"),
    // Online Sync Room controls
    roomPanel: document.getElementById("room-panel"),
    roomIdleControls: document.getElementById("room-idle-controls"),
    roomActiveControls: document.getElementById("room-active-controls"),
    createRoomBtn: document.getElementById("create-room-btn"),
    roomCodeInput: document.getElementById("room-code-input"),
    joinRoomBtn: document.getElementById("join-room-btn"),
    roomBadge: document.getElementById("room-badge"),
    roomRoleBadge: document.getElementById("room-role-badge"),
    copyRoomBtn: document.getElementById("copy-room-btn"),
    leaveRoomBtn: document.getElementById("leave-room-btn"),
    guestUnmuteBtn: document.getElementById("guest-unmute-btn"),
    guestDelayWrap: document.getElementById("guest-delay-wrap"),
    guestDelaySlider: document.getElementById("guest-delay-slider"),
    guestDelayVal: document.getElementById("guest-delay-val"),
    roomStatusText: document.getElementById("room-status-text"),
    // Player dock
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
    wantPlaying: false,
    pendingVideoId: null,
    pendingStartSec: 0,
    pendingAutoPlay: true,
    queue: [],
    index: -1,
    volume: 85,
    keepAliveCtx: null,
    wakeLock: null,
  };

  const room = {
    role: null, // "host" | "guest" | null
    code: "",
    peer: null,
    hostConn: null, // guest -> host DataConnection
    guests: new Map(), // host: peerId -> { conn, deviceName }
    peerList: [], // list of { name, role } shown in Output Devices
    delayMs: 0, // guest fine-tune offset (-500..+500 ms)
    clockOffsetMs: 0, // automatic NTP offset: hostTime - guestTime
    rttMs: 0,
    pingSamples: [],
    clockSyncTimer: null,
    lastSyncMsg: null,
    heartbeatTimer: null,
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

    return `${browser} on ${os}`;
  }

    function updateMediaSession(track, isPlaying, pos = 0, dur = 0) {
    if (!("mediaSession" in navigator)) return;
    if (track) {
      const thumb = track.video_id
        ? `https://i.ytimg.com/vi/${track.video_id}/hqdefault.jpg`
        : "";
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title || "Untitled",
        artist: track.artists || "Unknown Artist",
        album: track.album || "SyncPlay",
        artwork: thumb
          ? [
              { src: thumb, sizes: "480x360", type: "image/jpeg" },
            ]
          : [],
      });
      navigator.mediaSession.playbackState = isPlaying ? "playing" : "paused";
      if (navigator.mediaSession.setPositionState && dur > 0) {
        try {
          navigator.mediaSession.setPositionState({
            duration: dur,
            playbackRate: 1,
            position: Math.min(Math.max(0, pos), dur),
          });
        } catch {
          // Ignore invalid position state
        }
      }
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
        cloud.wantPlaying = true;
        startBgKeepAlive();
        cloud.player.playVideo();
        syncCloudUi();
        broadcastRoomState();
      }
    });
    safeHandler("pause", () => {
      if (cloud.player && cloud.ready) {
        cloud.wantPlaying = false;
        stopBgKeepAlive();
        cloud.player.pauseVideo();
        syncCloudUi();
        broadcastRoomState();
      }
    });
    safeHandler("previoustrack", () => {
      if (room.role === "guest") return;
      if (cloud.queue.length) cloudPlayIndex(Math.max(0, cloud.index - 1));
    });
    safeHandler("nexttrack", () => {
      if (room.role === "guest") return;
      if (cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
    });
    safeHandler("seekto", (details) => {
      if (room.role === "guest") return;
      if (cloud.player && cloud.ready && typeof details.seekTime === "number") {
        cloud.player.seekTo(details.seekTime, true);
        syncCloudUi();
        broadcastRoomState();
      }
    });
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
        broadcastRoomState();
      }
    });
    safeHandler("pause", () => {
      if (cloud.player && cloud.ready) {
        cloud.player.pauseVideo();
        syncCloudUi();
        broadcastRoomState();
      }
    });
    safeHandler("previoustrack", () => {
      if (room.role === "guest") return;
      if (cloud.queue.length) cloudPlayIndex(Math.max(0, cloud.index - 1));
    });
    safeHandler("nexttrack", () => {
      if (room.role === "guest") return;
      if (cloud.index + 1 < cloud.queue.length) cloudPlayIndex(cloud.index + 1);
    });
    safeHandler("seekto", (details) => {
      if (room.role === "guest") return;
      if (cloud.player && cloud.ready && typeof details.seekTime === "number") {
        cloud.player.seekTo(details.seekTime, true);
        syncCloudUi();
        broadcastRoomState();
      }
    });
  }

  function renderCloudDevicesList() {
    if (!cloud.enabled) return;
    dom.devicesList.replaceChildren();
    const frag = document.createDocumentFragment();

    const makeCard = (title, primaryBadge, secondaryBadge, isActive) => {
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
    };

    if (room.role && room.peerList.length) {
      room.peerList.forEach((p) => {
        frag.appendChild(
          makeCard(
            p.isSelf ? `${p.name} (This device)` : p.name,
            p.role === "host" ? "Host" : "Synced",
            p.isSelf ? "Earbuds / Speaker" : "Live room",
            true
          )
        );
      });
    } else {
      frag.appendChild(
        makeCard(
          `This Web Browser (${getBrowserDeviceName()})`,
          "Listening on",
          "System earbuds / speaker",
          true
        )
      );
    }

    dom.devicesList.appendChild(frag);
  }

  async function loadBrowserDevices(askPermission = false) {
    if (room.role) {
      renderCloudDevicesList();
      return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      renderCloudDevicesList();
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
        renderCloudDevicesList();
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
      renderCloudDevicesList();
    }
  }

  // ---- Background / Recent Apps Keep-Alive ----
  function startBgKeepAlive() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx && !cloud.keepAliveCtx) {
        const ctx = new AudioCtx();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.frequency.value = 1;
        gain.gain.value = 0.00001;
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        cloud.keepAliveCtx = ctx;
      } else if (cloud.keepAliveCtx && cloud.keepAliveCtx.state === "suspended") {
        cloud.keepAliveCtx.resume().catch(() => {});
      }
    } catch {
      // Ignore if browser blocks AudioContext
    }
    if ("wakeLock" in navigator && !cloud.wakeLock) {
      navigator.wakeLock
        .request("screen")
        .then((lock) => {
          cloud.wakeLock = lock;
          lock.addEventListener("release", () => {
            cloud.wakeLock = null;
          });
        })
        .catch(() => {});
    }
  }

  function stopBgKeepAlive() {
    if (cloud.wakeLock) {
      cloud.wakeLock.release().catch(() => {});
      cloud.wakeLock = null;
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!cloud.enabled || !cloud.player || !cloud.ready) return;
    if (cloud.wantPlaying) {
      startBgKeepAlive();
      setTimeout(() => {
        if (!cloud.wantPlaying || !cloud.player || !cloud.ready) return;
        const st = cloud.player.getPlayerState?.();
        if (st !== window.YT?.PlayerState?.PLAYING && st !== window.YT?.PlayerState?.BUFFERING) {
          cloud.player.playVideo();
        }
      }, 250);
    }
  });

  // ---- Website Sync Rooms (PeerJS WebRTC P2P + Automatic NTP Sync) ----
  function runAutoClockSync() {
    if (room.role !== "guest" || !room.hostConn || !room.hostConn.open) return;
    room.pingSamples = [];
    for (let i = 0; i < 6; i += 1) {
      setTimeout(() => {
        if (room.role === "guest" && room.hostConn && room.hostConn.open) {
          room.hostConn.send({ type: "ping", t0: Date.now() });
        }
      }, i * 120);
    }
  }

  function handleClockPong(data) {
    if (!data || typeof data.t0 !== "number" || typeof data.hostTime !== "number") return;
    const t3 = Date.now();
    const rtt = Math.max(0, t3 - data.t0);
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
      if (room.lastSyncMsg) {
        applyGuestSync(room.lastSyncMsg);
      }
    }
  }
  function updateRoomUi(statusMsg) {
    if (!dom.roomPanel) return;
    const inRoom = Boolean(room.role);
    if (dom.roomIdleControls) dom.roomIdleControls.classList.toggle("is-hidden", inRoom);
    if (dom.roomActiveControls) dom.roomActiveControls.classList.toggle("is-hidden", !inRoom);
    if (dom.roomBadge) dom.roomBadge.textContent = `Room ${room.code || "----"}`;
    if (dom.roomRoleBadge) {
      dom.roomRoleBadge.textContent =
        room.role === "host"
          ? `Host · ${room.guests.size + 1} device${room.guests.size ? "s" : ""}`
          : "Guest (Synced)";
    }
    if (dom.guestDelayWrap) {
      dom.guestDelayWrap.classList.toggle("is-hidden", room.role !== "guest");
    }
    if (dom.guestUnmuteBtn && room.role !== "guest") {
      dom.guestUnmuteBtn.classList.add("is-hidden");
    }
    if (statusMsg && dom.roomStatusText) {
      dom.roomStatusText.textContent = statusMsg;
    }
    renderCloudDevicesList();
  }

  function buildRoomSnapshot() {
    const track = cloud.queue[cloud.index] || null;
    let pos = 0;
    let playing = false;
    if (cloud.player && cloud.ready) {
      pos = Number(cloud.player.getCurrentTime?.() || 0);
      playing = cloud.player.getPlayerState?.() === window.YT?.PlayerState?.PLAYING;
    }
    return {
      type: "sync",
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
    const rawPeers = [
      { id: room.peer?.id || "host", name: getBrowserDeviceName(), role: "host" },
    ];
    room.guests.forEach((info, peerId) => {
      rawPeers.push({ id: peerId, name: info.deviceName, role: "guest" });
    });
    room.peerList = rawPeers.map((p) => ({
      name: p.name,
      role: p.role,
      isSelf: p.role === "host",
    }));
    room.guests.forEach((info, peerId) => {
      if (info.conn && info.conn.open) {
        info.conn.send({
          type: "peers",
          peers: rawPeers.map((p) => ({
            name: p.name,
            role: p.role,
            isSelf: p.id === peerId,
          })),
        });
      }
    });
    updateRoomUi(
      room.guests.size
        ? `${room.guests.size + 1} devices connected in Room ${room.code}. Play any song to listen together.`
        : `Room ${room.code} ready. Share the invite link or code with Phone 2.`
    );
  }

  function broadcastRoomState(targetConn = null) {
    if (room.role !== "host") return;
    const payload = buildRoomSnapshot();
    if (targetConn && targetConn.open) {
      targetConn.send(payload);
      return;
    }
    room.guests.forEach((info) => {
      if (info.conn && info.conn.open) {
        info.conn.send(payload);
      }
    });
  }

  function applyGuestSync(msg) {
    if (room.role !== "guest" || !msg) return;
    room.lastSyncMsg = msg;

    if (Array.isArray(msg.queue)) {
      cloud.queue = msg.queue;
      cloud.index = typeof msg.index === "number" ? msg.index : -1;
    }

    const track = msg.track || cloud.queue[cloud.index] || null;
    if (!track) {
      if (cloud.player && cloud.ready) {
        cloud.player.stopVideo();
      }
      syncCloudUi();
      return;
    }

    cloud.wantPlaying = Boolean(msg.isPlaying);
    if (cloud.wantPlaying) startBgKeepAlive();
    const estHostNow = Date.now() + room.clockOffsetMs;
    const elapsedSec = msg.isPlaying ? Math.max(0, (estHostNow - Number(msg.sentAt || estHostNow)) / 1000) : 0;
    const targetSec = Math.max(0, Number(msg.position || 0) + elapsedSec + room.delayMs / 1000);

    initCloudPlayer();
    if (!cloud.player || !cloud.ready) {
      cloud.pendingVideoId = track.video_id;
      cloud.pendingStartSec = targetSec;
      cloud.pendingAutoPlay = Boolean(msg.isPlaying);
      syncCloudUi();
      return;
    }

    const currentVideoId = cloud.player.getVideoData?.()?.video_id || "";
    if (currentVideoId !== track.video_id) {
      if (msg.isPlaying) {
        cloud.player.loadVideoById({ videoId: track.video_id, startSeconds: targetSec });
      } else {
        cloud.player.cueVideoById({ videoId: track.video_id, startSeconds: targetSec });
      }
      cloud.player.setVolume(cloud.volume);
    } else {
      const curPos = Number(cloud.player.getCurrentTime?.() || 0);
      if (Math.abs(curPos - targetSec) > 0.40) {
        cloud.player.seekTo(targetSec, true);
      }
      const ytState = cloud.player.getPlayerState?.();
      if (msg.isPlaying && ytState !== window.YT?.PlayerState?.PLAYING && ytState !== window.YT?.PlayerState?.BUFFERING) {
        cloud.player.playVideo();
      } else if (!msg.isPlaying && ytState === window.YT?.PlayerState?.PLAYING) {
        cloud.player.pauseVideo();
      }
    }

    // Check if mobile browser blocked autoplay and show 1-tap unmute button
    if (msg.isPlaying && dom.guestUnmuteBtn) {
      setTimeout(() => {
        if (room.role !== "guest" || !cloud.player || !cloud.ready) return;
        const st = cloud.player.getPlayerState?.();
        const blocked =
          st === window.YT?.PlayerState?.UNSTARTED ||
          st === window.YT?.PlayerState?.CUED ||
          st === window.YT?.PlayerState?.PAUSED;
        if (room.lastSyncMsg?.isPlaying && blocked) {
          dom.guestUnmuteBtn.classList.remove("is-hidden");
        } else {
          dom.guestUnmuteBtn.classList.add("is-hidden");
        }
      }, 900);
    }

    syncCloudUi();
  }

  function leaveRoom(message = "Left Sync Room.") {
    if (room.heartbeatTimer) {
      clearInterval(room.heartbeatTimer);
      room.heartbeatTimer = null;
    }
    if (room.clockSyncTimer) {
      clearInterval(room.clockSyncTimer);
      room.clockSyncTimer = null;
    }
    room.clockOffsetMs = 0;
    room.rttMs = 0;
    room.pingSamples = [];
    if (room.hostConn) {
      try { room.hostConn.close(); } catch {}
      room.hostConn = null;
    }
    room.guests.forEach((info) => {
      try { info.conn.close(); } catch {}
    });
    room.guests.clear();
    if (room.peer) {
      try { room.peer.destroy(); } catch {}
      room.peer = null;
    }
    room.role = null;
    room.code = "";
    room.peerList = [];
    room.lastSyncMsg = null;
    const url = new URL(window.location.href);
    url.searchParams.delete("room");
    window.history.replaceState({}, "", url.toString());
    updateRoomUi(message);
    syncCloudUi();
  }
  function createSyncRoom() {
    if (typeof window.Peer !== "function") {
      showError("Sync Room library is still loading. Please try again in a second.");
      return;
    }
    leaveRoom("");
    const code = String(Math.floor(1000 + Math.random() * 9000));
    const peerId = `syncplay-room-${code}`;
    room.role = "host";
    room.code = code;
    room.peerList = [{ name: getBrowserDeviceName(), role: "host", isSelf: true }];
    updateRoomUi(`Creating Room ${code}...`);

    const peer = new window.Peer(peerId);
    room.peer = peer;

    peer.on("open", () => {
      const url = new URL(window.location.href);
      url.searchParams.set("room", code);
      window.history.replaceState({}, "", url.toString());
      rebuildAndBroadcastPeers();
      room.heartbeatTimer = setInterval(() => {
        if (room.role === "host" && room.guests.size > 0) {
          broadcastRoomState();
        }
      }, 1500);
    });

    peer.on("connection", (conn) => {
      conn.on("open", () => {
        room.guests.set(conn.peer, { conn, deviceName: "Connected Device" });
        rebuildAndBroadcastPeers();
        broadcastRoomState(conn);
      });
      conn.on("data", (data) => {
        if (!data || typeof data !== "object") return;
        if (data.type === "ping") {
          if (conn.open) {
            conn.send({ type: "pong", t0: data.t0, hostTime: Date.now() });
          }
          return;
        }
        if (data.type === "hello") {
          room.guests.set(conn.peer, {
            conn,
            deviceName: String(data.deviceName || "Connected Device"),
          });
          rebuildAndBroadcastPeers();
          broadcastRoomState(conn);
        }
      });
      conn.on("close", () => {
        room.guests.delete(conn.peer);
        rebuildAndBroadcastPeers();
      });
      conn.on("error", () => {
        room.guests.delete(conn.peer);
        rebuildAndBroadcastPeers();
      });
    });

    peer.on("error", (err) => {
      if (err && err.type === "unavailable-id") {
        createSyncRoom();
        return;
      }
      showError(`Sync Room error: ${err?.message || err?.type || "Connection failed"}`);
      leaveRoom("Could not start Sync Room. Try again.");
    });
  }

  function joinSyncRoom(rawCode) {
    const code = String(rawCode || "").replace(/\D/g, "").slice(0, 6);
    if (!code) {
      showError("Enter the 4-digit Room code shown on Phone 1.");
      return;
    }
    if (typeof window.Peer !== "function") {
      showError("Sync Room library is still loading. Please try again in a second.");
      return;
    }
    showError("");
    leaveRoom("");
    initCloudPlayer();

    room.role = "guest";
    room.code = code;
    room.peerList = [{ name: getBrowserDeviceName(), role: "guest", isSelf: true }];
    updateRoomUi(`Connecting to Room ${code}...`);

    const peer = new window.Peer();
    room.peer = peer;

    peer.on("open", () => {
      const conn = peer.connect(`syncplay-room-${code}`, { reliable: true });
      room.hostConn = conn;

      conn.on("open", () => {
        conn.send({ type: "hello", deviceName: getBrowserDeviceName() });
        updateRoomUi(`Connected to Room ${code}. Auto-syncing clock...`);
        runAutoClockSync();
        room.clockSyncTimer = setInterval(runAutoClockSync, 15000);
      });

      conn.on("data", (data) => {
        if (!data || typeof data !== "object") return;
        if (data.type === "pong") {
          handleClockPong(data);
        } else if (data.type === "sync") {
          applyGuestSync(data);
        } else if (data.type === "peers" && Array.isArray(data.peers)) {
          room.peerList = data.peers;
          renderCloudDevicesList();
        }
      });

      conn.on("close", () => {
        leaveRoom("Host ended the Sync Room.");
      });

      conn.on("error", () => {
        leaveRoom("Lost connection to Room Host.");
      });
    });

    peer.on("error", (err) => {
      showError(
        err?.type === "peer-unavailable"
          ? `Room ${code} not found. Make sure Phone 1 clicked Create Sync Room first.`
          : `Sync Room error: ${err?.message || err?.type || "Could not connect"}`
      );
      leaveRoom(`Could not join Room ${code}.`);
    });
  }

  // ---- YouTube Cloud Player ----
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
            if (cloud.pendingAutoPlay) {
              cloud.player.loadVideoById({
                videoId: cloud.pendingVideoId,
                startSeconds: cloud.pendingStartSec || 0,
              });
            } else {
              cloud.player.cueVideoById({
                videoId: cloud.pendingVideoId,
                startSeconds: cloud.pendingStartSec || 0,
              });
            }
            cloud.pendingVideoId = null;
            cloud.pendingStartSec = 0;
          }
        },
        onStateChange: (ev) => {
          if (!cloud.enabled) return;
          if (ev.data === window.YT.PlayerState.ENDED && room.role !== "guest") {
            cloudPlayIndex(cloud.index + 1);
          }
          if (ev.data === window.YT.PlayerState.PLAYING && dom.guestUnmuteBtn) {
            dom.guestUnmuteBtn.classList.add("is-hidden");
          }
          syncCloudUi();
          if (room.role === "host") {
            broadcastRoomState();
          }
        },
        onError: () => {
          if (!cloud.enabled) return;
          showError("This track is blocked from browser embed playback. Skipping to next...");
          if (room.role !== "guest") {
            cloudPlayIndex(cloud.index + 1);
          }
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
    cloud.wantPlaying = true;
    startBgKeepAlive();
    const track = cloud.queue[idx];
    initCloudPlayer();
    if (cloud.player && cloud.ready) {
      cloud.player.loadVideoById(track.video_id);
      cloud.player.setVolume(cloud.volume);
    } else {
      cloud.pendingVideoId = track.video_id;
      cloud.pendingStartSec = 0;
      cloud.pendingAutoPlay = true;
    }
    syncCloudUi();
    if (room.role === "host") {
      broadcastRoomState();
    }
  }

  async function cloudPlayTrack(track) {
    if (room.role === "guest") {
      showError("You are in Guest mode. Leave the room or ask the Host to change the song.");
      return;
    }
    cloud.queue = [track];
    cloud.index = 0;
    switchTab("queue");
    cloudPlayIndex(0);
    try {
      const radio = await apiJson(`/api/radio?video_id=${encodeURIComponent(track.video_id)}`);
      if (cloud.queue[0] && cloud.queue[0].video_id === track.video_id) {
        cloud.queue = [track, ...(radio.tracks || [])];
        syncCloudUi();
        if (room.role === "host") {
          broadcastRoomState();
        }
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
    const modeTag =
      room.role === "host"
        ? `Room ${room.code} Host`
        : room.role === "guest"
          ? `Room ${room.code} Guest`
          : "Online";
    applyState({
      status: track
        ? playing
          ? `Playing '${track.title}' (${modeTag})`
          : `Paused '${track.title}' (${modeTag})`
        : room.role
          ? `Connected to Room ${room.code}`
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
   updateMediaSession(track, playing, pos, dur);

  }

  function enableCloudMode() {
    if (cloud.enabled) return;
    cloud.enabled = true;
    initCloudPlayer();
    bindMediaSessionControls();
    if (dom.localDeviceToolbar) dom.localDeviceToolbar.classList.add("is-hidden");
    if (dom.roomPanel) dom.roomPanel.classList.remove("is-hidden");
    if (dom.devicesSubtitle) {
      dom.devicesSubtitle.textContent = "Sync multiple phones & laptops over the web";
    }
    if (dom.refreshBtn) dom.refreshBtn.disabled = false;
    if (dom.resyncBtn) dom.resyncBtn.disabled = true;
    if (dom.autoSyncBtn) dom.autoSyncBtn.classList.add("is-hidden");

    renderCloudDevicesList();

    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
      navigator.mediaDevices.addEventListener("devicechange", () => {
        if (cloud.enabled && !room.role) loadBrowserDevices(false);
      });
    }

    // Pre-fill room code if opened via invite link (?room=XXXX)
    const inviteCode = new URLSearchParams(window.location.search).get("room");
    if (inviteCode && dom.roomCodeInput) {
      dom.roomCodeInput.value = inviteCode.replace(/\D/g, "").slice(0, 6);
      if (dom.roomStatusText) {
        dom.roomStatusText.textContent = `Invite detected for Room ${dom.roomCodeInput.value}. Tap Join Room to connect and sync audio.`;
      }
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
            if (room.role === "guest") {
              showError("Only the Room Host can change tracks.");
              return;
            }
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
      volSlider.className = "range";
      volSlider.min = "0";
      volSlider.max = "150";
      volSlider.step = "1";
      volSlider.value = String(initialVolPct);
      volSlider.id = `dev-vol-${dev.index}`;
      volTitle.htmlFor = volSlider.id;

      volGroup.append(volHeader, volSlider);

      // Per-device delay offset
      const delayGroup = document.createElement("div");
      delayGroup.className = "slider-group";
      const delayHeader = document.createElement("div");
      delayHeader.className = "slider-header";
      const delayTitle = document.createElement("label");
      delayTitle.className = "caption-4 muted";
      delayTitle.textContent = "Delay offset";
      const delayVal = document.createElement("span");
      delayVal.className = "caption-4 mono";
      const initialDelay = Math.round(Number(dev.delay_ms) || 0);
      delayVal.textContent = `${initialDelay} ms`;
      delayHeader.append(delayTitle, delayVal);

      const delaySlider = document.createElement("input");
      delaySlider.type = "range";
      delaySlider.className = "range";
      delaySlider.min = "0";
      delaySlider.max = String(maxDelayMs);
      delaySlider.step = "1";
      delaySlider.value = String(initialDelay);
       delaySlider.id = `dev-delay-${dev.index}`;
      delayTitle.htmlFor = delaySlider.id;

      delayGroup.append(delayHeader, delaySlider);
      controls.append(volGroup, delayGroup);

      const errBox = document.createElement("p");
      errBox.className = dev.error ? "device-error caption-5" : "device-error caption-5 is-hidden";
      errBox.textContent = dev.error ? `Disconnected: ${dev.error}` : "";

      checkbox.addEventListener("change", async () => {
        showError("");
        const enabled = checkbox.checked;
        card.classList.toggle("is-enabled", enabled);
        try {
          const snapshot = await apiJson(`/api/devices/${dev.index}/toggle`, {
            method: "POST",
            body: JSON.stringify({ enabled }),
          });
          applyState(snapshot);
        } catch (err) {
          checkbox.checked = !enabled;
          card.classList.toggle("is-enabled", !enabled);
          showError(err.message);
        }
      });

      volSlider.addEventListener("input", () => {
        const pct = Number(volSlider.value);
        volVal.textContent = `${pct}%`;
        scheduleDeviceUpdate(state.volumeTimers, dev.index, () => {
          apiJson(`/api/devices/${dev.index}/volume`, {
            method: "POST",
            body: JSON.stringify({ volume: pct / 100 }),
          }).catch((err) => showError(err.message));
        });
      });

      delaySlider.addEventListener("input", () => {
        const ms = Number(delaySlider.value);
        delayVal.textContent = `${ms} ms`;
        scheduleDeviceUpdate(state.delayTimers, dev.index, () => {
          apiJson(`/api/devices/${dev.index}/delay`, {
            method: "POST",
            body: JSON.stringify({ delay_ms: ms }),
          }).catch((err) => showError(err.message));
        });
      });

      card.append(head, controls, errBox);
      frag.appendChild(card);
      state.deviceEls.set(dev.index, { card, checkbox, errBox });
    });

    dom.devicesList.appendChild(frag);
  }
  function renderMicrophones(mics) {
    if (!dom.micSelect) {
      return;
    }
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
    if (prev && mics.some((m) => String(m.index) === prev)) {
      dom.micSelect.value = prev;
    }
  }

  async function loadMicrophones() {
    if (!dom.micSelect) {
      return;
    }
    try {
      const data = await apiJson("/api/microphones");
      renderMicrophones(data.microphones || []);
    } catch {
      renderMicrophones([]);
    }
  }

  function renderSyncReport(payload, isOk) {
    if (!dom.syncReport) {
      return;
    }
    dom.syncReport.replaceChildren();
    dom.syncReport.classList.remove("is-hidden", "is-ok", "is-error");
    dom.syncReport.classList.add(isOk ? "is-ok" : "is-error");

    const summary = document.createElement("p");
    summary.className = "caption-4";
    summary.textContent = isOk
      ? "Measured offsets applied and saved"
      : payload.error || "Auto sync could not complete";
    dom.syncReport.appendChild(summary);

    (payload.results || []).forEach((item) => {
      const row = document.createElement("div");
      row.className = "sync-report-line caption-5 muted";
      const name = document.createElement("span");
      name.textContent = item.name;
      const detail = document.createElement("span");
      detail.className = "mono";
      if (item.ok && typeof item.delay_ms === "number") {
        detail.textContent = `${item.raw_ms} ms raw -> ${item.delay_ms} ms delay`;
      } else if (item.ok) {
        detail.textContent = `${item.raw_ms} ms raw (SNR ${item.snr})`;
      } else {
        detail.textContent = item.error || "No sweep detected";
      }
      row.append(name, detail);
      dom.syncReport.appendChild(row);
    });
  }

  function applyState(snapshot) {
    if (!snapshot) {
      return;
    }

    if (snapshot.current_track) {
      dom.nowTitle.textContent = snapshot.current_track.title;
      dom.nowArtists.textContent = snapshot.current_track.artists;
    } else {
      dom.nowTitle.textContent = "No track selected";
      dom.nowArtists.textContent = "Select a song from search results";
    }

    const enabledList = snapshot.enabled_devices || [];
    const enabledCount = enabledList.length;
    if (cloud.enabled) {
      const totalRoomDevices = room.role ? Math.max(1, room.peerList.length) : 1;
      dom.activeOutputsBadge.textContent = room.role
        ? `${totalRoomDevices} synced`
        : "Online audio";
    } else {
      dom.activeOutputsBadge.textContent =
        enabledCount === 1 ? "1 output" : `${enabledCount} outputs`;
    }

    dom.statusText.textContent = snapshot.status || "Ready";
    if (snapshot.error) {
      showError(snapshot.error);
    }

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
    if (cloud.enabled) {
      return;
    }
    showError("");
    const showAll = dom.showAllApis ? dom.showAllApis.checked : false;
    try {
      if (forceRefresh) {
        clearTimers(state.delayTimers);
        clearTimers(state.volumeTimers);
        dom.refreshBtn.disabled = true;
        dom.statusText.textContent = "Refreshing devices";
        const data = await apiJson("/api/devices/refresh", {
          method: "POST",
          body: JSON.stringify({ all: showAll }),
        });
        renderDevices(data.devices || []);
        if (Array.isArray(data.microphones)) {
          renderMicrophones(data.microphones);
        } else {
          await loadMicrophones();
        }
        applyState(data.state);
      } else {
        const data = await apiJson(`/api/devices?all=${showAll ? "1" : "0"}`);
        if (data.mode === "cloud") {
          enableCloudMode();
          return;
        }
        renderDevices(data.devices || []);
      }
    } catch (err) {
      showError(err.message);
    } finally {
      if (!cloud.enabled) {
        dom.refreshBtn.disabled = false;
      }
    }
  }

  async function pollState() {
    if (cloud.enabled) {
      syncCloudUi();
      return;
    }
    try {
      const snapshot = await apiJson("/api/state");
      if (snapshot.mode === "cloud") {
        enableCloudMode();
        return;
      }
      applyState(snapshot);
    } catch {
      dom.statusText.textContent = "Reconnecting to local audio server";
    }
  }

  // ---- Event Bindings ----
  dom.searchForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const query = dom.searchInput.value.trim();
    if (!query) {
      showError("Enter a song title, artist, or album to search.");
      dom.searchInput.focus();
      return;
    }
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
      dom.resultsList.replaceChildren(
        makeEmptyState("Search unavailable", err.message)
      );
      showError(err.message);
    } finally {
      dom.searchBtn.disabled = false;
    }
  });

  dom.globalErrorDismiss.addEventListener("click", () => showError(""));
  dom.tabResults.addEventListener("click", () => switchTab("results"));
  dom.tabQueue.addEventListener("click", () => switchTab("queue"));
  if (dom.showAllApis) {
    dom.showAllApis.addEventListener("change", () => loadDevices(false));
  }

  // Room buttons
  if (dom.createRoomBtn) {
    dom.createRoomBtn.addEventListener("click", () => createSyncRoom());
  }
  if (dom.joinRoomBtn) {
    dom.joinRoomBtn.addEventListener("click", () => {
      joinSyncRoom(dom.roomCodeInput ? dom.roomCodeInput.value : "");
    });
  }
  if (dom.copyRoomBtn) {
    dom.copyRoomBtn.addEventListener("click", async () => {
      const link = `${window.location.origin}${window.location.pathname}?room=${room.code}`;
      try {
        await navigator.clipboard.writeText(link);
        const old = dom.copyRoomBtn.textContent;
        dom.copyRoomBtn.textContent = "Copied!";
        setTimeout(() => {
          dom.copyRoomBtn.textContent = old;
        }, 1500);
      } catch {
        window.prompt("Copy this Sync Room invite link:", link);
      }
    });
  }
  if (dom.leaveRoomBtn) {
    dom.leaveRoomBtn.addEventListener("click", () => leaveRoom("Left Sync Room."));
  }
  if (dom.guestUnmuteBtn) {
    dom.guestUnmuteBtn.addEventListener("click", () => {
      dom.guestUnmuteBtn.classList.add("is-hidden");
      if (room.lastSyncMsg) {
        applyGuestSync(room.lastSyncMsg);
      }
      if (cloud.player && cloud.ready) {
        cloud.player.playVideo();
      }
    });
  }
  if (dom.guestDelaySlider) {
    dom.guestDelaySlider.addEventListener("input", () => {
      room.delayMs = Number(dom.guestDelaySlider.value) || 0;
      if (dom.guestDelayVal) {
        dom.guestDelayVal.textContent = `${room.delayMs > 0 ? "+" : ""}${room.delayMs} ms`;
      }
      if (room.role === "guest" && room.lastSyncMsg) {
        applyGuestSync(room.lastSyncMsg);
      }
    });
  }

  if (dom.refreshBtn) {
    dom.refreshBtn.addEventListener("click", () => {
      if (cloud.enabled) {
        loadBrowserDevices(true);
      } else {
        loadDevices(true);
      }
    });
  }

  if (dom.resyncBtn) {
    dom.resyncBtn.addEventListener("click", async () => {
      if (cloud.enabled) return;
      try {
        const snapshot = await apiJson("/api/devices/resync", { method: "POST" });
        applyState(snapshot);
      } catch (err) {
        showError(err.message);
      }
    });
  }

  if (dom.autoSyncBtn) {
    dom.autoSyncBtn.addEventListener("click", async () => {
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
          body: JSON.stringify({
            mic_index: micVal !== "" ? Number(micVal) : null,
          }),
        });
        const data = await res.json().catch(() => ({}));
        renderSyncReport(data, Boolean(data.ok));
        if (data.state) {
          applyState(data.state);
        }
        if (data.ok) {
          await loadDevices(false);
        }
      } catch (err) {
        renderSyncReport({ error: err.message, results: [] }, false);
      } finally {
        dom.autoSyncBtn.disabled = false;
        dom.autoSyncBtn.textContent = "Auto sync";
      }
    });
  }

  dom.toggleBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (!cloud.player || !cloud.ready) return;
      const isPlaying = cloud.player.getPlayerState?.() === window.YT?.PlayerState?.PLAYING;
      if (isPlaying) {
        cloud.wantPlaying = false;
        stopBgKeepAlive();
        cloud.player.pauseVideo();
      } else {
        cloud.wantPlaying = true;
        startBgKeepAlive();
        cloud.player.playVideo();
      }
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try {
      const snapshot = await apiJson("/api/playback/toggle", { method: "POST" });
      applyState(snapshot);
    } catch (err) {
      showError(err.message);
    }
  });

  dom.stopBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role === "guest") return;
      cloud.wantPlaying = false;
      stopBgKeepAlive();
      if (cloud.player && cloud.ready) {
        cloud.player.stopVideo();
      }
      cloud.index = -1;
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try {
      const snapshot = await apiJson("/api/playback/stop", { method: "POST" });
      applyState(snapshot);
    } catch (err) {
      showError(err.message);
    }
  });

  dom.prevBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role === "guest") return;
      if (cloud.queue.length) {
        cloudPlayIndex(Math.max(0, cloud.index - 1));
      }
      return;
    }
    try {
      const snapshot = await apiJson("/api/playback/prev", { method: "POST" });
      applyState(snapshot);
    } catch (err) {
      showError(err.message);
    }
  });

  dom.nextBtn.addEventListener("click", async () => {
    if (cloud.enabled) {
      if (room.role === "guest") return;
      if (cloud.index + 1 < cloud.queue.length) {
        cloudPlayIndex(cloud.index + 1);
      }
      return;
    }
    try {
      const snapshot = await apiJson("/api/playback/next", { method: "POST" });
      applyState(snapshot);
    } catch (err) {
      showError(err.message);
    }
  });

  dom.seekSlider.addEventListener("pointerdown", () => {
    state.isSeeking = true;
  });

  dom.seekSlider.addEventListener("pointercancel", () => {
    state.isSeeking = false;
  });

  dom.seekSlider.addEventListener("input", () => {
    state.isSeeking = true;
    dom.timePos.textContent = fmtTime(dom.seekSlider.value);
  });

  dom.seekSlider.addEventListener("change", async () => {
    const seconds = Number(dom.seekSlider.value);
    state.isSeeking = false;
    if (cloud.enabled) {
      if (room.role === "guest") return;
      if (cloud.player && cloud.ready) {
        cloud.player.seekTo(seconds, true);
      }
      syncCloudUi();
      if (room.role === "host") broadcastRoomState();
      return;
    }
    try {
      const snapshot = await apiJson("/api/playback/seek", {
        method: "POST",
        body: JSON.stringify({ seconds }),
      });
      applyState(snapshot);
    } catch (err) {
      showError(err.message);
    }
  });

  dom.masterVolSlider.addEventListener("pointerdown", () => {
    state.isDraggingMaster = true;
  });

  const endMasterDrag = () => {
    state.isDraggingMaster = false;
  };
  dom.masterVolSlider.addEventListener("pointerup", endMasterDrag);
  dom.masterVolSlider.addEventListener("pointercancel", endMasterDrag);
  dom.masterVolSlider.addEventListener("change", endMasterDrag);

  dom.masterVolSlider.addEventListener("input", () => {
    const pct = Number(dom.masterVolSlider.value);
    dom.masterVolLabel.textContent = `${pct}%`;
    if (cloud.enabled) {
      cloud.volume = Math.min(100, Math.max(0, pct));
      if (cloud.player && cloud.ready) {
        cloud.player.setVolume(cloud.volume);
      }
      return;
    }
    if (state.masterTimer) {
      clearTimeout(state.masterTimer);
    }
    state.masterTimer = setTimeout(() => {
      apiJson("/api/playback/master-volume", {
        method: "POST",
        body: JSON.stringify({ volume: pct / 100 }),
      }).catch((err) => showError(err.message));
    }, 60);
  });

  // Boot
  Promise.all([loadDevices(false), loadMicrophones()]).then(pollState);
  setInterval(() => {
    if (cloud.enabled || !document.hidden) {
      pollState();
    }
  }, 500);
})();
