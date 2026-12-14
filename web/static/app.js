(() => {
  "use strict";

  const AVATAR_COLORS = [
    "#0084FF", "#00B2FF", "#7C3AED", "#EC4899",
    "#F59E0B", "#10B981", "#EF4444", "#06B6D4",
  ];
  const EMOJIS = [
    "😀", "😂", "😍", "🥳", "😎",
    "🤔", "😭", "👍", "👏", "🔥",
    "❤️", "✨", "🎉", "💯", "🙏",
    "👀", "💻", "🌐", "📡", "🚀",
  ];
  const MAX_FILE_BYTES = 200 * 1024 * 1024;
  const FILE_CHUNK_SIZE = 256 * 1024;
  const ROOM_COLORS = {};

  const $ = (id) => document.getElementById(id);

  // State
  const state = {
    ws: null,
    connected: false,
    manualDisconnect: false,
    reconnectAttempts: 0,
    reconnectStartedAt: 0,
    reconnectTimer: null,
    pingTimer: null,
    statsTimer: null,
    credentials: null,
    selectedColor: localStorage.getItem("tcp_color") || AVATAR_COLORS[0],
    soundEnabled: localStorage.getItem("tcp_sound") !== "false",
    notifyEnabled: localStorage.getItem("tcp_notify") === "true",
    myNick: "",
    myRole: "user",
    myColor: AVATAR_COLORS[0],
    rooms: [],
    users: [],
    bans: [],
    audit: [],
    activeConv: { type: "room", target: "General" },
    conversations: new Map(), // key -> array of messages
    hasMoreHistory: new Map(), // key -> boolean
    historyCursors: new Map(), // key -> { before_ts, before_rowid }
    unread: new Map(), // key -> number
    firstUnreadId: new Map(), // key -> msg_id
    drafts: new Map(), // key -> string
    previews: new Map(), // key -> { text, ts }
    msgIndex: new Map(), // msg_id -> { key, msg, node }
    clientPending: new Map(), // client_id -> { key, msg, node }
    offlineQueue: [], // [{ type, payload, clientId, key }]
    typingTimers: new Map(), // convKey -> Map<nick, timerId>
    latestServerTs: 0,
    pendingNewCount: 0,
    replyTo: null,
    pendingFile: null, // { file, dataUrl, cancelled }
    uploadWaiters: new Map(),
    reactTargetMsgId: null,
    typingActive: false,
    typingTarget: null,
    typingStopTimer: null,
    modDialogMode: null, // { action, target }
  };

  // DOM References
  const el = {
    connBanner: $("conn-banner"),
    connBannerText: $("conn-banner-text"),
    loginView: $("login-view"),
    loginForm: $("login-form"),
    nickInput: $("nick-input"),
    nickError: $("nick-error"),
    adminToggle: $("admin-toggle"),
    adminToggleBtn: $("admin-toggle-btn"),
    adminPwWrap: $("admin-pw-wrap"),
    adminPwInput: $("admin-pw-input"),
    adminPwError: $("admin-pw-error"),
    loginError: $("login-error"),
    connectBtn: $("connect-btn"),
    connectSpinner: $("connect-spinner"),
    connectLabel: $("connect-label"),
    loginAvatarPreview: $("login-avatar-preview"),
    colorSwatches: $("color-swatches"),

    workspace: $("workspace"),
    settingsMenuBtn: $("settings-menu-btn"),
    settingsPopover: $("settings-popover"),
    inviteBtn: $("invite-btn"),
    notifyToggleBtn: $("notify-toggle-btn"),
    notifyMenuLabel: $("notify-menu-label"),
    soundToggleBtn: $("sound-toggle-btn"),
    soundMenuLabel: $("sound-menu-label"),
    themeToggleBtn: $("theme-toggle-btn"),
    themeMenuLabel: $("theme-menu-label"),
    newRoomBtn: $("new-room-btn"),
    disconnectBtn: $("disconnect-btn"),
    confirmDisconnectDialog: $("confirm-disconnect-dialog"),
    confirmDisconnectCancel: $("confirm-disconnect-cancel"),
    confirmDisconnectOk: $("confirm-disconnect-ok"),
    myAvatar: $("my-avatar"),
    myName: $("my-name"),
    myConnStatus: $("my-conn-status"),
    myConnText: $("my-conn-text"),
    myAdminBadge: $("my-admin-badge"),
    sidebarSearch: $("sidebar-search"),
    roomsList: $("rooms-list"),
    usersList: $("users-list"),
    onlineCount: $("online-count"),

    mobileBackBtn: $("mobile-back-btn"),
    sidebarToggleBtn: $("sidebar-toggle-btn"),
    chatAvatar: $("chat-avatar"),
    chatTitle: $("chat-title"),
    chatSubtitle: $("chat-subtitle"),
    convSearchToggle: $("conv-search-toggle"),
    convSearchBar: $("conv-search-bar"),
    convSearchInput: $("conv-search-input"),
    convSearchCount: $("conv-search-count"),
    convSearchClose: $("conv-search-close"),
    convSearchEmpty: $("conv-search-empty"),
    rttBadge: $("rtt-badge"),
    infoToggleBtn: $("info-toggle-btn"),

    dropZone: $("drop-zone"),
    dropOverlay: $("drop-overlay"),
    messageFeed: $("message-feed"),
    loadOlderWrap: $("load-older-wrap"),
    loadOlderBtn: $("load-older-btn"),
    olderSkeleton: $("older-skeleton"),
    feedSkeleton: $("feed-skeleton"),
    emptyState: $("empty-state"),
    messagesContainer: $("messages-container"),
    jumpLatestBtn: $("jump-latest-btn"),
    typingBar: $("typing-bar"),
    charCounter: $("char-counter"),

    replyBar: $("reply-bar"),
    replyBarSender: $("reply-bar-sender"),
    replyBarSnippet: $("reply-bar-snippet"),
    replyBarCancel: $("reply-bar-cancel"),

    attachBar: $("attach-bar"),
    attachThumb: $("attach-thumb"),
    attachName: $("attach-name"),
    attachSize: $("attach-size"),
    attachStatus: $("attach-status"),
    attachProgressWrap: $("attach-progress-wrap"),
    attachProgressbar: $("attach-progressbar"),
    attachProgressFill: $("attach-progress-fill"),
    attachProgressPct: $("attach-progress-pct"),
    attachCancelBtn: $("attach-cancel-btn"),

    composerForm: $("composer-form"),
    fileInput: $("file-input"),
    attachBtn: $("attach-btn"),
    emojiBtn: $("emoji-btn"),
    messageInput: $("message-input"),
    sendBtn: $("send-btn"),

    infoPanel: $("info-panel"),
    mobileInfoBack: $("mobile-info-back"),
    tabBtns: [
      $("tab-btn-members"),
      $("tab-btn-network"),
      $("tab-btn-admin"),
    ],
    tabPanels: [
      $("tab-members"),
      $("tab-network"),
      $("tab-admin"),
    ],
    membersList: $("members-list"),
    netState: $("net-state"),
    netLocal: $("net-local"),
    netRemote: $("net-remote"),
    netRtt: $("net-rtt"),
    netTx: $("net-tx"),
    netRx: $("net-rx"),
    netPingBtn: $("net-ping-btn"),
    netFrameLog: $("net-frame-log"),

    adminTargetInput: $("admin-target-input"),
    adminKickBtn: $("admin-kick-btn"),
    adminBanBtn: $("admin-ban-btn"),
    adminAnnounceInput: $("admin-announce-input"),
    adminAnnounceBtn: $("admin-announce-btn"),
    adminRefreshBansBtn: $("admin-refresh-bans-btn"),
    banSearchInput: $("ban-search-input"),
    bansList: $("bans-list"),
    adminRefreshAuditBtn: $("admin-refresh-audit-btn"),
    auditList: $("audit-list"),

    emojiPopover: $("emoji-popover"),
    emojiGrid: $("emoji-grid"),
    reactionPopover: $("reaction-popover"),
    msgActionsPopover: $("msg-actions-popover"),
    msgActReact: $("msg-act-react"),
    msgActReply: $("msg-act-reply"),
    msgActCopy: $("msg-act-copy"),

    createRoomDialog: $("create-room-dialog"),
    createRoomForm: $("create-room-form"),
    newRoomName: $("new-room-name"),
    createRoomCancel: $("create-room-cancel"),

    inviteDialog: $("invite-dialog"),
    inviteUrlInput: $("invite-url-input"),
    inviteCopyBtn: $("invite-copy-btn"),
    inviteQr: $("invite-qr"),
    inviteCloseBtn: $("invite-close-btn"),

    quickSwitchDialog: $("quick-switch-dialog"),
    qsInput: $("qs-input"),
    qsList: $("qs-list"),
    qsCloseBtn: $("qs-close-btn"),

    confirmModDialog: $("confirm-mod-dialog"),
    confirmModForm: $("confirm-mod-form"),
    confirmModTitle: $("confirm-mod-title"),
    confirmModDesc: $("confirm-mod-desc"),
    confirmModReason: $("confirm-mod-reason"),
    reasonReqLabel: $("reason-req-label"),
    confirmModError: $("confirm-mod-error"),
    confirmModCancel: $("confirm-mod-cancel"),

    lightboxDialog: $("lightbox-dialog"),
    lightboxImg: $("lightbox-img"),
    lightboxCaption: $("lightbox-caption"),
    lightboxDownload: $("lightbox-download"),
    lightboxClose: $("lightbox-close"),

    toastRegion: $("toast-region"),
    srAnnouncer: $("sr-announcer"),
  };

  // Helpers
  const convKey = (type, target) => `${type}:${String(target).toLowerCase()}`;
  const activeKey = () => convKey(state.activeConv.type, state.activeConv.target);

  function initialsFor(name) {
    const clean = (name || "").trim();
    if (!clean) return "?";
    if (clean.startsWith("#")) return "#";
    const parts = clean.split(/\s+/);
    if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
    return clean.slice(0, 2).toUpperCase();
  }

  function formatBytes(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatLocalTime(msg) {
    if (typeof msg.ts === "number") {
      return new Intl.DateTimeFormat(undefined, {
        hour: "2-digit",
        minute: "2-digit",
      }).format(new Date(msg.ts));
    }
    return msg.timestamp || "";
  }

  function dateBucketFor(ts) {
    if (typeof ts !== "number") return "";
    const d = new Date(ts);
    const now = new Date();
    const sameDay = (a, b) =>
      a.getFullYear() === b.getFullYear() &&
      a.getMonth() === b.getMonth() &&
      a.getDate() === b.getDate();
    if (sameDay(d, now)) return "Today";
    const yest = new Date(now);
    yest.setDate(now.getDate() - 1);
    if (sameDay(d, yest)) return "Yesterday";
    return new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
      year: d.getFullYear() !== now.getFullYear() ? "numeric" : undefined,
    }).format(d);
  }

  function friendlyError(raw) {
    const s = String(raw || "Something went wrong.");
    const low = s.toLowerCase();
    if (low.includes("rate limit")) return "You're sending too fast — wait a moment.";
    if (low.includes("4000")) return "Message is too long (max 4,000 characters).";
    if (low.includes("5 mb") || low.includes("200 mb")) return "File is too large (max 200 MB).";
    return s;
  }

  function showToast(message, isError = false) {
    const cleanMsg = isError ? friendlyError(message) : message;
    const toast = document.createElement("div");
    toast.className = `toast${isError ? " error" : ""}`;
    const span = document.createElement("span");
    span.textContent = cleanMsg;
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "icon-btn";
    closeBtn.textContent = "✕";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.addEventListener("click", () => toast.remove());
    toast.append(span, closeBtn);
    el.toastRegion.appendChild(toast);
    el.srAnnouncer.textContent = cleanMsg;
    setTimeout(() => {
      if (toast.isConnected) toast.remove();
    }, 4500);
  }

  function maybeNotify(msg, k) {
    if (!state.notifyEnabled || !document.hidden) return;
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    const sender = msg.sender || msg.from || "";
    if (!sender || sender.toLowerCase() === state.myNick.toLowerCase()) return;
    const body = msg.text || (msg.filename ? `Sent ${msg.filename}` : "");
    const isDm = k.startsWith("dm:");
    const isMention = body.toLowerCase().includes(`@${state.myNick.toLowerCase()}`);
    if (!isDm && !isMention) return;
    try {
      new Notification(isDm ? `DM from ${sender}` : `${sender} mentioned you`, { body });
    } catch (_) {}
  }

  function playChime() {
    if (!state.soundEnabled || document.visibilityState === "visible") return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = 660;
      gain.gain.setValueAtTime(0.05, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.14);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.15);
    } catch (_) {}
  }

  function updateDocumentTitle() {
    let total = 0;
    for (const count of state.unread.values()) total += count;
    document.title =
      total > 0 && document.hidden ? `(${total}) TCP Messenger` : "TCP Messenger";
  }

  // Color scheme toggle (MWG two-state system-revert model)
  function getRenderedScheme() {
    const meta = document.querySelector('meta[name="color-scheme"]');
    const content = meta ? meta.content : "light dark";
    if (content === "light" || content === "dark") return content;
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  const ICON_SUN = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>';
  const ICON_MOON = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
  const ICON_BELL = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>';
  const ICON_BELL_OFF = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.7 3A6 6 0 0 1 18 8a21.3 21.3 0 0 0 .6 5"/><path d="M17 17H3s3-2 3-9a4.67 4.67 0 0 1 .3-1.7"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/><path d="m2 2 20 20"/></svg>';
  const ICON_SEND = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>';
  const ICON_THUMB = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>';

  function setConnectingState(connecting) {
    el.connectBtn.disabled = connecting;
    if (el.connectSpinner) el.connectSpinner.hidden = !connecting;
    if (el.connectLabel) el.connectLabel.textContent = connecting ? "Connecting…" : "Connect to Chat";
  }

  function syncThemeIcon() {
    const isDark = getRenderedScheme() === "dark";
    const svg = el.themeToggleBtn.querySelector("svg");
    if (svg) svg.outerHTML = isDark ? ICON_SUN : ICON_MOON;
    if (el.themeMenuLabel) el.themeMenuLabel.textContent = isDark ? "Light mode" : "Dark mode";
  }

  function toggleColorScheme() {
    const sysDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const sysScheme = sysDark ? "dark" : "light";
    const target = getRenderedScheme() === "dark" ? "light" : "dark";
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (target !== sysScheme) {
      localStorage.setItem("color-scheme", target);
      if (meta) meta.content = target;
    } else {
      localStorage.removeItem("color-scheme");
      if (meta) meta.content = "light dark";
    }
    syncThemeIcon();
  }

  // Keyboard & visualViewport support for phones (iOS Safari)
  function syncViewportHeight() {
    const vv = window.visualViewport;
    const h = vv ? vv.height : window.innerHeight;
    const top = vv ? vv.offsetTop : 0;
    document.documentElement.style.setProperty("--vvh", `${h}px`);
    document.documentElement.style.setProperty("--vv-top", `${top}px`);
  }

  function formatAndApplyRtt(rttMs) {
    const valid =
      typeof rttMs === "number" &&
      Number.isFinite(rttMs) &&
      rttMs >= 0 &&
      rttMs <= 60000;
    if (!valid) {
      el.rttBadge.textContent = "● -- ms";
      el.rttBadge.className = "rtt-pill rtt-idle";
      if (el.netRtt) {
        el.netRtt.textContent = "--";
        el.netRtt.className = "rtt-idle";
      }
      return;
    }
    const clamped = Math.max(0, Math.min(60000, rttMs));
    const cls = clamped < 100 ? "rtt-good" : clamped < 300 ? "rtt-warn" : "rtt-bad";
    el.rttBadge.textContent = `● ${clamped.toFixed(1)} ms`;
    el.rttBadge.className = `rtt-pill ${cls}`;
    if (el.netRtt) {
      el.netRtt.textContent = `${clamped.toFixed(2)} ms`;
      el.netRtt.className = cls;
    }
  }

  function createStatePlaceholder(iconSvg, text, compact = false) {
    const div = document.createElement("div");
    div.className = `state-placeholder${compact ? " state-placeholder-compact" : ""}`;
    div.innerHTML = iconSvg;
    const span = document.createElement("span");
    span.textContent = text;
    div.appendChild(span);
    return div;
  }

  // Build Login Swatches & Emoji Grid
  function initStaticUI() {
    const savedNick = localStorage.getItem("tcp_nick");
    if (savedNick) el.nickInput.value = savedNick;

    AVATAR_COLORS.forEach((c) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "swatch-btn";
      btn.style.background = c;
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-label", `Color ${c}`);
      btn.setAttribute("aria-checked", String(c === state.selectedColor));
      btn.addEventListener("click", () => {
        state.selectedColor = c;
        localStorage.setItem("tcp_color", c);
        el.colorSwatches.querySelectorAll(".swatch-btn").forEach((b) => {
          b.setAttribute("aria-checked", String(b === btn));
        });
        refreshLoginAvatar();
      });
      el.colorSwatches.appendChild(btn);
    });

    EMOJIS.forEach((em) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = em;
      btn.addEventListener("click", () => {
        const start = el.messageInput.selectionStart ?? el.messageInput.value.length;
        const end = el.messageInput.selectionEnd ?? el.messageInput.value.length;
        const val = el.messageInput.value;
        el.messageInput.value = val.slice(0, start) + em + val.slice(end);
        el.messageInput.focus();
        updateComposerButton();
        if (el.emojiPopover.hidePopover) {
          try { el.emojiPopover.hidePopover(); } catch (_) {}
        }
      });
      el.emojiGrid.appendChild(btn);
    });

    refreshLoginAvatar();
    syncThemeIcon();
    syncSoundMenu();
    syncNotifyMenu();
  }

  function syncSoundMenu() {
    const svg = el.soundToggleBtn.querySelector("svg");
    if (svg) svg.outerHTML = state.soundEnabled ? ICON_BELL : ICON_BELL_OFF;
    if (el.soundMenuLabel) el.soundMenuLabel.textContent = state.soundEnabled ? "Sound: On" : "Sound: Off";
    el.soundToggleBtn.setAttribute("aria-checked", String(state.soundEnabled));
  }

  function syncNotifyMenu() {
    if (el.notifyMenuLabel) el.notifyMenuLabel.textContent = state.notifyEnabled ? "Notifications: On" : "Notifications: Off";
    el.notifyToggleBtn.setAttribute("aria-checked", String(state.notifyEnabled));
  }

  function closeSettingsPopover() {
    if (el.settingsPopover && el.settingsPopover.hidePopover) {
      try { el.settingsPopover.hidePopover(); } catch (_) {}
    }
  }

  function refreshLoginAvatar() {
    el.loginAvatarPreview.textContent = initialsFor(el.nickInput.value || "ME");
    el.loginAvatarPreview.style.background = state.selectedColor;
  }

  // WebSocket Connection & Reconnect
  function wsUrl() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}/ws`;
  }

  function connectWebSocket(isReconnect = false) {
    if (state.ws) {
      try { state.ws.close(); } catch (_) {}
    }
    const ws = new WebSocket(wsUrl());
    state.ws = ws;

    ws.addEventListener("open", () => {
      if (!state.credentials) return;
      const tokens = getStoredTokens();
      const savedToken = tokens[state.credentials.nickname.toLowerCase()];
      const authPayload = { ...state.credentials };
      if (!authPayload.is_admin && savedToken) {
        authPayload.resume_token = savedToken;
      }
      if (isReconnect && state.latestServerTs > 0) {
        authPayload.since = state.latestServerTs;
      }
      ws.send(JSON.stringify({ type: "AUTH", payload: authPayload }));
    });

    ws.addEventListener("message", (ev) => {
      let frame;
      try { frame = JSON.parse(ev.data); } catch (_) { return; }
      handleServerFrame(frame.type, frame.payload || {}, isReconnect);
    });

    ws.addEventListener("close", () => {
      state.connected = false;
      setConnectionStatus("offline");
      clearTimers();
      if (!state.manualDisconnect && state.credentials) {
        scheduleReconnect();
      }
    });

    ws.addEventListener("error", () => {
      if (!isReconnect && el.connectBtn.disabled) {
        setConnectingState(false);
        el.loginError.textContent = `Can't reach the server at ${location.host}. Is it running?`;
      }
    });
  }

  function getStoredTokens() {
    try {
      const raw = JSON.parse(localStorage.getItem("tcp_tokens") || "{}");
      return raw && typeof raw === "object" ? raw : {};
    } catch (_) {
      return {};
    }
  }

  function saveStoredToken(nick, token) {
    if (!nick || !token) return;
    try {
      const tokens = getStoredTokens();
      tokens[nick.toLowerCase()] = token;
      localStorage.setItem("tcp_tokens", JSON.stringify(tokens));
    } catch (_) {}
  }

  function scheduleReconnect() {
    if (state.reconnectTimer) return;
    if (!state.reconnectStartedAt) state.reconnectStartedAt = Date.now();
    setConnectionStatus("reconnecting");
    const delay = Math.min(15000, 1000 * Math.pow(2, state.reconnectAttempts));
    state.reconnectAttempts += 1;
    el.connBanner.hidden = false;
    el.connBannerText.textContent = `Connection lost. Reconnecting in ${Math.round(delay / 1000)}s…`;

    state.reconnectTimer = setTimeout(() => {
      state.reconnectTimer = null;
      el.connBannerText.textContent = "Reconnecting to server…";
      connectWebSocket(true);
    }, delay);
  }

  function setConnectionStatus(status) {
    const dot = el.myConnStatus.querySelector(".status-dot");
    dot.className = "status-dot" + (status === "connected" ? "" : ` ${status}`);
    el.myConnText.textContent =
      status === "connected" ? "Connected" : status === "reconnecting" ? "Reconnecting" : "Offline";
    el.connBanner.classList.toggle("offline", status === "offline");
    if (status !== "connected") {
      formatAndApplyRtt(null);
    }
  }

  function clearTimers() {
    if (state.pingTimer) { clearInterval(state.pingTimer); state.pingTimer = null; }
    if (state.statsTimer) { clearInterval(state.statsTimer); state.statsTimer = null; }
  }

  function wsSend(type, payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({ type, payload }));
      return true;
    }
    return false;
  }

  // Server Frame Handlers
  function handleServerFrame(type, payload, wasReconnect) {
    switch (type) {
      case "AUTH_OK":
        onAuthOk(payload, wasReconnect);
        break;
      case "AUTH_ERROR": {
        setConnectingState(false);
        const errMsg = payload.message || "Authentication failed.";
        if (
          wasReconnect &&
          (payload.code === "NICKNAME_TAKEN" || errMsg.toLowerCase().includes("already in use")) &&
          Date.now() - state.reconnectStartedAt < 30000
        ) {
          scheduleReconnect();
          break;
        }
        if (el.workspace.hidden) {
          el.loginError.textContent = errMsg;
        } else {
          returnToLogin(errMsg);
        }
        break;
      }
      case "ROOM_MSG":
        ingestMessage(convKey("room", payload.room || "General"), payload);
        break;
      case "DM_MSG": {
        const sender = payload.from || "";
        const peer = sender.toLowerCase() === state.myNick.toLowerCase() ? payload.to : sender;
        ingestMessage(convKey("dm", peer), payload);
        break;
      }
      case "FILE_MSG": {
        const ttype = payload.target_type || "room";
        const target = payload.target || "General";
        const peer =
          ttype === "dm"
            ? (payload.sender || "").toLowerCase() === state.myNick.toLowerCase()
              ? target
              : payload.sender
            : target;
        ingestMessage(convKey(ttype, peer), payload);
        break;
      }
      case "FILE_PROGRESS": {
        const uid = payload.upload_id || "";
        const waiter = state.uploadWaiters.get(uid);
        if (waiter) {
          state.uploadWaiters.delete(uid);
          waiter({ ok: true, payload });
        }
        break;
      }
      case "ERROR": {
        const uid = payload && payload.upload_id;
        if (uid) {
          const waiter = state.uploadWaiters.get(uid);
          if (waiter) {
            state.uploadWaiters.delete(uid);
            waiter({ ok: false, error: payload.message || "Upload failed." });
            break;
          }
        }
        showToast(payload.message || "Server error", true);
        break;
      }
      case "SYSTEM_MSG": {
        const room = payload.room;
        const sysMsg = {
          kind: "system",
          text: payload.text || "",
          ts: payload.ts,
          timestamp: payload.timestamp || "",
          level: payload.level || "info",
        };
        const targetKey = room && state.rooms.includes(room)
          ? convKey("room", room)
          : activeKey();
        appendSystemMessage(targetKey, sysMsg);
        break;
      }
      case "PRESENCE":
        onPresence(payload);
        break;
      case "TYPING":
        onTyping(payload);
        break;
      case "REACT_UPDATE":
        onReactionUpdate(payload);
        break;
      case "HISTORY_DATA":
        onHistoryData(payload);
        break;
      case "PONG":
        formatAndApplyRtt(payload.rtt_ms);
        break;
      case "STATS":
        renderNetworkStats(payload);
        break;
      case "BAN_LIST":
        state.bans = payload.bans || [];
        renderBansList();
        break;
      case "AUDIT_LOG":
        state.audit = payload.entries || [];
        renderAuditList();
        break;
      case "KICKED":
      case "BANNED":
        state.manualDisconnect = true;
        returnToLogin(`${type}: ${payload.reason || "Disconnected by admin"}`);
        showToast(`${type}: ${payload.reason || ""}`, true);
        break;
      case "DISCONNECTED":
        if (!state.manualDisconnect) scheduleReconnect();
        break;
    }
  }

  function onAuthOk(payload, wasReconnect) {
    state.connected = true;
    state.reconnectAttempts = 0;
    state.reconnectStartedAt = 0;
    state.manualDisconnect = false;
    if (payload.resume_token) {
      saveStoredToken(payload.nickname, payload.resume_token);
    }
    el.connBanner.hidden = true;
    setConnectionStatus("connected");

    setConnectingState(false);
    el.loginError.textContent = "";

    state.myNick = payload.nickname;
    state.myRole = payload.role || "user";
    state.myColor = payload.avatar_color || state.selectedColor;
    state.rooms = payload.rooms || ["General"];
    state.users = payload.users || [];
    if (payload.bans) state.bans = payload.bans;

    localStorage.setItem("tcp_nick", state.myNick);

    if (!wasReconnect) {
      state.conversations.clear();
      state.unread.clear();
      state.previews.clear();
      state.msgIndex.clear();
      state.clientPending.clear();
      state.hasMoreHistory.clear();
      state.activeConv = {
        type: "room",
        target: state.rooms.includes("General") ? "General" : state.rooms[0],
      };
    }

    // Merge history (initial or missed since reconnect)
    const history = payload.history || {};
    for (const room of state.rooms) {
      const k = convKey("room", room);
      const list = history[room] || [];
      if (!state.conversations.has(k)) state.conversations.set(k, []);
      for (const m of list) mergeUniqueMessage(k, m);
      if (!wasReconnect) state.hasMoreHistory.set(k, list.length >= 20);
    }
    const dmHist = payload.dm_history || {};
    for (const [peer, list] of Object.entries(dmHist)) {
      const k = convKey("dm", peer);
      if (!state.conversations.has(k)) state.conversations.set(k, []);
      for (const m of list) mergeUniqueMessage(k, m);
    }

    // Update Profile UI
    el.myAvatar.textContent = initialsFor(state.myNick);
    el.myAvatar.style.background = state.myColor;
    el.myAvatar.classList.add("online");
    el.myName.textContent = state.myNick;
    el.myAdminBadge.hidden = state.myRole !== "admin";
    $("tab-btn-admin").hidden = state.myRole !== "admin";

    el.loginView.hidden = true;
    el.workspace.hidden = false;

    renderSidebarLists();
    renderMembersList();
    if (state.myRole === "admin") {
      renderBansList();
      wsSend("ADMIN_CMD", { action: "list_audit" });
    }
    renderActiveConversation();

    clearTimers();
    formatAndApplyRtt(null);
    wsSend("PING", {});
    state.pingTimer = setInterval(() => {
      wsSend("PING", {});
    }, 5000);
    // Flush any messages queued while offline
    if (state.offlineQueue.length) {
      const queued = state.offlineQueue.splice(0, state.offlineQueue.length);
      for (const item of queued) {
        if (!wsSend(item.type, item.payload)) {
          state.offlineQueue.push(item);
        }
      }
    }
  }

  function mergeUniqueMessage(k, msg) {
    if (typeof msg.ts === "number" && msg.ts > state.latestServerTs) {
      state.latestServerTs = msg.ts;
    }
    const list = state.conversations.get(k) || [];
    if (msg.msg_id && state.msgIndex.has(msg.msg_id)) {
      // Sync reactions updated while offline
      const existing = state.msgIndex.get(msg.msg_id);
      if (msg.reactions) {
        existing.msg.reactions = msg.reactions;
        if (existing.node) {
          const rxRow = existing.node.querySelector(".reactions-row");
          if (rxRow) renderReactionPills(rxRow, msg.msg_id, msg.reactions);
        }
      }
      return false;
    }
    list.push(msg);
    state.conversations.set(k, list);
    if (msg.msg_id) {
      state.msgIndex.set(msg.msg_id, { key: k, msg, node: null });
    }
    state.previews.set(k, {
      text: previewTextFor(msg),
      ts: msg.ts || Date.now(),
      timeLabel: formatLocalTime(msg),
    });
    return true;
  }

  function returnToLogin(errText) {
    clearTimers();
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    state.connected = false;
    state.credentials = null;
    if (state.ws) {
      try { state.ws.close(); } catch (_) {}
      state.ws = null;
    }
    el.connBanner.hidden = true;
    el.workspace.hidden = true;
    el.loginView.hidden = false;
    el.loginError.textContent = errText || "";
    document.title = "TCP Messenger";
  }

  function previewTextFor(msg) {
    const sender = msg.sender || msg.from || "";
    if (msg.filename) return `${sender}: 📎 ${msg.filename}`;
    return `${sender}: ${msg.text || ""}`;
  }

  // Incremental Message Ingestion (No full list re-render)
  function ingestMessage(k, msg) {
    if (typeof msg.ts === "number" && msg.ts > state.latestServerTs) {
      state.latestServerTs = msg.ts;
    }

    // Check optimistic dedupe
    if (msg.client_id && state.clientPending.has(msg.client_id)) {
      const pending = state.clientPending.get(msg.client_id);
      state.clientPending.delete(msg.client_id);
      Object.assign(pending.msg, msg, { _optimistic: false });
      if (msg.msg_id) {
        state.msgIndex.set(msg.msg_id, { key: pending.key, msg: pending.msg, node: pending.node });
      }
      if (pending.node) patchMessageAck(pending.node, pending.msg);
      state.previews.set(pending.key, {
        text: previewTextFor(pending.msg),
        ts: msg.ts || Date.now(),
        timeLabel: formatLocalTime(pending.msg),
      });
      updateSidebarRow(pending.key);
      return;
    }

    if (msg.msg_id && state.msgIndex.has(msg.msg_id)) return;

    const list = state.conversations.get(k) || [];
    const prevMsg = list.length ? list[list.length - 1] : null;
    list.push(msg);
    state.conversations.set(k, list);

    state.previews.set(k, {
      text: previewTextFor(msg),
      ts: msg.ts || Date.now(),
      timeLabel: formatLocalTime(msg),
    });

    // Clear typing indicator for sender
    const sender = msg.sender || msg.from;
    if (sender) clearTypingFor(k, sender);

    if (k === activeKey()) {
      el.emptyState.hidden = true;
      const nearBottom = isNearBottom();
      const node = appendMessageNode(msg, prevMsg);
      if (msg.msg_id) state.msgIndex.set(msg.msg_id, { key: k, msg, node });
      if (nearBottom) {
        scrollToBottom();
      } else {
        state.pendingNewCount += 1;
        el.jumpLatestBtn.hidden = false;
        el.jumpLatestBtn.textContent = `${state.pendingNewCount} new message${state.pendingNewCount > 1 ? "s" : ""} ↓`;
      }
    } else {
      state.unread.set(k, (state.unread.get(k) || 0) + 1);
      if (!state.firstUnreadId.has(k) && msg.msg_id) {
        state.firstUnreadId.set(k, msg.msg_id);
      }
      playChime();
      maybeNotify(msg, k);
    }

    if (!updateSidebarRow(k)) {
      renderSidebarLists();
    }
    updateDocumentTitle();
  }

  function appendSystemMessage(k, sysMsg) {
    const list = state.conversations.get(k) || [];
    list.push(sysMsg);
    state.conversations.set(k, list);
    if (k === activeKey()) {
      el.emptyState.hidden = true;
      const nearBottom = isNearBottom();
      const pill = createSystemPillNode(sysMsg);
      el.messagesContainer.appendChild(pill);
      if (nearBottom) scrollToBottom();
    }
  }

  function isNearBottom() {
    const f = el.messageFeed;
    return f.scrollHeight - f.scrollTop - f.clientHeight <= 120;
  }

  function scrollToBottom() {
    el.messageFeed.scrollTop = el.messageFeed.scrollHeight;
    state.pendingNewCount = 0;
    el.jumpLatestBtn.hidden = true;
  }

  // Safe DOM Text + Link + @Mention Renderer (Zero raw innerHTML)
  function appendRichText(container, text) {
    const tokenRe = /(https?:\/\/[^\s<>"']+|@[A-Za-z0-9_-]+)/g;
    let last = 0;
    let match;
    while ((match = tokenRe.exec(text)) !== null) {
      if (match.index > last) {
        container.appendChild(document.createTextNode(text.slice(last, match.index)));
      }
      const rawToken = match[0];
      if (rawToken.startsWith("http")) {
        const cleanUrl = rawToken.replace(/[.,;:!?)\]]+$/, "");
        const trailing = rawToken.slice(cleanUrl.length);
        const a = document.createElement("a");
        a.href = cleanUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = cleanUrl;
        container.appendChild(a);
        if (trailing) container.appendChild(document.createTextNode(trailing));
      } else {
        const span = document.createElement("span");
        span.className = "mention";
        span.textContent = token;
        container.appendChild(span);
      }
      last = match.index + token.length;
    }
    if (last < text.length) {
      container.appendChild(document.createTextNode(text.slice(last)));
    }
  }

  function createSystemPillNode(sysMsg) {
    const div = document.createElement("div");
    div.className = `system-pill${sysMsg.level === "admin" ? " admin" : ""}`;
    const t = formatLocalTime(sysMsg);
    div.textContent = t ? `${sysMsg.text} • ${t}` : sysMsg.text;
    return div;
  }

  function createMessageNode(msg, prevMsg) {
    const sender = msg.sender || msg.from || "Unknown";
    const isMe = sender.toLowerCase() === state.myNick.toLowerCase();
    const prevSender = prevMsg && prevMsg.kind !== "system" ? (prevMsg.sender || prevMsg.from || "") : "";
    const sameSender =
      prevSender.toLowerCase() === sender.toLowerCase() &&
      Math.abs((msg.ts || 0) - (prevMsg?.ts || 0)) < 5 * 60 * 1000;

    const row = document.createElement("div");
    row.className = `msg-row${isMe ? " me" : ""}${sameSender ? " grouped" : ""}`;
    if (msg.msg_id) row.dataset.msgId = msg.msg_id;

    if (!isMe) {
      const avSlot = document.createElement("div");
      avSlot.className = "msg-avatar-slot";
      const av = document.createElement("div");
      av.className = "avatar avatar-sm";
      av.style.background = msg.avatar_color || "#0084FF";
      av.textContent = initialsFor(sender);
      avSlot.appendChild(av);
      row.appendChild(avSlot);
    }

    const col = document.createElement("div");
    col.className = "msg-col";

    if (!isMe && !sameSender) {
      const senderLine = document.createElement("div");
      senderLine.className = "msg-sender-line";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = sender;
      senderLine.appendChild(nameSpan);
      if (msg.role === "admin") {
        const badge = document.createElement("span");
        badge.className = "badge badge-admin";
        badge.textContent = "ADMIN";
        senderLine.appendChild(badge);
      }
      col.appendChild(senderLine);
    }

    const bubbleLine = document.createElement("div");
    bubbleLine.className = "bubble-line";

    const bubble = document.createElement("div");
    bubble.className = "bubble";
    const rawText = (msg.text || "").trim();
    const isEmojiOnly =
      !msg.reply_to &&
      !msg.filename &&
      rawText.length > 0 &&
      /^[\p{Emoji_Presentation}\p{Extended_Pictographic}\s]{1,16}$/u.test(rawText) &&
      Array.from(rawText.replace(/\s+/g, "")).length <= 3;
    if (isEmojiOnly) {
      bubble.classList.add("emoji-only");
    }

    if (msg.reply_to) {
      const q = document.createElement("div");
      q.className = "bubble-quote";
      const qs = document.createElement("strong");
      qs.textContent = msg.reply_to.sender;
      const qt = document.createElement("div");
      qt.textContent = msg.reply_to.snippet;
      q.append(qs, qt);
      bubble.appendChild(q);
    }

    if (msg.filename) {
      const fileUrl = msg.file_id
        ? `/api/files/${encodeURIComponent(msg.file_id)}?name=${encodeURIComponent(msg.filename)}`
        : "";
      const imgSrc =
        msg.mime_type && msg.mime_type.startsWith("image/")
          ? msg.thumb_b64
            ? `data:image/jpeg;base64,${msg.thumb_b64}`
            : msg.file_id
              ? `/api/files/${encodeURIComponent(msg.file_id)}`
              : ""
          : "";
      const lightboxSrc = msg.file_id
        ? `/api/files/${encodeURIComponent(msg.file_id)}`
        : imgSrc;

      if (imgSrc) {
        const img = document.createElement("img");
        img.className = "bubble-img";
        img.src = imgSrc;
        img.alt = msg.filename;
        img.loading = "lazy";
        img.addEventListener("click", () =>
          openLightbox(lightboxSrc, msg.filename, fileUrl || lightboxSrc)
        );
        bubble.appendChild(img);
      }

      const card = document.createElement("div");
      card.className = "file-card";
      const info = document.createElement("div");
      info.className = "file-card-info";
      const fname = document.createElement("span");
      fname.className = "file-card-name";
      fname.textContent = `📄 ${msg.filename}`;
      const fsize = document.createElement("span");
      fsize.className = "file-card-size";
      fsize.textContent = formatBytes(Number(msg.file_size || 0));
      info.append(fname, fsize);
      card.appendChild(info);

      if (fileUrl) {
        const dl = document.createElement("a");
        dl.className = "btn-secondary btn-xs";
        dl.href = fileUrl;
        dl.download = msg.filename;
        dl.textContent = "Save";
        card.appendChild(dl);
      }
      bubble.appendChild(card);

      if (msg.caption) {
        const cap = document.createElement("div");
        cap.className = "bubble-text";
        appendRichText(cap, msg.caption);
        bubble.appendChild(cap);
      }
    } else {
      const txt = document.createElement("div");
      txt.className = "bubble-text";
      appendRichText(txt, msg.text || "");
      bubble.appendChild(txt);
    }

    const meta = document.createElement("div");
    meta.className = "bubble-meta";
    const timeSpan = document.createElement("span");
    timeSpan.className = "msg-time";
    timeSpan.textContent = formatLocalTime(msg);
    meta.appendChild(timeSpan);
    if (isMe) {
      const tick = document.createElement("span");
      if (msg._failed) {
        tick.className = "msg-tick msg-status failed";
        tick.textContent = "Failed · Tap to retry";
        tick.setAttribute("role", "button");
        tick.tabIndex = 0;
        tick.addEventListener("click", () => {
          if (typeof retryFailedMessage === "function") retryFailedMessage(msg, row);
        });
      } else {
        tick.className = "msg-tick";
        tick.textContent = msg._optimistic
          ? "Sending…"
          : msg.offline_queued
            ? "Delivered later"
            : "✓✓";
      }
      meta.appendChild(tick);
    }
    bubble.appendChild(meta);

    // Actions (react, reply, copy + touch/keyboard "..." menu)
    const actions = document.createElement("div");
    actions.className = "msg-actions";

    const reactBtn = document.createElement("button");
    reactBtn.type = "button";
    reactBtn.className = "msg-action-btn msg-action-inline";
    reactBtn.textContent = "☺";
    reactBtn.title = "React";
    reactBtn.setAttribute("aria-label", "React to message");
    reactBtn.addEventListener("click", (e) => {
      if (!msg.msg_id) return;
      state.reactTargetMsgId = msg.msg_id;
      const rect = e.currentTarget.getBoundingClientRect();
      el.reactionPopover.style.position = "fixed";
      el.reactionPopover.style.left = `${Math.max(8, Math.min(window.innerWidth - 210, rect.left - 60))}px`;
      el.reactionPopover.style.top = `${Math.max(8, rect.top - 48)}px`;
      try { el.reactionPopover.showPopover(); } catch (_) {}
    });

    const replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.className = "msg-action-btn msg-action-inline";
    replyBtn.textContent = "↩";
    replyBtn.title = "Reply";
    replyBtn.setAttribute("aria-label", "Reply to message");
    replyBtn.addEventListener("click", () => {
      if (!msg.msg_id) return;
      setReplyTo({
        msg_id: msg.msg_id,
        sender,
        snippet: (msg.text || msg.filename || "").slice(0, 80),
      });
    });

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "msg-action-btn msg-action-inline";
    copyBtn.textContent = "⧉";
    copyBtn.title = "Copy text";
    copyBtn.setAttribute("aria-label", "Copy message");
    copyBtn.addEventListener("click", async () => {
      const content = msg.text || msg.caption || msg.filename || "";
      try {
        await navigator.clipboard.writeText(content);
        showToast("Copied to clipboard");
      } catch (_) {}
    });

    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "msg-action-btn msg-more-btn";
    moreBtn.textContent = "⋯";
    moreBtn.title = "Message actions";
    moreBtn.setAttribute("aria-label", "Message actions");
    moreBtn.addEventListener("click", (e) => {
      state.actionTarget = { msg, sender, anchor: e.currentTarget };
      const rect = e.currentTarget.getBoundingClientRect();
      el.msgActionsPopover.style.position = "fixed";
      el.msgActionsPopover.style.left = `${Math.max(8, Math.min(window.innerWidth - 224, rect.left - 140))}px`;
      el.msgActionsPopover.style.top = `${Math.max(8, Math.min(window.innerHeight - 160, rect.bottom + 4))}px`;
      try { el.msgActionsPopover.showPopover(); } catch (_) {}
    });

    actions.append(reactBtn, replyBtn, copyBtn, moreBtn);
    bubbleLine.append(bubble, actions);
    col.appendChild(bubbleLine);

    const rxRow = document.createElement("div");
    rxRow.className = "reactions-row";
    renderReactionPills(rxRow, msg.msg_id, msg.reactions || {});
    col.appendChild(rxRow);

    row.appendChild(col);
    return row;
  }

  function appendMessageNode(msg, prevMsg, targetParent = el.messagesContainer) {
    if (msg.kind === "system") {
      const pill = createSystemPillNode(msg);
      targetParent.appendChild(pill);
      return pill;
    }
    const bucket = dateBucketFor(msg.ts);
    const prevBucket = prevMsg ? dateBucketFor(prevMsg.ts) : "";
    if (bucket && bucket !== prevBucket) {
      const sep = document.createElement("div");
      sep.className = "date-separator";
      sep.textContent = bucket;
      targetParent.appendChild(sep);
    }
    const node = createMessageNode(msg, prevMsg);
    targetParent.appendChild(node);
    return node;
  }

  function patchMessageAck(node, msg) {
    node.dataset.msgId = msg.msg_id || "";
    const timeEl = node.querySelector(".msg-time");
    if (timeEl) timeEl.textContent = formatLocalTime(msg);
    const tickEl = node.querySelector(".msg-tick");
    if (tickEl) tickEl.textContent = msg.offline_queued ? "Delivered later" : "✓✓";
    const retryBtn = node.querySelector(".retry-btn");
    if (retryBtn) retryBtn.remove();
  }

  function renderReactionPills(container, msgId, reactions) {
    container.replaceChildren();
    for (const [emoji, users] of Object.entries(reactions || {})) {
      if (!users || !users.length) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "reaction-pill";
      btn.textContent = `${emoji} ${users.length}`;
      btn.title = users.join(", ");
      btn.addEventListener("click", () => {
        if (msgId) wsSend("REACT", { msg_id: msgId, emoji });
      });
      container.appendChild(btn);
    }
  }

  function onReactionUpdate(payload) {
    const entry = state.msgIndex.get(payload.msg_id);
    if (!entry) return;
    entry.msg.reactions = payload.reactions || {};
    if (entry.node) {
      const rxRow = entry.node.querySelector(".reactions-row");
      if (rxRow) renderReactionPills(rxRow, payload.msg_id, entry.msg.reactions);
    }
  }

  // Active Conversation Rendering
  function renderActiveConversation() {
    const { type, target } = state.activeConv;
    const k = activeKey();
    state.unread.set(k, 0);
    updateDocumentTitle();

    if (type === "room") {
      el.chatAvatar.textContent = "#";
      el.chatAvatar.style.background = ROOM_COLORS[target] || "#0084FF";
      el.chatAvatar.classList.remove("online");
      el.chatTitle.textContent = `# ${target}`;
      el.chatSubtitle.textContent = `${state.users.length} online • TCP Broadcast Room`;
    } else {
      const peer = state.users.find((u) => u.nickname.toLowerCase() === target.toLowerCase());
      el.chatAvatar.textContent = initialsFor(target);
      el.chatAvatar.style.background = peer ? peer.avatar_color : "#65676B";
      el.chatAvatar.classList.toggle("online", Boolean(peer));
      el.chatTitle.textContent = target;
      el.chatSubtitle.textContent = peer ? "Active now • Direct Message" : "Offline • Direct Message";
    }

    const list = state.conversations.get(k) || [];
    const unreadAnchorId = state.firstUnreadId.get(k) || "";
    state.firstUnreadId.delete(k);

    if (state.renderRafId) {
      cancelAnimationFrame(state.renderRafId);
      state.renderRafId = 0;
    }
    if (el.feedSkeleton) el.feedSkeleton.hidden = true;
    el.messagesContainer.replaceChildren();
    el.emptyState.hidden = list.length > 0;
    el.loadOlderWrap.hidden = !state.hasMoreHistory.get(k) || list.length === 0;

    const TAIL_SIZE = 120;
    const splitIdx = list.length > TAIL_SIZE ? list.length - TAIL_SIZE : 0;
    const tailFrag = document.createDocumentFragment();
    let prev = splitIdx > 0 ? list[splitIdx - 1] : null;
    let dividerNode = null;
    for (let i = splitIdx; i < list.length; i++) {
      const msg = list[i];
      if (unreadAnchorId && msg.msg_id === unreadAnchorId) {
        const div = document.createElement("div");
        div.className = "unread-divider";
        div.textContent = "New messages";
        tailFrag.appendChild(div);
        dividerNode = div;
      }
      const node = appendMessageNode(msg, prev, tailFrag);
      if (msg.msg_id) state.msgIndex.set(msg.msg_id, { key: k, msg, node });
      prev = msg;
    }
    el.messagesContainer.appendChild(tailFrag);

    if (splitIdx > 0) {
      let cursor = splitIdx;
      const BATCH = 100;
      const renderOlderBatch = () => {
        if (k !== activeKey() || cursor <= 0) {
          state.renderRafId = 0;
          return;
        }
        const start = Math.max(0, cursor - BATCH);
        const batchFrag = document.createDocumentFragment();
        let bPrev = start > 0 ? list[start - 1] : null;
        for (let i = start; i < cursor; i++) {
          const msg = list[i];
          if (unreadAnchorId && msg.msg_id === unreadAnchorId) {
            const div = document.createElement("div");
            div.className = "unread-divider";
            div.textContent = "New messages";
            batchFrag.appendChild(div);
          }
          const node = appendMessageNode(msg, bPrev, batchFrag);
          if (msg.msg_id) state.msgIndex.set(msg.msg_id, { key: k, msg, node });
          bPrev = msg;
        }
        const prevH = el.messageFeed.scrollHeight;
        const prevTop = el.messageFeed.scrollTop;
        el.messagesContainer.prepend(batchFrag);
        el.messageFeed.scrollTop = prevTop + (el.messageFeed.scrollHeight - prevH);
        cursor = start;
        if (cursor > 0) {
          state.renderRafId = requestAnimationFrame(renderOlderBatch);
        } else {
          state.renderRafId = 0;
        }
      };
      state.renderRafId = requestAnimationFrame(renderOlderBatch);
    }

    updateTypingBar(k);
    if (dividerNode) {
      dividerNode.scrollIntoView({ block: "center" });
    } else {
      scrollToBottom();
    }
    applyConvSearch();
  }

  function onHistoryData(payload) {
    if (el.olderSkeleton) el.olderSkeleton.hidden = true;
    if (el.feedSkeleton) el.feedSkeleton.hidden = true;
    el.loadOlderBtn.disabled = false;
    const k = convKey(payload.target_type, payload.target);
    const older = payload.messages || [];
    state.hasMoreHistory.set(k, Boolean(payload.has_more));
    if (payload.next_cursor) {
      state.historyCursors.set(k, payload.next_cursor);
    }

    if (!older.length) {
      if (k === activeKey()) el.loadOlderWrap.hidden = true;
      return;
    }

    const existing = state.conversations.get(k) || [];
    const seenIds = new Set(existing.map((m) => m.msg_id).filter(Boolean));
    const uniqueOlder = older.filter((m) => !m.msg_id || !seenIds.has(m.msg_id));
    state.conversations.set(k, [...uniqueOlder, ...existing]);

    if (k === activeKey()) {
      const prevHeight = el.messageFeed.scrollHeight;
      const prevTop = el.messageFeed.scrollTop;
      renderActiveConversation();
      el.messageFeed.scrollTop = prevTop + (el.messageFeed.scrollHeight - prevHeight);
    }
  }

  // Sidebar Rendering & Incremental Row Updates
  function renderSidebarLists() {
    const q = el.sidebarSearch.value.trim().toLowerCase();
    el.roomsList.replaceChildren();
    state.rooms.forEach((room, idx) => {
      ROOM_COLORS[room] = ROOM_COLORS[room] || AVATAR_COLORS[idx % AVATAR_COLORS.length];
      if (q && !room.toLowerCase().includes(q)) return;
      const k = convKey("room", room);
      el.roomsList.appendChild(
        buildSidebarRow({
          key: k,
          type: "room",
          target: room,
          title: `# ${room}`,
          avatarText: "#",
          color: ROOM_COLORS[room],
          online: false,
          badge: null,
        })
      );
    });

    const peers = state.users.filter(
      (u) =>
        u.nickname.toLowerCase() !== state.myNick.toLowerCase() &&
        (!q || u.nickname.toLowerCase().includes(q))
    );
    el.onlineCount.textContent = String(
      state.users.filter((u) => u.nickname.toLowerCase() !== state.myNick.toLowerCase()).length
    );

    el.usersList.replaceChildren();
    peers.forEach((u) => {
      const k = convKey("dm", u.nickname);
      el.usersList.appendChild(
        buildSidebarRow({
          key: k,
          type: "dm",
          target: u.nickname,
          title: u.nickname,
          avatarText: initialsFor(u.nickname),
          color: u.avatar_color || "#0084FF",
          online: true,
          badge: u.role === "admin" ? "ADMIN" : null,
        })
      );
    });
    if (!peers.length) {
      const li = document.createElement("li");
      const icon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>';
      li.appendChild(
        createStatePlaceholder(
          icon,
          q ? "No matching people." : "No one else online right now.",
          true
        )
      );
      el.usersList.appendChild(li);
    }
  }

  function buildSidebarRow({ key, type, target, title, avatarText, color, online, badge }) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "conv-row";
    btn.dataset.convKey = key;
    if (key === activeKey()) btn.setAttribute("aria-current", "true");

    const av = document.createElement("div");
    av.className = `avatar avatar-md${online ? " online" : ""}`;
    av.style.background = color;
    av.textContent = avatarText;

    const body = document.createElement("div");
    body.className = "conv-body";

    const top = document.createElement("div");
    top.className = "conv-top";
    const nameEl = document.createElement("span");
    nameEl.className = "conv-name";
    nameEl.textContent = title;
    top.appendChild(nameEl);
    if (badge) {
      const b = document.createElement("span");
      b.className = "badge badge-admin";
      b.textContent = badge;
      top.appendChild(b);
    }
    const timeEl = document.createElement("span");
    timeEl.className = "conv-time";
    top.appendChild(timeEl);

    const bottom = document.createElement("div");
    bottom.className = "conv-bottom";
    const prevEl = document.createElement("span");
    prevEl.className = "conv-preview";
    const unreadEl = document.createElement("span");
    unreadEl.className = "unread-badge";
    unreadEl.hidden = true;
    bottom.append(prevEl, unreadEl);

    body.append(top, bottom);
    btn.append(av, body);
    btn.addEventListener("click", () => selectConversation(type, target));

    li.appendChild(btn);
    syncRowContents(btn, key, type === "room" ? "Tap to open room" : "Direct message");
    return li;
  }

  function syncRowContents(btn, key, fallbackText) {
    const prev = state.previews.get(key);
    const unread = state.unread.get(key) || 0;
    btn.classList.toggle("has-unread", unread > 0);
    btn.setAttribute("aria-current", String(key === activeKey()));
    const prevEl = btn.querySelector(".conv-preview");
    const timeEl = btn.querySelector(".conv-time");
    const badgeEl = btn.querySelector(".unread-badge");
    if (prevEl) prevEl.textContent = prev ? prev.text : fallbackText;
    if (timeEl) timeEl.textContent = prev ? prev.timeLabel : "";
    if (badgeEl) {
      badgeEl.hidden = unread <= 0;
      badgeEl.textContent = unread > 99 ? "99+" : String(unread);
    }
  }

  function updateSidebarRow(key) {
    const btn = document.querySelector(`.conv-row[data-conv-key="${CSS.escape(key)}"]`);
    if (!btn) return false;
    syncRowContents(btn, key, "");
    return true;
  }

  function selectConversation(type, target) {
    const oldKey = activeKey();
    state.drafts.set(oldKey, el.messageInput.value);
    state.activeConv = { type, target };
    const newKey = activeKey();
    el.messageInput.value = state.drafts.get(newKey) || "";
    updateComposerButton();
    el.workspace.dataset.mobilePane = "chat";
    updateSidebarRow(oldKey);
    updateSidebarRow(newKey);
    renderActiveConversation();
  }

  // Presence & Typing
  function onPresence(payload) {
    const newUsers = payload.users || [];
    const newRooms = payload.rooms || state.rooms;
    const onlineSet = new Set(newUsers.map((u) => u.nickname.toLowerCase()));

    // Clear typing timers for users who left
    for (const [k, map] of state.typingTimers.entries()) {
      for (const [nick, tid] of map.entries()) {
        if (!onlineSet.has(nick.toLowerCase())) {
          clearTimeout(tid);
          map.delete(nick);
          if (k === activeKey()) updateTypingBar(k);
        }
      }
    }

    state.users = newUsers;
    state.rooms = newRooms;
    renderSidebarLists();
    renderMembersList();
    if (state.activeConv.type === "room") {
      el.chatSubtitle.textContent = `${state.users.length} online • TCP Broadcast Room`;
    }
  }

  function clearTypingFor(k, nick) {
    const map = state.typingTimers.get(k);
    if (!map) return;
    for (const [n, tid] of map.entries()) {
      if (n.toLowerCase() === nick.toLowerCase()) {
        clearTimeout(tid);
        map.delete(n);
      }
    }
    if (k === activeKey()) updateTypingBar(k);
  }

  function onTyping(payload) {
    const nick = payload.nickname || "";
    const ttype = payload.target_type || "room";
    const target = payload.target || "";
    const k = ttype === "dm" ? convKey("dm", nick) : convKey("room", target);

    let map = state.typingTimers.get(k);
    if (!map) {
      map = new Map();
      state.typingTimers.set(k, map);
    }
    if (map.has(nick)) {
      clearTimeout(map.get(nick));
      map.delete(nick);
    }
    if (payload.is_typing) {
      const tid = setTimeout(() => {
        map.delete(nick);
        if (k === activeKey()) updateTypingBar(k);
      }, 4000);
      map.set(nick, tid);
    }
    if (k === activeKey()) updateTypingBar(k);
  }

  function updateTypingBar(k) {
    const map = state.typingTimers.get(k);
    const names = map ? Array.from(map.keys()) : [];
    if (!names.length) {
      el.typingBar.textContent = "";
    } else if (names.length === 1) {
      el.typingBar.textContent = `${names[0]} is typing…`;
    } else {
      el.typingBar.textContent = `${names.slice(0, 2).join(", ")} are typing…`;
    }
  }

  // Composer, Optimistic Send, Reply & Attachments
  function updateComposerButton() {
    const hasText = Boolean(el.messageInput.value.trim()) || Boolean(state.pendingFile);
    el.sendBtn.innerHTML = hasText ? ICON_SEND : ICON_THUMB;
    el.sendBtn.classList.toggle("ready", hasText);
    el.sendBtn.setAttribute("aria-label", hasText ? "Send message" : "Send quick like");
  }

  function setReplyTo(reply) {
    state.replyTo = reply;
    el.replyBar.hidden = !reply;
    if (reply) {
      el.replyBarSender.textContent = `Replying to ${reply.sender}`;
      el.replyBarSnippet.textContent = reply.snippet;
      el.messageInput.focus();
    }
  }

  function handleSendSubmit(e) {
    if (e) e.preventDefault();
    if (state.pendingFile) {
      sendPendingFile();
      return;
    }
    const text = el.messageInput.value.trim() || "👍";
    el.messageInput.value = "";
    el.messageInput.style.height = "auto";
    updateComposerButton();
    stopTyping();

    const clientId = `c_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    const k = activeKey();
    const { type, target } = state.activeConv;

    const optimisticMsg = {
      msg_id: "",
      client_id: clientId,
      sender: state.myNick,
      from: state.myNick,
      to: type === "dm" ? target : undefined,
      room: type === "room" ? target : undefined,
      role: state.myRole,
      avatar_color: state.myColor,
      text,
      ts: Date.now(),
      reactions: {},
      reply_to: state.replyTo || undefined,
      _optimistic: true,
    };

    const list = state.conversations.get(k) || [];
    const prev = list.length ? list[list.length - 1] : null;
    list.push(optimisticMsg);
    state.conversations.set(k, list);
    el.emptyState.hidden = true;
    const node = appendMessageNode(optimisticMsg, prev);
    state.clientPending.set(clientId, { key: k, msg: optimisticMsg, node });
    scrollToBottom();

    const payload =
      type === "room"
        ? { room: target, text, client_id: clientId, reply_to: state.replyTo || undefined }
        : { to: target, text, client_id: clientId, reply_to: state.replyTo || undefined };
    const msgType = type === "room" ? "ROOM_MSG" : "DM_MSG";

    setReplyTo(null);
    if (!state.connected || !wsSend(msgType, payload)) {
      state.offlineQueue.push({ type: msgType, payload, clientId, key: k });
      // Offer manual Retry button if still offline after 8s
      setTimeout(() => {
        if (state.clientPending.has(clientId) && !node.querySelector(".retry-btn")) {
          const retry = document.createElement("button");
          retry.type = "button";
          retry.className = "btn-secondary btn-xs retry-btn";
          retry.textContent = "Retry";
          retry.addEventListener("click", () => {
            if (wsSend(msgType, payload)) {
              retry.remove();
            } else {
              showToast("Still reconnecting…", true);
            }
          });
          const meta = node.querySelector(".bubble-meta");
          if (meta) meta.appendChild(retry);
        }
      }, 8000);
    }
  }

  function setUploadProgress(pct, label = "Uploading…") {
    const clamped = Math.max(0, Math.min(100, Math.round(pct)));
    if (el.attachProgressWrap) el.attachProgressWrap.hidden = false;
    if (el.attachProgressFill) el.attachProgressFill.style.width = `${clamped}%`;
    if (el.attachProgressbar) el.attachProgressbar.setAttribute("aria-valuenow", String(clamped));
    if (el.attachProgressPct) el.attachProgressPct.textContent = `${clamped}%`;
    el.attachStatus.hidden = false;
    el.attachStatus.textContent = label;
  }

  function stageFile(file) {
    if (!file) return;
    if (file.size === 0) {
      showToast("Cannot send an empty file.", true);
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      showToast(`File "${file.name}" exceeds the 200 MB limit.`, true);
      return;
    }
    if (state.pendingFile && state.pendingFile.objectUrl) {
      try { URL.revokeObjectURL(state.pendingFile.objectUrl); } catch (_) {}
    }
    state.pendingFile = {
      file,
      cancelled: false,
      uploading: false,
      reader: null,
      objectUrl: null,
      onCancel: null,
    };
    el.attachBar.hidden = false;
    el.attachName.textContent = file.name;
    el.attachSize.textContent = formatBytes(file.size);
    el.attachStatus.hidden = true;
    if (el.attachProgressWrap) el.attachProgressWrap.hidden = true;
    if (el.attachProgressFill) el.attachProgressFill.style.width = "0%";
    if (el.attachProgressPct) el.attachProgressPct.textContent = "0%";
    el.attachCancelBtn.disabled = false;
    el.attachThumb.hidden = true;
    if (file.type && file.type.startsWith("image/")) {
      const url = URL.createObjectURL(file);
      state.pendingFile.objectUrl = url;
      el.attachThumb.src = url;
      el.attachThumb.hidden = false;
    }
    updateComposerButton();
  }

  function clearStagedFile(userCancelled = false) {
    const entry = state.pendingFile;
    if (entry) {
      entry.cancelled = true;
      if (entry.reader) {
        try { entry.reader.abort(); } catch (_) {}
      }
      if (typeof entry.onCancel === "function") {
        try { entry.onCancel(); } catch (_) {}
      }
      if (entry.objectUrl) {
        try { URL.revokeObjectURL(entry.objectUrl); } catch (_) {}
      }
      if (userCancelled && entry.uploading) {
        showToast("Upload cancelled");
      }
    }
    state.pendingFile = null;
    el.attachBar.hidden = true;
    if (el.attachProgressWrap) el.attachProgressWrap.hidden = true;
    el.attachStatus.hidden = true;
    el.fileInput.value = "";
    updateComposerButton();
  }

  function uint8ToBase64(bytes) {
    let bin = "";
    const step = 0x8000;
    for (let i = 0; i < bytes.length; i += step) {
      bin += String.fromCharCode(...bytes.subarray(i, i + step));
    }
    return btoa(bin);
  }

  function waitForUploadEvent(uploadId, timeoutMs = 15000) {
    return new Promise((resolve) => {
      const tid = setTimeout(() => {
        if (state.uploadWaiters.delete(uploadId)) {
          resolve({ ok: false, error: "Upload timed out." });
        }
      }, timeoutMs);
      state.uploadWaiters.set(uploadId, (res) => {
        clearTimeout(tid);
        resolve(res);
      });
    });
  }

  async function sendPendingFile() {
    const entry = state.pendingFile;
    if (!entry || entry.uploading) return;
    const file = entry.file;
    const caption = el.messageInput.value.trim();
    const { type, target } = state.activeConv;
    const uploadId = `u_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;

    entry.uploading = true;
    entry.uploadId = uploadId;
    entry.onCancel = () => {
      wsSend("FILE_ABORT", { upload_id: uploadId });
      const w = state.uploadWaiters.get(uploadId);
      if (w) {
        state.uploadWaiters.delete(uploadId);
        w({ ok: false, cancelled: true });
      }
    };
    el.attachCancelBtn.disabled = false;
    setUploadProgress(0, "Starting…");

    const readyPromise = waitForUploadEvent(uploadId);
    if (
      !wsSend("FILE_BEGIN", {
        upload_id: uploadId,
        target_type: type,
        target,
        filename: file.name || "attachment.bin",
        size: file.size,
        mime_type: file.type || "application/octet-stream",
        caption,
      })
    ) {
      showToast("Not connected to server.", true);
      clearStagedFile(false);
      return;
    }
    const readyRes = await readyPromise;
    if (!readyRes.ok || entry.cancelled) {
      if (!entry.cancelled) {
        showToast(readyRes.error || "Upload rejected.", true);
        clearStagedFile(false);
      }
      return;
    }

    const startedAt = performance.now();
    let offset = 0;
    let index = 0;
    while (offset < file.size) {
      if (entry.cancelled) return;
      const end = Math.min(file.size, offset + FILE_CHUNK_SIZE);
      const buf = await file.slice(offset, end).arrayBuffer();
      if (entry.cancelled) return;

      const ackPromise = waitForUploadEvent(uploadId);
      if (
        !wsSend("FILE_CHUNK", {
          upload_id: uploadId,
          index,
          data_b64: uint8ToBase64(new Uint8Array(buf)),
        })
      ) {
        showToast("Connection lost during upload.", true);
        clearStagedFile(false);
        return;
      }
      const ackRes = await ackPromise;
      if (!ackRes.ok || entry.cancelled) {
        if (!entry.cancelled) {
          showToast(ackRes.error || "Chunk upload failed.", true);
          clearStagedFile(false);
        }
        return;
      }

      offset = end;
      index += 1;
      const elapsedSec = Math.max(0.05, (performance.now() - startedAt) / 1000);
      const speed = formatBytes(Math.round(offset / elapsedSec)) + "/s";
      setUploadProgress((offset / file.size) * 100, `Uploading · ${speed}`);
    }

    if (entry.cancelled) return;
    const endPromise = waitForUploadEvent(uploadId, 30000);
    wsSend("FILE_END", { upload_id: uploadId });
    const endRes = await endPromise;
    if (!endRes.ok && !entry.cancelled) {
      showToast(endRes.error || "Upload failed to finalize.", true);
    } else if (!entry.cancelled) {
      el.messageInput.value = "";
    }
    clearStagedFile(false);
  }

  function stopTyping() {
    if (state.typingStopTimer) {
      clearTimeout(state.typingStopTimer);
      state.typingStopTimer = null;
    }
    if (state.typingActive && state.typingTarget) {
      state.typingActive = false;
      wsSend("TYPING", {
        target_type: state.typingTarget.type,
        target: state.typingTarget.target,
        is_typing: false,
      });
      state.typingTarget = null;
    }
  }

  // Info Panel: Members, Network Inspector & Admin
  function renderMembersList() {
    el.membersList.replaceChildren();
    state.users.forEach((u) => {
      const isSelf = u.nickname.toLowerCase() === state.myNick.toLowerCase();
      const li = document.createElement("li");
      li.className = "member-item";

      const left = document.createElement("div");
      left.className = "member-left";
      const av = document.createElement("div");
      av.className = "avatar avatar-sm online";
      av.style.background = u.avatar_color || "#0084FF";
      av.textContent = initialsFor(u.nickname);
      const name = document.createElement("span");
      name.textContent = isSelf ? `${u.nickname} (You)` : u.nickname;
      left.append(av, name);
      if (u.role === "admin") {
        const b = document.createElement("span");
        b.className = "badge badge-admin";
        b.textContent = "ADMIN";
        left.appendChild(b);
      }

      const btns = document.createElement("div");
      btns.className = "member-btns";
      if (!isSelf) {
        const dmBtn = document.createElement("button");
        dmBtn.type = "button";
        dmBtn.className = "btn-primary btn-xs";
        dmBtn.textContent = "DM";
        dmBtn.addEventListener("click", () => selectConversation("dm", u.nickname));
        btns.appendChild(dmBtn);

        if (state.myRole === "admin" && u.role !== "admin") {
          const kickBtn = document.createElement("button");
          kickBtn.type = "button";
          kickBtn.className = "btn-secondary btn-xs";
          kickBtn.textContent = "Kick";
          kickBtn.addEventListener("click", () => openModDialog("kick", u.nickname));

          const banBtn = document.createElement("button");
          banBtn.type = "button";
          banBtn.className = "btn-danger btn-xs";
          banBtn.textContent = "Ban";
          banBtn.addEventListener("click", () => openModDialog("ban", u.nickname));

          btns.append(kickBtn, banBtn);
        }
      }

      li.append(left, btns);
      el.membersList.appendChild(li);
    });
  }

  function renderNetworkStats(stats) {
    el.netState.textContent = stats.connected ? "ESTABLISHED" : "CLOSED";
    el.netLocal.textContent = stats.local_addr ? `${stats.local_addr[0]}:${stats.local_addr[1]}` : "--";
    el.netRemote.textContent = stats.remote_addr ? `${stats.remote_addr[0]}:${stats.remote_addr[1]}` : "--";
    formatAndApplyRtt(stats.last_rtt_ms);
    el.netTx.textContent = `${stats.frames_sent || 0} (${formatBytes(stats.bytes_sent || 0)})`;
    el.netRx.textContent = `${stats.frames_recv || 0} (${formatBytes(stats.bytes_recv || 0)})`;
    const logs = (stats.frame_logs || []).slice(-25).reverse();
    el.netFrameLog.textContent = logs
      .map((l) => `[${l.time}] ${l.dir} ${l.type} (${l.bytes} B)`)
      .join("\n");
  }

  function renderBansList() {
    el.bansList.replaceChildren();
    const q = el.banSearchInput.value.trim().toLowerCase();
    const filtered = state.bans.filter(
      (b) =>
        !q ||
        (b.nickname || "").toLowerCase().includes(q) ||
        (b.reason || "").toLowerCase().includes(q)
    );
    if (!filtered.length) {
      const li = document.createElement("li");
      li.className = "ban-item";
      li.textContent = "No banned users";
      el.bansList.appendChild(li);
      return;
    }
    filtered.forEach((b) => {
      const li = document.createElement("li");
      li.className = "ban-item";
      const info = document.createElement("div");
      const strong = document.createElement("strong");
      strong.textContent = b.nickname;
      const reason = document.createElement("div");
      reason.textContent = b.reason || "";
      info.append(strong, reason);

      const unbanBtn = document.createElement("button");
      unbanBtn.type = "button";
      unbanBtn.className = "btn-primary btn-xs";
      unbanBtn.textContent = "Unban";
      unbanBtn.addEventListener("click", () => {
        wsSend("ADMIN_CMD", { action: "unban", target: b.nickname });
      });

      li.append(info, unbanBtn);
      el.bansList.appendChild(li);
    });
  }

  function renderAuditList() {
    el.auditList.replaceChildren();
    if (!state.audit.length) {
      const li = document.createElement("li");
      li.className = "audit-item";
      li.textContent = "No admin actions recorded yet";
      el.auditList.appendChild(li);
      return;
    }
    state.audit.slice(0, 20).forEach((entry) => {
      const li = document.createElement("li");
      li.className = "audit-item";
      const line = document.createElement("strong");
      line.textContent = `${entry.admin} → ${entry.action.toUpperCase()} ${entry.target}`;
      const sub = document.createElement("span");
      const t = entry.ts ? formatLocalTime({ ts: entry.ts }) : "";
      sub.textContent = `${t}${entry.reason ? ` • ${entry.reason}` : ""}`;
      li.append(line, sub);
      el.auditList.appendChild(li);
    });
  }

  // Modals & Lightbox
  function openModDialog(action, target) {
    if (!target) {
      showToast("Enter a target nickname first.", true);
      return;
    }
    state.modDialogMode = { action, target };
    el.confirmModTitle.textContent = action === "ban" ? `Ban ${target}?` : `Kick ${target}?`;
    el.confirmModDesc.textContent =
      action === "ban"
        ? `Banning ${target} will disconnect them and block re-login until unbanned.`
        : `Kicking ${target} will disconnect their current session.`;
    el.reasonReqLabel.hidden = action !== "ban";
    el.confirmModReason.value = "";
    el.confirmModError.textContent = "";
    el.confirmModDialog.showModal();
  }

  function openLightbox(src, caption, downloadHref) {
    el.lightboxImg.src = src;
    el.lightboxImg.alt = caption;
    el.lightboxCaption.textContent = caption;
    el.lightboxDownload.href = downloadHref;
    el.lightboxDownload.download = caption;
    el.lightboxDialog.showModal();
  }

  // In-conversation Search
  function applyConvSearch() {
    const q = el.convSearchInput.value.trim().toLowerCase();
    let hits = 0;
    el.messagesContainer.querySelectorAll(".msg-row").forEach((row) => {
      if (!q) {
        row.classList.remove("search-match");
        return;
      }
      const text = row.textContent.toLowerCase();
      const matched = text.includes(q);
      row.classList.toggle("search-match", matched);
      if (matched) hits += 1;
    });
    el.convSearchCount.textContent = q ? `${hits} match${hits === 1 ? "" : "es"}` : "";
    if (el.convSearchEmpty) {
      el.convSearchEmpty.hidden = !(q && hits === 0);
    }
  }

  // Event Wiring
  function bindEvents() {
    initStaticUI();
    syncViewportHeight();
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", syncViewportHeight);
      window.visualViewport.addEventListener("scroll", syncViewportHeight);
    }
    window.addEventListener("resize", syncViewportHeight);
    el.messageInput.addEventListener("focus", () => {
      setTimeout(() => {
        syncViewportHeight();
        if (isNearBottom()) scrollToBottom();
      }, 150);
    });
    if (el.settingsPopover && el.settingsMenuBtn) {
      el.settingsPopover.addEventListener("beforetoggle", (e) => {
        if (e.newState !== "open") return;
        const rect = el.settingsMenuBtn.getBoundingClientRect();
        el.settingsPopover.style.position = "fixed";
        el.settingsPopover.style.left = `${Math.max(8, Math.min(window.innerWidth - 224, rect.right - 215))}px`;
        el.settingsPopover.style.top = `${Math.max(8, Math.min(window.innerHeight - 240, rect.bottom + 6))}px`;
      });
    }
    if (el.emojiPopover && el.emojiBtn) {
      el.emojiPopover.addEventListener("beforetoggle", (e) => {
        if (e.newState !== "open") return;
        const rect = el.emojiBtn.getBoundingClientRect();
        el.emojiPopover.style.position = "fixed";
        el.emojiPopover.style.left = `${Math.max(8, Math.min(window.innerWidth - 224, rect.left))}px`;
        el.emojiPopover.style.top = `${Math.max(8, rect.top - 185)}px`;
      });
    }
    document.addEventListener("visibilitychange", updateDocumentTitle);

    el.nickInput.addEventListener("input", refreshLoginAvatar);
    if (el.adminToggleBtn) {
      el.adminToggleBtn.addEventListener("click", () => {
        const next = !el.adminToggle.checked;
        el.adminToggle.checked = next;
        el.adminPwWrap.hidden = !next;
        el.adminToggleBtn.setAttribute("aria-expanded", String(next));
        el.adminToggleBtn.textContent = next ? "Cancel admin sign-in" : "Sign in as administrator";
        el.loginError.textContent = "";
        if (next) {
          el.adminPwInput.focus();
        } else {
          el.adminPwInput.value = "";
        }
      });
    }

    el.nickInput.addEventListener("input", () => {
      if (el.nickError) el.nickError.textContent = "";
      el.loginError.textContent = "";
    });
    el.adminPwInput.addEventListener("input", () => {
      if (el.adminPwError) el.adminPwError.textContent = "";
      el.loginError.textContent = "";
    });

    el.loginForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const nickname = el.nickInput.value.trim();
      if (el.nickError) el.nickError.textContent = "";
      if (el.adminPwError) el.adminPwError.textContent = "";
      el.loginError.textContent = "";

      if (!nickname) {
        if (el.nickError) el.nickError.textContent = "Please enter a nickname.";
        else el.loginError.textContent = "Please enter a nickname.";
        el.nickInput.focus();
        return;
      }
      if (!/^[A-Za-z0-9 _-]+$/.test(nickname)) {
        const msg = "Use letters, numbers, spaces, _ or - only.";
        if (el.nickError) el.nickError.textContent = msg;
        else el.loginError.textContent = msg;
        el.nickInput.focus();
        return;
      }
      if (el.adminToggle.checked && !el.adminPwInput.value) {
        if (el.adminPwError) el.adminPwError.textContent = "Please enter the admin password.";
        else el.loginError.textContent = "Please enter the admin password.";
        el.adminPwInput.focus();
        return;
      }
      setConnectingState(true);
      state.manualDisconnect = false;
      state.credentials = {
        nickname,
        avatar_color: state.selectedColor,
        is_admin: el.adminToggle.checked,
        password: el.adminToggle.checked ? el.adminPwInput.value : "",
      };
      connectWebSocket(false);
    });

    el.themeToggleBtn.addEventListener("click", () => {
      toggleColorScheme();
      closeSettingsPopover();
    });
    el.soundToggleBtn.addEventListener("click", () => {
      state.soundEnabled = !state.soundEnabled;
      localStorage.setItem("tcp_sound", String(state.soundEnabled));
      syncSoundMenu();
      closeSettingsPopover();
    });

    el.notifyToggleBtn.addEventListener("click", async () => {
      closeSettingsPopover();
      if (!("Notification" in window)) {
        showToast("Browser notifications are not supported here.", true);
        return;
      }
      if (!state.notifyEnabled && Notification.permission === "default") {
        await Notification.requestPermission();
      }
      state.notifyEnabled = !state.notifyEnabled && Notification.permission === "granted";
      localStorage.setItem("tcp_notify", String(state.notifyEnabled));
      syncNotifyMenu();
      showToast(state.notifyEnabled ? "Notifications enabled for DMs & @mentions" : "Notifications off");
    });

    el.inviteBtn.addEventListener("click", async () => {
      closeSettingsPopover();
      el.inviteQr.hidden = true;
      el.inviteUrlInput.value = location.origin;
      openDialogWithReturn(el.inviteDialog);
      try {
        const res = await fetch("/api/info");
        if (res.ok) {
          const info = await res.json();
          if (info.share_url && info.qr_svg) {
            el.inviteUrlInput.value = info.share_url;
            el.inviteQr.innerHTML = info.qr_svg;
            el.inviteQr.hidden = false;
            el.inviteCopyBtn.disabled = false;
          } else {
            el.inviteUrlInput.value = info.share_url || location.origin;
            el.inviteQr.textContent = info.no_lan_message || "No LAN IPv4 address detected.";
            el.inviteQr.hidden = false;
            el.inviteCopyBtn.disabled = !info.share_url;
          }
        }
      } catch (_) {}
    });
    el.inviteCopyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(el.inviteUrlInput.value);
        showToast("Invite link copied!");
      } catch (_) {}
    });
    el.inviteCloseBtn.addEventListener("click", () => el.inviteDialog.close());

    function renderQuickSwitch() {
      const q = el.qsInput.value.trim().toLowerCase();
      el.qsList.replaceChildren();
      const items = [
        ...state.rooms.map((r) => ({ type: "room", target: r, label: `# ${r}` })),
        ...state.users
          .filter((u) => u.nickname.toLowerCase() !== state.myNick.toLowerCase())
          .map((u) => ({ type: "dm", target: u.nickname, label: u.nickname })),
      ].filter((it) => !q || it.label.toLowerCase().includes(q));
      items.forEach((it) => {
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "qs-item";
        btn.textContent = it.label;
        btn.addEventListener("click", () => {
          selectConversation(it.type, it.target);
          el.quickSwitchDialog.close();
        });
        li.appendChild(btn);
        el.qsList.appendChild(li);
      });
    }
    el.qsInput.addEventListener("input", renderQuickSwitch);
    el.qsCloseBtn.addEventListener("click", () => el.quickSwitchDialog.close());
    function openDialogWithReturn(dlg) {
      dlg._returnFocusEl = document.activeElement;
      dlg.showModal();
    }

    [
      el.inviteDialog,
      el.quickSwitchDialog,
      el.createRoomDialog,
      el.confirmModDialog,
      el.confirmDisconnectDialog,
      el.lightboxDialog,
    ].forEach((dlg) => {
      if (!dlg) return;
      dlg.addEventListener("close", () => {
        const ret = dlg._returnFocusEl;
        dlg._returnFocusEl = null;
        if (ret && typeof ret.focus === "function" && document.contains(ret)) {
          ret.focus();
        }
      });
    });

    document.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !el.workspace.hidden) {
        e.preventDefault();
        el.qsInput.value = "";
        renderQuickSwitch();
        openDialogWithReturn(el.quickSwitchDialog);
        el.qsInput.focus();
      }
    });

    el.newRoomBtn.addEventListener("click", () => {
      el.newRoomName.value = "";
      openDialogWithReturn(el.createRoomDialog);
    });
    el.createRoomCancel.addEventListener("click", () => el.createRoomDialog.close());
    el.createRoomForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const name = el.newRoomName.value.trim();
      if (name) wsSend("CREATE_ROOM", { room: name });
      el.createRoomDialog.close();
    });

    el.disconnectBtn.addEventListener("click", () => {
      closeSettingsPopover();
      openDialogWithReturn(el.confirmDisconnectDialog);
    });
    el.confirmDisconnectCancel.addEventListener("click", () => {
      el.confirmDisconnectDialog.close();
    });
    el.confirmDisconnectOk.addEventListener("click", () => {
      el.confirmDisconnectDialog.close();
      state.manualDisconnect = true;
      returnToLogin("");
    });

    el.sidebarSearch.addEventListener("input", renderSidebarLists);

    el.mobileBackBtn.addEventListener("click", () => {
      el.workspace.dataset.mobilePane = "chats";
    });
    el.sidebarToggleBtn.addEventListener("click", () => {
      el.workspace.classList.toggle("sidebar-collapsed");
    });
    el.mobileInfoBack.addEventListener("click", () => {
      el.workspace.dataset.mobilePane = "chat";
    });
    el.infoToggleBtn.addEventListener("click", () => {
      if (window.innerWidth < 768) {
        el.workspace.dataset.mobilePane =
          el.workspace.dataset.mobilePane === "info" ? "chat" : "info";
      } else {
        el.workspace.classList.toggle("info-collapsed");
      }
    });

    el.rttBadge.addEventListener("click", () => wsSend("PING", {}));
    el.netPingBtn.addEventListener("click", () => wsSend("PING", {}));

    el.convSearchToggle.addEventListener("click", () => {
      el.convSearchBar.hidden = !el.convSearchBar.hidden;
      if (!el.convSearchBar.hidden) el.convSearchInput.focus();
      else { el.convSearchInput.value = ""; applyConvSearch(); }
    });
    el.convSearchClose.addEventListener("click", () => {
      el.convSearchBar.hidden = true;
      el.convSearchInput.value = "";
      applyConvSearch();
    });
    el.convSearchInput.addEventListener("input", applyConvSearch);

    el.loadOlderBtn.addEventListener("click", () => {
      const k = activeKey();
      const list = state.conversations.get(k) || [];
      const oldest = list.find((m) => typeof m.ts === "number");
      const cursor = state.historyCursors.get(k);
      if (el.olderSkeleton) el.olderSkeleton.hidden = false;
      el.loadOlderBtn.disabled = true;
      wsSend("HISTORY_GET", {
        target_type: state.activeConv.type,
        target: state.activeConv.target,
        before_ts: cursor ? cursor.before_ts : (oldest ? oldest.ts : undefined),
        before_rowid: cursor ? cursor.before_rowid : undefined,
        limit: 30,
      });
    });

    el.messageFeed.addEventListener("scroll", () => {
      if (isNearBottom()) {
        state.pendingNewCount = 0;
        el.jumpLatestBtn.hidden = true;
      }
    });
    el.jumpLatestBtn.addEventListener("click", scrollToBottom);

    // Composer
    el.messageInput.addEventListener("input", () => {
      el.messageInput.style.height = "auto";
      el.messageInput.style.height = `${Math.min(120, el.messageInput.scrollHeight)}px`;
      const len = el.messageInput.value.length;
      el.charCounter.hidden = len < 3500;
      if (len >= 3500) {
        el.charCounter.textContent = `${len} / 4000`;
        el.charCounter.classList.toggle("warn", len >= 3900);
      }
      updateComposerButton();

      const hasText = Boolean(el.messageInput.value.trim());
      if (hasText && !state.typingActive) {
        state.typingActive = true;
        state.typingTarget = {
          type: state.activeConv.type,
          target: state.activeConv.target,
        };
        wsSend("TYPING", {
          target_type: state.typingTarget.type,
          target: state.typingTarget.target,
          is_typing: true,
        });
      }
      if (state.typingStopTimer) clearTimeout(state.typingStopTimer);
      if (hasText) {
        state.typingStopTimer = setTimeout(stopTyping, 2500);
      } else {
        stopTyping();
      }
    });

    el.messageInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        handleSendSubmit();
      }
    });

    el.messageInput.addEventListener("paste", (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (const item of items) {
        if (item.kind === "file") {
          const f = item.getAsFile();
          if (f) {
            e.preventDefault();
            stageFile(f);
            break;
          }
        }
      }
    });

    el.composerForm.addEventListener("submit", handleSendSubmit);
    el.replyBarCancel.addEventListener("click", () => setReplyTo(null));
    el.attachBtn.addEventListener("click", () => el.fileInput.click());
    el.fileInput.addEventListener("change", () => {
      if (el.fileInput.files && el.fileInput.files[0]) {
        stageFile(el.fileInput.files[0]);
      }
    });
    el.attachCancelBtn.addEventListener("click", () => clearStagedFile(true));

    // Drag & Drop files
    el.dropZone.addEventListener("dragover", (e) => {
      e.preventDefault();
      el.dropOverlay.hidden = false;
    });
    el.dropZone.addEventListener("dragleave", () => {
      el.dropOverlay.hidden = true;
    });
    el.dropZone.addEventListener("drop", (e) => {
      e.preventDefault();
      el.dropOverlay.hidden = true;
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
        stageFile(e.dataTransfer.files[0]);
      }
    });

    // Reaction popover clicks
    el.reactionPopover.querySelectorAll("button[data-emoji]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.reactTargetMsgId) {
          wsSend("REACT", { msg_id: state.reactTargetMsgId, emoji: btn.dataset.emoji });
        }
        try { el.reactionPopover.hidePopover(); } catch (_) {}
      });
    });

    // Message actions popover (touch / keyboard)
    if (el.msgActReact) {
      el.msgActReact.addEventListener("click", () => {
        const t = state.actionTarget;
        try { el.msgActionsPopover.hidePopover(); } catch (_) {}
        if (!t || !t.msg.msg_id) return;
        state.reactTargetMsgId = t.msg.msg_id;
        const rect = t.anchor.getBoundingClientRect();
        el.reactionPopover.style.position = "fixed";
        el.reactionPopover.style.left = `${Math.max(8, Math.min(window.innerWidth - 210, rect.left - 60))}px`;
        el.reactionPopover.style.top = `${Math.max(8, rect.top - 48)}px`;
        try { el.reactionPopover.showPopover(); } catch (_) {}
      });
    }
    if (el.msgActReply) {
      el.msgActReply.addEventListener("click", () => {
        const t = state.actionTarget;
        try { el.msgActionsPopover.hidePopover(); } catch (_) {}
        if (!t || !t.msg.msg_id) return;
        setReplyTo({
          msg_id: t.msg.msg_id,
          sender: t.sender,
          snippet: (t.msg.text || t.msg.filename || "").slice(0, 80),
        });
      });
    }
    if (el.msgActCopy) {
      el.msgActCopy.addEventListener("click", async () => {
        const t = state.actionTarget;
        try { el.msgActionsPopover.hidePopover(); } catch (_) {}
        if (!t) return;
        const content = t.msg.text || t.msg.caption || t.msg.filename || "";
        try {
          await navigator.clipboard.writeText(content);
          showToast("Copied to clipboard");
        } catch (_) {}
      });
    }

    // Tabs + ArrowLeft/ArrowRight/Home/End keyboard navigation
    function activateTab(idx) {
      el.tabBtns.forEach((b, i) => {
        b.setAttribute("aria-selected", String(i === idx));
        b.tabIndex = i === idx ? 0 : -1;
      });
      el.tabPanels.forEach((p, i) => { p.hidden = i !== idx; });
    }
    el.tabBtns.forEach((btn, idx) => {
      btn.tabIndex = idx === 0 ? 0 : -1;
      btn.addEventListener("click", () => activateTab(idx));
      btn.addEventListener("keydown", (e) => {
        const visible = el.tabBtns
          .map((b, i) => ({ b, i }))
          .filter((x) => !x.b.hidden);
        const pos = visible.findIndex((x) => x.i === idx);
        if (pos < 0) return;
        let nextPos = null;
        if (e.key === "ArrowRight") nextPos = (pos + 1) % visible.length;
        else if (e.key === "ArrowLeft") nextPos = (pos - 1 + visible.length) % visible.length;
        else if (e.key === "Home") nextPos = 0;
        else if (e.key === "End") nextPos = visible.length - 1;
        if (nextPos !== null) {
          e.preventDefault();
          const target = visible[nextPos];
          activateTab(target.i);
          target.b.focus();
        }
      });
    });

    // Admin actions
    el.adminKickBtn.addEventListener("click", () =>
      openModDialog("kick", el.adminTargetInput.value.trim())
    );
    el.adminBanBtn.addEventListener("click", () =>
      openModDialog("ban", el.adminTargetInput.value.trim())
    );
    el.adminAnnounceBtn.addEventListener("click", () => {
      const text = el.adminAnnounceInput.value.trim();
      if (!text) return;
      el.adminAnnounceInput.value = "";
      wsSend("ADMIN_CMD", { action: "announce", text });
    });
    el.adminRefreshBansBtn.addEventListener("click", () =>
      wsSend("ADMIN_CMD", { action: "list_bans" })
    );
    el.adminRefreshAuditBtn.addEventListener("click", () =>
      wsSend("ADMIN_CMD", { action: "list_audit" })
    );
    el.banSearchInput.addEventListener("input", renderBansList);

    el.confirmModCancel.addEventListener("click", () => el.confirmModDialog.close());
    el.confirmModForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!state.modDialogMode) return;
      const { action, target } = state.modDialogMode;
      const reason = el.confirmModReason.value.trim();
      if (action === "ban" && !reason) {
        el.confirmModError.textContent = "A reason is required when banning a user.";
        el.confirmModReason.focus();
        return;
      }
      wsSend("ADMIN_CMD", { action, target, reason });
      el.confirmModDialog.close();
      wsSend("ADMIN_CMD", { action: "list_audit" });
    });

    el.lightboxClose.addEventListener("click", () => el.lightboxDialog.close());
    // Safari fallback for closedby="any"
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      const outside = (e, dlg) => {
        const r = dlg.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      let pressedOutside = false;
      el.lightboxDialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, el.lightboxDialog);
      });
      el.lightboxDialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, el.lightboxDialog)) el.lightboxDialog.close();
      });
    }
  }

  bindEvents();
})();
