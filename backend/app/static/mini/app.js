import * as experience from "./experience.mjs?v=remaining-ux-v1";
import {initTracking} from "./tracking.mjs?v=20261125results";
import {automationClock} from "./automation-clocks.mjs?v=20261113";
const tg = window.Telegram?.WebApp;

const state = {
  token: null,
  tokenExp: 0,
  authReady: false,
  selectedGameId: null,
    adminWithdrawWalletStatus: new Map(),
  lastEventId: 0,
  liveEventCursorByGame: {},
  pollTimer: null,
  miniSocket: null,
  miniSocketReconnectTimer: null,
  miniSocketManualClose: false,
  miniSocketConnected: false,
  miniSocketLiveGameId: 0,
  miniSocketCryptoInvoiceId: 0,
  miniSocketFinanceKey: "",
  tokenRefreshPromise: null,
  depositDestinations: [],
  cryptoOptions: null,
  cryptoCurrentInvoice: null,
  cryptoQrObjectUrl: "",
  cryptoQrInvoiceId: 0,
  cryptoCountdownTimer: null,
  cryptoServerOffsetMs: 0,
  cryptoInvoiceViewOpen: false,
  cryptoExpiryRefreshId: 0,
  cryptoWalletCheckout: null,
  cryptoPaymentBusy: false,
  cryptoRefreshBusy: false,
  cryptoManualPaymentOpen: false,
  cryptoTxDetailsOpen: false,
  cryptoInvoiceHintText: "",
  cryptoInvoiceHintType: "",
  cryptoTxHashDraft: "",
  notifications: [],
  notificationReadIds: new Set(),
  notificationsOpen: false,
  latestLiveBarGameId: 0,
  liveBarExpanded: false,
  cardsPollTimer: null,
  cardsPrevCalledByGame: {},
  cardsLatestSeenEventByGame: {},
  cardsPullBusy: false,
  currentUserId: 0,
  lastWinnerEventId: 0,
  lastWinnerModalKey: "",
  userWinnerNoticeSeen: new Set(),
  userWinnerSeenStorageKey: "",
  gameSnapshots: new Map(),
  myCardsByGame: new Map(),
  walletTxs: [],
  recentGamesStats: [],
  dashboardTrust: null,
  hotGameId: null,
  userFlags: {
    inGame: false,
    recentWinner: false,
  },
  latestLiveNumberByGame: {},
  globalRefreshTimer: null,
  historyModalCtx: null,
  toastTimer: null,
  adminNotifyTimer: null,
  adminNotifyCurrent: null,
  audioCtx: null,
  soundEnabled: false,
  countdownVibration: false,
  receiptPreviewUrl: null,
  depositReceiptObjectUrl: null,
  splashHidden: false,
  gamesCache: [],
  walletCache: {
    balance: null,
    txs: null,
    deposits: null,
    withdraws: null,
    destinations: null,
    cryptoOptions: null,
    cryptoDeposits: null,
  },
  admin: {
    enabled: false,
    isSuper: false,
    canManageSuperSettings: false,
    roles: [],
    cryptoSettings: null,
    bankDepositSettings: null,
    superAdminsCache: [],
    ownTgUserId: 0,
    selectedAdminTgId: 0,
    bankDestinations: [],
    bankDestinationsRevision: "",
    bankDestinationEditingId: "",
    selectedGameId: 0,
    gamesById: new Map(),
    liveLinksByGame: new Map(),
    autoDrawByGame: new Map(),
    depositsById: new Map(),
    users: {
      selectedTgUserId: 0,
      lastQuery: "",
      reportMode: "none",
      profile: null,
      recentIds: [],
    },
    notify: {
      ready: false,
      lastDepositId: 0,
      lastWithdrawId: 0,
      checking: false,
    },
    create: {
      groupId: null,
      topics: [],
      enforceTopic: false,
      selectedTopicId: null,
    },
  },
};

const MINI_SESSION_STORAGE_KEY = "davarna_mini_session_v1";
const FETCH_RETRY_DELAY_MS = 350;
const TOKEN_REFRESH_BEFORE_SEC = 180;
const MINI_SOCKET_RECONNECT_MS = 2500;

function _nowSec() {
  return Math.floor(Date.now() / 1000);
}

function clearMiniSession() {
  tracking.clear();
  stopMiniSocket();
  state.token = null;
  state.tokenExp = 0;
  state.authReady = false;
  syncAdminWorkspaceAccess();
  state.currentUserId = 0;
  state.myCardsByGame.clear();
  renderCardsOverview();
  resetCardsSync();
  state.gameSnapshots.clear();
  seenCardLayouts.clear();
  state.liveEventCursorByGame = {};
  state.latestLiveNumberByGame = {};
  purchasedGameId = 0;
  walletReturnGameId = 0;
  getEl("walletGameReturn").hidden = true;
  state.gamesCache = [];
  selectLiveGame(0);
  clearLiveDashboard();
  cardsTargetId = 0;
  exitCardFocus(false);
  renderReturnGames([]);
  loadEventCues();
  try {
    sessionStorage.removeItem(MINI_SESSION_STORAGE_KEY);
  } catch (_) {}
}

function persistMiniSession() {
  const token = String(state.token || "").trim();
  const tokenExp = Number(state.tokenExp || 0);
  const userId = Number(state.currentUserId || 0);
  if (!token || !Number.isFinite(tokenExp) || tokenExp <= 0) return;
  try {
    sessionStorage.setItem(
      MINI_SESSION_STORAGE_KEY,
      JSON.stringify({
        token,
        tokenExp: Math.trunc(tokenExp),
        userId: Number.isFinite(userId) && userId > 0 ? Math.trunc(userId) : 0,
      })
    );
  } catch (_) {}
}

function restoreMiniSession() {
  try {
    const raw = sessionStorage.getItem(MINI_SESSION_STORAGE_KEY);
    if (!raw) return false;
    const parsed = JSON.parse(raw);
    const token = String(parsed?.token || "").trim();
    const tokenExp = Number(parsed?.tokenExp || 0);
    const userId = Number(parsed?.userId || 0);
    if (!token || !Number.isFinite(tokenExp) || tokenExp <= _nowSec() + 20) {
      sessionStorage.removeItem(MINI_SESSION_STORAGE_KEY);
      return false;
    }
    state.token = token;
    state.tokenExp = Math.trunc(tokenExp);
    state.currentUserId = Number.isFinite(userId) && userId > 0 ? Math.trunc(userId) : 0;
    state.authReady = true;
    return true;
  } catch (_) {
    return false;
  }
}

const authBadge = document.getElementById("authBadge");
const liveGameMeta = document.getElementById("liveGameMeta");
const headerUserName = document.getElementById("headerUserName");
const headerWalletBalance = document.getElementById("headerWalletBalance");
const headerUserStatus = document.getElementById("headerUserStatus");
const headerRoleBadge = document.getElementById("headerRoleBadge");

const STATUS_LABELS = {
  LOBBY: "در انتظار شروع",
  RUNNING: "در حال اجرا",
  ENDED: "پایان‌یافته",
  CANCELLED: "لغو شده",
  ACTIVE: "فعال",
  PENDING: "در انتظار",
  APPROVED: "تایید شده",
  REJECTED: "رد شده",
};

const DEPOSIT_STATUS_LABELS = {
  AWAITING_RECEIPT: "منتظر رسید",
  PENDING_REVIEW: "در انتظار بررسی ادمین",
  APPROVED: "تایید شده",
  REJECTED: "رد شده",
};

const WITHDRAW_STATUS_LABELS = {
  PENDING: "در انتظار بررسی",
  APPROVED: "تایید شده",
  REJECTED: "رد شده",
  PAID: "پرداخت شده",
  CANCELLED: "لغو شده",
};

const CRYPTO_STATUS_LABELS = {
  WAITING_PAYMENT: "در انتظار پرداخت",
  CONFIRMING: "در حال تایید شبکه",
  CREDITED: "تایید و شارژ شده",
  EXPIRED: "منقضی شده",
  NEEDS_REVIEW: "نیازمند بررسی ادمین",
  REJECTED: "رد شده",
  CANCELLED: "لغو شده",
};

const EVENT_KIND_LABELS = {
  GAME_CREATED: "ایجاد بازی",
  GAME_STARTED: "شروع بازی",
  GAME_ENDED: "پایان بازی",
  GAME_CANCELLED: "لغو بازی",
  GAME_LOBBY_CLOSED: "بسته شدن لابی",
  NUMBER_CALLED: "اعلام عدد",
  NUMBER_UNDONE: "حذف آخرین عدد",
  CARDS_PURCHASED: "خرید کارت",
  CARD_BOUGHT: "خرید کارت",
  PRIZE_COL: "جایزه تورنا",
  PRIZE_ROW: "جایزه نهایی بازی",
  CLAIM_SUBMITTED: "ثبت ادعا",
  CLAIM_APPROVED: "تایید ادعا",
  CLAIM_REJECTED: "رد ادعا",
  WINNER_DECLARED: "اعلام برنده",
};

const ADMIN_ROLE_LABELS = {
  GAME_OPERATOR: "اپراتور بازی",
  FINANCE_ADMIN: "ادمین مالی",
  ADMIN: "ادمین",
  SUPER_ADMIN: "سوپرادمین",
};

const ADMIN_AUDIT_ACTION_LABELS = {
  "game.create": "ایجاد بازی",
  "game.start": "شروع بازی",
  "game.call": "اعلام عدد",
  "user.restrict": "محدود کردن کاربر",
  "user.unrestrict": "رفع محدودیت کاربر",
  "user.wallet_adjust": "اصلاح کیف پول",
  "settings.update": "تغییر تنظیمات",
  "admin.grant": "اعطای نقش",
  "admin.revoke": "حذف نقش",
  "deposit.approve": "تایید واریز",
  "deposit.reject": "رد واریز",
  "crypto.deposit.approve": "تایید واریز کریپتو",
  "crypto.deposit.reject": "رد واریز کریپتو",
  "crypto.wallet.connected": "اتصال کیف پول کریپتو",
  "crypto.payment.requested": "درخواست پرداخت کریپتو",
  "risk.buy.insufficient_balance": "تلاش خرید با موجودی ناکافی",
};

const ACTIVE_GAME_STATUSES = new Set(["LOBBY", "RUNNING"]);
const CARDS_REFRESH_INTERVAL_MS = 2200;
const GLOBAL_REFRESH_INTERVAL_MS = 12000;
const ADMIN_NOTIFY_STORAGE_KEY = "davarna_admin_notify_seen_v1";
const NOTIFICATION_READ_STORAGE_KEY = "davarna_notification_read_v1";
const ADMIN_NOTIFY_HIDE_MS = 8500;
const HISTORY_LIST_LIMIT = 15;
const CARD_HISTORY_LIMIT = 10;
const LIVE_EVENTS_LIMIT = 15;
const DRAW_INTERVALS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15];

const UI_TEXT = {
  brandTitle: "دبرنای طوفان",
  headerUserLabel: "کاربر",
  headerWalletMiniLabel: "کیف پول",
  gamesTitle: "بازی‌ها",
  refreshGamesBtn: "به‌روزرسانی",
  gamesGuideText:
    "قانون هر بازی را بررسی کن. تا وقتی بازی در لابی است می‌توانی کارت بخری؛ بعد از شروع، اعداد زنده را دنبال کن.",
  recentStatsTitle: "آمار و برندگان ۵ بازی اخیر",
  trustPanelTitle: "سیستم اعتماد",
  liveTitle: "وضعیت زنده بازی",
  buyQtyLabel: "تعداد کارت",
  buyCardsBtn: "خرید کارت",
  cardsTitle: "کارت‌های من",
  refreshCardsBtn: "به‌روزرسانی",
  cardsHint:
    "کارت‌های بازی فعال با هایلایت عددهای خوانده‌شده نمایش داده می‌شوند.",
  cardsGuideText:
    "در خطی، پیشرفت بهترین ردیف را می‌بینی؛ در پرکردنی، تکمیل ۱۵ عدد مهم است. جزئیات بردهای قبلی در تاریخچه است.",
  cardsActiveTitle: "کارت‌های فعال",
  cardsHistoryTitle: "تاریخچه خرید کارت (۱۰ مورد آخر)",
  cardsHistoryMeta: "اسکرول‌پذیر",
  cardsWinsTitle: "بردهای من",
  walletTitle: "کیف پول",
  refreshWalletBtn: "به‌روزرسانی",
  walletGuideText:
    "برای واریز یا برداشت، مراحل را به ترتیب انجام دهید و وضعیت درخواست‌ها را پیگیری کنید.",
  walletBalanceLabel: "موجودی فعلی",
  depositFlowTitle: "واریز به کیف پول",
  depositFlowDesc:
    "مبلغ را بزنید، کارت‌به‌کارت کنید، بعد رسید را بفرستید.",
  depositAmountLabel: "مبلغ واریز (تومان)",
  depositDestinationLabel: "به این کارت پول بزنید",
  copyDepositCardBtn: "کپی شماره کارت",
  depositReceiptLabel: "عکس رسید",
  submitDepositBtn: "ثبت واریز",
  withdrawFlowTitle: "برداشت از کیف پول",
  withdrawFlowDesc:
    "مبلغ و شماره کارت خودتان را بنویسید.",
  withdrawLabel: "مبلغ برداشت (تومان)",
  withdrawFullNameLabel: "نام و نام خانوادگی",
  withdrawCardLabel: "شماره کارت",
  withdrawIbanLabel: "شبا (اختیاری)",
  withdrawAccountLabel: "شماره حساب (اختیاری)",
  withdrawReviewLabel: "قبل از ثبت، نگاه کنید",
  submitWithdrawBtn: "ثبت برداشت",
  depositRequestsTitle: "درخواست‌های واریز",
  withdrawRequestsTitle: "درخواست‌های برداشت",
  navGamesText: "بازی",
  navCardsText: "کارت‌های من",
  navWalletText: "کیف پول",
  navAdminText: "مدیریت",
  adminTitle: "پنل مدیریت",
  adminGuideText:
    "بازی موردنظر را انتخاب کن، سپس همان بازی را کنترل کن. برای واریزی‌ها و برداشت‌ها از میانبرهای بالا استفاده کن.",
  adminCreateTitle: "ایجاد بازی دستی",
  adminCreateHint: "تاپیک، قیمت کارت و کمیسیون همین بازی دستی را تعیین کنید.",
  adminCreateGroupLabel: "شناسه گروه",
  adminCreateTopicLabel: "تاپیک بازی",
  adminCreatePriceLabel: "قیمت کارت (تومان)",
  adminCreateCommissionLabel: "کمیسیون بازی (%)",
  adminCreateBtn: "ایجاد بازی سفارشی",
  adminGamesTitle: "بازی‌های دستی فعال",
  adminActionsTitle: "عملیات بازی",
  adminCallLabel: "عدد برای اعلام",
  adminUndoBtn: "حذف آخرین عدد",
  adminStartBtn: "شروع بازی",
  adminCancelReasonLabel: "علت عمومی لغو لابی (بدون اطلاعات شخصی)",
  adminCloseLobbyBtn: "لغو بازی قبل از شروع",
  adminLiveLinkLabel: "لینک پخش زنده",
  adminSetLiveBtn: "ثبت لینک لایو",
  adminClearLiveBtn: "حذف لینک لایو",
  adminDepositsTitle: "واریزهای در انتظار",
  adminWithdrawsTitle: "برداشت‌های مدیریتی",
  adminUsersTitle: "مدیریت کاربران",
  adminUsersSearchLabel: "جستجو (شناسه تلگرام / یوزرنیم / gid / dep / wdr)",
  adminUsersSearchBtn: "جستجو",
  adminUsersRefreshBtn: "بازخوانی کاربر انتخابی",
  superAdminTitle: "مدیریت ادمین‌ها (سوپر ادمین)",
  superAdminUserLabel: "شناسه تلگرام کاربر",
  superAdminRoleLabel: "نقش",
  winnerModalTitle: "تبریک، شما برنده شدید",
  winnerWalletBtn: "مشاهده در کیف پول",
  winnerDismissBtn: "بستن",
};

const ADMIN_CREATE_TOPIC_LABELS = {
  game_low: "🎯 خطی ۱",
  game_medium: "🎯 خطی ۲",
  game_high: "🏆 پرکردنی",
};

function localizeShell() {
  Object.entries(UI_TEXT).forEach(([id, value]) => {
    const el = getEl(id);
    if (el) el.textContent = value;
  });

  const placeholders = {
    depositAmountInput: "مثلاً ۵۰٬۰۰۰",
    withdrawAmountInput: "مثلاً ۵۰٬۰۰۰",
    withdrawFullNameInput: "نام و نام خانوادگی",
    withdrawCardInput: "شماره کارت ۱۶ رقمی",
    withdrawIbanInput: "IRxxxxxxxxxxxxxxxxxxxxxxxx",
    withdrawAccountInput: "شماره حساب (اختیاری)",
    adminCallNumberInput: "عدد بین 1 تا 90",
    adminCancelReasonInput: "علت لغو بازی قبل از شروع",
    adminLiveLinkInput: "https://...",
    adminCreateGroupIdInput: "مثال: -1001234567890",
    adminCreateTopicIdInput: "مثال: 14",
    adminCreateCardPriceInput: "مثال: 100000",
    adminCreateCommissionInput: "مثال: 10",
    adminUsersSearchInput: "مثال: 6171256645 یا @username یا gid:12",
    superAdminTgUserInput: "شناسه عددی تلگرام",
  };
  Object.entries(placeholders).forEach(([id, text]) => {
    const el = getEl(id);
    if (el) el.setAttribute("placeholder", text);
  });
}

function getEl(id) {
  return document.getElementById(id);
}

function bind(id, event, handler) {
  const el = getEl(id);
  if (!el) {
    console.warn(`[mini] element not found: #${id}`);
    return false;
  }
  el.addEventListener(event, handler);
  return true;
}

function formatAmount(v) {
  const n = Number(v || 0);
  return n.toLocaleString("fa-IR");
}

function toman(v) {
  return `${formatAmount(v)} تومان`;
}

function setBadge(type, text) {
  if (!authBadge) return;
  authBadge.classList.remove("pending", "success", "error");
  authBadge.classList.add(type);
  authBadge.textContent = text;
  const visible = type === "pending" || type === "error";
  authBadge.classList.toggle("hidden", !visible);
  authBadge.classList.toggle("is-visible", visible);
}

function triggerLightHaptic(kind = "success") {
  try {
    tg?.HapticFeedback?.impactOccurred?.("light");
    tg?.HapticFeedback?.notificationOccurred?.(kind);
  } catch (_) {}
  try {
    if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
      navigator.vibrate(18);
    }
  } catch (_) {}
}


function setSplashStatus(text) {
  const el = getEl("splashStatus");
  if (el) el.textContent = String(text || "در حال آماده‌سازی...");
}

function hideSplash() {
  if (state.splashHidden) return;
  state.splashHidden = true;
  const el = getEl("appSplash");
  if (!el) return;
  el.classList.add("is-hidden");
  setTimeout(() => {
    try { el.remove(); } catch (_) {}
  }, 420);
}

function getAudioContext() {
  if (state.audioCtx) return state.audioCtx;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  state.audioCtx = new Ctx();
  return state.audioCtx;
}

function playTone({ freq = 660, duration = 0.09, type = "sine", gain = 0.035 } = {}) {
  if (!state.soundEnabled) return;
  try {
    const ctx = getAudioContext();
    if (!ctx) return;
    if (ctx.state === "suspended") ctx.resume().catch(() => {});
    const osc = ctx.createOscillator();
    const vol = ctx.createGain();
    osc.type = type;
    osc.frequency.value = freq;
    vol.gain.setValueAtTime(0.0001, ctx.currentTime);
    vol.gain.exponentialRampToValueAtTime(gain, ctx.currentTime + 0.012);
    vol.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + duration);
    osc.connect(vol);
    vol.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + duration + 0.02);
  } catch (_) {}
}

function playNumberSound() {
  playTone({ freq: 720, duration: 0.075, type: "triangle", gain: 0.028 });
  setTimeout(() => playTone({ freq: 980, duration: 0.06, type: "sine", gain: 0.022 }), 68);
}

// API acceptance cannot prove that a physical vibration occurred.
function requestGameHaptic() {
  if (!state.countdownVibration || document.hidden) return false;
  try {
    if (tg?.HapticFeedback?.impactOccurred && (!tg.isVersionAtLeast || tg.isVersionAtLeast("6.1"))) {
      tg.HapticFeedback.impactOccurred("light");
      return true;
    }
  } catch (_) {}
  try { return Boolean(navigator.vibrate?.(18)); } catch (_) { return false; }
}

function playNumberFeedback() {
  if (state.eventCues?.number === false || document.hidden) return;
  playNumberSound();
  requestGameHaptic();
}

function playNotifySound(type = "success") {
  if (type === "error") {
    playTone({ freq: 230, duration: 0.11, type: "sawtooth", gain: 0.024 });
    setTimeout(() => playTone({ freq: 180, duration: 0.09, type: "sawtooth", gain: 0.018 }), 95);
    return;
  }
  playTone({ freq: 523, duration: 0.08, type: "triangle", gain: 0.026 });
  setTimeout(() => playTone({ freq: 784, duration: 0.1, type: "triangle", gain: 0.024 }), 85);
}

function playWinnerSound() {
  [523, 659, 784, 1046].forEach((freq, idx) => {
    setTimeout(() => playTone({ freq, duration: 0.11, type: "triangle", gain: 0.032 }), idx * 85);
  });
}

function updateSoundButton() {
  const btn = getEl("soundBtn");
  if (!btn) return;
  btn.classList.toggle("is-on", Boolean(state.soundEnabled));
  btn.textContent = state.soundEnabled ? "🔔 صدا" : "🔕 صدا";
  btn.setAttribute("aria-label", state.soundEnabled ? "غیرفعال‌سازی صدای بازی" : "فعال‌سازی صدای بازی");
}

function toggleSound() {
  state.soundEnabled = !state.soundEnabled;
  try { localStorage.setItem("davarna_sound_enabled", state.soundEnabled ? "1" : "0"); } catch (_) {}
  if (state.soundEnabled) {
    getAudioContext();
    playNotifySound("success");
    showToast("صدای بازی فعال شد", "success");
  } else {
    showToast("صدای بازی غیرفعال شد", "pending");
  }
  updateSoundButton();
}

function updateCountdownVibrationButton() {
  const button = getEl("countdownVibrationBtn");
  if (!button) return;
  button.setAttribute("aria-pressed", String(state.countdownVibration));
  button.classList.toggle("is-on", state.countdownVibration);
  button.textContent = state.countdownVibration ? "لرزش روشن" : "لرزش خاموش";
  button.setAttribute("aria-label", state.countdownVibration ? "خاموش‌کردن لرزش بازی" : "روشن‌کردن لرزش بازی");
}

function toggleCountdownVibration() {
  state.countdownVibration = !state.countdownVibration;
  try { localStorage.setItem("davarna_countdown_vibration", state.countdownVibration ? "1" : "0"); } catch (_) {}
  updateCountdownVibrationButton();
  if (state.countdownVibration) {
    const accepted = requestGameHaptic();
    showToast(accepted ? "لرزش روشن شد؛ پشتیبانی به دستگاه بستگی دارد" : "تنظیم لرزش ذخیره شد؛ در این محیط قابل اجرا نیست", "pending");
  } else {
    showToast("لرزش بازی خاموش شد", "pending");
  }
}

function initSoundPreference() {
  try {
    state.soundEnabled = localStorage.getItem("davarna_sound_enabled") === "1";
    state.countdownVibration = localStorage.getItem("davarna_countdown_vibration") === "1";
  } catch (_) {}
  updateCountdownVibrationButton();
  updateSoundButton();
}

function showToast(message, type = "success") {
  const toast = getEl("miniToast");
  if (!toast) return;
  if (state.toastTimer) {
    clearTimeout(state.toastTimer);
    state.toastTimer = null;
  }
  toast.classList.remove("hidden", "show", "success", "error", "pending");
  toast.classList.add(type);
  toast.textContent = String(message || "");
  requestAnimationFrame(() => toast.classList.add("show"));
  state.toastTimer = setTimeout(() => {
    toast.classList.remove("show");
    state.toastTimer = setTimeout(() => {
      toast.classList.add("hidden");
      state.toastTimer = null;
    }, 220);
  }, 1700);
}

function loadAdminNotifySeen() {
  try {
    const raw = localStorage.getItem(ADMIN_NOTIFY_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    state.admin.notify.lastDepositId = Number(parsed?.deposit || 0);
    state.admin.notify.lastWithdrawId = Number(parsed?.withdraw || 0);
  } catch (_) {}
}

function saveAdminNotifySeen() {
  try {
    localStorage.setItem(
      ADMIN_NOTIFY_STORAGE_KEY,
      JSON.stringify({
        deposit: Number(state.admin.notify.lastDepositId || 0),
        withdraw: Number(state.admin.notify.lastWithdrawId || 0),
      })
    );
  } catch (_) {}
}

function hideAdminNotify() {
  const box = getEl("adminNotify");
  if (!box) return;
  if (state.adminNotifyTimer) {
    clearTimeout(state.adminNotifyTimer);
    state.adminNotifyTimer = null;
  }
  box.classList.add("is-dismissing");
  box.classList.remove("show");
  setTimeout(() => {
    box.classList.add("hidden");
    box.classList.remove("deposit", "withdraw", "is-dismissing");
    box.style.transform = "";
    state.adminNotifyCurrent = null;
  }, 220);
}

function showAdminNotify(item) {
  const box = getEl("adminNotify");
  if (!box || !item) return;
  const kind = String(item.kind || "");
  const title = getEl("adminNotifyTitle");
  const meta = getEl("adminNotifyMeta");
  const label = getEl("adminNotifyKind");

  state.adminNotifyCurrent = item;
  box.classList.remove("hidden", "deposit", "withdraw", "is-dismissing");
  box.classList.add(kind === "withdraw" ? "withdraw" : "deposit");
  box.style.transform = "";

  if (label) label.textContent = kind === "withdraw" ? "برداشت جدید" : "واریزی جدید";
  if (title) title.textContent = item.title || "مورد جدید مدیریتی";
  if (meta) meta.textContent = item.meta || "برای مشاهده جزئیات لمس کنید";

  requestAnimationFrame(() => box.classList.add("show"));
  triggerLightHaptic(kind === "withdraw" ? "warning" : "success");
  playNotifySound(kind === "withdraw" ? "pending" : "success");

  if (state.adminNotifyTimer) clearTimeout(state.adminNotifyTimer);
  state.adminNotifyTimer = setTimeout(hideAdminNotify, ADMIN_NOTIFY_HIDE_MS);
}

async function openAdminNotifyTarget(item) {
  if (!item) return;
  hideAdminNotify();
  await openNotificationRoute(item);
}

function scrollAndHighlight(target) {
  if (!target) return;
  target.scrollIntoView({ behavior: "smooth", block: "center" });
  target.classList.add("admin-notify-highlight");
  setTimeout(() => target.classList.remove("admin-notify-highlight"), 1800);
}

function cssAttrValue(value) {
  const raw = String(value ?? "");
  if (window.CSS && typeof window.CSS.escape === "function") return window.CSS.escape(raw);
  return raw.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function openAdminSectionForList(listId) {
  const list = getEl(listId);
  if (!list) return;
  const details = list.closest("details");
  if (details) details.open = true;
  return list;
}

function adminListAttrFor(listId) {
  const map = {
    adminDepositsList: "data-admin-deposit-id",
    adminWithdrawsList: "data-admin-withdraw-id",
    adminCryptoDepositsList: "data-admin-crypto-id",
    adminAuditLogsList: "data-admin-audit-id",
  };
  return map[listId] || "";
}

function openAdminAccordionFor(listId, itemId, attrName = "") {
  const list = openAdminSectionForList(listId);
  if (!list) return;
  const attr = attrName || adminListAttrFor(listId);
  const item = itemId ? list.querySelector(`[${attr}="${Number(itemId)}"]`) : null;
  const target = item || list;
  scrollAndHighlight(target);
}

async function openAdminRoute(route) {
  if (!state.admin.enabled) {
    switchToView("games");
    showToast("این اعلان فقط برای مدیران قابل مشاهده است. به صفحه بازی‌ها منتقل شدید.", "error");
    return;
  }

  switchToView("admin");
  const section = String(route.section || "").toLowerCase();
  const targetType = String(route.targetType || "").toLowerCase();
  const id = Number(route.targetId || 0);

  if (section === "deposits" || targetType === "deposit_request") {
    await refreshAdminDeposits();
    openAdminAccordionFor("adminDepositsList", id);
    if (route.action === "open_receipt" && id) {
      await openAdminDepositReceipt(id);
    }
    return;
  }

  if (section === "withdraws" || targetType === "withdraw_request") {
    await refreshAdminWithdraws();
    openAdminAccordionFor("adminWithdrawsList", id);
    return;
  }

  if (section === "crypto" || section === "crypto_deposits" || targetType === "crypto_deposit_request") {
    await refreshAdminCryptoDeposits();
    openAdminAccordionFor("adminCryptoDepositsList", id);
    return;
  }

  if (section === "risk" || targetType === "risk_alert") {
    await refreshAdminRiskAlerts();
    const list = openAdminSectionForList("adminRiskAlertsList");
    const riskType = cssAttrValue(route.meta?.target_type || "");
    const riskId = Number(route.meta?.target_id || id || 0);
    const target = list?.querySelector(`[data-risk-target-type="${riskType}"][data-risk-target-id="${riskId}"]`) || list;
    scrollAndHighlight(target);
    return;
  }

  if (section === "audit" || targetType === "admin_audit_log") {
    await refreshAdminAuditLogs();
    openAdminAccordionFor("adminAuditLogsList", id);
    return;
  }

  if (section === "users" || targetType === "user") {
    openAdminSectionForList("adminUsersProfileBox");
    const tgId = Number(route.meta?.tg_user_id || route.targetId || 0);
    if (tgId) {
      await adminUsersOpenProfile(tgId, { silent: false });
      scrollAndHighlight(getEl("adminUsersProfileBox"));
    }
    return;
  }

  if (section === "games" || targetType === "game") {
    if (id) {
      setAdminSelectedGame(id);
      switchToView("games");
      await openLiveGame(id);
      return;
    }
  }

  await refreshAdminPanel();
  scrollAndHighlight(getEl("adminOpsDashboard"));
}

async function openNotificationRoute(item) {
  const route = notificationRoute(item || {});
  const view = String(route.view || "").toLowerCase();
  const section = String(route.section || "").toLowerCase();
  const targetType = String(route.targetType || "").toLowerCase();
  const id = Number(route.targetId || 0);

  if (view === "admin") {
    await openAdminRoute(route);
    return;
  }

  if (view === "games" || section === "live" || route.action === "open_live_game") {
    switchToView("games");
    if (id) {
      await openLiveGame(id);
      getEl("liveTitle")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    return;
  }

  if (view === "cards" || section === "wins" || route.action === "open_winning_card") {
    switchToView("cards", { skipCardsRefresh: true });
    await refreshCards({ silent: true });
    const gameId = id || Number(route.meta?.game_id || 0);
    const cardId = Number(route.meta?.card_id || 0);
    if (gameId) {
      await openHistoryModalForGame(gameId, { cardId, source: "notification" });
    }
    return;
  }

  const walletSections = new Set(["wallet_history", "bank_deposits", "withdraws", "crypto_deposits"]);
  if (view === "wallet" || walletSections.has(section) || route.action === "open_receipt") {
    switchToView("wallet");
    await refreshWallet();
    if (route.action === "open_receipt" && route.receiptKind && route.receiptId) {
      await openReceiptModal(route.receiptKind, route.receiptId);
    }
    return;
  }

  switchToView("games");
  showToast("مقصد این اعلان مشخص نیست. صفحه بازی‌ها نمایش داده شد.", "error");
}

function wireAdminNotify() {
  const box = getEl("adminNotify");
  const body = getEl("adminNotifyBody");
  const close = getEl("adminNotifyClose");
  if (!box || !body) return;
  body.addEventListener("click", () => {
    openAdminNotifyTarget(state.adminNotifyCurrent).catch((e) => setBadge("error", e.message));
  });
  if (close) {
    close.addEventListener("click", (ev) => {
      ev.stopPropagation();
      hideAdminNotify();
    });
  }

  let startX = 0;
  let startY = 0;
  let dragging = false;
  const start = (x, y) => {
    startX = x;
    startY = y;
    dragging = true;
  };
  const move = (x, y) => {
    if (!dragging || box.classList.contains("hidden")) return;
    const dx = x - startX;
    const dy = y - startY;
    if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return;
    box.style.transform = `translate(${dx}px, ${Math.min(18, Math.max(-18, dy))}px)`;
    if (Math.abs(dx) > 90 || Math.abs(dy) > 70) box.classList.add("is-dismissing");
  };
  const end = (x, y) => {
    if (!dragging) return;
    dragging = false;
    const dx = x - startX;
    const dy = y - startY;
    if (Math.abs(dx) > 90 || Math.abs(dy) > 70) {
      hideAdminNotify();
      return;
    }
    box.classList.remove("is-dismissing");
    box.style.transform = "";
  };

  box.addEventListener("touchstart", (ev) => {
    const t = ev.touches && ev.touches[0];
    if (t) start(t.clientX, t.clientY);
  }, { passive: true });
  box.addEventListener("touchmove", (ev) => {
    const t = ev.touches && ev.touches[0];
    if (t) move(t.clientX, t.clientY);
  }, { passive: true });
  box.addEventListener("touchend", (ev) => {
    const t = ev.changedTouches && ev.changedTouches[0];
    end(t ? t.clientX : startX, t ? t.clientY : startY);
  }, { passive: true });
  box.addEventListener("pointerdown", (ev) => {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    start(ev.clientX, ev.clientY);
  });
  box.addEventListener("pointermove", (ev) => move(ev.clientX, ev.clientY));
  box.addEventListener("pointerup", (ev) => end(ev.clientX, ev.clientY));
  box.addEventListener("pointercancel", () => {
    dragging = false;
    box.style.transform = "";
  });
}

function inferDisplayName() {
  const tgUser = tg?.initDataUnsafe?.user;
  const username = String(tgUser?.username || "").trim();
  if (username) return `@${username}`;
  const fn = String(tgUser?.first_name || "").trim();
  const ln = String(tgUser?.last_name || "").trim();
  const full = `${fn} ${ln}`.trim();
  if (full) return full;
  return "کاربر دبرنای طوفان";
}

function updateHeaderWallet(balance) {
  if (headerWalletBalance) headerWalletBalance.textContent = toman(balance || 0);
}

function updateHeaderStatus() {
  if (!headerUserStatus) return;
  const hasRecentWinner = Boolean(state.userFlags?.recentWinner);
  const hasInGame = Boolean(state.userFlags?.inGame);
  headerUserStatus.classList.remove("normal", "ingame", "winner");
  if (hasRecentWinner) {
    headerUserStatus.classList.add("winner");
    headerUserStatus.textContent = "برنده اخیر";
    return;
  }
  if (hasInGame) {
    headerUserStatus.classList.add("ingame");
    headerUserStatus.textContent = "در بازی";
    return;
  }
  headerUserStatus.classList.add("normal");
  headerUserStatus.textContent = "بدون بازی";
}

function updateHeaderRoleBadge() {
  if (!headerRoleBadge) return;
  headerRoleBadge.classList.toggle("hidden", !state.admin.enabled);
  if (!state.admin.enabled) {
    headerRoleBadge.textContent = "";
    return;
  }
  const roles = new Set((state.admin.roles || []).map((role) => String(role).toUpperCase()));
  if (state.admin.isSuper || roles.has("SUPER_ADMIN")) {
    headerRoleBadge.textContent = "👑 سوپرادمین";
  } else if (roles.has("FINANCE_ADMIN")) {
    headerRoleBadge.textContent = "ادمین مالی";
  } else if (roles.has("GAME_OPERATOR")) {
    headerRoleBadge.textContent = "اپراتور بازی";
  } else {
    headerRoleBadge.textContent = "ادمین";
  }
  headerRoleBadge.setAttribute("title", "نقش مدیریتی حساب؛ نشان دیگر وضعیت حضور در بازی است.");
}

function safeText(v) {
  return String(v ?? "").replace(/[<>&]/g, (m) => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;" }[m]));
}

function statusLabel(value) {
  const key = String(value || "").toUpperCase();
  return STATUS_LABELS[key] || (value ? String(value) : "-");
}

function depositStatusLabel(value) {
  const key = String(value || "").toUpperCase();
  return DEPOSIT_STATUS_LABELS[key] || statusLabel(value);
}

function withdrawStatusLabel(value) {
  const key = String(value || "").toUpperCase();
  return WITHDRAW_STATUS_LABELS[key] || statusLabel(value);
}

function cryptoStatusLabel(value) {
  const key = String(value || "").toUpperCase();
  return CRYPTO_STATUS_LABELS[key] || statusLabel(value);
}

function eventKindLabel(value, payload = {}, fallbackRule = "LEGACY") {
  const key = String(value || "").toUpperCase();
  if (key === "PRIZE_COL" || key === "PRIZE_ROW") {
    return winnerKindLabelByReason(key, payload?.game_rule || fallbackRule);
  }
  return EVENT_KIND_LABELS[key] || String(value || "رویداد");
}

function adminCreateTopicTitle(topic) {
  const key = String(topic?.key || "");
  if (ADMIN_CREATE_TOPIC_LABELS[key]) return ADMIN_CREATE_TOPIC_LABELS[key];
  const fallback = String(topic?.title || "").trim();
  if (fallback) return fallback;
  const topicId = Number(topic?.topic_id || 0);
  return topicId > 0 ? `تاپیک ${topicId}` : "تاپیک بازی";
}

const WALLET_REASON_LABELS = {
  BUY_CARDS: "خرید کارت",
  DEPOSIT_APPROVED: "تایید واریز",
  DEPOSIT_CRYPTO: "واریز تاییدشده رمزارز",
  WITHDRAW_APPROVED: "تایید برداشت",
  WITHDRAW_REJECTED: "رد برداشت",
  GAME_CANCEL_REFUND: "برگشت وجه لغو بازی",
  REFUND_GAME_CANCELLED: "برگشت وجه لغو بازی",
};

function walletReasonLabel(reason, gameRule = "LEGACY") {
  const key = String(reason || "").toUpperCase();
  if (key === "PRIZE_ROW" || key === "PRIZE_COL") return winnerKindLabelByReason(key, gameRule);
  if (WALLET_REASON_LABELS[key]) return WALLET_REASON_LABELS[key];
  if (!key) return "-";
  return key.replaceAll("_", " ");
}

function loadNotificationReadIds() {
  try {
    const raw = localStorage.getItem(`${NOTIFICATION_READ_STORAGE_KEY}:${state.currentUserId || "guest"}`);
    const parsed = raw ? JSON.parse(raw) : [];
    state.notificationReadIds = new Set(Array.isArray(parsed) ? parsed.map((x) => String(x)) : []);
  } catch (_) {
    state.notificationReadIds = new Set();
  }
}

function saveNotificationReadIds() {
  try {
    localStorage.setItem(
      `${NOTIFICATION_READ_STORAGE_KEY}:${state.currentUserId || "guest"}`,
      JSON.stringify([...state.notificationReadIds].slice(-300))
    );
  } catch (_) {}
}

function notificationSeverityLabel(severity) {
  const key = String(severity || "").toLowerCase();
  if (key === "success") return "موفق";
  if (key === "danger" || key === "error") return "نیازمند توجه";
  if (key === "pending") return "در انتظار";
  return "اطلاع";
}

function notificationRoute(item) {
  const route = item?.route && typeof item.route === "object" ? item.route : {};
  const meta = route.meta && typeof route.meta === "object" ? route.meta : {};
  return {
    view: String(route.view || item?.target_view || "").trim(),
    section: String(route.section || item?.target_section || "").trim(),
    targetType: String(route.target_type || item?.target_type || "").trim(),
    targetId: Number(route.target_id ?? item?.target_id ?? 0) || 0,
    action: String(route.action || item?.action || "").trim(),
    meta,
    receiptKind: String(item?.receipt_kind || ""),
    receiptId: Number(item?.receipt_id || 0),
  };
}

function updateNotificationBadge() {
  const badge = getEl("notificationsBadge");
  const count = (state.notifications || []).filter((item) => !state.notificationReadIds.has(String(item?.id || ""))).length;
  if (badge) {
    badge.textContent = toFaDigits(count);
    badge.classList.toggle("hidden", count <= 0);
  }
  const meta = getEl("notificationCenterMeta");
  if (meta) {
    meta.textContent = count > 0
      ? `${toFaDigits(count)} اعلان خوانده‌نشده`
      : "همه اعلان‌ها خوانده شده‌اند";
  }
}

const inboxUi = { filter: "all", loading: false, error: false, partial: false, feed: [], games: [], syncedAt: null, request: null, timer: null, owner: null };
const INBOX_CATEGORIES = { all: "همه", unread: "نخوانده", game: "بازی‌ها", win: "بردها", payment: "مالی", system: "سیستم" };

function renderNotificationCenter() {
  const root = getEl("notificationList");
  if (!root) return;
  const previousScroll = root.scrollTop;
  const focused = document.activeElement;
  const focusId = focused?.closest?.(".notification-item")?.dataset.id;
  const focusAction = focused?.dataset?.inboxAction;
  const all = Array.isArray(state.notifications) ? state.notifications : [];
  const items = experience.filterInbox(all, inboxUi.filter, state.notificationReadIds);
  const status = getEl("notificationSyncStatus");
  if (status) {
    status.dataset.state = inboxUi.error ? "error" : inboxUi.loading ? "loading" : "ready";
    status.textContent = inboxUi.error
      ? inboxUi.partial ? "بخشی از اعلان‌ها به‌روز نشد؛ اطلاعات قبلی آن بخش حفظ شده است" : `دریافت تازه انجام نشد؛ ${inboxUi.syncedAt ? "نمایش آخرین اطلاعات ذخیره‌شده" : "دوباره تلاش کنید"}`
      : inboxUi.loading ? "در حال دریافت اعلان‌ها…"
      : inboxUi.syncedAt ? `آخرین دریافت: ${formatFaDateTime(inboxUi.syncedAt)} · خوانده‌شدن در همین دستگاه ذخیره می‌شود` : "هنوز همگام‌سازی نشده";
  }
  getEl("notificationRefreshBtn")?.toggleAttribute("disabled", inboxUi.loading);
  getEl("notificationMarkAllBtn")?.toggleAttribute("disabled", !all.some(item => !state.notificationReadIds.has(String(item.id))));
  root.setAttribute("aria-busy", String(inboxUi.loading));
  getEl("notificationFilters")?.querySelectorAll("button").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.filter === inboxUi.filter)));
  if (!items.length) {
    root.innerHTML = inboxUi.loading && !all.length
      ? '<div class="inbox-skeleton" aria-label="در حال دریافت"><i></i><i></i><i></i></div>'
      : `<div class="inbox-empty"><span aria-hidden="true">◇</span><strong>${inboxUi.error && !all.length ? "ارتباط برقرار نشد" : inboxUi.filter === "unread" ? "همه اعلان‌ها را دیده‌اید" : "اعلانی در این بخش نیست"}</strong><p>${inboxUi.error ? "با دکمه به‌روزرسانی دوباره تلاش کنید." : "اعلان‌های مرتبط پس از ثبت در این بخش نمایش داده می‌شوند."}</p></div>`;
    updateNotificationBadge(); return;
  }
  root.innerHTML = items.map(item => {
    const id = String(item.id);
    const read = state.notificationReadIds.has(id);
    const category = experience.notificationCategory(item);
    const severity = ["success", "danger", "error", "pending"].includes(item.severity) ? item.severity : "info";
    const route = notificationRoute(item);
    const game = item.game;
    const gameStatus = game ? statusLabel(game.status) : "";
    const action = category === "game" ? (game.status === "LOBBY" ? "مشاهده بازی و کارت‌ها" : game.status === "ENDED" ? "مشاهده نتیجه بازی" : "ورود به بازی") : category === "win" ? "مشاهده کارت برنده" : "مشاهده جزئیات";
    const level = ({ LOW: "سطح پایین", MEDIUM: "سطح متوسط", HIGH: "سطح بالا" })[game?.game_level] || "سطح ثبت نشده";
    return `<article class="notification-item inbox-card ${read ? "is-read" : "is-unread"} category-${category}" data-id="${safeText(id)}">
      <div class="inbox-card-top"><span class="inbox-type">${safeText(INBOX_CATEGORIES[category])}</span><span class="notification-status ${severity}">${safeText(read ? "خوانده‌شده" : "خوانده‌نشده")}</span></div>
      <div class="notification-item-main"><strong>${safeText(item.title || "اعلان")}</strong><p>${safeText(item.body || "")}</p>
      ${game ? `<div class="inbox-game-facts"><span>${safeText(gameStatus)}</span><span>${safeText(level)}</span><span>هر کارت ${safeText(toman(game.card_price))}</span></div><p class="inbox-game-time">${game.scheduled_start_at ? `زمان برنامه‌ریزی‌شده: ${safeText(formatFaDateTime(game.scheduled_start_at))}؛ شروع منوط به تأیید سرور` : "زمان شروع قطعی ثبت نشده"}</p>` : ""}
      <small>${safeText(formatFaDateTime(item.created_at))}</small></div>
      <div class="notification-item-actions">
      ${route.receiptKind && route.receiptId ? '<button class="small-btn" data-inbox-action="receipt" type="button">رسید</button>' : ""}
      <button class="small-btn inbox-open-btn" data-inbox-action="open" type="button">${action}</button>
      ${read ? "" : '<button class="small-btn inbox-read-btn" data-inbox-action="read" type="button">خواندم</button>'}</div></article>`;
  }).join("");
  root.querySelectorAll("[data-inbox-action]").forEach(button => button.addEventListener("click", async () => {
    const item = items.find(item => String(item.id) === button.closest(".notification-item").dataset.id);
    if (!item || button.disabled) return;
    button.disabled = true;
    try {
      const route = notificationRoute(item);
      if (button.dataset.inboxAction === "receipt") await openReceiptModal(route.receiptKind, route.receiptId);
      else if (button.dataset.inboxAction === "open") {
        if (item.game) { switchToView("games"); await openLiveGame(item.game.id, { announce: false }); }
        else await openNotificationRoute(item);
        closeNotificationCenter();
      }
      state.notificationReadIds.add(String(item.id)); saveNotificationReadIds();
      if (button.dataset.inboxAction === "receipt") {
        const row = button.closest(".notification-item");
        row.classList.replace("is-unread", "is-read");
        row.querySelector(".notification-status").textContent = "خوانده‌شده";
        updateNotificationBadge();
      } else renderNotificationCenter();
    } catch (error) { showToast(localizeApiError(error?.message || error), "error"); }
    finally { button.disabled = false; }
  }));
  root.scrollTop = previousScroll;
  if (focusId && focusAction) [...root.querySelectorAll(".notification-item")].find(row => row.dataset.id === focusId)?.querySelector(`[data-inbox-action="${focusAction}"]`)?.focus({ preventScroll: true });
  updateNotificationBadge();
}

async function refreshNotifications({ silent = true } = {}) {
  const owner = Number(state.currentUserId || 0);
  if (!owner) return;
  if (inboxUi.owner !== owner) {
    inboxUi.owner = owner; state.notifications = []; inboxUi.feed = []; inboxUi.games = []; inboxUi.partial = false; inboxUi.syncedAt = null; inboxUi.error = false; loadNotificationReadIds();
  }
  if (inboxUi.request) return inboxUi.request;
  inboxUi.loading = true; renderNotificationCenter();
  inboxUi.request = (async () => {
    try {
      const [out, games] = await Promise.allSettled([apiFetch("/mini-api/me/notifications?limit=50"), apiFetch("/mini-api/games?status=LOBBY,RUNNING,ENDED&limit=30")]);
      if (Number(state.currentUserId || 0) !== owner) return;
      const feedOk = out.status === "fulfilled" && Array.isArray(out.value?.items);
      const gamesOk = games.status === "fulfilled" && Array.isArray(games.value?.items);
      if (feedOk) inboxUi.feed = out.value.items;
      if (gamesOk) inboxUi.games = games.value.items;
      state.notifications = experience.inboxItems(inboxUi.feed, inboxUi.games);
      inboxUi.error = !feedOk || !gamesOk; inboxUi.partial = feedOk !== gamesOk;
      if (feedOk && gamesOk) inboxUi.syncedAt = new Date().toISOString();
    } catch (error) {
      if (Number(state.currentUserId || 0) === owner) inboxUi.error = true;
      if (!silent) showToast("دریافت اعلان‌ها انجام نشد؛ دوباره تلاش کنید.", "error");
    } finally {
      inboxUi.loading = false; inboxUi.request = null; renderNotificationCenter();
    }
  })();
  return inboxUi.request;
}

function openNotificationCenter() {
  state.notificationsOpen = true;
  const modal = getEl("notificationCenter");
  if (!modal) return;
  experience.openDialog(modal, closeNotificationCenter);
  renderNotificationCenter();
  refreshNotifications({ silent: false }).catch(() => {});
  if (!inboxUi.timer) inboxUi.timer = setInterval(() => {
    if (state.notificationsOpen && !document.hidden && navigator.onLine !== false) refreshNotifications().catch(() => {});
  }, 30000);
}

function closeNotificationCenter() {
  state.notificationsOpen = false;
  clearInterval(inboxUi.timer); inboxUi.timer = null;
  experience.closeDialog(getEl("notificationCenter"));
}

function markAllNotificationsRead() {
  (state.notifications || []).forEach(item => state.notificationReadIds.add(String(item.id)));
  saveNotificationReadIds(); renderNotificationCenter();
}

function receiptStatusLabel(kind, status) {
  const k = String(kind || "").toLowerCase();
  if (k === "bank_deposit") return depositStatusLabel(status);
  if (k === "withdraw") return withdrawStatusLabel(status);
  if (k === "crypto_deposit") return cryptoStatusLabel(status);
  return statusLabel(status);
}

function receiptAmountText(receipt) {
  const sign = String(receipt?.direction || "").toUpperCase() === "DEBIT" ? "-" : "+";
  return `${sign}${toman(receipt?.amount || 0)}`;
}

function renderReceiptModal(receipt) {
  const body = getEl("receiptModalBody");
  const title = getEl("receiptModalTitle");
  if (!body) return;
  if (title) title.textContent = String(receipt?.title || "رسید تراکنش");
  const items = Array.isArray(receipt?.items) ? receipt.items : [];
  body.innerHTML = `
    <div class="receipt-hero">
      <div class="receipt-seal">✓</div>
      <div>
        <strong>${safeText(receipt?.title || "رسید تراکنش")}</strong>
        <span>${safeText(receiptStatusLabel(receipt?.kind, receipt?.status))}</span>
      </div>
    </div>
    <div class="receipt-grid">
      <div><span>مبلغ</span><strong>${safeText(receiptAmountText(receipt))}</strong></div>
      <div><span>کد پیگیری</span><strong dir="ltr">${safeText(receipt?.tracking_code || "-")}</strong></div>
      <div><span>تاریخ ثبت</span><strong>${safeText(formatFaDateTime(receipt?.created_at))}</strong></div>
      <div><span>تاریخ نهایی</span><strong>${safeText(formatFaDateTime(receipt?.completed_at))}</strong></div>
    </div>
    <div class="receipt-detail-list">
      ${items.map((item) => `
        <div class="receipt-detail-row">
          <span>${safeText(item?.label || "-")}</span>
          <strong dir="auto">${safeText(item?.value || "-")}</strong>
        </div>
      `).join("")}
    </div>
    <div class="receipt-actions">
      ${receipt?.explorer_url ? `<a class="small-btn primary" href="${safeText(receipt.explorer_url)}" target="_blank" rel="noopener noreferrer">مشاهده در Explorer</a>` : ""}
      <button id="receiptCopyBtn" class="small-btn" type="button">کپی رسید</button>
    </div>
  `;
  getEl("receiptCopyBtn")?.addEventListener("click", () => {
    const text = [
      receipt?.title || "رسید تراکنش",
      `وضعیت: ${receiptStatusLabel(receipt?.kind, receipt?.status)}`,
      `مبلغ: ${receiptAmountText(receipt)}`,
      `کد پیگیری: ${receipt?.tracking_code || "-"}`,
      `تاریخ ثبت: ${formatFaDateTime(receipt?.created_at)}`,
      ...items.map((item) => `${item?.label || "-"}: ${item?.value || "-"}`),
    ].join("\n");
    copyTextToClipboard(text)
      .then(() => showToast("رسید کپی شد.", "success"))
      .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
  });
}

async function openReceiptModal(kind, id) {
  const normalized = String(kind || "").trim();
  const itemId = Number(id || 0);
  if (!normalized || !itemId) throw new Error("رسید انتخاب‌شده نامعتبر است.");
  const modal = getEl("receiptModal");
  const body = getEl("receiptModalBody");
  if (body) body.innerHTML = '<div class="cards-skeleton"><div class="skeleton-line lg"></div><div class="skeleton-line"></div><div class="skeleton-line"></div></div>';
  if (modal) {
    experience.openDialog(modal, closeReceiptModal);
  }
  try {
    const receipt = await apiFetch(`/mini-api/me/receipts/${encodeURIComponent(normalized)}/${itemId}`);
    renderReceiptModal(receipt);
  } catch (error) {
    if (body) body.innerHTML = '<div class="inbox-empty"><strong>رسید دریافت نشد</strong><p>پنجره را ببندید و دوباره تلاش کنید.</p></div>';
    throw error;
  }
}

function closeReceiptModal() {
  const modal = getEl("receiptModal");
  if (!modal) return;
  experience.closeDialog(modal);
}

const WIN_PATTERN_LABELS = {
  کامل: "برد سطری(تمام)",
  تورنا: "برد ستونی(تورنا)",
  خطی: "خطی",
  نامشخص: "نامشخص",
  ROW: "برد سطری(تمام)",
  COL: "برد ستونی(تورنا)",
  FULL: "برد سطری(تمام)",
  LINE: "برد خطی (۵ عدد)",
  FULL_CARD: "برد پرکردنی (۱۵ عدد)",
  TOURNA: "تورنا (۳ عدد از یک ردیف)",
};

function repairMojibakeText(raw) {
  const text = String(raw || "");
  const maybeBroken = Array.from(text).some((ch) => {
    const code = ch.charCodeAt(0);
    return code >= 0x00c0 && code <= 0x00ff;
  });
  if (!maybeBroken || typeof TextDecoder === "undefined") return text;
  try {
    const bytes = Uint8Array.from(Array.from(text).map((ch) => ch.charCodeAt(0) & 0xff));
    const repaired = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    return repaired || text;
  } catch (_) {
    return text;
  }
}

function normalizeWinPatternLabel(raw) {
  const val = repairMojibakeText(raw).trim();
  if (!val) return "-";
  if (WIN_PATTERN_LABELS[val]) return WIN_PATTERN_LABELS[val];
  const upper = val.toUpperCase();
  if (WIN_PATTERN_LABELS[upper]) return WIN_PATTERN_LABELS[upper];
  return val;
}

function winnerKindLabelByReason(reason, rule = "LEGACY") {
  const key = String(reason || "").toUpperCase();
  const gameRule = String(rule || "LEGACY").toUpperCase();
  if (key === "PRIZE_COL") return gameRule === "LINE" ? "تورنا (۳ عدد از یک ردیف)" : "برد ستونی(تورنا)";
  if (key === "PRIZE_ROW") {
    if (gameRule === "FULL_CARD") return "برد پرکردنی (۱۵ عدد)";
    if (gameRule === "LINE") return "برد خطی (۵ عدد)";
    return "برد سطری(تمام)";
  }
  return "برد";
}

function winnerKindLabelByFlags({ row = false, col = false, rule = "LEGACY" } = {}) {
  const gameRule = String(rule || "LEGACY").toUpperCase();
  if (gameRule === "FULL_CARD") return row ? "برد پرکردنی (۱۵ عدد)" : "";
  if (gameRule === "LINE") {
    if (row && col) return "تورنا (۳ عدد) + خطی (۵ عدد)";
    if (row) return "برد خطی (۵ عدد)";
    if (col) return "تورنا (۳ عدد)";
    return "";
  }
  if (row && col) return "برد ستونی(تورنا) + برد سطری(تمام)";
  if (row) return "برد سطری(تمام)";
  if (col) return "برد ستونی(تورنا)";
  return "";
}


function toEnglishDigits(raw) {
  return String(raw || "")
    .replace(/[۰-۹]/g, (d) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(d)))
    .replace(/[٠-٩]/g, (d) => String("٠١٢٣٤٥٦٧٨٩".indexOf(d)));
}

function parsePositiveInt(raw) {
  const normalized = toEnglishDigits(String(raw || "")).trim();
  if (!normalized) return 0;
  if (/[^0-9,٬،_\s]/.test(normalized)) return 0;
  const cleaned = normalized.replace(/[,٬،_\s]/g, "");
  if (!/^\d+$/.test(cleaned)) return 0;
  const n = Number(cleaned);
  if (!Number.isFinite(n)) return 0;
  return Math.max(0, Math.trunc(n));
}

function telegramInitData() {
  return String(tg?.initData || "").trim();
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, Math.max(0, Number(ms) || 0)));
}

function isNetworkFetchError(err) {
  const msg = String(err?.message || err || "").toLowerCase();
  return (
    msg.includes("failed to fetch") ||
    msg.includes("networkerror") ||
    msg.includes("load failed") ||
    msg.includes("network request failed")
  );
}

async function fetchWithRetry(path, options, retries = 1) {
  try {
    return await fetch(path, options);
  } catch (err) {
    if (retries > 0 && isNetworkFetchError(err)) {
      await sleep(FETCH_RETRY_DELAY_MS);
      return fetchWithRetry(path, options, retries - 1);
    }
    throw err;
  }
}

function idem(prefix) {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function localizeApiError(detail) {
  const raw = String(detail || "").trim();
  if (!raw) return "خطای نامشخص";
  const low = raw.toLowerCase();
  const exactMap = {
    forbidden: "دسترسی کافی ندارید.",
    "game not found": "بازی موردنظر پیدا نشد.",
    "user not found": "کاربر موردنظر پیدا نشد.",
    "receipt file not found": "فایل رسید پیدا نشد.",
    "deposit_request not found": "درخواست واریز پیدا نشد.",
    "wallet not found": "کیف پول شما پیدا نشد. ابتدا کیف پول را شارژ کنید.",
    "insufficient balance": "موجودی کیف پول برای خرید کارت کافی نیست.",
    "wallet balance became negative": "خطای امنیتی کیف پول رخ داد. عملیات انجام نشد.",
    "game is not in lobby": "خرید کارت فقط قبل از شروع بازی فعال است.",
    "prize locked": "این بازی قفل شده و خرید کارت امکان‌پذیر نیست.",
    "amount must be > 0": "مبلغ باید بیشتر از صفر باشد.",
    "super admin required": "این عملیات فقط برای سوپرادمین مجاز است.",
    "super admin owner required": "این عملیات فقط برای سوپرادمین اصلی مجاز است.",
    "missing authorization": "احراز هویت انجام نشد.",
    "missing telegram init data": "داده احراز هویت تلگرام ارسال نشده است.",
    "invalid live_url": "لینک پخش زنده نامعتبر است.",
    "live_url is required": "لینک پخش زنده الزامی است.",
    "live_url is too long": "طول لینک پخش زنده بیش از حد مجاز است.",
    "cannot revoke your own super admin role": "امکان حذف نقش سوپرادمین از خودتان وجود ندارد.",
    "cannot revoke last super admin": "نقش آخرین سوپرادمین قابل حذف نیست.",
    "cannot start: at least 2 unique players are required": "برای شروع بازی حداقل ۲ بازیکن متفاوت باید کارت داشته باشند.",
    "super admin owner required": "فقط سوپرادمین اصلی مجاز به این عملیات است.",
    "only game admin can manage this game": "فقط ادمین همان بازی می‌تواند این عملیات را انجام دهد.",
    "invalid bot token": "توکن سرویس ربات نامعتبر است.",
  };
  if (exactMap[low]) return exactMap[low];

  if (low.includes("invalid hash")) {
    return "احراز هویت تلگرام نامعتبر است. مینی‌اپ را فقط از منوی رسمی ربات باز کنید.";
  }
  if (low.includes("insufficient balance")) {
    return "موجودی کیف پول برای خرید کارت کافی نیست.";
  }
  if (low.includes("wallet not found")) {
    return "کیف پول شما پیدا نشد. ابتدا کیف پول را شارژ کنید.";
  }
  if (low.includes("game is not in lobby")) {
    return "خرید کارت فقط قبل از شروع بازی فعال است.";
  }
  if (low.includes("json decode error")) {
    return "فرمت داده ارسالی نامعتبر است.";
  }
  if (
    low.includes("name or service not known") ||
    low.includes("order book has no asks") ||
    low.includes("rate provider") ||
    low.includes("دریافت نرخ لحظه‌ای ممکن نشد")
  ) {
    return "نرخ لحظه‌ای این ارز موقتاً در دسترس نیست. چند لحظه دیگر دوباره تلاش کنید.";
  }
  if (low.includes("input should be greater than")) {
    return "یکی از مقادیر ارسالی کمتر از حد مجاز است.";
  }
  if (low.includes("field required")) {
    return "برخی فیلدهای ضروری ارسال نشده‌اند.";
  }
  if (low.includes("[object object]")) {
    return "ورودی ارسال‌شده معتبر نیست.";
  }
  if (low === "http 401") {
    return "نشست مینی‌اپ منقضی شده است. مینی‌اپ را از منوی رسمی ربات دوباره باز کنید.";
  }
  if (low === "http 403") {
    return "دسترسی شما برای این عملیات مجاز نیست.";
  }
  if (low.startsWith("http 5")) {
    return "خطای داخلی سرویس رخ داد. چند لحظه بعد دوباره تلاش کنید.";
  }
  if (low.startsWith("http ")) return "خطای ارتباط با سرور رخ داد.";
  return raw;
}

function getVal(id) {
  const el = getEl(id);
  return el ? String(el.value || "").trim() : "";
}

function setVal(id, value) {
  const el = getEl(id);
  if (el) el.value = value;
}

function setHint(id, text, type = "") {
  const el = getEl(id);
  if (!el) return;
  el.textContent = String(text || "");
  el.dataset.type = String(type || "");
}

function setCryptoInvoiceHint(text, type = "") {
  state.cryptoInvoiceHintText = String(text || "");
  state.cryptoInvoiceHintType = String(type || "");
  setHint("cryptoInvoiceHint", state.cryptoInvoiceHintText, state.cryptoInvoiceHintType);
}

const ADMIN_ACTION_HINT_IDS = ["adminCallActionHint", "adminCloseLobbyHint", "adminLiveActionHint", "adminActionHint"];

function setAdminLocalHint(id, text, type = "") {
  ADMIN_ACTION_HINT_IDS.forEach((hintId) => {
    if (hintId !== id) setHint(hintId, "");
  });
  setHint(id, text, type);
}

function setLocalError(hintId, err) {
  const message = String(err?.message || err || "خطا رخ داد.");
  if (hintId === "cryptoInvoiceHint") {
    setCryptoInvoiceHint(message, "error");
    return;
  }
  setHint(hintId, message, "error");
}

function setAdminLocalError(hintId, err) {
  const message = String(err?.message || err || "خطا رخ داد.");
  setAdminLocalHint(hintId, message, "error");
}

function setAdminNavVisible(visible) {
  syncAdminWorkspaceAccess();
  const btn = getEl("adminNavBtn");
  if (!btn) return;
  btn.classList.toggle("hidden", !visible);
  if (!visible) {
    const adminView = getEl("view-admin");
    if (adminView && adminView.classList.contains("active")) {
      switchToView("games");
    }
  }
}

function adminRoleBadgeText() {
  if (!state.admin.enabled) return "دسترسی ادمین فعال نیست.";
  if (state.admin.isSuper) return "سطح دسترسی: سوپر ادمین";
  return "سطح دسترسی: ادمین";
}

function maskCard(cardNumber) {
  const d = toEnglishDigits(cardNumber || "").replace(/\D/g, "");
  if (!d) return "-";
  if (d.length <= 8) return d;
  return `${d.slice(0, 4)}-${"*".repeat(Math.max(0, d.length - 8))}-${d.slice(-4)}`;
}

function selectedDepositDestination() {
  const selectedId = getVal("depositDestinationSelect");
  if (!selectedId) return null;
  const items = Array.isArray(state.depositDestinations) ? state.depositDestinations : [];
  return items.find((x) => String(x?.id || "") === selectedId) || null;
}

function normalizedCardNumber(raw) {
  return toEnglishDigits(raw || "").replace(/\D/g, "").slice(0, 19);
}

function prettyCardNumber(raw) {
  const digits = normalizedCardNumber(raw);
  if (!digits) return "-";
  return digits.replace(/(\d{4})(?=\d)/g, "$1-");
}

function ltrNumberHtml(value) {
  return `<bdi dir="ltr" class="ltr-number">${safeText(value)}</bdi>`;
}

function ltrIsolateText(value) {
  return `${String.fromCharCode(0x2066)}${String(value || "")}${String.fromCharCode(0x2069)}`;
}

function renderDepositDestinationHint() {
  const selectEl = getEl("depositDestinationSelect");
  const copyBtn = getEl("copyDepositCardBtn");
  const cardBox = getEl("depositDestinationCardBox");
  const selected = selectedDepositDestination();
  if (!selected) {
    setHint("depositDestinationHint", "ابتدا یک کارت مقصد انتخاب کنید.");
    if (selectEl) selectEl.classList.remove("has-selection");
    if (copyBtn) copyBtn.disabled = true;
    if (cardBox) {
      cardBox.classList.add("hidden");
      cardBox.innerHTML = "";
    }
    return;
  }
  const bank = String(selected.bank_name || "-");
  const owner = String(selected.account_name || "-");
  const card = prettyCardNumber(selected.card_number);
  const title = String(selected.title || selected.id || "مقصد");
  setHint("depositDestinationHint", "");
  if (selectEl) selectEl.classList.add("has-selection");
  if (copyBtn) copyBtn.disabled = false;
  if (cardBox) {
    cardBox.classList.remove("hidden");
    cardBox.innerHTML = `
      <div class="destination-selected-title">${safeText(title)}</div>
      <div class="destination-selected-meta">${safeText(bank)} | ${safeText(owner)}</div>
      <div class="destination-selected-number">${ltrNumberHtml(card)}</div>
    `;
  }
}

async function copyTextToClipboard(value) {
  const text = String(value || "");
  if (!text) throw new Error("متنی برای کپی وجود ندارد.");
  if (navigator?.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "readonly");
  ta.style.position = "fixed";
  ta.style.top = "-1000px";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  const ok = document.execCommand("copy");
  document.body.removeChild(ta);
  if (!ok) throw new Error("کپی خودکار ممکن نشد.");
}

async function copySelectedDepositCard() {
  const selected = selectedDepositDestination();
  const rawCard = normalizedCardNumber(selected?.card_number || "");
  if (!rawCard) {
    setHint("depositDestinationHint", "کارت مقصد انتخاب نشده است.", "error");
    return;
  }
  try {
    await copyTextToClipboard(rawCard);
    const hint = getEl("depositDestinationHint");
    if (hint) {
      hint.innerHTML = `شماره کارت ${ltrNumberHtml(prettyCardNumber(rawCard))} کپی شد.`;
      hint.dataset.type = "success";
    }
    triggerLightHaptic("success");
  } catch (err) {
    const msg = String(err?.message || "کپی شماره کارت انجام نشد.");
    setHint("depositDestinationHint", msg, "error");
  }
}

function renderWithdrawPreview() {
  const amount = parsePositiveInt(getVal("withdrawAmountInput"));
  const fullName = getVal("withdrawFullNameInput");
  const cardRaw = toEnglishDigits(getVal("withdrawCardInput")).replace(/\D/g, "").slice(0, 16);
  const ibanRaw = toEnglishDigits(getVal("withdrawIbanInput")).replace(/\s+/g, "").toUpperCase();
  const accountRaw = toEnglishDigits(getVal("withdrawAccountInput")).replace(/[^\d]/g, "").slice(0, 20);
  const review = getEl("withdrawReviewCard");
  const complete = Boolean(amount > 0 && fullName && cardRaw.length === 16);
  const step = getEl("withdrawReviewStep");
  if (step) step.hidden = !complete;
  if (review) {
    review.hidden = !complete;
    review.innerHTML = complete ? `
      <div class="withdraw-review-row"><span>مبلغ</span><strong>${safeText(toman(amount))}</strong></div>
      <div class="withdraw-review-row"><span>صاحب کارت</span><strong>${safeText(fullName)}</strong></div>
      <div class="withdraw-review-row"><span>کارت</span><strong dir="ltr">${safeText(prettyCardNumber(cardRaw))}</strong></div>
      ${ibanRaw ? `<div class="withdraw-review-row"><span>شبا</span><strong dir="ltr">${safeText(ibanRaw)}</strong></div>` : ""}
      ${accountRaw ? `<div class="withdraw-review-row"><span>شماره حساب</span><strong>${safeText(accountRaw)}</strong></div>` : ""}
    ` : "";
  }
  setHint("withdrawPreviewHint", complete ? "درست است؟ دکمهٔ ثبت برداشت را بزنید." : "");
}

async function readFileAsDataUrl(file) {
  return await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("خواندن فایل رسید انجام نشد."));
    reader.readAsDataURL(file);
  });
}

async function apiFetch(path, { method = "GET", body = null, headers = {} } = {}) {
  const reqHeaders = { ...headers };
  const isFormDataBody = typeof FormData !== "undefined" && body instanceof FormData;
  let requestPath = String(path || "");
  const initData = telegramInitData();
  const isExchange = requestPath.startsWith("/mini-api/auth/exchange");
  const isAuthRefresh = requestPath.startsWith("/mini-api/auth/refresh");

  if (state.token && !isExchange && !isAuthRefresh) {
    await refreshMiniSessionIfNeeded();
  }

  if (!state.token && !isExchange) {
    throw new Error("نشست کاربری فعال نیست. مینی‌اپ را از منوی رسمی ربات باز کنید.");
  }

  if (state.token) {
    reqHeaders.Authorization = `Bearer ${state.token}`;
  } else if (initData && isExchange) {
    reqHeaders["X-Tg-Init-Data"] = initData;
  } else if (isExchange) {
    throw new Error("داده احراز هویت تلگرام وجود ندارد. مینی‌اپ را از منوی ربات باز کنید.");
  }

  const options = { method, headers: reqHeaders, cache: "no-store" };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== null) {
    reqHeaders["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }

  if (String(method || "GET").toUpperCase() === "GET") {
    requestPath += requestPath.includes("?") ? `&_=${Date.now()}` : `?_=${Date.now()}`;
  }

  let resp;
  try {
    resp = await fetchWithRetry(requestPath, options, 1);
  } catch (err) {
    if (isNetworkFetchError(err)) {
      if (requestPath.startsWith("/mini-api/deposits")) {
        throw new Error("ارتباط با سرور قطع شد. وضعیت واریز را در تاریخچه بررسی کنید و درخواست را بی‌جهت تکرار نکنید.");
      }
      if (String(method || "GET").toUpperCase() === "GET") {
        throw new Error("دریافت اطلاعات ناموفق بود. اتصال را بررسی و دوباره تازه‌سازی کنید.");
      }
      throw new Error("اتصال در زمان ثبت عملیات قطع شد. وضعیت نهایی نامشخص است؛ ابتدا اطلاعات را تازه‌سازی کنید و سپس تصمیم بگیرید.");
    }
    throw err;
  }
  if (!resp.ok) {
    if (resp.status === 401) {
      clearMiniSession();
    }
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      if (Array.isArray(data?.detail)) {
        const first = data.detail[0];
        detail = String(first?.msg || "ورودی ارسال‌شده معتبر نیست.");
      } else if (data?.detail) {
        detail = String(data.detail);
      }
    } catch (_) {}
    throw new Error(localizeApiError(detail));
  }
  return await resp.json();
}

async function apiFetchBlob(path) {
  if (state.token) {
    await refreshMiniSessionIfNeeded();
  }
  if (!state.token) {
    throw new Error("نشست کاربری فعال نیست. مینی‌اپ را از منوی رسمی ربات باز کنید.");
  }
  const requestPath = `${String(path || "")}${String(path || "").includes("?") ? "&" : "?"}_=${Date.now()}`;
  const resp = await fetchWithRetry(
    requestPath,
    {
      method: "GET",
      headers: { Authorization: `Bearer ${state.token}` },
      cache: "no-store",
    },
    1
  );
  if (!resp.ok) {
    throw new Error(localizeApiError(`HTTP ${resp.status}`));
  }
  return await resp.blob();
}

function filenameFromContentDisposition(headerValue, fallback = "receipt") {
  const text = String(headerValue || "");
  const utf = /filename\*=UTF-8''([^;]+)/i.exec(text);
  if (utf?.[1]) {
    try { return decodeURIComponent(utf[1].replace(/["']/g, "")); } catch (_) {}
  }
  const plain = /filename="?([^";]+)"?/i.exec(text);
  return String(plain?.[1] || fallback || "receipt").trim();
}

async function apiBlobFetch(path, { headers = {} } = {}) {
  if (!state.token) {
    throw new Error("نشست کاربری فعال نیست. مینی‌اپ را از منوی رسمی ربات باز کنید.");
  }
  let requestPath = String(path || "");
  requestPath += requestPath.includes("?") ? `&_=${Date.now()}` : `?_=${Date.now()}`;
  const resp = await fetchWithRetry(requestPath, {
    method: "GET",
    headers: {
      ...headers,
      Authorization: `Bearer ${state.token}`,
    },
    cache: "no-store",
  }, 1);

  if (!resp.ok) {
    if (resp.status === 401) clearMiniSession();
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.clone().json();
      if (data?.detail) detail = String(data.detail);
    } catch (_) {
      try { detail = await resp.text(); } catch (_) {}
    }
    throw new Error(localizeApiError(detail));
  }

  const blob = await resp.blob();
  const contentType = String(resp.headers.get("content-type") || blob.type || "application/octet-stream");
  const filename = filenameFromContentDisposition(resp.headers.get("content-disposition"), "deposit-receipt");
  return { blob, contentType, filename };
}

async function refreshMiniSession(force = false) {
  if (!state.token) {
    throw new Error("نشست کاربری فعال نیست. مینی‌اپ را از منوی رسمی ربات باز کنید.");
  }
  if (!force && Number(state.tokenExp || 0) > _nowSec() + TOKEN_REFRESH_BEFORE_SEC) {
    return false;
  }
  if (state.tokenRefreshPromise) return await state.tokenRefreshPromise;

  state.tokenRefreshPromise = (async () => {
    const resp = await fetchWithRetry("/mini-api/auth/refresh", {
      method: "POST",
      headers: {
        Authorization: `Bearer ${state.token}`,
      },
      cache: "no-store",
    }, 1);

    if (!resp.ok) {
      if (resp.status === 401) clearMiniSession();
      let detail = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        if (data?.detail) detail = String(data.detail);
      } catch (_) {}
      throw new Error(localizeApiError(detail));
    }

    const res = await resp.json();
    const oldToken = String(state.token || "");
    state.token = String(res.access_token || "");
    state.tokenExp = Number(res.expires_at || 0);
    state.currentUserId = Number(res.user_id || state.currentUserId || 0);
    state.authReady = Boolean(state.token);
    persistMiniSession();
    if (oldToken && oldToken !== state.token && state.miniSocketConnected) {
      restartMiniSocket();
    }
    return true;
  })();

  try {
    return await state.tokenRefreshPromise;
  } finally {
    state.tokenRefreshPromise = null;
  }
}

async function refreshMiniSessionIfNeeded() {
  if (!state.token || !state.tokenExp) return false;
  if (Number(state.tokenExp || 0) > _nowSec() + TOKEN_REFRESH_BEFORE_SEC) return false;
  return await refreshMiniSession(true);
}

async function runManualRefresh(buttonId, taskFn) {
  const btn = getEl(buttonId);
  const originalText = btn ? String(btn.textContent || "به‌روزرسانی") : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "در حال به‌روزرسانی...";
  }
  setBadge("pending", "در حال به‌روزرسانی...");
  try {
    await taskFn();
    setBadge("success", "به‌روزرسانی انجام شد");
  } catch (err) {
    setBadge("error", String(err?.message || "خطا در به‌روزرسانی"));
    throw err;
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = originalText || "به‌روزرسانی";
    }
  }
}

async function exchangeSession() {
  const initData = telegramInitData();
  if (!initData) {
    setBadge("error", "initData یافت نشد");
    return;
  }

  setBadge("pending", "در حال احراز هویت...");
  const res = await apiFetch("/mini-api/auth/exchange", {
    method: "POST",
    body: { init_data: initData },
  });
  state.token = res.access_token;
  state.tokenExp = Number(res.expires_at || 0);
  state.authReady = true;
  state.currentUserId = Number(res.user_id || 0);
  persistMiniSession();
  setBadge("success", "متصل شد");
}

function soldCardsCount(game, snap) {
  const fromSnap = Number(snap?.state?.sold_cards_count || 0);
  if (fromSnap > 0) return fromSnap;
  const price = Number(game?.card_price || 0);
  const soldAmount = Number(game?.sold_amount || 0);
  if (price > 0) return Math.max(0, Math.floor(soldAmount / price));
  return 0;
}

function selectedGameCardPrice() {
  const gid = Number(state.selectedGameId || 0);
  if (!gid) return 0;
  const snap = state.gameSnapshots.get(gid);
  const snapPrice = Number(snap?.game?.card_price || 0);
  if (snapPrice > 0) return snapPrice;
  const game = Array.isArray(state.gamesCache)
    ? state.gamesCache.find((g) => Number(g?.id || 0) === gid)
    : null;
  return Number(game?.card_price || 0);
}

function buyInsufficientBalanceMessage({ balance, totalPrice, qty, unitPrice }) {
  return `موجودی کیف پول کافی نیست. موجودی فعلی: ${toman(balance)} | مبلغ لازم برای ${qty} کارت: ${toman(totalPrice)} | قیمت هر کارت: ${toman(unitPrice)}`;
}

function playersCount(game, snap) {
  return Number(snap?.state?.players_count || 0);
}

function gameRuleUiMeta(game, snapshot = null) {
  const rule = String(game?.game_rule || snapshot?.state?.game_rule || snapshot?.game?.game_rule || "LEGACY").toUpperCase();
  const level = String(game?.game_level || snapshot?.game?.game_level || "").toUpperCase();
  if (rule === "FULL_CARD") return {
    rule, label: "پرکردنی",
    levelLabel: "سطح پرکردنی",
    description: "شرط برد: تکمیل تمام ۱۵ عدد یک کارت؛ بدون تورنا یا جایزه میانی.",
  };
  if (rule === "LINE") return {
    rule, label: "تورنا و خطی",
    levelLabel: level === "LOW" ? "خطی ۱" : level === "MEDIUM" ? "خطی ۲" : "بازی خطی",
    description: "تورنا: ۳ عدد از یک ردیف · خطی: ۵ عدد از یک ردیف",
  };
  return {
    rule: "LEGACY", label: "قوانین قدیمی",
    levelLabel: "نسخه قدیمی",
    description: "کارت ۲۰عددی با قوانین ستونی و ردیفی قدیمی",
  };
}

let selectedGameFilter = "ALL";

function applyGameFilter() {
  const cards = getEl("gamesList")?.querySelectorAll(".game-hero-v2") || [];
  let visible = 0;
  for (const card of cards) {
    card.hidden = selectedGameFilter !== "ALL" && card.dataset.status !== selectedGameFilter;
    if (!card.hidden) visible++;
  }
  const empty = getEl("gameFilterEmpty");
  if (empty) empty.hidden = !cards.length || visible > 0;
  getEl("gamesOverview")?.querySelectorAll("button").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.gameFilter === selectedGameFilter));
  });
}

function drawGamesOverview(items) {
  const counts = { ALL: items.length, LOBBY: 0, RUNNING: 0 };
  for (const game of items) {
    const status = String(game.status || "").toUpperCase();
    if (status === "LOBBY" || status === "RUNNING") counts[status]++;
  }
  const filters = getEl("gamesOverview");
  if (filters) filters.hidden = !counts.LOBBY || !counts.RUNNING;
  if (!counts[selectedGameFilter] || filters?.hidden) selectedGameFilter = "ALL";
  const owned = Array.from(state.myCardsByGame.values()).reduce((sum, count) => sum + count, 0);
  const badge = getEl("navCardsCount");
  if (badge) {
    badge.hidden = owned === 0;
    badge.textContent = toFaDigits(owned);
    badge.closest("button").setAttribute("aria-label", owned ? `کارت‌های من، ${toFaDigits(owned)} کارت در بازی‌های جاری` : "کارت‌های من");
  }
  getEl("gamesOverview")?.querySelectorAll("button").forEach(button => {
    button.querySelector("span").textContent = toFaDigits(counts[button.dataset.gameFilter]);
  });
}

// Autopilot is the only authority for the deadline. This module only displays
// the time supplied by /mini-api/games; it never triggers GameService.start_game.
let gameStartCountdownTicker = null;
let gameStartCountdownServerOffsetMs = 0;
const gameStartCountdownFeedback = new Map();
let gameStartCountdownLastFeedbackSecond = -1;
let automationItems = [];
let automationReceivedAt = 0;

function renderAutomationTimeline() {
  for (const box of document.querySelectorAll("[data-start-readiness]")) {
    const item = automationItems.find(row => Number(row.game_id) === Number(box.dataset.startReadiness));
    const ready = item?.readiness;
    box.hidden = !ready;
    if (!ready) continue;
    const rows = [
      ["بازیکنان متمایز", ready.players, ready.minimum_players],
      ["کارت‌های فروخته‌شده", ready.cards, ready.minimum_cards],
    ];
    const html = '<strong>شرط شروع بازی</strong>' + rows.filter(([, , target]) => target > 0)
      .map(([label, value, target]) => `<div class="readiness-line"><span>${label}</span><b>${toFaDigits(value)} / ${toFaDigits(target)}</b><progress aria-label="${label}" value="${Number(value)}" max="${Number(target)}"></progress></div>`).join("");
    if (box.innerHTML !== html) box.innerHTML = html;
  }
  const guide = getEl("gamesGuideText")?.closest("details");
  if (!guide) return;
  let root = getEl("automationTimeline");
  if (!root) {
    root = document.createElement("div");
    root.id = "automationTimeline";
    root.className = "automation-timeline";
    guide.append(root);
  }
  root.innerHTML = automationItems.map((item, index) => {
    const view = automationClock(item, Date.now() + gameStartCountdownServerOffsetMs, automationReceivedAt);
    if (!view) return "";
    return `<div class="automation-phase item" data-automation-index="${index}">
      <strong>${safeText(autopilotLevelLabel(item.level))}</strong>
      <span class="automation-label">${safeText(view.label)}</span>
      <b class="automation-digits" role="timer" aria-live="off"></b>
      <progress max="100" value="${view.progress}" aria-label="زمان باقی‌مانده"></progress>
    </div>`;
  }).join("");
  tickAutomationTimeline();
}

function tickAutomationTimeline() {
  document.querySelectorAll("[data-automation-index]").forEach((card) => {
    const item = automationItems[Number(card.dataset.automationIndex)];
    const view = automationClock(item, Date.now() + gameStartCountdownServerOffsetMs, automationReceivedAt);
    if (!view) return;
    card.querySelector(".automation-label").textContent = view.label;
    card.querySelector(".automation-digits").textContent = view.seconds == null ? "—" :
      toFaDigits(String(Math.floor(view.seconds/60)).padStart(2,"0")+":"+String(view.seconds%60).padStart(2,"0"));
    card.querySelector("progress").value = view.progress;
    card.classList.toggle("is-pending", view.pending);
  });
}

function autopilotGameStartClock(game, nowMs = Date.now() + gameStartCountdownServerOffsetMs) {
  if (
    !game || !game.countdown_enabled || !game.scheduled_start_at ||
    String(game.status || "").toUpperCase() !== "LOBBY" ||
    String(game.execution_source || "ADMIN").toUpperCase() !== "SYSTEM"
  ) return null;
  const scheduledMs = parseApiDate(game.scheduled_start_at).getTime();
  if (!Number.isFinite(scheduledMs)) return null;
  const total = Math.max(5, Number(game.countdown_seconds || 30));
  const seconds = Math.max(0, Math.ceil((scheduledMs - nowMs) / 1000));
  return {
    seconds,
    scheduledMs,
    total,
    pending: seconds === 0,
    urgent: seconds > 0 && seconds <= 10,
    progress: Math.max(0, Math.min(100, seconds / total * 100)),
    label: seconds === 0 ? "زمان شروع رسیده؛ در انتظار تأیید سرور" : "شروع بازی تا",
    digits: toFaDigits(
      String(Math.floor(seconds / 60)).padStart(2, "0") + ":" +
      String(seconds % 60).padStart(2, "0")
    ),
  };
}

function autopilotGameStartClockHtml(game, clock) {
  if (!clock) return "";
  const mode = String(game.draw_mode || "").toUpperCase() === "AUTO"
    ? "شماره‌خوان خودکار" : "شماره‌خوان دستی";
  return `
    <div class="autopilot-start-clock${clock.urgent ? " is-urgent" : ""}${clock.pending ? " is-pending" : ""}"
      data-autopilot-clock="${safeText(Number(game.id || 0))}" style="--countdown-progress:${clock.progress.toFixed(1)}%">
      <div class="autopilot-start-clock-ring" aria-hidden="true">
        <div class="autopilot-start-clock-inner">⏱</div>
      </div>
      <div class="autopilot-start-clock-content">
        <span class="autopilot-start-clock-caption">${safeText(clock.label)}</span>
        <strong class="autopilot-start-clock-digits" role="timer" aria-live="off">${safeText(clock.digits)}</strong>
        <span class="autopilot-start-clock-mode">⚡ هماهنگ با Autopilot • ${safeText(mode)}</span>
      </div>
      <div class="autopilot-start-clock-track" aria-hidden="true">
        <div class="autopilot-start-clock-fill" style="width:${clock.progress.toFixed(1)}%"></div>
      </div>
    </div>
  `;
}

function tickAutopilotGameStartClocks() {
  tickAutomationTimeline();
  const root = getEl("gamesList");
  if (!root) return;
  const cards = root.querySelectorAll("[data-autopilot-clock]");
  if (gameStartCountdownFeedback.size > 128) gameStartCountdownFeedback.clear();
  const enabledFeedback = state.eventCues?.start !== false && getEl("view-games")?.classList.contains("active") &&
    (typeof document.visibilityState === "undefined" || document.visibilityState === "visible");
  let feedbackPlayedThisTick = false;
  for (const card of cards) {
    const gid = Number(card.getAttribute("data-autopilot-clock") || 0);
    const game = state.gamesCache.find((item) => Number(item.id) === gid);
    const view = autopilotGameStartClock(game);
    if (!view) {
      card.remove();
      continue;
    }
    card.style.setProperty("--countdown-progress", view.progress.toFixed(1) + "%");
    const digits = card.querySelector(".autopilot-start-clock-digits");
    const caption = card.querySelector(".autopilot-start-clock-caption");
    const fill = card.querySelector(".autopilot-start-clock-fill");
    if (digits && digits.textContent !== view.digits) digits.textContent = view.digits;
    if (caption && caption.textContent !== view.label) caption.textContent = view.label;
    if (fill) fill.style.width = view.progress.toFixed(1) + "%";
    card.classList.toggle("is-urgent", view.urgent);
    card.classList.toggle("is-pending", view.pending);
    card.closest(".game-hero-v2")?.classList.toggle("countdown-urgent", view.urgent);

    // At most one gentle tick per second and per displayed game. Do not
    // replay missed beats when a backgrounded Telegram Mini App resumes.
    if (enabledFeedback && !card.closest(".game-hero-v2")?.hidden && !feedbackPlayedThisTick && view.seconds >= 1 && view.seconds <= 3) {
      const key = gid + ":" + view.scheduledMs;
      const currentSecond = Math.floor(Date.now() / 1000);
      if (gameStartCountdownFeedback.get(key) !== view.seconds &&
          gameStartCountdownLastFeedbackSecond !== currentSecond) {
        if (!gameStartCountdownFeedback.has(key) && state.myCardsByGame?.get(gid) > 0) {
          showToast("بازی " + (game.display_code || toFaDigits(gid)) + " در آستانه شروع است.");
        }
        gameStartCountdownFeedback.set(key, view.seconds);
        gameStartCountdownLastFeedbackSecond = currentSecond;
        if (state.soundEnabled) playTone({ freq: 660 + (4 - view.seconds) * 120, duration: 0.085, gain: 0.024 });
        requestGameHaptic();
        feedbackPlayedThisTick = true;
      }
    }
  }
}

function startAutopilotGameStartClockTicker() {
  if (gameStartCountdownTicker !== null) return;
  gameStartCountdownTicker = setInterval(tickAutopilotGameStartClocks, 250);
}

function drawGames(items) {
  const root = getEl("gamesList");
  const hotBanner = getEl("hotGameBanner");
  if (!root) return;

  const games = Array.isArray(items) ? items : [];
  drawGamesOverview(games);
  if (hotBanner) {
    hotBanner.classList.add("hidden");
    hotBanner.textContent = "";
  }
  if (!games.length) {
    root.innerHTML = `
      <div class="empty-rich game-empty-v2">
        <strong>فعلاً بازی فعالی وجود ندارد</strong>
        <span>وقتی بازی جدید ایجاد شود، اطلاعات و دکمه ورود همین‌جا نمایش داده می‌شود.</span>
        <button class="small-btn game-empty-reload" type="button">بررسی دوباره بازی‌ها</button>
      </div>
    `;
    applyGameFilter();
    root.querySelector(".game-empty-reload")?.addEventListener("click", () =>
      refreshGames({ manual: true }).catch((err) => setLocalError("gamesHint", err))
    );
    return;
  }

  const sorted = [...games].sort((a, b) => {
    const rank = (g) => autopilotGameStartClock(g) ? 0 :
      ({ LOBBY: 1, RUNNING: 2, ENDED: 3 }[String(g?.status || "").toUpperCase()] ?? 4);
    return rank(a) - rank(b) || Number(b?.id || 0) - Number(a?.id || 0);
  });
  const openDetails = new Set([...root.querySelectorAll(".game-info-details[open]")].map(el => el.dataset.gameId));
  root.innerHTML = sorted.map((g) => {
    const gid = Number(g.id);
    const snap = state.gameSnapshots.get(gid);
    const ruleMeta = gameRuleUiMeta(g, snap);
    const statusKey = String(g.status || "").toUpperCase();
    const isLobby = statusKey === "LOBBY";
    const isRunning = statusKey === "RUNNING";
    const startClock = autopilotGameStartClock(g);
    const myCards = Number(state.myCardsByGame.get(gid) || 0);
    const soldCards = soldCardsCount(g, snap);
    const players = playersCount(g, snap);
    const statusClass = isRunning ? "running" : isLobby ? "lobby" : "ended";
    const price = Number(g.card_price || 0);
    const commissionRate = g.commission_rate == null ? NaN : Number(g.commission_rate);
    const commission = Number.isFinite(commissionRate) ? `${toFaDigits(Math.round(commissionRate * 10000) / 100)}٪` : "—";
    const primaryLabel = isLobby
      ? (myCards > 0 ? "خرید کارت بیشتر" : "خرید کارت")
      : isRunning ? "مشاهده اعداد زنده" : "جزئیات بازی";

    return `
      <article class="item game-hero game-hero-v2${startClock ? " countdown-soon" : ""}" data-game-id="${safeText(gid)}" data-status="${safeText(statusKey)}">
        ${isLobby ? `<div class="game-start-readiness" data-start-readiness="${gid}" hidden></div>` : ""}
        <div class="item-row game-hero-top">
          <div class="game-identity">
            <span class="game-identity-overline">${safeText(ruleMeta.levelLabel)}</span>
            <h3>بازی ${safeText(toFaDigits(g.display_code?.split("-").at(-1) || gid))}</h3>
            ${g.display_code ? `<small>کد پیگیری بازی <bdi>${safeText(g.display_code)}</bdi></small>` : ""}
          </div>
          <span class="game-state ${statusClass}">${safeText(statusLabel(statusKey))}</span>
        </div>
        ${autopilotGameStartClockHtml(g, startClock)}
        <div class="game-kpis">
          <div class="kpi"><div class="label">قیمت هر کارت</div><div class="value">${safeText(toman(price))}</div></div>
          <div class="kpi"><div class="label">جایزه فعلی</div><div class="value">${safeText(toman(g.prize_pool || 0))}</div></div>
        </div>
        <div class="game-rule-brief"><strong>قانون برد: </strong>${safeText(ruleMeta.label)}</div>
        <div class="game-hero-actions">
          <button type="button" class="small-btn primary open-btn" data-game-id="${gid}" data-action="${isLobby ? "buy" : "live"}">
            ${safeText(primaryLabel)}
          </button>
          ${myCards > 0 ? `<button type="button" class="small-btn game-open-my-cards" data-game-id="${gid}">کارت‌های من</button>` : ""}
        </div>
        <details class="game-info-details simple-details" data-game-id="${gid}" ${openDetails.has(String(gid)) ? "open" : ""}>
          <summary>قوانین و جزئیات</summary>
        <div class="rule-chip-v2 rule-chip-${safeText(ruleMeta.rule.toLowerCase())}">
          <strong>${safeText(ruleMeta.label)}</strong>
          <span>${safeText(ruleMeta.description)}</span>
        </div>
        <div class="game-hero-details">
          <span>بازیکنان: <strong>${players > 0 ? safeText(toFaDigits(players)) : "—"}</strong></span>
          <span>کمیسیون: <strong>${safeText(commission)}</strong></span>
          ${myCards > 0 ? `<span>کارت‌های شما: <strong>${safeText(toFaDigits(myCards))}</strong></span>` : ""}
        </div>
          <div class="game-hero-details"><span>کارت فروخته‌شده: <strong>${safeText(toFaDigits(soldCards))}</strong></span></div>
        </details>
      </article>
    `;
  }).join("");
  applyGameFilter();
  renderAutomationTimeline();
  tickAutopilotGameStartClocks();

  root.querySelectorAll(".open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      if (!gid || btn.disabled) return;
      const buy = btn.getAttribute("data-action") === "buy";
      btn.disabled = true;
      openLiveBarGame(gid, { buy })
        .catch((err) => setLocalError(buy ? "buyStatusHint" : "liveActionHint", err))
        .finally(() => { btn.disabled = false; });
    });
  });
  root.querySelectorAll(".game-open-my-cards").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      if (!gid || btn.disabled) return;
      btn.disabled = true;
      openMyCardsForGame(gid)
        .catch((err) => showToast(localizeApiError(err?.message || err), "error"))
        .finally(() => { btn.disabled = false; });
    });
  });
}

let returnGames = [];
let cardsTargetId = 0;
let focusGameId = 0;
let focusSnapshot = null;
let gamesRequestSerial = 0;
let liveSelectionRevision = 0;
let liveOpenSerial = 0;
let cardsRequestSerial = 0;
let cardsSyncAccount = null;
let cardsSyncLastAt = null;
let cardsSyncStatusSerial = 0;

function setCardsSyncStatus(kind, sequence = cardsRequestSerial) {
  if (sequence < cardsSyncStatusSerial) return;
  cardsSyncStatusSerial = sequence;
  const status = getEl("cardsSyncStatus");
  const time = getEl("cardsSyncTime");
  if (!status || !time) return;
  const labels = {"loading":"در حال همگام‌سازی کارت‌ها…","ready":"کارت‌ها به‌روز شدند","partial":"بخشی از اطلاعات بازی به‌روز نشد","error":"به‌روزرسانی ناموفق؛ اطلاعات ممکن است قدیمی باشد","idle":"در انتظار دریافت کارت‌ها"};
  if (kind === "ready") cardsSyncLastAt = new Date();
  status.dataset.syncState = kind;
  if (status.textContent !== labels[kind]) status.textContent = labels[kind];
  time.textContent = cardsSyncLastAt ? "آخرین به‌روزرسانی کامل: " + cardsSyncLastAt.toLocaleTimeString("fa-IR", {hour:"2-digit",minute:"2-digit",second:"2-digit"}) : "";
}

function resetCardsSync() {
  cardsSyncAccount = null;
  cardsSyncLastAt = null;
  setCardsSyncStatus("idle", ++cardsRequestSerial);
}
let lastAppliedCardsRequest = 0;
let eventCueAccount = null;

function loadEventCues() {
  const account = Number(state.currentUserId || 0);
  if (eventCueAccount === account) return;
  eventCueAccount = account;
  state.eventCues = {start: true, number: true};
  if (account) {
    try {
      const saved = JSON.parse(localStorage.getItem("davarna_event_cues:" + account) || "{}");
      for (const kind of ["start", "number"]) state.eventCues[kind] = saved?.[kind] !== false;
    } catch (_) {}
  }
  for (const kind of ["start", "number"]) {
    const checkbox = getEl(kind + "Cue");
    checkbox.checked = state.eventCues[kind];
    checkbox.disabled = !account;
  }
}

function saveEventCue(kind) {
  loadEventCues();
  if (!eventCueAccount) return;
  state.eventCues[kind] = getEl(kind + "Cue").checked;
  try { localStorage.setItem("davarna_event_cues:" + eventCueAccount, JSON.stringify(state.eventCues)); } catch (_) {}
}

// Keep native select controls stable while polling, including keyboard focus.
function updatePlayerChoices(select, choices) {
  const current = select.value;
  if (select.length !== choices.length || choices.some(([id, label], i) =>
    String(id) !== select.options[i]?.value || label !== select.options[i]?.text)) {
    select.replaceChildren(...choices.map(([id, label]) => new Option(label, String(id))));
    if (choices.some(([id]) => String(id) === current)) select.value = current;
  }
}

function renderReturnGames(items) {
  returnGames = items;
  const panel = getEl("returnGamePanel");
  const select = getEl("returnGameSelect");
  panel.hidden = !items.length;
  updatePlayerChoices(select, items.map(g => [g.game_id, "بازی " + (g.display_code || toFaDigits(g.game_id))]));
  const game = items.find(g => String(g.game_id) === select.value);
  if (!game) return;
  getEl("returnGameStatus").textContent = [
    statusLabel(game.status), toFaDigits(game.card_count) + " کارت",
    game.last_number == null ? "هنوز عددی اعلام نشده" : "آخرین عدد " + toFaDigits(game.last_number),
  ].join(" · ");
}

function focusEligible(snap) {
  const game = snap?.game, st = snap?.state;
  return ["FULL_CARD", "LINE"].includes(game?.game_rule) && Number(game.card_layout_version) === 2 &&
    game.status === "RUNNING" && (!st?.game_rule || st.game_rule === game.game_rule) &&
    (st?.card_layout_version == null || Number(st.card_layout_version) === 2) &&
    (!st?.status || st.status === game.status) && Array.isArray(snap.my_cards) && snap.my_cards.length > 0;
}

function focusMessage(message) {
  getEl("focusReadout").hidden = true;
  getEl("focusState").textContent = message;
}

function renderFocusSnapshot(snap) {
  if (!focusGameId || Number(snap?.game?.id) !== focusGameId) return;
  if (focusSnapshot && Number(snap.last_event_id) < Number(focusSnapshot.last_event_id)) return;
  const previous = focusSnapshot?.state?.called_numbers;
  focusSnapshot = snap;
  if (!focusEligible(snap)) {
    focusMessage(snap.game.status === "ENDED" ? "این بازی پایان یافته است." : "اطلاعات بازی یا کارت برای حالت تمرکز قابل تأیید نیست.");
    return;
  }
  const called = snap.state?.called_numbers;
  const validNumber = n => Number.isInteger(n) && n >= 1 && n <= 90;
  if (!Array.isArray(called) || !called.every(validNumber) || new Set(called).size !== called.length ||
      (snap.state.last_number != null && snap.state.last_number !== called.at(-1))) {
    focusMessage("اعداد اعلام‌شده از سرور قابل تأیید نیستند.");
    return;
  }
  const select = getEl("focusCardSelect");
  updatePlayerChoices(select, snap.my_cards.map(c => [c.card_id, "کارت " + toFaDigits(c.display_serial || c.card_id)]));
  const card = snap.my_cards.find(c => String(c.card_id) === select.value);
  const hits = new Set(called);
  const cells = card?.layoutConflict ? null : cardCells(card, focusGameId, 2);
  getEl("focusGrid").innerHTML = buildCardGrid(cells, hits, new Set(called.slice(-1)));
  const rule = snap.game.game_rule;
  const progress = cells ? cardProgressInfo(cells, hits, rule) : null;
  getEl("focusMatches").textContent = progress?.label || "";
  getEl("focusRule").textContent = gameRuleUiMeta(snap.game, snap).description;
  getEl("focusRows").textContent = cells && rule === "LINE" ? [0, 1, 2].map(r => {
    const count = cells.slice(r * 9, (r + 1) * 9).filter(n => n > 0 && hits.has(n)).length;
    return "ردیف " + toFaDigits(r + 1) + ": " + toFaDigits(count) + "/۵";
  }).join(" · ") : "";
  getEl("focusRows").hidden = !cells || rule !== "LINE";
  getEl("focusTourna").innerHTML = rule === "LINE" ? renderTournaResult(liveTournaRows(snap)) : "";
  getEl("focusTourna").hidden = !getEl("focusTourna").innerHTML;
  getEl("focusReadout").hidden = false;
  getEl("focusState").textContent = "بازی " + (snap.game.display_code || toFaDigits(focusGameId));
  const lastNumber = called.length ? toFaDigits(called.at(-1)) : "—";
  if (getEl("focusLastNumber").textContent !== lastNumber) getEl("focusLastNumber").textContent = lastNumber;
  getEl("focusRecent").innerHTML = called.slice(-6).reverse()
    .map(n => `<bdi>${toFaDigits(n)}</bdi>`).join("") || "هنوز اعلام نشده";
  if (Array.isArray(previous) && called.length > previous.length) playNumberFeedback();
}

function exitCardFocus(restoreFocus = true) {
  if (!focusGameId) return;
  const oldId = focusGameId;
  focusGameId = 0;
  focusSnapshot = null;
  getEl("cardFocus").hidden = true;
  getEl("cardsPanel").hidden = false;
  if (restoreFocus) (getEl("cardsActiveList").querySelector('[data-focus-game="' + oldId + '"]') || getEl("refreshCardsBtn")).focus();
}

function enterCardFocus(snapshot) {
  const previous = state.gameSnapshots.get(Number(snapshot?.game?.id));
  if (!focusEligible(snapshot) || (isTerminalLiveStatus(liveStatus(previous)) &&
      Number(snapshot.last_event_id || 0) <= Number(previous.last_event_id || 0))) return;
  focusGameId = cardsTargetId = Number(snapshot.game.id);
  focusSnapshot = null;
  getEl("cardFocus").hidden = false;
  getEl("cardsPanel").hidden = true;
  if (state.selectedGameId !== focusGameId) {
    renderLiveSnapshot(snapshot, focusGameId, { select: true });
  }
  renderFocusSnapshot(snapshot);
  getEl("exitCardFocus").focus();
  getEl("cardFocus").scrollIntoView({block: "start"});
}

async function openMyCardsForGame(gameId) {
  const gid = Number(gameId || 0);
  if (!gid) return;
  exitCardFocus(false);
  cardsTargetId = gid;
  switchToView("cards", { skipCardsRefresh: true });
  await refreshCards({ silent: true });
  const root = getEl("cardsActiveList");
  const block = [...(root?.querySelectorAll(".active-game-block") || [])]
    .find((item) => Number(item.getAttribute("data-game-id") || "0") === gid);
  if (!block) {
    showToast("کارت فعالی برای این بازی پیدا نشد. تاریخچه کارت‌ها را بررسی کن.", "error");
    return;
  }
  block.scrollIntoView({ behavior: "smooth", block: "start" });
  block.classList.add("focused-game-v2");
  setTimeout(() => block.classList.remove("focused-game-v2"), 2100);
}

function liveBarGameInfo(game) {
  const gid = Number(game?.id || 0);
  const snap = state.gameSnapshots.get(gid);
  const st = snap?.state || {};
  const called = Array.isArray(st.called_numbers) ? st.called_numbers : [];
  const lastNumber = st.last_number ?? (called.length ? called[called.length - 1] : null);
  const lastFiveNumbers = called.slice(-5).reverse();
  const statusKey = String(st.status || game?.status || "").toUpperCase();
  const myCards = Number(st.my_cards_count ?? state.myCardsByGame.get(gid) ?? 0);
  return { gid, snap, st, called, lastNumber, lastFiveNumbers, statusKey, myCards };
}

function gameDisplayRef(id) {
  const gid = Number(id);
  return state.gameSnapshots.get(gid)?.game?.display_code ||
    state.gamesCache?.find(g => Number(g.id) === gid)?.display_code ||
    state.admin.gamesById?.get(gid)?.display_code || String(id);
}

function winnerCardRef(gameId, cardId) {
  const snap = state.gameSnapshots.get(Number(gameId));
  const serial = snap?.my_cards?.find(c => Number(c.card_id) === Number(cardId))?.display_serial;
  return serial ? `کارت ${toFaDigits(serial)}` : `شناسه کارت ${toFaDigits(cardId)}`;
}

function sortLiveBarGames(items = state.gamesCache) {
  const selectedId = Number(state.selectedGameId || 0);
  return (Array.isArray(items) ? items : [])
    .filter((g) => {
      const status = String(g?.status || "").toUpperCase();
      return Number(g?.id || 0) > 0 && ["LOBBY", "RUNNING"].includes(status);
    })
    .sort((a, b) => {
      const ai = liveBarGameInfo(a);
      const bi = liveBarGameInfo(b);
      const score = (g, info) => {
        let out = 0;
        if (Number(g?.id || 0) === selectedId) out += 1000;
        if (info.myCards > 0) out += 500;
        if (info.statusKey === "RUNNING") out += 250;
        if (info.statusKey === "LOBBY") out += 80;
        out += Number(g?.id || 0) / 1000;
        return out;
      };
      return score(b, bi) - score(a, ai);
    });
}

async function openLiveBarGame(gameId, { buy = false } = {}) {
  const gid = Number(gameId || 0);
  if (!gid) return;
  await openLiveGame(gid);
  switchToView("games");
  const target = buy ? getEl("buyActionForm") : getEl("liveTitle");
  if (target) target.scrollIntoView({ behavior: "smooth", block: buy ? "center" : "start" });
}

function renderLiveGameBar(items = state.gamesCache) {
  const bar = getEl("liveGameBar");
  if (!bar) return;
  const liveGames = sortLiveBarGames(activeDashboardGames(items));
  const game = liveGames[0];
  if (!game) {
    state.latestLiveBarGameId = 0;
    state.liveBarExpanded = false;
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  const { gid, lastNumber, lastFiveNumbers, myCards, statusKey } = liveBarGameInfo(game);
  state.latestLiveBarGameId = gid;
  bar.classList.remove("hidden");
  bar.classList.toggle("is-expanded", Boolean(state.liveBarExpanded));
  const lastFiveText = lastFiveNumbers.length ? lastFiveNumbers.map((n) => toFaDigits(n)).join("، ") : "هنوز اعلام نشده";
  const myCardsText = myCards > 0 ? ` · کارت‌های من: ${toFaDigits(myCards)}` : "";
  const summaryTitle = `بازی ${game.display_code || toFaDigits(gid)}${myCardsText}`;
  const summaryDetail = `آخرین عدد: ${toFaDigits(lastNumber ?? "-")} · ۵ عدد آخر: ${lastFiveText}`;
  const rows = liveGames.slice(0, 5).map((g) => {
    const info = liveBarGameInfo(g);
    const canBuy = info.statusKey === "LOBBY";
    const actionText = canBuy && info.myCards <= 0 ? "خرید" : "ورود";
    return `
      <button class="live-bar-row" data-game-id="${safeText(info.gid)}" data-buy="${canBuy && info.myCards <= 0 ? "1" : "0"}" type="button">
        <b>${safeText(g.display_code || toFaDigits(info.gid))}</b>
        <span>${safeText(statusLabel(info.statusKey))}</span>
        <span>آخرین عدد: ${safeText(toFaDigits(info.lastNumber ?? "-"))}</span>
        <span>کارت من: ${safeText(toFaDigits(info.myCards))}</span>
        <strong>${actionText}</strong>
      </button>
    `;
  }).join("");
  bar.innerHTML = `
    <button class="live-game-bar-summary" type="button" aria-expanded="${state.liveBarExpanded ? "true" : "false"}">
      <span class="live-game-bar-summary-text">
        <strong><i class="live-status-badge ${safeText(statusKey.toLowerCase())}">${safeText(statusLabel(statusKey))}</i> 🎲 ${safeText(summaryTitle)}</strong>
        <small>${safeText(summaryDetail)}</small>
      </span>
      <b>${state.liveBarExpanded ? "×" : "▾"}</b>
    </button>
    <div class="live-game-bar-list">${rows}</div>
  `;
  bar.querySelector(".live-game-bar-summary")?.addEventListener("click", () => {
    state.liveBarExpanded = !state.liveBarExpanded;
    renderLiveGameBar(items);
  });
  bar.querySelectorAll(".live-bar-row").forEach((row) => {
    row.addEventListener("click", () => {
      const rowGameId = Number(row.getAttribute("data-game-id") || "0");
      const buy = row.getAttribute("data-buy") === "1";
      state.liveBarExpanded = false;
      renderLiveGameBar(items);
      openLiveBarGame(rowGameId, { buy }).catch((e) => setLocalError(buy ? "buyStatusHint" : "liveActionHint", e));
    });
  });
}

function formatDuration(sec) {
  const s = Number(sec || 0);
  if (s <= 0) return "-";
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function formatFaDateTime(raw) {
  if (!raw) return "-";
  try {
    const d = parseApiDate(raw);
    if (Number.isNaN(d.getTime())) return String(raw);
    return d.toLocaleString("fa-IR", {
      calendar: "persian",
      numberingSystem: "arabext",
      timeZone: "Asia/Tehran",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch (_) {
    return String(raw);
  }
}

function parseApiDate(raw) {
  let text = String(raw || "").trim();
  text = text.replace(/^(\d{4}-\d{2}-\d{2})\s+/, "$1T");
  text = text.replace(/\.(\d{3})\d+/, ".$1");
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(?:\.\d+)?)?$/.test(text)) {
    text += "Z";
  }
  return new Date(text);
}

let resultsRequest = null;
function renderRecentResultCard(game, expanded) {
  const winners = Array.isArray(game.winners) ? game.winners : [];
  const money = value => value == null ? "هنوز ثبت نشده" : toman(value);
  const count = value => value == null ? "هنوز ثبت نشده" : toFaDigits(value);
  const prizeSummary = kind => {
    const rows = winners.filter(w => w.kind === kind);
    if (!rows.length) return game.incomplete ? "قابل تأیید نیست" : "بردی ثبت نشده";
    const total = !game.incomplete && rows.every(w => Number.isSafeInteger(w.amount) && w.amount >= 0)
      ? rows.reduce((sum,w) => sum + w.amount,0) : null;
    return `${count(rows.length)} کارت · ${total == null ? "مبلغ قابل تأیید نیست" : money(total)}`;
  };
  const rule = String(game.game_rule || "UNKNOWN");
  const kindLabel = kind => ["LINE","FULL_CARD","LEGACY"].includes(rule) ? winnerKindLabelByReason(kind,rule) : "قانون برد قابل تأیید نیست";
  return `<article class="stat-card recent-result-card" data-result-game="${Number(game.game_id)}">
    <header class="recent-result-head"><h4>بازی ${safeText(game.code)}</h4><span class="recent-result-status">پایان‌یافته</span></header>
    <p class="recent-result-date">${safeText(formatFaDateTime(game.ended_at))}</p>
    <div class="meta-row"><span>مبلغ کارت</span><strong>${safeText(money(game.card_price))}</strong></div>
    <div class="meta-row"><span>کارت فروخته‌شده</span><strong>${safeText(count(game.sold_cards))}</strong></div>
    <div class="meta-row"><span>مجموع فروش کارت</span><strong>${safeText(money(game.sold_amount))}</strong></div>
    <div class="meta-row"><span>کمیسیون</span><strong>${safeText(money(game.commission_amount))}</strong></div>
    <div class="meta-row result-pool"><span>صندوق جایزه</span><strong>${safeText(money(game.prize_pool))}</strong></div>
    <div class="meta-row"><span>برندگان ثبت‌شده</span><strong>${safeText(count(game.winners_count))}</strong></div>
    <div class="recent-prize-summary">
      ${rule === "FULL_CARD" ? '<p class="meta">این قانون تورنا ندارد.</p>' : `<div><span>${safeText(kindLabel("PRIZE_COL"))}</span><strong>${safeText(prizeSummary("PRIZE_COL"))}</strong></div>`}
      <div><span>${safeText(kindLabel("PRIZE_ROW"))}</span><strong>${safeText(prizeSummary("PRIZE_ROW"))}</strong></div>
    </div>
    ${game.incomplete ? '<p class="hint">بخشی از اطلاعات برد قابل تأیید نیست.</p>' : ""}
    <details class="recent-winner-details" ${expanded ? "open" : ""}>
      <summary>جزئیات برندگان <span>${safeText(count(winners.length))} کارت</span></summary>
      <div class="recent-winner-list">${winners.map(w => `<div class="result-winner"><div><strong>${safeText(w.alias)}</strong><span>کارت ${safeText(count(w.card))}</span></div>
        <span>${safeText(kindLabel(w.kind))}</span>
        <b>${w.amount == null ? "مبلغ قابل تأیید نیست" : safeText(toman(w.amount))}</b></div>`).join("") || '<p class="hint">بردی برای این بازی ثبت نشده است.</p>'}</div>
    </details>
  </article>`;
}
async function refreshRecentResults() {
  if (resultsRequest) return resultsRequest;
  resultsRequest = (async () => {
    const root = getEl("recentStatsSlider");
    const button = getEl("refreshRecentResults");
    if (button) button.disabled = true;
    try {
      const data = await apiFetch("/mini-api/games/recent-results");
      const expanded = new Set([...root.querySelectorAll('.recent-winner-details[open]')].map(el => el.closest('[data-result-game]').dataset.resultGame));
      const focused = document.activeElement?.closest?.('.recent-winner-details')?.closest('[data-result-game]')?.dataset.resultGame;
      const left = root.scrollLeft;
      root.innerHTML = (data.items || []).slice(0,5).map(game => renderRecentResultCard(game, expanded.has(String(game.game_id)))).join("") || '<p class="empty">هنوز بازی پایان‌یافته‌ای ثبت نشده است.</p>';
      root.scrollLeft = left;
      if (focused) root.querySelector(`[data-result-game="${Number(focused)}"] summary`)?.focus({preventScroll:true});
      getEl("recentResultsStatus").textContent = "نتایج پنج بازی پایان‌یافتهٔ اخیر";
    } catch (_) {
      getEl("recentResultsStatus").textContent = "دریافت نتایج تازه انجام نشد؛ دوباره تلاش کنید.";
    } finally { resultsRequest = null; if (button) button.disabled = false; }
  })();
  return resultsRequest;
}
function drawRecentStats() { refreshRecentResults(); }

function drawTrustStrip(payload) {
  const root = getEl("trustStrip");
  if (!root) return;
  const trust = payload || {};
  const latest = trust.latest_win || null;
  const latestText = latest
    ? `${safeText(latest.user_alias || "کاربر")} | ${safeText(toman(latest.amount || 0))}`
    : "-";

  root.innerHTML = `
    <div class="trust-chip">
      <div class="label">مجموع پرداختی امروز</div>
      <div class="value">${safeText(toman(trust.total_paid_today || 0))}</div>
    </div>
    <div class="trust-chip">
      <div class="label">برندگان امروز</div>
      <div class="value">${safeText(trust.winners_today || 0)} نفر</div>
    </div>
    <div class="trust-chip">
      <div class="label">آخرین برد واقعی</div>
      <div class="value">${latestText}</div>
    </div>
  `;
}

function normalizeIntList(values) {
  if (!Array.isArray(values)) return [];
  return [...new Set(values.map((x) => Number(x)).filter((x) => Number.isFinite(x) && x > 0))];
}

function liveEventCursorKnown(gameId) {
  const gid = String(Number(gameId || 0));
  return gid !== "0" && Object.prototype.hasOwnProperty.call(state.liveEventCursorByGame || {}, gid);
}

function getLiveEventCursor(gameId) {
  const gid = String(Number(gameId || 0));
  return Number((state.liveEventCursorByGame || {})[gid] || 0);
}

function markLiveEventCursor(gameId, eventId) {
  const gid = Number(gameId || 0);
  const eid = Number(eventId || 0);
  if (!gid) return;
  state.liveEventCursorByGame[String(gid)] = Math.max(getLiveEventCursor(gid), Number.isFinite(eid) ? eid : 0);
  state.lastEventId = Math.max(Number(state.lastEventId || 0), getLiveEventCursor(gid));
}

function userWinnerSeenStorageKey() {
  const uid = Number(state.currentUserId || 0);
  return `davarna_user_winner_seen_v1:${uid > 0 ? uid : "anon"}`;
}

function ensureUserWinnerSeenLoaded() {
  const storageKey = userWinnerSeenStorageKey();
  if (state.userWinnerSeenStorageKey === storageKey) return;
  state.userWinnerSeenStorageKey = storageKey;
  state.userWinnerNoticeSeen = new Set();
  try {
    const raw = localStorage.getItem(storageKey);
    const keys = JSON.parse(raw || "[]");
    if (Array.isArray(keys)) keys.forEach((key) => state.userWinnerNoticeSeen.add(String(key)));
  } catch (_) {}
}

function winnerEventSeenKey(event) {
  const payload = event?.payload || {};
  const kind = String(event?.kind || "").toUpperCase();
  const gameId = Number(event?.game_id || state.selectedGameId || 0);
  const eventId = Number(event?.id || event?.event_id || 0);
  if (eventId > 0) return `${kind}:${gameId}:${eventId}`;
  return `${kind}:${gameId}:${payload.call_number || ""}:${normalizeIntList(payload.winner_user_ids || []).join("-")}:${normalizeIntList(payload.winner_card_ids || []).join("-")}`;
}

function hasSeenWinnerEvent(event) {
  const key = winnerEventSeenKey(event);
  if (!key) return false;
  ensureUserWinnerSeenLoaded();
  return state.userWinnerNoticeSeen.has(key);
}

function rememberWinnerEventSeen(event) {
  const key = winnerEventSeenKey(event);
  if (!key) return;
  ensureUserWinnerSeenLoaded();
  state.userWinnerNoticeSeen.add(key);
  try {
    const keys = Array.from(state.userWinnerNoticeSeen).slice(-100);
    localStorage.setItem(state.userWinnerSeenStorageKey, JSON.stringify(keys));
  } catch (_) {}
}

function extractWinnerUserIds(payload) {
  if (!payload || typeof payload !== "object") return [];
  const out = [];
  const keys = ["winner_user_ids", "row_winner_user_ids", "col_winner_user_ids", "winner_ids"];
  keys.forEach((k) => {
    const vals = payload[k];
    if (Array.isArray(vals)) out.push(...vals);
  });
  if (payload.winner_user_id !== undefined && payload.winner_user_id !== null) out.push(payload.winner_user_id);
  return normalizeIntList(out);
}

function isMyWinnerEvent(event) {
  const myId = Number(state.currentUserId || 0);
  if (!myId || !event) return false;
  const kind = String(event.kind || "").toUpperCase();
  if (!["PRIZE_COL", "PRIZE_ROW", "WINNER_DECLARED"].includes(kind)) return false;
  const winners = extractWinnerUserIds(event.payload || {});
  return winners.includes(myId);
}

function buildWinnerNoticeText(event) {
  const kind = String(event?.kind || "").toUpperCase();
  const gid = Number(event?.game_id || state.selectedGameId || 0);
  const payload = event?.payload || {};
  const amount = resolveWinnerAmount(payload);
  const kindLabel = resolveWinnerKindLabel(kind, payload);
  const amountPart = amount > 0 ? ` | مبلغ: ${toman(amount)}` : "";
  const gamePart = gid > 0 ? ` در بازی ${gameDisplayRef(gid)}` : "";
  return `تبریک! ${kindLabel}${gamePart}${amountPart}`;
}

function resolveWinnerAmount(payload) {
  return experience.personalPrize(payload, state.currentUserId);
}

function resolveWinnerKindLabel(kind, payload) {
  return experience.prizeLabel(kind, payload);
}

function extractWinnerInfo(event) {
  const kind = String(event?.kind || "").toUpperCase();
  const payload = event?.payload || {};
  const gameId = Number(event?.game_id || state.selectedGameId || 0);
  const amount = resolveWinnerAmount(payload);
  const kindLabel = resolveWinnerKindLabel(kind, payload);
  return {
    key: `${kind}:${gameId}:${amount}:${event?.id || 0}`,
    gameId,
    amount,
    kindLabel,
  };
}

const winnerPopupQueue = [];
let activeWinnerEvent = null;

function closeWinnerModal() {
  experience.closeDialog(getEl("winnerModal"));
  activeWinnerEvent = null;
  const next = winnerPopupQueue.shift();
  if (next) openWinnerModal(next);
}

function openWinnerModal(event) {
  const modal = getEl("winnerModal");
  if (!modal || !isMyWinnerEvent(event) || hasSeenWinnerEvent(event)) return;
  const info = extractWinnerInfo(event);
  if (activeWinnerEvent) {
    if (extractWinnerInfo(activeWinnerEvent).key !== info.key && !winnerPopupQueue.some(item => extractWinnerInfo(item).key === info.key)) winnerPopupQueue.push(event);
    return;
  }
  activeWinnerEvent = event;
  rememberWinnerEventSeen(event);
  state.lastWinnerModalKey = info.key;
  const rows = experience.prizeRows(event.payload).filter(row => row.userId === Number(state.currentUserId));
  getEl("winnerModalKind").textContent = info.kindLabel;
  getEl("winnerModalAmount").textContent = info.amount !== null ? toman(info.amount) : "مبلغ اختصاصی هنوز قابل تأیید نیست";
  getEl("winnerModalGame").textContent = `بازی ${gameDisplayRef(info.gameId)} · ${rows.length ? `${toFaDigits(rows.length)} کارت برنده` : "جزئیات کارت در حال بررسی"}`;
  getEl("winnerModalStatus").textContent = "نتیجه بازی ثبت شده است؛ وضعیت پرداخت را از رسید کیف پول بررسی کنید.";
  getEl("winnerCardDetails").innerHTML = rows.map(row => `<div class="winner-card-share"><span>${safeText(winnerCardRef(info.gameId, row.cardId))}</span><strong>${safeText(toman(row.amount))}</strong></div>`).join("");
  getEl("winnerGameBtn").onclick = async () => {
    try { closeWinnerModal(); switchToView("cards"); await openHistoryModalForGame(info.gameId, { source: "wins" }); }
    catch (error) { showToast(localizeApiError(error?.message || error), "error"); }
  };
  experience.openDialog(modal, closeWinnerModal);
  if (state.countdownVibration && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    try { tg?.HapticFeedback?.notificationOccurred?.("success"); } catch (_) {}
  }
  playWinnerSound();
}

function pushWinnerNotice(event) {
  if (!event || !isMyWinnerEvent(event) || hasSeenWinnerEvent(event)) return;
  setBadge("success", buildWinnerNoticeText(event));
  state.userFlags.recentWinner = true;
  updateHeaderStatus();
  openWinnerModal(event);
}

function renderWinnerBannerFromState(gameId, st) {
  const host = getEl("liveWinnerBanner");
  if (!host) return;
  const myId = Number(state.currentUserId || 0);
  const rowMine = myId > 0 && normalizeIntList(st?.row_winner_user_ids).includes(myId);
  const colMine = myId > 0 && normalizeIntList(st?.col_winner_user_ids).includes(myId);
  if (!rowMine && !colMine) { host.innerHTML = ""; return; }
  const notes = [];
  if (colMine) notes.push(experience.prizeLabel("PRIZE_COL", st));
  if (rowMine) notes.push(experience.prizeLabel("PRIZE_ROW", st));
  host.innerHTML = `<div class="winner-banner"><strong>نتیجه برد شما ثبت شده است</strong><span>${safeText(notes.join(" | "))}</span><span>سهم اختصاصی و وضعیت پرداخت را در رسید کیف پول ببینید.</span></div>`;
}

function renderGameTimeline(game, st) {
  const root = getEl("gameTimeline");
  if (!root) return;
  const status = String(st?.status || game?.status || "").toUpperCase();
  const calledCount = Number(st?.called_count || (Array.isArray(st?.called_numbers) ? st.called_numbers.length : 0));
  const rowPaid = Number(st?.row_paid || 0) === 1;
  const colPaid = Number(st?.col_paid || 0) === 1;

  let stage = 1;
  if (status === "LOBBY") stage = 1;
  if (status === "RUNNING") stage = calledCount < 35 ? 2 : 3;
  if (rowPaid || colPaid) stage = Math.max(stage, 4);
  if (status === "ENDED") stage = 5;

  const gameRule = String(st?.game_rule || game?.game_rule || "LEGACY").toUpperCase();
  const labels = gameRule === "FULL_CARD"
    ? ["لابی", "شروع", "نیمه بازی", "تکمیل کارت", "پایان"]
    : ["لابی", "شروع", "نیمه بازی", "تورنا", "پایان"];
  root.innerHTML = labels
    .map((label, idx) => {
      const n = idx + 1;
      const cls = n < stage ? "timeline-step done" : n === stage ? "timeline-step active" : "timeline-step";
      return `<div class="${cls}">${label}</div>`;
    })
    .join("");
}

function renderLiveInsights(st) {
  const root = getEl("liveInsights");
  if (!root) return;
  const remain = Number(st?.remaining_players_estimate || 0);
  const calledCount = Number(st?.called_count || (Array.isArray(st?.called_numbers) ? st.called_numbers.length : 0));
  const progress = Number(st?.called_progress_pct || 0);
  root.innerHTML = `
    <div class="live-insight">
      <div class="k">بازیکنان باقی‌مانده</div>
      <div class="v">${safeText(remain || "-")}</div>
    </div>
    <div class="live-insight">
      <div class="k">اعداد اعلام‌شده</div>
      <div class="v">${safeText(calledCount)}</div>
    </div>
    <div class="live-insight">
      <div class="k">درصد پیشرفت بازی</div>
      <div class="v">${safeText(progress)}%</div>
    </div>
  `;
}

function normalizeSafeHttpUrl(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  if (!/^https?:\/\//i.test(text)) return null;
  return text;
}

function renderLiveLink(st) {
  const section = getEl("liveLinkSection");
  const anchor = getEl("liveLinkAnchor");
  const meta = getEl("liveLinkMeta");
  if (!section || !anchor) return;

  const url = normalizeSafeHttpUrl(st?.live_link_url);
  if (!url) {
    section.classList.add("hidden");
    anchor.removeAttribute("href");
    if (meta) meta.textContent = "";
    return;
  }

  section.classList.remove("hidden");
  anchor.setAttribute("href", url);
  if (meta) {
    const updated = String(st?.live_link_updated_at || "").trim();
    meta.textContent = updated ? `آخرین بروزرسانی: ${formatFaDateTime(updated)}` : "لینک لایو توسط مدیریت ثبت شده است.";
  }
}

function updateBuyActionState({ statusKey, myCardsCount }) {
  renderGameJourney();
  const actionForm = getEl("buyActionForm");
  const actionHint = getEl("liveActionHint");
  const buyHint = getEl("buyStatusHint");
  const buyBtn = getEl("buyCardsBtn");

  const canBuy = Boolean(state.selectedGameId) && String(statusKey || "").toUpperCase() === "LOBBY";
  if (actionForm) actionForm.classList.toggle("hidden", !canBuy);
  if (buyBtn) {
    buyBtn.disabled = !canBuy || purchaseInFlight;
    buyBtn.classList.toggle("disabled", !canBuy);
  }

  if (buyHint) {
    if (!canBuy) buyHint.textContent = "";
    else if (Number(myCardsCount || 0) <= 0) buyHint.textContent = "هنوز کارتی نخریدی. الان وارد بازی شو.";
    else buyHint.textContent = "";
  }

  if (actionHint) {
    if (!state.selectedGameId) {
      actionHint.textContent = "برای خرید کارت، ابتدا یکی از بازی‌ها را باز کنید.";
    } else if (!canBuy) {
      actionHint.textContent = "خرید کارت فقط قبل از شروع بازی فعال است.";
    } else {
      actionHint.textContent = "";
    }
  }
}

function renderLiveEvents(events, { notifyFresh = false, notifyAfterId = 0, gameRule = "LEGACY" } = {}) {
  const evRoot = getEl("liveEvents");
  if (!evRoot) return;
  const list = Array.isArray(events) ? events.slice(-LIVE_EVENTS_LIMIT) : [];
  evRoot.innerHTML = list.length
    ? list
        .map((e) => {
          const mine = isMyWinnerEvent(e);
          const chipClass = mine ? "event-chip winner-event" : "event-chip";
          const winnerText = mine
            ? '<div class="winner-note">تبریک! این برد برای شما ثبت شد.</div>'
            : "";
          return `
          <div class="${chipClass}">
            <strong>${safeText(eventKindLabel(e.kind, e.payload || {}, gameRule))}</strong>
            <div>${safeText(formatFaDateTime(e.created_at))}</div>
            ${winnerText}
          </div>`;
        })
        .join("")
    : '<div class="empty">هنوز رویدادی ثبت نشده است.</div>';
  if (notifyFresh) {
    list
      .filter((e) => Number(e?.id || 0) > Number(notifyAfterId || 0))
      .forEach((e) => {
        pushWinnerNotice(e);
        pushAdminWinnerNotice(e);
      });
  }
}

function liveTournaRows(snapshot) {
  if (liveStatus(snapshot) !== "RUNNING" || snapshot?.state?.game_rule === "FULL_CARD") return [];
  return Array.isArray(snapshot?.state?.live_tourna) ? snapshot.state.live_tourna : [];
}

function renderTournaResult(rows, fresh = false) {
  if (!rows.length) return "";
  const winners = rows.map(row =>
    `<span>کارت <bdi>${safeText(row.card)}</bdi> · <bdi>${safeText(row.alias)}</bdi></span>`
  ).join("");
  return `<div class="tourna-result${fresh ? " tourna-fresh" : ""}"${fresh ? ' role="status"' : ""}>
    <strong>🏆 تورنا ثبت شد</strong>${winners}<small>بازی ادامه دارد</small>
  </div>`;
}

function renderLive(snapshot, options = {}) {
  const stateBox = getEl("liveState");
  if (!stateBox) return;
  getEl("liveDetailPanel").hidden = false;

  const game = snapshot.game;
  const st = snapshot.state || {};
  if (liveGameMeta) {
    liveGameMeta.textContent = `${game.display_code || toFaDigits(game.id)} | ${statusLabel(game.status)} | ${gameRuleUiMeta(game, snapshot).label}`;
  }

  const called = Array.isArray(st.called_numbers) ? st.called_numbers : [];
  const tailNumbers = called.slice(-45);
  const lastNow = st.last_number ?? (called.length ? called[called.length - 1] : null);
  const prevLast = state.latestLiveNumberByGame[Number(game.id)];
  const lastFresh = prevLast !== undefined && lastNow != null && Number(lastNow) !== Number(prevLast);
  state.latestLiveNumberByGame[Number(game.id)] = lastNow;
  const lastNumberClass = lastFresh ? "last-number-pop fresh" : "last-number-pop";
  const calledGrid = tailNumbers.length
    ? tailNumbers
        .map((n) => {
          const isFresh = Number(lastNow) === Number(n) && lastFresh;
          return `<span class="${isFresh ? "live-called-chip fresh" : "live-called-chip"}">${safeText(n)}</span>`;
        })
        .join("")
    : '<div class="empty">هنوز عددی اعلام نشده است.</div>';

  const tourna = liveTournaRows(snapshot);
  const freshTourna = Boolean(options.notifyFresh && prevLast !== undefined && tourna.length &&
    !stateBox.querySelector(".tourna-result"));
  stateBox.innerHTML = `
    <div id="liveWinnerBanner"></div>
    <div class="live-main live-main-pro">
      <div class="live-top">
        <div>
          <div>وضعیت: <strong>${safeText(statusLabel(st.status || game.status))}</strong></div>
          <div>مجموع جایزه: <strong>${toman(st.prize_pool ?? game.prize_pool)}</strong></div>
          <div class="meta">اعداد اعلام‌شده: ${safeText(st.called_count || called.length)}</div>
        </div>
        <div class="live-last-wrap">
          <div class="live-last-label">آخرین عدد</div>
          <div class="${lastNumberClass}">${safeText(lastNow ?? "-")}</div>
        </div>
      </div>
      ${renderTournaResult(tourna, freshTourna)}
      <div class="live-called-grid">${calledGrid}</div>
    </div>
  `;

  if (!focusGameId && lastFresh && lastNow !== null && lastNow !== undefined) {
    playNumberFeedback();
  }

  renderWinnerBannerFromState(game.id, st);
  renderGameTimeline(game, st);
  renderLiveInsights(st);
  renderLiveLink(st);
  updateBuyActionState({
    statusKey: String(st.status || game.status || "").toUpperCase(),
    myCardsCount: Number(st.my_cards_count || 0),
  });
  renderLiveEvents(snapshot.recent_events || [], {
    notifyFresh: Boolean(options.notifyFresh),
    notifyAfterId: Number(options.notifyAfterId || 0),
    gameRule: st.game_rule || game.game_rule || "LEGACY",
  });
  renderFocusSnapshot(snapshot);
  renderLiveGameBar(state.gamesCache);
}

function liveStatus(snapshot) {
  return String(snapshot?.state?.status || snapshot?.game?.status || "").toUpperCase();
}

function isTerminalLiveStatus(status) {
  return ["ENDED", "CANCELLED", "CANCELED"].includes(status);
}

function activeDashboardGames(items) {
  return (Array.isArray(items) ? items : []).flatMap(game => {
    const cachedStatus = liveStatus(state.gameSnapshots.get(Number(game.id)));
    if (isTerminalLiveStatus(cachedStatus) || !["LOBBY", "RUNNING"].includes(String(game.status).toUpperCase())) return [];
    return [cachedStatus === "RUNNING" && game.status === "LOBBY" ? { ...game, status: "RUNNING" } : game];
  });
}

function pickAutoLiveGameId(gameItems) {
  const items = activeDashboardGames(gameItems);
  const current = Number(state.selectedGameId || 0);
  if (items.some(game => Number(game.id) === current)) return current;
  return Number((items.find(game => game.status === "RUNNING") || items[0])?.id || 0);
}

function liveSelectionIsCurrent(gid, revision, account) {
  return Number(state.selectedGameId || 0) === gid &&
    revision === liveSelectionRevision && account === state.currentUserId;
}

function selectLiveGame(gid) {
  if (Number(state.selectedGameId || 0) === gid) return;
  stopEventPolling();
  if (state.miniSocketLiveGameId) sendMiniSocket({ type: "unsubscribe_live" });
  state.miniSocketLiveGameId = 0;
  state.selectedGameId = gid;
  liveSelectionRevision++;
}

function clearLiveDashboard() {
  const details = getEl("liveDetailPanel");
  if (details) {
    details.hidden = true;
    details.open = false;
  }
  if (liveGameMeta) liveGameMeta.textContent = "-";
  for (const id of ["gameTimeline", "liveInsights", "liveEvents"]) getEl(id)?.replaceChildren();
  const box = getEl("liveState");
  if (box) box.innerHTML = '<div class="empty">در انتظار بازی فعال</div>';
  renderLiveLink(null);
  updateBuyActionState({ statusKey: "", myCardsCount: 0 });
}

function cacheLiveSnapshot(snapshot, gid, { preview = false } = {}) {
  const status = liveStatus(snapshot);
  if (Number(snapshot?.game?.id) !== gid ||
      !(["LOBBY", "RUNNING"].includes(status) || isTerminalLiveStatus(status))) return false;
  const previous = state.gameSnapshots.get(gid);
  const previousStatus = liveStatus(previous);
  const eventId = Number(snapshot.last_event_id || 0);
  const previousId = Number(previous?.last_event_id || 0);
  if (eventId < Math.max(previousId, getLiveEventCursor(gid))) return false;
  // An admin undo can reopen a finished game, but only with a newer server event.
  if (isTerminalLiveStatus(previousStatus) && !isTerminalLiveStatus(status) && eventId <= previousId) return false;
  if (previousStatus === "RUNNING" && status === "LOBBY") return false;
  if (preview && previous && eventId === previousId && status === previousStatus) return false;
  state.gameSnapshots.set(gid, snapshot);
  return true;
}

function clearCompletedGame(gid, snapshot) {
  if (purchasedGameId === gid) {
    purchasedGameId = 0;
    getEl("purchaseCompleteText").textContent = "";
  }
  if (walletReturnGameId === gid) {
    walletReturnGameId = 0;
    getEl("walletGameReturn").hidden = true;
    getEl("walletGameReturnLabel").textContent = "";
  }
  delete state.latestLiveNumberByGame[gid];
  state.myCardsByGame.delete(gid);
  state.gamesCache = activeDashboardGames(state.gamesCache);
  automationItems = automationItems.filter(item => Number(item.game_id) !== gid);
  renderAutomationTimeline();
  renderReturnGames(returnGames.filter(game => Number(game.game_id) !== gid));
  renderFocusSnapshot(snapshot);
  if (Number(state.selectedGameId) === gid) {
    selectLiveGame(0);
    clearLiveDashboard();
  }
  renderLiveGameBar();
  drawGames(state.gamesCache);
  refreshRecentResults();
}

function renderLiveSnapshot(snapshot, gid, options = {}) {
  if ((!options.select && Number(state.selectedGameId || 0) !== gid) || !cacheLiveSnapshot(snapshot, gid)) return false;
  if (options.hydrateAdmin) hydrateAdminCallPanelFromSnapshot(gid, snapshot);
  const previousCursor = Number(options.notifyAfterId ?? getLiveEventCursor(gid));
  const canNotify = Boolean(options.notifyFresh) && liveEventCursorKnown(gid);
  if (isTerminalLiveStatus(liveStatus(snapshot))) {
    // Process the final events before discarding the live panel. Winner dedup stays intact.
    if (canNotify) {
      for (const event of snapshot.recent_events || []) {
        if (Number(event.id) <= Math.max(previousCursor, getLiveEventCursor(gid))) continue;
        pushWinnerNotice(event);
        pushAdminWinnerNotice(event);
      }
    }
    markLiveEventCursor(gid, snapshot.last_event_id);
    clearCompletedGame(gid, snapshot);
    if (options.refreshAfterEnd && !state.selectedGameId) refreshGames().catch(() => {});
    return false;
  }
  if (options.select) selectLiveGame(gid);
  renderLive(snapshot, { notifyFresh: canNotify, notifyAfterId: Math.max(previousCursor, getLiveEventCursor(gid)) });
  markLiveEventCursor(gid, snapshot.last_event_id);
  if (options.startPolling !== false) startEventPolling();
  return true;
}

async function syncAutoLiveGame(gameItems, isCurrent) {
  const current = Number(state.selectedGameId || 0);
  if (current) {
    const revision = liveSelectionRevision;
    const account = state.currentUserId;
    const snapshot = await apiFetch(`/mini-api/games/${current}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`);
    if (!isCurrent() || !liveSelectionIsCurrent(current, revision, account)) return;
    renderLiveSnapshot(snapshot, current, { notifyFresh: true });
    if (state.selectedGameId) return;
  }

  const gid = pickAutoLiveGameId(gameItems);
  if (!gid) {
    clearLiveDashboard();
    return;
  }
  const revision = liveSelectionRevision;
  const snapshot = await apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`);
  if (!isCurrent() || revision !== liveSelectionRevision || state.selectedGameId) return;
  renderLiveSnapshot(snapshot, gid, { select: true });
}

async function openForumGameLink(raw) {
  const value = String(raw || "");
  const gid = /^[1-9][0-9]{0,15}$/.test(value) ? Number(value) : 0;
  if (!state.authReady || !Number.isSafeInteger(gid) || gid <= 0) return false;
  const account = state.currentUserId;
  const snapshot = await apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`);
  if (account !== state.currentUserId || !state.authReady) return false;
  if (Number(snapshot?.game?.id) !== gid) throw new Error("Game identity mismatch");
  switchToView("games");
  if (isTerminalLiveStatus(liveStatus(snapshot))) {
    await openHistoryModalForGame(gid, {source:"forum"});
    return true;
  }
  if (!renderLiveSnapshot(snapshot,gid,{select:true,hydrateAdmin:true,startPolling:true})) {
    throw new Error("Game details unavailable");
  }
  return true;
}

async function openLiveGame(gameId, options = {}) {
  const gid = Number(gameId);
  const openSerial = ++liveOpenSerial;
  const account = state.currentUserId;
  const revision = liveSelectionRevision;
  const previousCursor = Number(options.notifyAfterId ?? getLiveEventCursor(gid));
  const snapshot = await apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`);
  if (openSerial !== liveOpenSerial || account !== state.currentUserId ||
      (revision !== liveSelectionRevision && Number(state.selectedGameId) !== gid)) return;
  if (renderLiveSnapshot(snapshot, gid, {
    select: true,
    hydrateAdmin: true,
    notifyFresh: Boolean(options.notifyFresh) || isTerminalLiveStatus(liveStatus(snapshot)),
    notifyAfterId: previousCursor,
    refreshAfterEnd: true,
  }) && options.announce !== false) setHint("liveActionHint", `بازی ${gameDisplayRef(gameId)} انتخاب شد.`, "success");
}

function appendEvents(events) {
  if (!events?.length) return;
  const evRoot = getEl("liveEvents");
  if (!evRoot) return;

  const html = events
    .map((e) => {
      const mine = isMyWinnerEvent(e);
      const chipClass = mine ? "event-chip winner-event" : "event-chip";
      const winnerText = mine ? '<div class="winner-note">تبریک! این برد برای شما ثبت شد.</div>' : "";
      return `
      <div class="${chipClass}">
        <strong>${safeText(eventKindLabel(e.kind, e.payload || {}, state.gameSnapshots.get(Number(e.game_id || state.selectedGameId || 0))?.state?.game_rule || state.gameSnapshots.get(Number(e.game_id || state.selectedGameId || 0))?.game?.game_rule || "LEGACY"))}</strong>
        <div>${safeText(formatFaDateTime(e.created_at))}</div>
        ${winnerText}
      </div>`;
    })
    .join("");

  evRoot.insertAdjacentHTML("beforeend", html);
  while (evRoot.children.length > LIVE_EVENTS_LIMIT) {
    evRoot.removeChild(evRoot.firstElementChild);
  }
  evRoot.scrollTop = evRoot.scrollHeight;

  events.forEach((e) => { pushWinnerNotice(e); pushAdminWinnerNotice(e); });
}


function miniSocketUrl() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/mini-api/ws`;
}

function isMiniSocketOpen() {
  return Boolean(state.miniSocket && state.miniSocket.readyState === WebSocket.OPEN && state.miniSocketConnected);
}

function sendMiniSocket(payload) {
  if (!isMiniSocketOpen()) return false;
  try {
    state.miniSocket.send(JSON.stringify(payload));
    return true;
  } catch (_) {
    return false;
  }
}

function subscribeLiveSocket(gameId) {
  const gid = Number(gameId || state.selectedGameId || 0);
  if (!gid || state.miniSocketLiveGameId === gid) return;
  if (sendMiniSocket({ type: "subscribe_live", game_id: gid })) {
    state.miniSocketLiveGameId = gid;
    stopEventPolling();
  }
}

function subscribeAdminSocket() {
  if (!state.admin.enabled) return;
  sendMiniSocket({ type: "subscribe_admin", enabled: true });
}

function subscribeCryptoSocket(invoiceId) {
  const id = Number(invoiceId || state.cryptoCurrentInvoice?.id || 0);
  state.miniSocketCryptoInvoiceId = id;
  if (!id) return;
  sendMiniSocket({ type: "subscribe_crypto", invoice_id: id });
}

function unsubscribeCryptoSocket() {
  state.miniSocketCryptoInvoiceId = 0;
  sendMiniSocket({ type: "unsubscribe_crypto" });
}

function scheduleMiniSocketReconnect() {
  if (state.miniSocketManualClose || !state.authReady || !state.token) return;
  if (state.miniSocketReconnectTimer) clearTimeout(state.miniSocketReconnectTimer);
  state.miniSocketReconnectTimer = setTimeout(() => {
    state.miniSocketReconnectTimer = null;
    startMiniSocket();
  }, MINI_SOCKET_RECONNECT_MS);
}

function stopMiniSocket() {
  state.miniSocketManualClose = true;
  if (state.miniSocketReconnectTimer) clearTimeout(state.miniSocketReconnectTimer);
  state.miniSocketReconnectTimer = null;
  state.miniSocketConnected = false;
  state.miniSocketLiveGameId = 0;
  const ws = state.miniSocket;
  state.miniSocket = null;
  if (ws) {
    try { ws.close(1000, "closed"); } catch (_) {}
  }
}

function restartMiniSocket() {
  stopMiniSocket();
  state.miniSocketManualClose = false;
  if (!state.authReady || !state.token) return;
  state.miniSocketReconnectTimer = setTimeout(() => {
    state.miniSocketReconnectTimer = null;
    startMiniSocket();
  }, 120);
}

function handleMiniSocketFinance(payload) {
  if (!state.admin.enabled) return;
  const statePayload = payload?.state || {};
  const key = JSON.stringify({
    dep: statePayload.latest_pending_deposit_id || 0,
    depCount: statePayload.pending_deposit_count || 0,
    wdr: statePayload.latest_pending_withdraw_id || 0,
    wdrCount: statePayload.pending_withdraw_count || 0,
    approvedWdr: statePayload.approved_withdraw_count || 0,
  });
  if (key === state.miniSocketFinanceKey) return;
  state.miniSocketFinanceKey = key;
  checkAdminFinanceNotifications({ silent: false }).catch(() => {});
  if (isAdminViewActive()) {
    Promise.allSettled([
      refreshAdminOpsDashboard(),
      refreshAdminRiskAlerts(),
      refreshAdminDeposits(),
      refreshAdminWithdraws(),
    ]).catch(() => {});
  }
}

function handleMiniSocketMessage(event) {
  let payload = null;
  try {
    payload = JSON.parse(String(event?.data || "{}"));
  } catch (_) {
    return;
  }
  const type = String(payload?.type || "");
  if (type === "connected") {
    state.miniSocketConnected = true;
    subscribeAdminSocket();
    if (state.selectedGameId) subscribeLiveSocket(state.selectedGameId);
    if (state.miniSocketCryptoInvoiceId || isCryptoInvoicePending(state.cryptoCurrentInvoice)) {
      subscribeCryptoSocket(state.miniSocketCryptoInvoiceId || state.cryptoCurrentInvoice?.id);
    }
    return;
  }
  if (type === "live_snapshot") {
    const gid = Number(payload.game_id || payload.snapshot?.game?.id || 0);
    if (!gid || Number(state.selectedGameId || 0) !== gid) return;
    const snapshot = payload.snapshot;
    if (!snapshot) return;
    const previousCursor = getLiveEventCursor(gid);
    renderLiveSnapshot(snapshot, gid, {
      notifyFresh: true,
      notifyAfterId: previousCursor,
      startPolling: false,
      refreshAfterEnd: true,
    });
    if (state.admin.enabled && Number(state.admin?.selectedGameId || 0) === gid) {
      refreshAdminAutoDraw(gid).catch(() => {});
    }
    return;
  }
  if (type === "finance_status") {
    handleMiniSocketFinance(payload);
    return;
  }
  if (type === "crypto_invoice") {
    const invoice = payload?.invoice;
    const id = Number(payload?.invoice_id || invoice?.id || 0);
    if (!invoice || !id || Number(state.cryptoCurrentInvoice?.id || 0) !== id) return;
    const previousStatus = String(state.cryptoCurrentInvoice?.status || "");
    renderCryptoInvoice(invoice, { open: state.cryptoInvoiceViewOpen });
    const nextStatus = String(invoice.status || "");
    if (nextStatus !== previousStatus && nextStatus === "CREDITED") {
      triggerLightHaptic("success");
      refreshWallet().catch(() => {});
    }
  }
}

function startMiniSocket() {
  if (!("WebSocket" in window)) return;
  if (!state.authReady || !state.token) return;
  if (state.miniSocket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(state.miniSocket.readyState)) return;

  state.miniSocketManualClose = false;
  const ws = new WebSocket(miniSocketUrl());
  state.miniSocket = ws;

  ws.addEventListener("open", () => {
    try {
      ws.send(JSON.stringify({ type: "auth", token: state.token }));
    } catch (_) {}
  });
  ws.addEventListener("message", (event) => {
    if (state.miniSocket === ws) handleMiniSocketMessage(event);
  });
  ws.addEventListener("close", () => {
    if (state.miniSocket !== ws) return;
    state.miniSocket = null;
    state.miniSocketConnected = false;
    state.miniSocketLiveGameId = 0;
    if (!state.miniSocketManualClose && state.selectedGameId) startEventPolling();
    scheduleMiniSocketReconnect();
  });
  ws.addEventListener("error", () => {
    try { ws.close(); } catch (_) {}
  });
}

function startEventPolling() {
  if (!state.selectedGameId) return;
  if (isMiniSocketOpen()) {
    subscribeLiveSocket(state.selectedGameId);
    return;
  }
  if (state.pollTimer) return;
  const gid = Number(state.selectedGameId);
  const revision = liveSelectionRevision;
  const account = state.currentUserId;
  let pending = false;
  state.pollTimer = setInterval(async () => {
    if (pending || !liveSelectionIsCurrent(gid, revision, account)) return;
    pending = true;
    try {
      const previousCursor = getLiveEventCursor(gid);
      const events = await apiFetch(
        `/mini-api/games/${gid}/events?after_id=${previousCursor}&limit=${LIVE_EVENTS_LIMIT}`
      );
      if (events?.length && liveSelectionIsCurrent(gid, revision, account)) {
        const snap = await apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`);
        if (!liveSelectionIsCurrent(gid, revision, account)) return;
        renderLiveSnapshot(snap, gid, {
          notifyFresh: true,
          notifyAfterId: previousCursor,
          startPolling: false,
          refreshAfterEnd: true,
        });
        if (state.admin.enabled && Number(state.admin?.selectedGameId || 0) === gid) {
          refreshAdminAutoDraw(gid).catch(() => {});
        }
      }
    } catch (_) {}
    finally { pending = false; }
  }, 1200);
}

function stopEventPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
}

async function refreshAutoTick() {
  const tasks = [refreshGames(), refreshWallet()];
  if (isCardsViewActive()) {
    tasks.push(refreshCards({ silent: true }));
  }
  if (state.admin.enabled && isAdminViewActive()) {
    tasks.push(refreshAdminPanel({ silent: true }));
  }
  if (state.admin.enabled && !isMiniSocketOpen()) {
    tasks.push(checkAdminFinanceNotifications({ silent: false }));
  }
  await Promise.allSettled(tasks);
}

function startGlobalRefresh() {
  stopGlobalRefresh();
  state.globalRefreshTimer = setInterval(() => {
    if (!state.authReady) return;
    refreshAutoTick().catch(() => {});
  }, GLOBAL_REFRESH_INTERVAL_MS);
  if (!state.automationPollTimer) state.automationPollTimer = setInterval(refreshAutomationTimeline, 2000);
}

let automationRequestPending = false;
async function refreshAutomationTimeline() {
  if (automationRequestPending || !state.authReady || document.visibilityState === "hidden" ||
      !getEl("view-games")?.classList.contains("active")) return;
  automationRequestPending = true;
  try {
    const data = await apiFetch("/mini-api/automation/timeline");
    const serverMs = Date.parse(String(data.server_time_utc || ""));
    if (Array.isArray(data.automation) && Number.isFinite(serverMs)) {
      gameStartCountdownServerOffsetMs = serverMs - Date.now();
      automationReceivedAt = serverMs;
      automationItems = data.automation.filter(item => !isTerminalLiveStatus(liveStatus(state.gameSnapshots.get(Number(item.game_id)))));
      // A fresh phase can revoke an older game-list countdown immediately.
      state.gamesCache.forEach((game) => {
        const phase = automationItems.find((item) => Number(item.game_id) === Number(game.id));
        if (game.execution_source !== "SYSTEM" || game.status !== "LOBBY") return;
        game.countdown_enabled = phase?.phase === "START";
        if (game.countdown_enabled) {
          game.scheduled_start_at = phase.deadline_utc;
          game.countdown_seconds = phase.duration_seconds;
        }
      });
      renderAutomationTimeline();
      tickAutopilotGameStartClocks();
    }
  } catch (_) { tickAutomationTimeline(); }
  finally { automationRequestPending = false; }
}

function stopGlobalRefresh() {
  if (state.globalRefreshTimer) clearInterval(state.globalRefreshTimer);
  state.globalRefreshTimer = null;
  if (state.automationPollTimer) clearInterval(state.automationPollTimer);
  state.automationPollTimer = null;
}

async function refreshGames({ manual = false } = {}) {
  const sequence = ++gamesRequestSerial;
  const account = state.currentUserId;
  const [gamesSettled, cardsSettled, insightsSettled] = await Promise.allSettled([
    apiFetch("/mini-api/games?status=LOBBY,RUNNING&limit=30"),
    apiFetch("/mini-api/me/active-games"),
    apiFetch("/mini-api/dashboard/insights"),
  ]);

  const isCurrent = () => sequence === gamesRequestSerial && account === state.currentUserId;
  if (!isCurrent()) return;
  loadEventCues();
  const gamesRes = gamesSettled.status === "fulfilled" ? gamesSettled.value : null;
  const cardsRes = cardsSettled.status === "fulfilled" ? cardsSettled.value : null;
  const insights = insightsSettled.status === "fulfilled" ? insightsSettled.value : null;

  const gameItems = Array.isArray(gamesRes?.items) ? gamesRes.items : (Array.isArray(state.gamesCache) ? state.gamesCache : []);
  const cards = Array.isArray(cardsRes?.items) ? cardsRes.items : null;
  if (Array.isArray(gamesRes?.items)) {
    // Correct client clock drift using the same server clock used by Autopilot.
    const serverMs = Date.parse(String(gamesRes.server_time_utc || ""));
    if (Number.isFinite(serverMs)) gameStartCountdownServerOffsetMs = serverMs - Date.now();
    state.gamesCache = gamesRes.items;
    if (Array.isArray(gamesRes.automation) && Number.isFinite(serverMs)) {
      automationItems = gamesRes.automation.filter(item => !isTerminalLiveStatus(liveStatus(state.gameSnapshots.get(Number(item.game_id)))));
      automationReceivedAt = serverMs;
      renderAutomationTimeline();
    }
  }

  if (insights) {
    state.hotGameId = null;
    state.userFlags.inGame = Boolean(insights?.in_game);
    state.userFlags.recentWinner = Boolean(insights?.recent_winner);
    state.recentGamesStats = Array.isArray(insights?.recent_games) ? insights.recent_games : [];
    state.dashboardTrust = insights?.trust || null;
  }
  updateHeaderStatus();

  const selected = Number(state.selectedGameId || 0);
  const journeyIds = [purchasedGameId, walletReturnGameId].filter(id => id && id !== selected);
  const previewIds = new Set([...journeyIds, ...gameItems.map(game => Number(game.id)).filter(id => id !== selected).slice(0, 10)]);
  const snapshotResults = await Promise.allSettled(
    [...previewIds].map(id => apiFetch(`/mini-api/games/${id}/snapshot?events_limit=1`))
  );
  if (sequence !== gamesRequestSerial || account !== state.currentUserId) return;
  snapshotResults.forEach((res) => {
    if (res.status === "fulfilled") {
      const gid = Number(res.value?.game?.id || 0);
      if (gid && gid !== Number(state.selectedGameId) && cacheLiveSnapshot(res.value, gid, { preview: true }) &&
          isTerminalLiveStatus(liveStatus(res.value)) && (gid === walletReturnGameId || gid === purchasedGameId)) {
        clearCompletedGame(gid, res.value);
      }
    }
  });

  if (cards) {
    const activeCards = cards.filter(game => !isTerminalLiveStatus(liveStatus(state.gameSnapshots.get(Number(game.game_id)))));
    renderReturnGames(activeCards);
    state.myCardsByGame = new Map(activeCards.map(g => [Number(g.game_id), Number(g.card_count)]));
  }

  try {
    await syncAutoLiveGame(gameItems, isCurrent);
  } catch (error) {
    if (manual && isCurrent()) throw error;
  }
  if (!isCurrent()) return;
  state.gamesCache = activeDashboardGames(gameItems);
  renderLiveGameBar();
  drawGames(state.gamesCache);
  drawRecentStats(state.recentGamesStats);
  drawTrustStrip(state.dashboardTrust);
  if (manual && gamesSettled.status === "rejected") throw gamesSettled.reason;
}

function localizeCardsShell() {
  const textMap = {
    cardsTitle: "کارت‌های من",
    refreshCardsBtn: "به‌روزرسانی",
    cardsHint:
      "کارت‌های بازی‌های فعال به صورت زنده هایلایت می‌شوند و ۱۰ خرید آخر در تاریخچه نمایش داده می‌شود.",
    cardsPullHint: "برای نوسازی، صفحه را کمی به پایین بکشید.",
    cardsLiveStatus: "در انتظار بازی فعال",
    cardsActiveTitle: "کارت‌های فعال",
    cardsHistoryTitle: "تاریخچه خرید کارت (۱۰ مورد آخر)",
    cardsHistoryMeta: "اسکرول‌پذیر",
  };

  Object.entries(textMap).forEach(([id, value]) => {
    const el = getEl(id);
    if (el) el.textContent = value;
  });
}

function renderCardsPullHint(textValue = "", stateName = "idle") {
  const hint = getEl("cardsPullHint");
  if (!hint) return;
  hint.dataset.state = String(stateName || "idle");
  if (textValue) {
    hint.textContent = textValue;
    return;
  }
  hint.textContent = "برای نوسازی، صفحه را کمی به پایین بکشید.";
}

function buildCalledStream(numbers, freshNumbers = [], limit = 42) {
  const list = Array.isArray(numbers) ? numbers : [];
  if (!list.length) return '<div class="empty">هنوز عددی اعلام نشده است.</div>';
  const freshSet = new Set((freshNumbers || []).map((x) => Number(x)));
  return list
    .slice(-Math.max(1, Number(limit) || 42))
    .map((n) => {
      const klass = freshSet.has(Number(n)) ? "called-chip new" : "called-chip";
      return `<span class="${klass}">${safeText(n)}</span>`;
    })
    .join("");
}

const seenCardLayouts = new Map();

function cardCells(card, gameId, layout, reference) {
  const values = card?.numbers;
  const key = `${state.currentUserId}:${gameId}:${card?.card_id}`;
  const previous = seenCardLayouts.get(key);
  const v2 = Number(layout ?? card?.card_layout_version) === 2 || values?.length === 27 || Boolean(previous);
  if (!v2) return Array.isArray(values) ? values : null;
  const positive = Array.isArray(values) ? values.filter(value => value > 0) : [];
  const valid = Array.isArray(values) && values.length === 27 && positive.length === 15 &&
    new Set(positive).size === 15 &&
    values.every(n => Number.isInteger(n) && n >= 0 && n <= 90) &&
    [0, 9, 18].every(start => values.slice(start, start + 9).filter(Boolean).length === 5) &&
    Array.from({ length: 9 }, (_, col) => col).every(col => {
      const column = [values[col], values[col + 9], values[col + 18]].filter(Boolean);
      return column.length > 0 && column.every((value, i) =>
        value >= Math.max(1, col * 10) && value <= (col === 8 ? 90 : col * 10 + 9) &&
        (i === 0 || column[i - 1] < value));
    });
  const order = valid ? values.join(",") : null;
  const disagrees = reference && (!Array.isArray(reference.numbers) || reference.numbers.join(",") !== order);
  if (!valid || (previous && previous !== order) || disagrees) {
    console.error("[mini] card layout mismatch", { gameId, cardId: card?.card_id });
    return null;
  }
  seenCardLayouts.set(key, order);
  return values;
}

function buildCardGrid(numbers, calledSet, freshSet, winnerSet = new Set()) {
  if (!numbers?.length) return '<span class="card-layout-error">چیدمان این کارت قابل تأیید نیست.</span>';
  const list = numbers;
  return list
    .map((n, idx) => {
      const num = Number(n);
      const position = list.length === 27
        ? ` data-slot="${idx}" style="grid-row:${Math.floor(idx / 9) + 1};grid-column:${idx % 9 + 1}"` : "";
      if (list.length === 27 && num === 0) {
        return `<span class="num-chip empty-cell"${position} aria-hidden="true"></span>`;
      }
      let cls = freshSet.has(num) ? "num-chip called fresh" : calledSet.has(num) ? "num-chip called" : "num-chip";
      if (winnerSet.has(idx)) cls += " win";
      return `<span class="${cls}"${position}>${safeText(num)}</span>`;
    })
    .join("");
}

function calcWinnerCellIndices(numbers, calledSet, { row = false, col = false } = {}) {
  const out = new Set();
  const nums = Array.isArray(numbers) ? numbers : [];

  if (nums.length === 27) {
    for (let r = 0; r < 3; r += 1) {
      const start = r * 9;
      const indices = Array.from({ length: 9 }, (_, i) => start + i)
        .filter((i) => Number(nums[i]) > 0);
      const matches = indices.filter((i) => calledSet.has(Number(nums[i])));
      if ((row && matches.length === 5) || (col && matches.length >= 3)) {
        for (const idx of matches) out.add(idx);
      }
    }
    return out;
  }

  if (nums.length !== 20) return out;
  if (row) {
    for (let r = 0; r < 4; r += 1) {
      const start = r * 5;
      const rowNums = nums.slice(start, start + 5);
      if (rowNums.every((n) => calledSet.has(Number(n)))) {
        for (let i = start; i < start + 5; i += 1) out.add(i);
      }
    }
  }
  if (col) {
    for (let c = 0; c < 5; c += 1) {
      const colNums = [nums[c], nums[c + 5], nums[c + 10], nums[c + 15]];
      if (colNums.every((n) => calledSet.has(Number(n)))) {
        out.add(c);
        out.add(c + 5);
        out.add(c + 10);
        out.add(c + 15);
      }
    }
  }
  return out;
}

function bindCardsEmptyCta() {
  const btn = getEl("goGamesFromCardsBtn");
  if (!btn) return;
  btn.addEventListener("click", () => {
    switchToView("games");
  });
}

function renderCardsOverview(games = null) {
  const values = games === null ? ["—", "—"] :
    [games.reduce((sum, game) => sum + game.cards.length, 0), games.length];
  for (const [index, id] of ["cardsOverviewCount", "cardsOverviewGames"].entries()) {
    const element = getEl(id);
    if (element) element.textContent = typeof values[index] === "number" ? toFaDigits(values[index]) : values[index];
  }
}

function renderCardsSkeleton() {
  renderCardsOverview();
  const activeRoot = getEl("cardsActiveList");
  const historyRoot = getEl("cardsHistoryList");
  const activeMeta = getEl("cardsActiveMeta");
  if (activeMeta) activeMeta.textContent = "در حال بارگذاری...";
  if (activeRoot) {
    activeRoot.innerHTML = `
      <div class="cards-skeleton">
        <div class="skeleton-line lg"></div>
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
      </div>
      <div class="cards-skeleton">
        <div class="skeleton-line lg"></div>
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
      </div>
    `;
  }
  if (historyRoot) {
    historyRoot.innerHTML = `
      <div class="cards-skeleton"><div class="skeleton-line"></div><div class="skeleton-line"></div></div>
      <div class="cards-skeleton"><div class="skeleton-line"></div><div class="skeleton-line"></div></div>
      <div class="cards-skeleton"><div class="skeleton-line"></div><div class="skeleton-line"></div></div>
    `;
  }
  const badgeStatus = getEl("cardsLiveStatus");
  const badgeLast = getEl("cardsLiveLast");
  const calledStream = getEl("cardsCalledStream");
  if (badgeStatus) badgeStatus.textContent = "در حال همگام‌سازی زنده";
  if (badgeLast) badgeLast.textContent = "...";
  if (calledStream) calledStream.innerHTML = '<div class="empty">در حال دریافت اعداد خوانده‌شده...</div>';
}

function renderCardsEmpty() {
  renderCardsOverview([]);
  const activeRoot = getEl("cardsActiveList");
  const historyRoot = getEl("cardsHistoryList");
  const activeMeta = getEl("cardsActiveMeta");
  if (activeMeta) activeMeta.textContent = "۰ کارت فعال";
  if (activeRoot) {
    activeRoot.innerHTML = `
      <div class="empty-rich">
        <div>هنوز کارتی خریداری نکرده‌ای.</div>
        <button id="goGamesFromCardsBtn" class="small-btn primary" type="button">رفتن به بازی‌ها</button>
      </div>
    `;
  }
  if (historyRoot) {
    historyRoot.innerHTML = '<div class="empty">تاریخچه‌ای برای نمایش وجود ندارد.</div>';
  }
  const badgeStatus = getEl("cardsLiveStatus");
  const badgeLast = getEl("cardsLiveLast");
  const calledStream = getEl("cardsCalledStream");
  if (badgeStatus) badgeStatus.textContent = "در انتظار خرید کارت";
  if (badgeLast) badgeLast.textContent = "-";
  if (calledStream) calledStream.innerHTML = '<div class="empty">پس از خرید کارت در بازی فعال، اعداد اینجا نمایش داده می‌شوند.</div>';
  bindCardsEmptyCta();
}

function renderCardsBadge(activeGames) {
  const badgeStatus = getEl("cardsLiveStatus");
  const badgeLast = getEl("cardsLiveLast");
  const calledStream = getEl("cardsCalledStream");
  if (!badgeStatus || !badgeLast || !calledStream) return;

  if (!activeGames.length) {
    badgeStatus.textContent = "بازی فعالی برای پایش نیست";
    badgeLast.textContent = "-";
    calledStream.innerHTML = '<div class="empty">عددی برای نمایش وجود ندارد.</div>';
    return;
  }

  const sorted = [...activeGames].sort((a, b) => {
    const ea = Number(a.eventMarker || 0);
    const eb = Number(b.eventMarker || 0);
    if (eb !== ea) return eb - ea;
    return Number(b.gameId || 0) - Number(a.gameId || 0);
  });
  const g = sorted[0];
  const lastNum = g.lastNumber ?? (g.calledNumbers.length ? g.calledNumbers[g.calledNumbers.length - 1] : "-");
  const freshLast = g.freshNumbers.length ? g.freshNumbers[g.freshNumbers.length - 1] : null;

  if (freshLast !== null && freshLast !== undefined) {
    badgeStatus.textContent = `عدد جدید رسید | بازی ${g.displayCode || gameDisplayRef(g.gameId)}`;
    badgeLast.textContent = String(freshLast);
  } else {
    badgeStatus.textContent = `آخرین عدد بازی ${g.displayCode || gameDisplayRef(g.gameId)}`;
    badgeLast.textContent = String(lastNum ?? "-");
  }

  calledStream.innerHTML = buildCalledStream(g.calledNumbers, g.freshNumbers, 55);
}

function cardProgressInfo(nums, calledSet, rule) {
  const values = Array.isArray(nums) ? nums : [];
  const matched = values.filter((n) => Number(n) > 0 && calledSet.has(Number(n))).length;
  const total = values.filter((n) => Number(n) > 0).length;
  const gameRule = String(rule || "LEGACY").toUpperCase();
  if (values.length === 27 && gameRule === "LINE") {
    const matchedByRow = [0, 1, 2].map((r) =>
      values.slice(r * 9, (r + 1) * 9).filter((n) => Number(n) > 0 && calledSet.has(Number(n))).length
    );
    const bestRow = Math.max(0, ...matchedByRow);
    return {
      label: `بیشترین تطابق یک ردیف: ${toFaDigits(bestRow)} از ۵ عدد`,
      ruleHint: "تورنا: ۳ عدد یک ردیف · خطی: ۵ عدد یک ردیف",
      percent: Math.round((bestRow / 5) * 100),
    };
  }
  if (values.length === 27 && gameRule === "FULL_CARD") {
    return {
      label: `اعداد تکمیل‌شده: ${toFaDigits(matched)} از ۱۵`,
      ruleHint: "پرکردنی: تمام ۱۵ عدد · بدون تورنا",
      percent: Math.round((matched / 15) * 100),
    };
  }
  return {
    label: `اعداد تکمیل‌شده: ${toFaDigits(matched)} از ${toFaDigits(total)}`,
    ruleHint: "قوانین قدیمی: ستونی و ردیفی",
    percent: total ? Math.round((matched / total) * 100) : 0,
  };
}

function renderCardsActive(activeGames) {
  renderCardsOverview(activeGames);
  const root = getEl("cardsActiveList");
  const activeMeta = getEl("cardsActiveMeta");
  if (!root) return;

  if (!activeGames.length) {
    if (activeMeta) activeMeta.textContent = "۰ کارت فعال";
    root.innerHTML = `
      <div class="empty-rich">
        <div>فعلاً کارت فعالی در بازی‌های جاری نداری.</div>
        <button id="goGamesFromCardsBtn" class="small-btn" type="button">مشاهده بازی‌های فعال</button>
      </div>
    `;
    bindCardsEmptyCta();
    return;
  }

  const totalCards = activeGames.reduce((acc, g) => acc + g.cards.length, 0);
  if (activeMeta) {
    activeMeta.textContent = `${activeGames.length} بازی فعال | ${totalCards} کارت`;
  }

  root.innerHTML = activeGames
    .map((g) => {
      const calledSet = new Set((g.calledNumbers || []).map((x) => Number(x)));
      const freshSet = new Set((g.freshNumbers || []).map((x) => Number(x)));
      const calledTail = (g.calledNumbers || []).slice(-20);
      const calledTailText = calledTail.length ? calledTail.join("، ") : "هنوز عددی اعلام نشده";
      const tourna = liveTournaRows(g.snapshot);
      return `
        <div class="active-game-block game-emphasis-block active-game-block-ux21" data-game-id="${g.gameId}">
          <div class="active-game-head">
            <h4>بازی <bdi>${safeText(g.displayCode || g.gameId)}</bdi></h4>
            <div class="active-game-meta">
              <span>${safeText(statusLabel(g.status))}</span>
              <span>آخرین عدد: <strong>${safeText(g.lastNumber ?? "-")}</strong></span>
              ${focusEligible(g.snapshot) ? `<button type="button" class="small-btn primary" data-focus-game="${g.gameId}">حالت تمرکز</button>` : ""}
              <button class="small-btn open-from-cards" data-game-id="${g.gameId}" type="button">ورود</button>
            </div>
          </div>
          <div class="history-meta">اعداد اعلام‌شده: ${safeText(calledTailText)}</div>
          ${renderTournaResult(tourna)}
          <div class="cards-active-grid">
            ${g.cards
              .map((c) => {
                const nums = c.layoutConflict ? null : cardCells(c, g.gameId, g.snapshot?.game?.card_layout_version);
                const progress = cardProgressInfo(nums || [], calledSet, nums?.length === 27 ? g.gameRule : "LEGACY");
                const rowWinner = new Set((g.rowWinnerCardIds || []).map((x) => Number(x)));
                const colWinner = new Set((g.colWinnerCardIds || []).map((x) => Number(x)));
                const isRowWinner = rowWinner.has(Number(c.card_id));
                const isColWinner = colWinner.has(Number(c.card_id));
                const winnerCells = calcWinnerCellIndices(nums, calledSet, {
                  row: isRowWinner,
                  col: isColWinner,
                });
                const winnerText = winnerKindLabelByFlags({
                  row: isRowWinner,
                  col: isColWinner,
                  rule: nums?.length === 27 ? g.gameRule : "LEGACY",
                });
                const winnerLabel = winnerText ? `<span class="winner-kind-pill">${safeText(winnerText)}</span>` : "";
                const cardClass = isRowWinner || isColWinner ? "card-pro winner-focus" : "card-pro";
                return `
                  <div class="${cardClass}">
                    <div class="card-pro-head">
                      <strong>کارت ${safeText(c.display_serial || c.card_id)}</strong>
                      <span>${safeText(formatFaDateTime(c.created_at))}</span>
                    </div>
                    ${tourna.some(row => Number(row.my_card_id) === Number(c.card_id))
                      ? '<span class="winner-kind-pill">کارت شما برندهٔ تورنا شد</span>' : winnerLabel}
                    <div class="card-progress card-progress-v2">
                      <span>${safeText(progress.label)}</span>
                      <small class="card-progress-rule">${safeText(progress.ruleHint)}</small>
                      <div class="card-progress-bar" role="progressbar" aria-label="${safeText(progress.label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progress.percent}"><i style="width:${progress.percent}%"></i></div>
                    </div>
                    <div class="mini-card-grid ${nums?.length === 27 ? "v2" : ""}">${buildCardGrid(nums, calledSet, freshSet, winnerCells)}</div>
                  </div>
                `;
              })
              .join("")}
          </div>
        </div>
      `;
    })
    .join("");

  root.querySelectorAll("[data-focus-game]").forEach(button => {
    button.addEventListener("click", () => enterCardFocus(activeGames.find(g => g.gameId === Number(button.dataset.focusGame))?.snapshot));
  });
  root.querySelectorAll(".open-from-cards").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      if (!gid) return;
      switchToView("games");
      openLiveGame(gid)
        .then(() => getEl("liveTitle")?.scrollIntoView({ behavior: "smooth", block: "start" }))
        .catch((err) => setLocalError("liveActionHint", err));
    });
  });
}

function renderCardsHistory(items) {
  const root = getEl("cardsHistoryList");
  if (!root) return;
  const list = Array.isArray(items) ? items.slice(0, CARD_HISTORY_LIMIT) : [];
  if (!list.length) {
    root.innerHTML = '<div class="empty">تاریخچه خرید کارت خالی است.</div>';
    return;
  }

  root.innerHTML = list
    .map(
      (c) => `
        <div class="history-item clickable" data-game-id="${Number(c.game_id || 0)}" data-card-id="${Number(c.card_id || 0)}">
          <strong>بازی <bdi>${safeText(c.display_code || c.game_id)}</bdi> | کارت ${safeText(c.display_serial || c.card_id)}</strong>
          <div class="history-meta">
            وضعیت بازی: ${safeText(statusLabel(c.game_status))}<br />
            قیمت کارت: ${toman(c.card_price)}<br />
            زمان خرید: ${safeText(formatFaDateTime(c.created_at))}
          </div>
          <div class="history-open-hint">برای مشاهده جزئیات کارت لمس کنید</div>
        </div>
      `
    )
    .join("");

  root.querySelectorAll(".history-item.clickable").forEach((row) => {
    row.addEventListener("click", () => {
      const gameId = Number(row.getAttribute("data-game-id") || "0");
      const cardId = Number(row.getAttribute("data-card-id") || "0");
      if (!gameId) return;
      openHistoryModalForGame(gameId, { cardId, source: "history" }).catch((e) => renderCardsPullHint(localizeApiError(e?.message || e), "error"));
    });
  });
}

function closeHistoryModal() {
  const modal = getEl("historyModal");
  if (!modal) return;
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden", "true");
}

async function openHistoryModalForGame(gameId, { cardId = 0, source = "history" } = {}) {
  const modal = getEl("historyModal");
  const titleEl = getEl("historyModalTitle");
  const metaEl = getEl("historyModalMeta");
  const bodyEl = getEl("historyModalBody");
  if (!modal || !titleEl || !metaEl || !bodyEl) return;

  const gid = Number(gameId || 0);
  if (!gid) return;
  bodyEl.innerHTML = '<div class="empty">در حال بارگذاری جزئیات...</div>';
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");

  try {
    const [snapshot, cardsPayload] = await Promise.all([
      apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=${LIVE_EVENTS_LIMIT}`),
      apiFetch(`/mini-api/me/cards?game_id=${gid}&limit=200`),
    ]);

    const cards = Array.isArray(cardsPayload?.items) ? cardsPayload.items : [];
    const targetCards = Number(cardId || 0) > 0
      ? cards.filter((c) => Number(c?.card_id || 0) === Number(cardId))
      : cards;
    const shownCards = targetCards.slice(0, HISTORY_LIST_LIMIT);

    const st = snapshot?.state || {};
    const calledNumbers = Array.isArray(st.called_numbers)
      ? st.called_numbers.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      : [];
    const calledSet = new Set(calledNumbers);
    const rowWinnerSet = new Set((st.row_winner_card_ids || []).map((x) => Number(x)));
    const colWinnerSet = new Set((st.col_winner_card_ids || []).map((x) => Number(x)));
    const gameRule = String(st.game_rule || snapshot?.game?.game_rule || "LEGACY").toUpperCase();

    titleEl.textContent = source === "forum" ? `جزئیات بازی ${String(snapshot?.game?.display_code || gameDisplayRef(gid))}` : source === "wins" ? `جزئیات برد بازی ${gameDisplayRef(gid)}` : `جزئیات کارت‌های بازی ${gameDisplayRef(gid)}`;
    metaEl.textContent = `وضعیت: ${statusLabel(st.status || snapshot?.game?.status)} | اعداد اعلام‌شده: ${calledNumbers.length}`;

    if (!shownCards.length) {
      if (source === "forum") {
        bodyEl.innerHTML = `<div class="history-modal-head">اعداد اعلام‌شده: <strong>${safeText(calledNumbers.join(", ") || "—")}</strong><br>صندوق جایزه: <strong>${safeText(toman(st.prize_pool ?? snapshot?.game?.prize_pool ?? 0))}</strong></div>`;
      } else {
        bodyEl.innerHTML = '<div class="empty">کارتی برای نمایش در این بازی پیدا نشد.</div>';
      }
      return;
    }

    const head = `
      <div class="history-modal-head history-modal-head-ux21">
        آخرین عدد: <strong>${safeText(st.last_number ?? "-")}</strong> |
        مجموع جایزه: <strong>${safeText(toman((st.prize_pool ?? snapshot?.game?.prize_pool ?? 0)))}</strong>
      </div>
    `;

    const cardsHtml = shownCards
      .map((c) => {
        const nums = cardCells(c, gid, snapshot?.game?.card_layout_version,
          snapshot?.my_cards?.find(item => Number(item.card_id) === Number(c.card_id)));
        const isRowWinner = rowWinnerSet.has(Number(c.card_id || 0));
        const isColWinner = colWinnerSet.has(Number(c.card_id || 0));
        const winnerCells = calcWinnerCellIndices(nums, calledSet, { row: isRowWinner, col: isColWinner });
        const winnerLabel = winnerKindLabelByFlags({ row: isRowWinner, col: isColWinner, rule: nums?.length === 27 ? gameRule : "LEGACY" });
        const resultText = winnerLabel ? `برنده: ${winnerLabel}` : "هنوز برنده ثبت نشده";
        return `
          <div class="history-modal-card-item history-modal-card-item-ux21">
            <div class="card-pro-head">
              <span class="card-id-stack"><strong>کارت ${safeText(c.display_serial || c.card_id)}</strong><em>شناسه پیگیری ${safeText(c.card_id)}</em></span>
              <span class="card-game-badge">بازی <bdi>${safeText(c.display_code || gid)}</bdi></span>
              <span>${safeText(formatFaDateTime(c.created_at))}</span>
            </div>
            ${winnerLabel ? `<span class="winner-kind-pill">${safeText(winnerLabel)}</span>` : ""}
            <div class="history-modal-result history-modal-result-ux21">${safeText(resultText)}</div>
            <div class="mini-card-grid ${nums?.length === 27 ? "v2" : ""}">${buildCardGrid(nums, calledSet, new Set(), winnerCells)}</div>
          </div>
        `;
      })
      .join("");

    bodyEl.innerHTML = `${head}<div class="history-modal-grid history-modal-grid-ux21">${cardsHtml}</div>`;
  } catch (err) {
    const msg = localizeApiError(err?.message || err || "خطای بارگذاری جزئیات");
    titleEl.textContent = source === "wins" ? `جزئیات برد بازی ${gameDisplayRef(gid)}` : `جزئیات کارت‌های بازی ${gameDisplayRef(gid)}`;
    metaEl.textContent = "بارگذاری ناموفق";
    bodyEl.innerHTML = `<div class="empty">جزئیات کارت‌ها بارگذاری نشد. ${safeText(msg)}</div>`;
    renderCardsPullHint(msg, "error");
  }
}

async function openAdminWinnerCardModal(gameId, cardId) {
  const modal = getEl("adminWinnerModal");
  const panel = getEl("adminWinnerCardPanel");
  const btn = getEl("adminWinnerCardBtn");
  if (!modal || !panel) return;

  const gid = Number(gameId || 0);
  const cid = Number(cardId || 0);
  if (!gid || !cid) {
    setAdminLocalHint("adminActionHint", "شناسه کارت برنده برای نمایش موجود نیست.", "error");
    return;
  }

  if (!panel.classList.contains("hidden") && Number(panel.dataset.cardId || 0) === cid) {
    hideAdminWinnerCardPanel();
    return;
  }

  panel.dataset.cardId = String(cid);
  panel.classList.remove("hidden");
  panel.innerHTML = '<div class="empty">در حال بارگذاری کارت برنده...</div>';
  if (btn) {
    btn.disabled = true;
    btn.textContent = "در حال نمایش کارت...";
  }

  try {
    const [snapshot, card] = await Promise.all([
      apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=1`),
      apiFetch(`/mini-api/admin/games/${gid}/cards/${cid}`),
    ]);
    const st = snapshot?.state || {};
    const calledNumbers = Array.isArray(st.called_numbers)
      ? st.called_numbers.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      : [];
    const calledSet = new Set(calledNumbers);
    const rowWinnerSet = new Set((st.row_winner_card_ids || []).map((x) => Number(x)));
    const colWinnerSet = new Set((st.col_winner_card_ids || []).map((x) => Number(x)));
    const nums = cardCells(card, gid, snapshot?.game?.card_layout_version,
      snapshot?.my_cards?.find(item => Number(item.card_id) === cid));
    const isRowWinner = rowWinnerSet.has(Number(cid));
    const isColWinner = colWinnerSet.has(Number(cid));
    const gameRule = String(st.game_rule || snapshot?.game?.game_rule || "LEGACY").toUpperCase();
    const winnerCells = calcWinnerCellIndices(nums, calledSet, { row: isRowWinner, col: isColWinner });
    const winnerLabel = winnerKindLabelByFlags({ row: isRowWinner, col: isColWinner, rule: nums?.length === 27 ? gameRule : "LEGACY" }) || "کارت برنده";
    const user = card?.user || {};
    const username = String(user?.username || "").trim();
    const displayName = String(user?.display_name || "").trim();
    const userLabel = displayName || (username ? `@${username}` : `کاربر #${user?.user_id || "-"}`);

    panel.innerHTML = `
      <div class="admin-winner-card-head">
        <div>
          <strong>کارت ${safeText(card.display_serial || cid)}</strong>
          <span>${safeText(winnerLabel)} | بازی ${safeText(gameDisplayRef(gid))}</span>
        </div>
      </div>
      <div class="admin-winner-card-meta">
        بازیکن: ${safeText(userLabel)}
        ${user?.tg_user_id ? ` | تلگرام: ${safeText(user.tg_user_id)}` : ""}
        | آخرین عدد: ${safeText(st.last_number ?? "-")}
        | اعداد اعلام‌شده: ${safeText(calledNumbers.length)}
      </div>
      <div class="mini-card-grid ${nums?.length === 27 ? "v2" : ""}">${buildCardGrid(nums, calledSet, new Set(), winnerCells)}</div>
    `;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "مخفی کردن کارت";
    }
  } catch (err) {
    const msg = localizeApiError(err?.message || err || "خطای بارگذاری کارت برنده");
    panel.innerHTML = `<div class="empty">کارت برنده بارگذاری نشد. ${safeText(msg)}</div>`;
    if (btn) {
      btn.disabled = false;
      btn.textContent = "تلاش دوباره برای کارت";
    }
    setAdminLocalHint("adminActionHint", msg, "error");
  }
}

function groupCardsByGame(items) {
  const out = new Map();
  for (const item of items || []) {
    const gid = Number(item?.game_id || 0);
    if (!gid) continue;
    if (!out.has(gid)) out.set(gid, []);
    out.get(gid).push(item);
  }
  return out;
}

async function refreshCards({ silent = false } = {}) {
  const sequence = ++cardsRequestSerial;
  const target = cardsTargetId;
  const account = state.currentUserId;
  if (cardsSyncAccount !== account) {
    cardsSyncAccount = account;
    cardsSyncLastAt = null;
    setCardsSyncStatus("idle", sequence);
  }
  if (!silent) {
    setCardsSyncStatus("loading", sequence);
    if (!cardsSyncLastAt) renderCardsSkeleton();
  }

  let payload;
  try {
    payload = await apiFetch("/mini-api/me/cards?limit=100");
    if (!Array.isArray(payload?.items)) throw new Error("اطلاعات کارت‌ها قابل تأیید نیست.");
  } catch (error) {
    if (account === state.currentUserId && target === cardsTargetId && sequence === cardsRequestSerial) setCardsSyncStatus("error", sequence);
    throw error;
  }
  const allCards = payload.items;

  if (account !== state.currentUserId || target !== cardsTargetId || sequence < lastAppliedCardsRequest) return;
  if (!allCards.length && !target) {
    lastAppliedCardsRequest = sequence;
    renderCardsEmpty();
    if (sequence === cardsRequestSerial) setCardsSyncStatus("ready", sequence);
    return;
  }

  const historyItems = allCards.slice(0, CARD_HISTORY_LIMIT);
  const activeCards = allCards.filter((c) => ACTIVE_GAME_STATUSES.has(String(c?.game_status || "").toUpperCase()));
  const byGame = groupCardsByGame(activeCards);
  if (target && !byGame.has(target)) byGame.set(target, []);
  const gameIds = [...byGame.keys()].sort((a, b) => b - a);

  const snapshotResults = await Promise.allSettled(
    gameIds.map((gid) => apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=1`))
  );

  if (account !== state.currentUserId || target !== cardsTargetId || sequence < lastAppliedCardsRequest) return;
  lastAppliedCardsRequest = sequence;
  const snapshots = new Map();
  snapshotResults.forEach((res, idx) => {
    if (res.status === "fulfilled") {
      snapshots.set(gameIds[idx], res.value);
    }
  });

  const partial = snapshotResults.some(result => result.status !== "fulfilled" || !result.value?.game || !result.value?.state);
  if (partial && sequence === cardsRequestSerial) setCardsSyncStatus("partial", sequence);
  if (target && !focusGameId && !snapshots.has(target) && !byGame.get(target)?.length) {
    throw new Error("دریافت کارت‌های این بازی انجام نشد. دوباره تلاش کنید.");
  }
  const activeGames = gameIds.map((gid) => {
    const recentCards = byGame.get(gid) || [];
    const snap = snapshots.get(gid) || null;
    const recentById = new Map(recentCards.map(c => [Number(c.card_id), c]));
    const cards = Array.isArray(snap?.my_cards)
      ? snap.my_cards.map(c => {
        const reference = recentById.get(Number(c.card_id));
        const layout = snap?.game?.card_layout_version ?? reference?.card_layout_version;
        return { ...reference, ...c, layoutConflict: !cardCells(c, gid, layout, reference) };
      })
      : recentCards;
    const calledNumbers = Array.isArray(snap?.state?.called_numbers)
      ? snap.state.called_numbers.map((x) => Number(x)).filter((x) => Number.isFinite(x))
      : [];
    const prevNumbers = Array.isArray(state.cardsPrevCalledByGame[gid]) ? state.cardsPrevCalledByGame[gid] : [];
    const prevSet = new Set(prevNumbers.map((x) => Number(x)));
    const freshNumbers = calledNumbers.filter((n) => !prevSet.has(Number(n)));

    state.cardsPrevCalledByGame[gid] = calledNumbers;
    state.cardsLatestSeenEventByGame[gid] = Number(snap?.last_event_id || 0);

    return {
      gameId: gid,
      snapshot: snap && { ...snap, my_cards: cards },
      displayCode: snap?.game?.display_code || cards[0]?.display_code,
      status: String(snap?.game?.status || cards[0]?.game_status || "LOBBY"),
      eventMarker: Number(snap?.last_event_id || 0),
      calledNumbers,
      freshNumbers,
      lastNumber: snap?.state?.last_number ?? (calledNumbers.length ? calledNumbers[calledNumbers.length - 1] : null),
      gameRule: String(snap?.state?.game_rule || snap?.game?.game_rule || "LEGACY").toUpperCase(),
      rowWinnerCardIds: Array.isArray(snap?.state?.row_winner_card_ids) ? snap.state.row_winner_card_ids.map((x) => Number(x)) : [],
      colWinnerCardIds: Array.isArray(snap?.state?.col_winner_card_ids) ? snap.state.col_winner_card_ids.map((x) => Number(x)) : [],
      cards,
    };
  }).filter(g => g.cards.length && ACTIVE_GAME_STATUSES.has(g.status));
  if (focusGameId) {
    const current = activeGames.find(game => game.gameId === focusGameId)?.snapshot || snapshots.get(focusGameId);
    if (current) renderFocusSnapshot(current);
    else focusMessage("به‌روزرسانی بازی انجام نشد. در انتظار ارتباط با سرور…");
  }

  state.userFlags.inGame = activeGames.length > 0;
  updateHeaderStatus();

  renderCardsBadge(activeGames);
  renderCardsActive(activeGames);
  renderCardsHistory(historyItems);
  drawWinTimeline();
  if (sequence === cardsRequestSerial) setCardsSyncStatus(partial ? "partial" : "ready", sequence);

  if (!silent && !partial) {
    renderCardsPullHint("کارت‌های من به‌روزرسانی شد.", "success");
  }
}

function startCardsPolling() {
  stopCardsPolling();
  state.cardsPollTimer = setInterval(() => {
    if (!isCardsViewActive()) return;
    refreshCards({ silent: true }).catch(() => { if (focusGameId) focusMessage("ارتباط با سرور برقرار نشد؛ منتظر به‌روزرسانی باشید."); });
  }, CARDS_REFRESH_INTERVAL_MS);
}

function stopCardsPolling() {
  if (state.cardsPollTimer) clearInterval(state.cardsPollTimer);
  state.cardsPollTimer = null;
}

async function refreshCardsFromPull() {
  if (state.cardsPullBusy) return;
  state.cardsPullBusy = true;
  renderCardsPullHint("در حال به‌روزرسانی کارت‌ها...", "refresh");
  try {
    await refreshCards({ silent: false });
  } finally {
    state.cardsPullBusy = false;
    renderCardsPullHint("برای نوسازی، صفحه را کمی به پایین بکشید.", "idle");
  }
}

function wireCardsPullToRefresh() {
  const panel = getEl("cardsPanel");
  if (!panel) return;

  let tracking = false;
  let startY = 0;
  let deltaY = 0;

  panel.addEventListener(
    "touchstart",
    (e) => {
      if (!isCardsViewActive()) return;
      const top = Number(window.scrollY || document.documentElement.scrollTop || 0);
      if (top > 2) return;
      tracking = true;
      startY = Number(e.touches?.[0]?.clientY || 0);
      deltaY = 0;
    },
    { passive: true }
  );

  panel.addEventListener(
    "touchmove",
    (e) => {
      if (!tracking) return;
      const y = Number(e.touches?.[0]?.clientY || 0);
      deltaY = y - startY;
      if (deltaY > 84) {
        renderCardsPullHint("رها کنید تا کارت‌ها به‌روزرسانی شوند.", "ready");
      } else if (deltaY > 26) {
        renderCardsPullHint("برای نوسازی بیشتر به پایین بکشید.", "pull");
      }
    },
    { passive: true }
  );

  panel.addEventListener(
    "touchend",
    () => {
      if (!tracking) return;
      tracking = false;
      if (deltaY > 84) {
        refreshCardsFromPull().catch((e) => renderCardsPullHint(localizeApiError(e?.message || e), "error"));
      } else {
        renderCardsPullHint("برای نوسازی، صفحه را کمی به پایین بکشید.", "idle");
      }
      deltaY = 0;
    },
    { passive: true }
  );
}


function drawWallet(balancePayload, txPayload) {
  const balEl = getEl("walletBalance");
  const balance = Number(balancePayload?.balance || 0);
  if (balEl) balEl.textContent = toman(balance);

  const txRoot = getEl("walletTxs");
  if (!txRoot) return;

  const txItems = Array.isArray(txPayload)
    ? txPayload
    : Array.isArray(txPayload?.items)
      ? txPayload.items
      : [];
  state.walletTxs = txItems;
  const nowMs = Date.now();
  const hasRecentPrize = txItems.some((tx) => {
    const reason = String(tx?.reason || "").toUpperCase();
    if (!(reason === "PRIZE_COL" || reason === "PRIZE_ROW")) return false;
    const created = Date.parse(String(tx?.created_at || ""));
    if (!Number.isFinite(created)) return true;
    return nowMs - created <= 24 * 60 * 60 * 1000;
  });
  if (hasRecentPrize) {
    state.userFlags.recentWinner = true;
  }
  updateHeaderStatus();

  if (!txItems.length) {
    txRoot.innerHTML = '<div class="empty">تراکنشی برای نمایش وجود ندارد.</div>';
    return;
  }

  txRoot.innerHTML = txItems
    .slice(0, HISTORY_LIST_LIMIT)
    .map((tx) => {
      const direction = String(tx.direction || "").toUpperCase();
      const credit = direction === "CREDIT";
      const klass = credit ? "tx-chip credit" : "tx-chip debit";
      const sign = credit ? "+" : "-";
      const reason = walletReasonLabel(tx.reason, tx.game_rule || "LEGACY");
      return `
        <div class="${klass}">
          <div>
            <strong>${safeText(reason)}</strong><br />
            <span class="meta">${safeText(formatFaDateTime(tx.created_at))}</span>
          </div>
          <div class="tx-chip-side">
            <strong>${sign}${toman(tx.amount || 0)}</strong>
            <button class="small-btn receipt-open-btn" data-kind="wallet_tx" data-id="${safeText(tx.id)}" type="button">رسید</button>
          </div>
        </div>
      `;
    })
    .join("");

  txRoot.querySelectorAll(".receipt-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openReceiptModal(String(btn.getAttribute("data-kind") || ""), Number(btn.getAttribute("data-id") || 0))
        .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });
}

function drawDepositRequests(payload) {
  const root = getEl("depositRequestsList");
  if (!root) return;

  const items = Array.isArray(payload?.items) ? payload.items.slice(0, HISTORY_LIST_LIMIT) : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">درخواست واریزی ثبت نشده است.</div>';
    return;
  }

  root.innerHTML = items
    .map((d) => `
      <div class="item">
        <h3>واریزی #${d.id}</h3>
        <p>وضعیت: ${safeText(depositStatusLabel(d.status))} | مبلغ: ${toman(d.amount || 0)}</p>
        <div class="meta">کارت مقصد: ${safeText(String(d.destination_title || "-"))}</div>
        ${String(d.status || "").toUpperCase() === "REJECTED" && d.rejection_reason ? `<div class="withdraw-user-rejection-reason"><strong>دلیل رد:</strong> ${safeText(d.rejection_reason)}</div>` : ""}
        <div class="meta">زمان ثبت: ${safeText(formatFaDateTime(d.created_at))}</div>
        <div class="admin-item-actions">
          <button class="small-btn receipt-open-btn" data-kind="bank_deposit" data-id="${safeText(d.id)}" type="button">رسید واریز</button>
        </div>
      </div>
    `)
    .join("");

  root.querySelectorAll(".receipt-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openReceiptModal(String(btn.getAttribute("data-kind") || ""), Number(btn.getAttribute("data-id") || 0))
        .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });
}

function compactCryptoAmount(value) {
  const raw = String(value ?? "0");
  return raw.includes(".") ? raw.replace(/0+$/, "").replace(/\.$/, "") : raw;
}

function toFaDigits(value) {
  return String(value ?? "").replace(/\d/g, (digit) => "۰۱۲۳۴۵۶۷۸۹"[Number(digit)]);
}

function depositMethodAvailability() {
  return {
    bank: Array.isArray(state.depositDestinations) && state.depositDestinations.length > 0,
    crypto: Boolean(state.cryptoOptions?.enabled && Array.isArray(state.cryptoOptions?.options) && state.cryptoOptions.options.length),
  };
}

function setDepositMode(mode) {
  const available = depositMethodAvailability();
  const requested = mode === "crypto" ? "crypto" : "bank";
  const normalized = available[requested] ? requested : (available.bank ? "bank" : (available.crypto ? "crypto" : null));
  document.querySelectorAll(".deposit-mode-btn").forEach((btn) => {
    const active = btn.getAttribute("data-deposit-mode") === normalized;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.tabIndex = active ? 0 : -1;
  });
  getEl("bankDepositPanel")?.classList.toggle("hidden", normalized !== "bank");
  getEl("cryptoDepositPanel")?.classList.toggle("hidden", normalized !== "crypto");
  const description = getEl("depositFlowDesc");
  if (description) {
    description.textContent = normalized === "crypto"
      ? "۱) مبلغ شارژ ۲) انتخاب شبکه ۳) دریافت مبلغ دقیق و آدرس پرداخت"
      : normalized === "bank"
        ? "مبلغ را بزنید، کارت‌به‌کارت کنید، بعد رسید را بفرستید."
        : "در حال حاضر روش واریز فعالی وجود ندارد.";
  }
}

function syncDepositMethodAvailability() {
  const available = depositMethodAvailability();
  const methodSwitch = document.querySelector(".deposit-mode-switch");
  if (methodSwitch) methodSwitch.hidden = !(available.bank && available.crypto);
  const bankBtn = getEl("bankDepositModeBtn");
  const cryptoBtn = getEl("cryptoDepositModeBtn");
  if (bankBtn) {
    bankBtn.classList.toggle("hidden", !available.bank);
    bankBtn.disabled = !available.bank;
  }
  if (cryptoBtn) {
    cryptoBtn.classList.toggle("hidden", !available.crypto);
    cryptoBtn.disabled = !available.crypto;
  }
  getEl("depositUnavailableNote")?.classList.toggle("hidden", available.bank || available.crypto);
  const current = document.querySelector(".deposit-mode-btn.active")?.getAttribute("data-deposit-mode") || "bank";
  setDepositMode(current);
}

function renderCryptoHealthSummary(payload) {
  const root = getEl("cryptoHealthSummary");
  if (!root) return;
  const enabled = Boolean(payload?.enabled);
  const options = Array.isArray(payload?.options) ? payload.options : [];
  if (!enabled || !options.length) {
    root.innerHTML = `
      <div class="crypto-health-card is-off">
        <strong>وضعیت رمزارز</strong>
        <span>پرداخت ارز دیجیتال فعلاً برای کاربران فعال نیست.</span>
      </div>
    `;
    return;
  }
  root.innerHTML = options.map((item) => {
    const healthy = Boolean(item?.healthy);
    const network = String(item?.network || "-").toUpperCase();
    const asset = String(item?.asset || "-").toUpperCase();
    const provider = String(item?.rate_provider || "-");
    const rate = item?.rate_toman ? toman(item.rate_toman) : "-";
    const checkedAt = item?.checked_at ? formatFaDateTime(item.checked_at) : "-";
    const reason = String(item?.unavailable_reason || "").trim();
    return `
      <div class="crypto-health-card ${healthy ? "is-ok" : "is-warning"}">
        <div>
          <strong dir="ltr">${safeText(asset)} / ${safeText(network)}</strong>
          <span>${healthy ? "آخرین بررسی موفق بود" : safeText(reason || "آخرین نرخ‌گیری موفق نبود؛ هنگام صدور فاکتور دوباره تلاش می‌شود.")}</span>
        </div>
        <div class="crypto-health-meta">
          <span>نرخ: <b>${safeText(rate)}</b></span>
          <span>منبع: <b>${safeText(provider)}</b></span>
          <span>آخرین بررسی: <b>${safeText(checkedAt)}</b></span>
        </div>
      </div>
    `;
  }).join("");
}

function drawCryptoOptions(payload) {
  state.cryptoOptions = payload || null;
  renderCryptoHealthSummary(payload);
  const enabled = Boolean(payload?.enabled && Array.isArray(payload?.options) && payload.options.length);
  const modeBtn = getEl("cryptoDepositModeBtn");
  if (modeBtn) {
    modeBtn.disabled = !enabled;
    modeBtn.title = enabled ? "واریز با ارز دیجیتال" : "واریز ارز دیجیتال فعال نیست";
  }
  syncDepositMethodAvailability();
  const networkInput = getEl("cryptoNetworkSelect");
  if (!networkInput) return;
  const optionMap = new Map(
    (Array.isArray(payload?.options) ? payload.options : [])
      .map((item) => [String(item.network || "").toUpperCase(), item])
      .filter(([network]) => Boolean(network))
  );
  const available = new Set([...optionMap.keys()]);
  document.querySelectorAll(".crypto-network-option").forEach((button) => {
    const network = String(button.getAttribute("data-network") || "").toUpperCase();
    const option = optionMap.get(network);
    const usable = enabled && Boolean(option);
    const rateOk = Boolean(option?.healthy);
    button.disabled = !usable;
    button.classList.toggle("is-unavailable", !usable);
    button.classList.toggle("is-rate-warning", usable && !rateOk);
    button.title = usable
      ? "شبکه قابل انتخاب است؛ نرخ لحظه‌ای هنگام صدور فاکتور گرفته می‌شود."
      : "شبکه در تنظیمات پرداخت فعال نیست.";
    let health = button.querySelector(".crypto-network-health");
    if (!health) {
      health = document.createElement("span");
      health.className = "crypto-network-health";
      button.querySelector(".crypto-network-copy")?.appendChild(health);
    }
    health.textContent = usable
      ? rateOk
        ? `آخرین نرخ ${toman(option?.rate_toman || 0)}`
        : "قابل انتخاب؛ نرخ هنگام صدور گرفته می‌شود"
      : "در تنظیمات فعال نیست";
    health.dataset.state = usable ? (rateOk ? "ok" : "warning") : "error";
  });
  if (!enabled) {
    networkInput.value = "";
    setHint("cryptoNetworkHint", "واریز ارز دیجیتال روی سرور فعال نشده است.");
     return;
  }
  const current = String(networkInput.value || "").toUpperCase();
  const selected = available.has(current) ? current : ([...available][0] || "");
  selectCryptoNetwork(selected, { haptic: false });
  const validity = getEl("cryptoInvoiceValidity");
  if (validity) validity.textContent = `${toFaDigits(payload.invoice_expire_minutes || 15)} دقیقه`;
  const daily = getEl("cryptoDailyLimit");
  if (daily) daily.textContent = toman(payload.daily_user_max_toman || 0);
  if (!selected) {
    setHint("cryptoNetworkHint", "در حال حاضر هیچ شبکه‌ای در تنظیمات رمزارز فعال نیست.", "error");
  } else {
    const selectedOption = cryptoOption(selected);
    setHint(
      "cryptoNetworkHint",
      selectedOption?.healthy
        ? "آخرین بررسی نرخ موفق بود. نرخ نهایی هنگام صدور فاکتور دوباره گرفته می‌شود."
        : "شبکه قابل انتخاب است؛ نرخ لحظه‌ای هنگام صدور فاکتور گرفته می‌شود.",
      selectedOption?.healthy ? "success" : "pending"
    );
  }
}

function cryptoOption(network) {
  const key = String(network || "").toUpperCase();
  return (state.cryptoOptions?.options || []).find(
    (item) => String(item?.network || "").toUpperCase() === key
  ) || null;
}

function selectCryptoNetwork(network, { haptic = true } = {}) {
  const normalized = String(network || "").toUpperCase();
  const input = getEl("cryptoNetworkSelect");
  if (input) input.value = normalized;
  document.querySelectorAll(".crypto-network-option").forEach((button) => {
    const selected = !button.disabled && String(button.getAttribute("data-network") || "").toUpperCase() === normalized;
    button.classList.toggle("is-selected", selected);
    button.setAttribute("aria-checked", selected ? "true" : "false");
  });
  const option = cryptoOption(normalized);
  if (option) {
    const rateTime = option.checked_at ? formatFaDateTime(option.checked_at) : "همین لحظه";
    setHint(
      "cryptoNetworkHint",
      option.healthy
        ? `شبکه آماده است؛ نرخ در ${rateTime} بررسی شد.`
        : "شبکه انتخاب شد؛ نرخ لحظه‌ای هنگام صدور فاکتور گرفته می‌شود.",
      option.healthy ? "success" : "pending"
    );
  }
  if (haptic) triggerLightHaptic("success");
}

function isCryptoInvoicePending(invoice) {
  return ["WAITING_PAYMENT", "CONFIRMING"].includes(String(invoice?.status || "").toUpperCase());
}

function shortenCryptoAddress(value) {
  const text = String(value || "");
  if (text.length <= 24) return text;
  return `${text.slice(0, 10)}…${text.slice(-9)}`;
}

function setCryptoClosingConfirmation(enabled) {
  try {
    if (enabled) tg?.enableClosingConfirmation?.();
    else tg?.disableClosingConfirmation?.();
  } catch (_) {}
}

function stopCryptoCountdown() {
  if (state.cryptoCountdownTimer) clearInterval(state.cryptoCountdownTimer);
  state.cryptoCountdownTimer = null;
}

function updateCryptoCountdown(invoice) {
  const countdown = getEl("cryptoInvoiceCountdown");
  if (!countdown) return;
  const expiresAt = parseApiDate(invoice?.expires_at).getTime();
  if (!Number.isFinite(expiresAt)) {
    countdown.textContent = "--:--";
    return;
  }
  const now = Date.now() + Number(state.cryptoServerOffsetMs || 0);
  const remaining = Math.max(0, Math.ceil((expiresAt - now) / 1000));
  const minutes = Math.floor(remaining / 60);
  const seconds = remaining % 60;
  countdown.textContent = `${toFaDigits(minutes)}:${toFaDigits(String(seconds).padStart(2, "0"))}`;
  countdown.closest(".crypto-countdown")?.classList.toggle("is-urgent", remaining > 0 && remaining <= 120);
  if (
    remaining === 0 &&
    isCryptoInvoicePending(invoice) &&
    Number(state.cryptoExpiryRefreshId || 0) !== Number(invoice.id || 0)
  ) {
    state.cryptoExpiryRefreshId = Number(invoice.id || 0);
    refreshCryptoInvoice(invoice.id, { open: true, silent: true }).catch(() => {});
  }
}

function startCryptoCountdown(invoice) {
  stopCryptoCountdown();
  const serverNow = parseApiDate(invoice?.server_now).getTime();
  state.cryptoServerOffsetMs = Number.isFinite(serverNow) ? serverNow - Date.now() : 0;
  updateCryptoCountdown(invoice);
  if (isCryptoInvoicePending(invoice)) {
    state.cryptoCountdownTimer = setInterval(() => updateCryptoCountdown(invoice), 1000);
  }
}

function cryptoTimeline(status) {
  const key = String(status || "").toUpperCase();
  const progress = key === "CREDITED"
    ? 4
    : key === "CONFIRMING"
      ? 2
      : key === "NEEDS_REVIEW"
        ? 2
        : 1;
  const labels = ["صدور فاکتور", "مشاهده تراکنش", "تایید شبکه", "شارژ کیف پول"];
  return labels.map((label, index) => {
    const done = index < progress;
    const active = index === progress && progress < 4;
    const warning = key === "NEEDS_REVIEW" && index === 2;
    return `
      <div class="crypto-timeline-step${done ? " is-done" : ""}${active ? " is-active" : ""}${warning ? " is-warning" : ""}">
        <i>${done ? "✓" : index + 1}</i>
        <span>${safeText(warning ? "بررسی ادمین" : label)}</span>
      </div>
    `;
  }).join("");
}

function clearCryptoQrObjectUrl() {
  if (state.cryptoQrObjectUrl) {
    try { URL.revokeObjectURL(state.cryptoQrObjectUrl); } catch (_) {}
  }
  state.cryptoQrObjectUrl = "";
  state.cryptoQrInvoiceId = 0;
}

function captureCryptoInvoiceUiState(box) {
  if (!box) return null;
  const manual = box.querySelector(".crypto-manual-payment");
  const txDetails = box.querySelector(".crypto-tx-details");
  const txInput = box.querySelector("#cryptoTxHashInput");
  const hint = box.querySelector("#cryptoInvoiceHint");
  return {
    manualOpen: manual ? Boolean(manual.open) : Boolean(state.cryptoManualPaymentOpen),
    txDetailsOpen: txDetails ? Boolean(txDetails.open) : Boolean(state.cryptoTxDetailsOpen),
    txHashDraft: txInput ? String(txInput.value || "") : String(state.cryptoTxHashDraft || ""),
    hintText: hint ? String(hint.textContent || "") : String(state.cryptoInvoiceHintText || ""),
    hintType: hint ? String(hint.dataset?.type || "") : String(state.cryptoInvoiceHintType || ""),
  };
}

function restoreCryptoInvoiceUiState(box, invoice, captured = null) {
  if (!box || !invoice) return;
  const manual = box.querySelector(".crypto-manual-payment");
  const txDetails = box.querySelector(".crypto-tx-details");

  if (manual) {
    state.cryptoManualPaymentOpen = Boolean(captured?.manualOpen ?? state.cryptoManualPaymentOpen);
    manual.open = state.cryptoManualPaymentOpen;
    manual.addEventListener("toggle", () => {
      state.cryptoManualPaymentOpen = Boolean(manual.open);
    });
  }

  if (txDetails) {
    state.cryptoTxDetailsOpen = Boolean(captured?.txDetailsOpen ?? state.cryptoTxDetailsOpen);
    txDetails.open = state.cryptoTxDetailsOpen;
    txDetails.addEventListener("toggle", () => {
      state.cryptoTxDetailsOpen = Boolean(txDetails.open);
    });
  }

  if (captured) {
    state.cryptoTxHashDraft = String(captured.txHashDraft || state.cryptoTxHashDraft || "");
    state.cryptoInvoiceHintText = String(captured.hintText || state.cryptoInvoiceHintText || "");
    state.cryptoInvoiceHintType = String(captured.hintType || state.cryptoInvoiceHintType || "");
  }

  const txInput = box.querySelector("#cryptoTxHashInput");
  if (txInput) {
    if (state.cryptoTxHashDraft && txInput.value !== state.cryptoTxHashDraft) {
      txInput.value = state.cryptoTxHashDraft;
    }
    txInput.addEventListener("input", () => {
      state.cryptoTxHashDraft = String(txInput.value || "");
    });
  }

  setHint("cryptoInvoiceHint", state.cryptoInvoiceHintText, state.cryptoInvoiceHintType);
}

function setCryptoInvoiceView(open) {
  const active = Boolean(open);
  const wasOpen = Boolean(state.cryptoInvoiceViewOpen);
  state.cryptoInvoiceViewOpen = active;
  document.body.classList.toggle("crypto-payment-active", active);
  getEl("view-wallet")?.classList.toggle("crypto-payment-active", active);
  getEl("cryptoCreateView")?.classList.toggle("hidden", active);
  getEl("cryptoInvoiceBox")?.classList.toggle("hidden", !active);
  setCryptoClosingConfirmation(active && isCryptoInvoicePending(state.cryptoCurrentInvoice));
  if (active && !wasOpen) {
    requestAnimationFrame(() => {
      getEl("cryptoInvoiceBox")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }
  if (!active) {
    stopCryptoCountdown();
    syncCryptoActiveResume();
  }
}

function syncCryptoActiveResume() {
  const resume = getEl("cryptoActiveResume");
  const invoice = state.cryptoCurrentInvoice;
  const active = isCryptoInvoicePending(invoice);
  resume?.classList.toggle("hidden", !active);
  const meta = getEl("cryptoActiveResumeMeta");
  if (meta && active) {
    meta.textContent = `فاکتور #${invoice.id} • ${compactCryptoAmount(invoice.amount_crypto)} ${invoice.asset}`;
  }
  const createButton = getEl("createCryptoInvoiceBtn");
  if (createButton) {
    createButton.textContent = active ? "ادامه فاکتور فعال" : "دریافت نرخ و ادامه";
  }
}

function closeCryptoInvoiceView() {
  setCryptoInvoiceView(false);
  getEl("cryptoCreateView")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function rememberCryptoInvoice(invoice) {
  if (!invoice) return;
  state.cryptoCurrentInvoice = invoice;
  if (Number(state.cryptoExpiryRefreshId || 0) !== Number(invoice.id || 0)) {
    state.cryptoExpiryRefreshId = 0;
  }
  if (isCryptoInvoicePending(invoice)) {
    try { localStorage.setItem("davarna_crypto_active_invoice_id", String(invoice.id)); } catch (_) {}
    subscribeCryptoSocket(invoice.id);
  } else {
    try { localStorage.removeItem("davarna_crypto_active_invoice_id"); } catch (_) {}
    if (Number(state.miniSocketCryptoInvoiceId || 0) === Number(invoice.id || 0)) {
      unsubscribeCryptoSocket();
    }
  }
  syncCryptoActiveResume();
}

function cryptoReceiptMarkup(invoice) {
  const txHash = String(invoice.tx_hash || "");
  const explorerUrl = String(invoice.explorer_url || "");
  return `
    <div class="crypto-receipt">
      <div class="crypto-receipt-seal">✓</div>
      <div class="crypto-receipt-title">
        <strong>پرداخت تایید شد</strong>
        <span>کیف پول شما با موفقیت شارژ شد.</span>
      </div>
      <div class="crypto-receipt-grid">
        <div><span>مبلغ شارژ</span><strong>${safeText(toman(invoice.amount_toman || 0))}</strong></div>
        <div><span>مبلغ رمزارز</span><strong dir="ltr">${safeText(compactCryptoAmount(invoice.paid_amount_crypto || invoice.amount_crypto))} ${safeText(invoice.asset)}</strong></div>
        <div><span>کد پیگیری داخلی</span><strong dir="ltr">${safeText(invoice.tracking_code || `DAV-${invoice.public_id}`)}</strong></div>
        <div><span>تاریخ تایید</span><strong>${safeText(formatFaDateTime(invoice.credited_at || invoice.confirmed_at))}</strong></div>
      </div>
      ${txHash ? `
        <div class="crypto-receipt-hash">
          <span>هش تراکنش</span>
          <code dir="ltr">${safeText(txHash)}</code>
        </div>
      ` : ""}
      <div class="crypto-receipt-actions">
        ${explorerUrl ? `<a class="small-btn primary" href="${safeText(explorerUrl)}" target="_blank" rel="noopener noreferrer">مشاهده در Explorer</a>` : ""}
        <button id="receiptCloseCryptoInvoiceBtn" class="small-btn" type="button">بازگشت به کیف پول</button>
      </div>
    </div>
  `;
}

function showCryptoConfirmation(invoice, { cancel = false } = {}) {
  return new Promise((resolve) => {
    const overlay = document.createElement("div");
    overlay.className = "crypto-confirm-overlay";
    const networkLabel = String(invoice.network || "").toUpperCase() === "TRON"
      ? "TRON (TRC20) Mainnet"
      : "TON Mainnet";
    overlay.innerHTML = `
      <div class="crypto-confirm-dialog" role="dialog" aria-modal="true">
        <div class="crypto-confirm-head">
          <strong>${cancel ? "لغو فاکتور" : "تایید نهایی پرداخت"}</strong>
          <button class="crypto-confirm-close" type="button" aria-label="بستن">×</button>
        </div>
        ${cancel ? `
          <p>این فاکتور پرداخت‌نشده لغو می‌شود و قابل استفاده نخواهد بود.</p>
        ` : `
          <div class="crypto-confirm-summary">
            <div><span>شبکه</span><strong dir="ltr">${safeText(networkLabel)}</strong></div>
            <div><span>مبلغ</span><strong dir="ltr">${safeText(compactCryptoAmount(invoice.amount_crypto))} ${safeText(invoice.asset)}</strong></div>
            <div><span>مقصد</span><code dir="ltr">${safeText(shortenCryptoAddress(invoice.destination_address))}</code></div>
          </div>
          <label class="crypto-confirm-check">
            <input type="checkbox" />
            <span>مبلغ، شبکه و مقصد را بررسی کردم. کارمزد شبکه جداگانه توسط کیف پول محاسبه می‌شود.</span>
          </label>
        `}
        <div class="crypto-confirm-actions">
          <button class="small-btn crypto-confirm-cancel" type="button">انصراف</button>
          <button class="small-btn ${cancel ? "danger" : "primary"} crypto-confirm-accept" type="button" ${cancel ? "" : "disabled"}>
            ${cancel ? "لغو فاکتور" : "اتصال کیف پول و پرداخت"}
          </button>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);
    const finish = (accepted) => {
      overlay.remove();
      resolve(Boolean(accepted));
    };
    overlay.querySelector(".crypto-confirm-close")?.addEventListener("click", () => finish(false));
    overlay.querySelector(".crypto-confirm-cancel")?.addEventListener("click", () => finish(false));
    overlay.addEventListener("click", (event) => {
      if (event.target === overlay) finish(false);
    });
    const checkbox = overlay.querySelector("input[type='checkbox']");
    const accept = overlay.querySelector(".crypto-confirm-accept");
    checkbox?.addEventListener("change", () => {
      accept.disabled = !checkbox.checked;
    });
    accept?.addEventListener("click", () => finish(true));
  });
}

async function cryptoWalletEvent(event, invoice, extra = {}) {
  return apiFetch("/mini-api/crypto/wallet-events", {
    method: "POST",
    body: {
      event,
      provider: extra.provider || (String(invoice.network).toUpperCase() === "TON" ? "TON_CONNECT" : "WALLETCONNECT_TRON"),
      invoice_id: Number(invoice.id),
      wallet_address: extra.walletAddress || null,
      client_event_id: extra.clientEventId || (globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`),
      detail: extra.detail || null,
    },
  });
}

async function getCryptoWalletCheckout() {
  if (state.cryptoWalletCheckout) return state.cryptoWalletCheckout;
  const module = await import("./wallet-connect.js?v=20260625wallet2");
  state.cryptoWalletCheckout = new module.CryptoWalletCheckout({
    options: state.cryptoOptions,
    theme: document.documentElement.dataset.theme || "dark",
    onEvent: (event) => {
      const invoice = state.cryptoCurrentInvoice;
      if (!invoice || event?.event !== "CONNECTED") return;
      cryptoWalletEvent("CONNECTED", invoice, event).catch(() => {});
    },
  });
  return state.cryptoWalletCheckout;
}

async function payCryptoInvoiceDirect(invoiceId) {
  if (state.cryptoPaymentBusy) return;
  const invoice = state.cryptoCurrentInvoice;
  if (!invoice || Number(invoice.id) !== Number(invoiceId)) return;
  state.cryptoPaymentBusy = true;
  if (!await showCryptoConfirmation(invoice)) {
    state.cryptoPaymentBusy = false;
    return;
  }
  const button = getEl("cryptoDirectPayBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "در حال اتصال به کیف پول...";
  }
  let submitted = false;
  try {
    await cryptoWalletEvent("PAYMENT_REQUESTED", invoice);
    const checkout = await getCryptoWalletCheckout();
    const result = await checkout.pay(invoice);
    submitted = true;
    await cryptoWalletEvent("PAYMENT_SUBMITTED", invoice, result).catch((error) => {
      console.warn("[crypto] payment audit failed", error);
    });
    if (result?.txHash) {
      try {
        await apiFetch(`/mini-api/crypto/deposits/${invoice.id}/tx-hash`, {
          method: "POST",
          body: { tx_hash: result.txHash },
        });
      } catch (error) {
        console.warn("[crypto] submitted transaction hash claim failed", error);
      }
    }
    subscribeCryptoSocket(invoice.id);
    await refreshCryptoInvoice(invoice.id, { silent: true }).catch(() => {});
    setCryptoInvoiceHint("تراکنش ارسال شد. تایید شبکه به‌صورت زنده نمایش داده می‌شود.", "success");
  } catch (error) {
    if (!submitted) {
      cryptoWalletEvent("PAYMENT_FAILED", invoice, {
        detail: localizeApiError(error?.message || error),
      }).catch(() => {});
      setCryptoInvoiceHint(localizeApiError(error?.message || error), "error");
    } else {
      subscribeCryptoSocket(invoice.id);
      setCryptoInvoiceHint(
        "تراکنش ارسال شده است و بررسی شبکه ادامه دارد. دوباره پرداخت نکنید.",
        "success"
      );
    }
  } finally {
    state.cryptoPaymentBusy = false;
    const currentButton = getEl("cryptoDirectPayBtn");
    if (currentButton) {
      const paymentRequested = Boolean(state.cryptoCurrentInvoice?.payment_requested_at);
      currentButton.disabled = paymentRequested || !Boolean(cryptoOption(invoice.network)?.direct_payment_available);
      currentButton.textContent = paymentRequested
        ? "تراکنش ارسال شده؛ منتظر تایید شبکه"
        : String(invoice.network).toUpperCase() === "TON"
        ? "اتصال کیف پول TON و پرداخت"
        : "اتصال کیف پول TRON و پرداخت";
    }
  }
}

async function cancelCryptoInvoice(invoiceId) {
  const invoice = state.cryptoCurrentInvoice;
  if (!invoice || Number(invoice.id) !== Number(invoiceId)) return;
  if (!await showCryptoConfirmation(invoice, { cancel: true })) return;
  const cancelled = await apiFetch(`/mini-api/crypto/deposits/${invoice.id}/cancel`, {
    method: "POST",
  });
  renderCryptoInvoice(cancelled, { open: true });
  await refreshWallet();
}

function renderCryptoInvoice(invoice, { open = true } = {}) {
  const box = getEl("cryptoInvoiceBox");
  if (!box) return;

  const previousInvoiceId = Number(state.cryptoCurrentInvoice?.id || 0);
  const previousUiState = captureCryptoInvoiceUiState(box);
  state.cryptoCurrentInvoice = invoice || null;

  if (!invoice) {
    clearCryptoQrObjectUrl();
    state.cryptoManualPaymentOpen = false;
    state.cryptoTxDetailsOpen = false;
    state.cryptoInvoiceHintText = "";
    state.cryptoInvoiceHintType = "";
    state.cryptoTxHashDraft = "";
    setCryptoInvoiceView(false);
    box.innerHTML = "";
    return;
  }

  rememberCryptoInvoice(invoice);
  const id = Number(invoice.id || 0);
  const reuseUiState = previousInvoiceId > 0 && previousInvoiceId === id;
  if (!reuseUiState) {
    state.cryptoManualPaymentOpen = false;
    state.cryptoTxDetailsOpen = false;
    state.cryptoInvoiceHintText = "";
    state.cryptoInvoiceHintType = "";
    state.cryptoTxHashDraft = "";
    clearCryptoQrObjectUrl();
  }
  const status = String(invoice.status || "").toUpperCase();
  const pending = status === "WAITING_PAYMENT" || status === "CONFIRMING";
  if (!pending) clearCryptoQrObjectUrl();
  const amountCrypto = compactCryptoAmount(invoice.amount_crypto);
  const asset = String(invoice.asset || "");
  const memo = String(invoice.memo || "").trim();
  const txHash = String(invoice.tx_hash || "").trim();
  const reason = String(invoice.failure_reason || "").trim();
  const variance = String(invoice.payment_variance || "").toUpperCase();
  const explorerUrl = String(invoice.explorer_url || "").trim();
  const network = String(invoice.network || "").toUpperCase();
  const address = String(invoice.destination_address || "");
  const paymentUri = String(invoice.payment_uri || "").trim();
  const option = cryptoOption(network);
  const paymentRequested = Boolean(invoice.payment_requested_at);
  const directAvailable = Boolean(option?.direct_payment_available) && !paymentRequested;
  const manualFallbackPreferred = pending && !directAvailable && !paymentRequested;
  if (!reuseUiState && manualFallbackPreferred) {
    state.cryptoManualPaymentOpen = true;
  }
  const canCancel = status === "WAITING_PAYMENT" && !paymentRequested && !txHash && !invoice.detected_at;
  const confirmations = Number(invoice.confirmation_count || 0);
  const requiredConfirmations = Math.max(1, Number(invoice.required_confirmations || 1));
  const statusClass = status === "CREDITED"
    ? "is-success"
    : status === "NEEDS_REVIEW"
      ? "is-warning"
      : status === "EXPIRED" || status === "REJECTED" || status === "CANCELLED"
        ? "is-danger"
        : "is-pending";
  box.innerHTML = `
    <div class="crypto-payment-head">
      <button id="closeCryptoInvoiceBtn" class="crypto-back-btn" type="button" aria-label="بازگشت به ساخت فاکتور">‹</button>
      <div>
        <span>شماره فاکتور</span>
        <strong>#${safeText(id)}</strong>
      </div>
      <span class="crypto-payment-status ${statusClass}">${safeText(cryptoStatusLabel(status))}</span>
    </div>

    ${status === "CREDITED" ? cryptoReceiptMarkup(invoice) : `
    ${pending ? `
      <div class="crypto-countdown">
        <span>زمان باقی‌مانده برای پرداخت</span>
        <strong id="cryptoInvoiceCountdown">--:--</strong>
      </div>
    ` : ""}

    <div class="crypto-payment-amount">
      <span>مبلغ دقیق پرداخت</span>
      <div>
        <strong dir="ltr">${safeText(amountCrypto)} ${safeText(asset)}</strong>
        <button class="crypto-copy-text-btn crypto-copy-btn" data-copy="${safeText(amountCrypto)}" data-copy-label="مبلغ" type="button">کپی مبلغ</button>
      </div>
      <small>معادل شارژ: ${safeText(toman(invoice.amount_toman || 0))}</small>
    </div>

    <div class="crypto-invoice-facts">
      <div><span>نرخ قفل‌شده</span><strong>${safeText(toman(invoice.rate_toman_per_asset || 0))} / ${safeText(asset)}</strong></div>
      <div><span>زمان دریافت نرخ</span><strong>${safeText(formatFaDateTime(invoice.rate_fetched_at || invoice.created_at))}</strong></div>
      <div><span>تایید شبکه</span><strong>${toFaDigits(confirmations)} از ${toFaDigits(requiredConfirmations)}</strong></div>
      <div><span>کارمزد تقریبی</span><strong dir="ltr">~ ${safeText(compactCryptoAmount(invoice.estimated_network_fee || 0))} ${safeText(invoice.estimated_network_fee_asset || "")}</strong></div>
    </div>

    ${status === "WAITING_PAYMENT" ? `
      <div class="crypto-wallet-trust">
        <strong>پرداخت مستقیم با کیف پول</strong>
        <span>اتصال کیف پول فقط درخواست پرداخت می‌سازد؛ دبرنای طوفان رمز، عبارت بازیابی یا کلید خصوصی را نمی‌بیند. پرداخت فقط با تأیید نهایی تو داخل کیف پول ارسال می‌شود.</span>
      </div>
      <button id="cryptoDirectPayBtn" class="small-btn primary crypto-direct-pay-btn" type="button" ${directAvailable ? "" : "disabled"}>
        ${paymentRequested ? "تراکنش ارسال شده؛ منتظر تایید شبکه" : network === "TON" ? "اتصال کیف پول TON و پرداخت" : "اتصال کیف پول TRON و پرداخت"}
      </button>
      ${!directAvailable ? `<div class="crypto-direct-unavailable">${safeText(paymentRequested ? "دوباره پرداخت نکنید؛ وضعیت فاکتور خودکار به‌روزرسانی می‌شود." : option?.direct_payment_reason || "پرداخت مستقیم موقتاً در دسترس نیست؛ از QR استفاده کنید.")}</div>` : ""}
    ` : ""}

    ${pending ? `
      <details class="crypto-manual-payment">
        <summary>
          <strong>پرداخت دستی با QR و کپی آدرس</strong>
          <span>اگر کیف پول مستقیم باز نشد، از این بخش پرداخت کن.</span>
        </summary>
        <div class="crypto-manual-help">مبلغ دقیق، شبکه و آدرس مقصد را کنترل کن. برای TON اگر Memo نمایش داده شد، حتماً آن را هم بفرست.</div>
        <div class="crypto-qr-wrap">
          <img id="cryptoInvoiceQr" alt="QR پرداخت ارز دیجیتال" />
        </div>
        <div class="crypto-address-block">
          <span>آدرس مقصد • ${safeText(network === "TRON" ? "TRC20" : "TON Mainnet")}</span>
          <div>
            <code dir="ltr" title="${safeText(address)}">${safeText(shortenCryptoAddress(address))}</code>
            <button class="crypto-copy-text-btn crypto-copy-btn" data-copy="${safeText(address)}" data-copy-label="آدرس" type="button">کپی آدرس</button>
          </div>
        </div>
        ${memo ? `
          <div class="crypto-address-block">
            <span>Memo / Comment</span>
            <div>
              <code dir="ltr">${safeText(memo)}</code>
              <button class="crypto-copy-text-btn crypto-copy-btn" data-copy="${safeText(memo)}" data-copy-label="Memo" type="button">کپی Memo</button>
            </div>
          </div>
        ` : ""}
        ${paymentUri.startsWith("ton://") ? `<a class="small-btn crypto-manual-wallet-link" href="${safeText(paymentUri)}">باز کردن کیف پول TON</a>` : ""}
      </details>
    ` : txHash ? `
      <div class="crypto-address-block">
        <span>هش تراکنش</span>
        <div>
          <code dir="ltr" title="${safeText(txHash)}">${safeText(shortenCryptoAddress(txHash))}</code>
          <button class="crypto-copy-text-btn crypto-copy-btn" data-copy="${safeText(txHash)}" data-copy-label="هش" type="button">کپی هش</button>
        </div>
      </div>
    ` : ""}

    <div class="crypto-invoice-guide">
      <strong>راهنمای سریع این فاکتور</strong>
      <span>۱) همین مبلغ دقیق را پرداخت کن. ۲) فقط از شبکه <b dir="ltr">${safeText(network === "TRON" ? "TRON/TRC20" : "TON Mainnet")}</b> استفاده کن. ۳) بعد از پرداخت، سیستم خودکار بررسی می‌کند؛ ثبت هش فقط برای بررسی سریع‌تر است.</span>
    </div>

    <div class="crypto-network-warning">
      فقط از شبکه <b dir="ltr">${safeText(network === "TRON" ? "TRON (TRC20) Mainnet" : "TON Mainnet")}</b> استفاده کنید. کارمزد شبکه جدا از مبلغ فاکتور است.
    </div>

    ${variance === "OVERPAID" ? `<div class="crypto-invoice-warning">مبلغ بیشتر از فاکتور دریافت شده و در صف بررسی ادمین است.</div>` : ""}
    ${variance === "UNDERPAID" ? `<div class="crypto-invoice-warning">مبلغ پرداخت کمتر از فاکتور است و در صف بررسی ادمین قرار دارد.</div>` : ""}
    ${reason ? `<div class="crypto-invoice-warning">${safeText(reason)}</div>` : ""}

    ${status === "WAITING_PAYMENT" ? `
      <details class="crypto-tx-details crypto-tx-details-highlight">
        <summary>
          <strong>تراکنش را انجام دادی؟ هش را اینجا ثبت کن</strong>
          <span>اختیاری است، ولی بررسی پرداخت را سریع‌تر می‌کند.</span>
        </summary>
        <div class="crypto-tx-claim">
          <input id="cryptoTxHashInput" type="text" dir="ltr" value="${safeText(txHash || state.cryptoTxHashDraft || "")}" placeholder="Transaction Hash / TxID" autocomplete="off" autocapitalize="off" spellcheck="false" />
          <button id="submitCryptoTxHashBtn" class="small-btn primary crypto-submit-hash-btn" type="button">${txHash ? "به‌روزرسانی هش" : "ثبت هش تراکنش"}</button>
        </div>
        <div class="crypto-tx-claim-note">${txHash ? "هش فعلی ثبت شده؛ اگر اشتباه است، مقدار درست را جایگزین کن." : "هش را از رسید کیف پول کپی کن. بدون هش هم سیستم خودکار بررسی می‌کند."}</div>
      </details>
    ` : ""}

    <div class="crypto-payment-timeline">${cryptoTimeline(status)}</div>

    <div class="crypto-invoice-secondary-actions">
      ${explorerUrl ? `<a class="small-btn crypto-explorer-link" href="${safeText(explorerUrl)}" target="_blank" rel="noopener noreferrer">مشاهده در Explorer</a>` : ""}
      ${canCancel ? `<button id="cancelCryptoInvoiceBtn" class="small-btn danger" type="button">لغو فاکتور</button>` : ""}
    </div>

    ${pending ? `<button id="refreshCryptoInvoiceBtn" class="small-btn crypto-payment-done-btn" type="button">بررسی فوری پرداخت</button>` : ""}
    <div id="cryptoInvoiceHint" class="step-hint"></div>
    `}
  `;
  setCryptoInvoiceView(open);
  if (open) startCryptoCountdown(invoice);
  restoreCryptoInvoiceUiState(box, invoice, reuseUiState ? previousUiState : null);
  if (pending) {
    const existingQr = getEl("cryptoInvoiceQr");
    if (existingQr && state.cryptoQrObjectUrl && Number(state.cryptoQrInvoiceId || 0) === id) {
      existingQr.src = state.cryptoQrObjectUrl;
    } else {
      clearCryptoQrObjectUrl();
      apiFetchBlob(`/mini-api/crypto/deposits/${id}/qr`)
        .then((blob) => {
          const img = getEl("cryptoInvoiceQr");
          if (!img || Number(state.cryptoCurrentInvoice?.id || 0) !== id) return;
          clearCryptoQrObjectUrl();
          const objectUrl = URL.createObjectURL(blob);
          state.cryptoQrObjectUrl = objectUrl;
          state.cryptoQrInvoiceId = id;
          img.src = objectUrl;
        })
        .catch(() => {
          const qrWrap = box.querySelector(".crypto-qr-wrap");
          if (qrWrap) qrWrap.classList.add("hidden");
        });
    }
  }
  box.querySelectorAll(".crypto-copy-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const label = String(btn.getAttribute("data-copy-label") || "متن");
      copyTextToClipboard(String(btn.getAttribute("data-copy") || ""))
        .then(() => {
          setCryptoInvoiceHint(`${label} کپی شد.`, "success");
          triggerLightHaptic("success");
        })
        .catch((e) => setLocalError("cryptoInvoiceHint", e));
    });
  });
  getEl("closeCryptoInvoiceBtn")?.addEventListener("click", closeCryptoInvoiceView);
  getEl("receiptCloseCryptoInvoiceBtn")?.addEventListener("click", closeCryptoInvoiceView);
  getEl("cryptoDirectPayBtn")?.addEventListener("click", () => {
    payCryptoInvoiceDirect(id).catch((e) => setLocalError("cryptoInvoiceHint", e));
  });
  getEl("cancelCryptoInvoiceBtn")?.addEventListener("click", () => {
    cancelCryptoInvoice(id).catch((e) => setLocalError("cryptoInvoiceHint", e));
  });
  getEl("refreshCryptoInvoiceBtn")?.addEventListener("click", () => {
    refreshCryptoInvoice(id).catch((e) => setLocalError("cryptoInvoiceHint", e));
  });
  getEl("submitCryptoTxHashBtn")?.addEventListener("click", () => {
    submitCryptoTxHash(id).catch((e) => setLocalError("cryptoInvoiceHint", e));
  });
}

function drawCryptoDeposits(payload) {
  const root = getEl("cryptoDepositRequestsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items.slice(0, HISTORY_LIST_LIMIT) : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">واریز ارز دیجیتالی ثبت نشده است.</div>';
    syncCryptoActiveResume();
    return;
  }
  const activeInvoice = items.find((item) => isCryptoInvoicePending(item));
  if (activeInvoice && !isCryptoInvoicePending(state.cryptoCurrentInvoice)) {
    rememberCryptoInvoice(activeInvoice);
  } else {
    syncCryptoActiveResume();
  }
  root.innerHTML = items.map((item) => `
    <div class="item crypto-history-item" data-id="${safeText(item.id)}">
      <h3>فاکتور رمزارز #${safeText(item.id)}</h3>
      <p>وضعیت: ${safeText(cryptoStatusLabel(item.status))} | مبلغ: ${safeText(toman(item.amount_toman || 0))}</p>
      <div class="meta">${safeText(compactCryptoAmount(item.amount_crypto))} ${safeText(item.asset)} روی ${safeText(item.network)}</div>
      <div class="meta">زمان ثبت: ${safeText(formatFaDateTime(item.created_at))}</div>
      <div class="admin-item-actions">
        <button class="small-btn crypto-history-open-btn" data-id="${safeText(item.id)}" type="button">مشاهده</button>
        <button class="small-btn receipt-open-btn" data-kind="crypto_deposit" data-id="${safeText(item.id)}" type="button">رسید</button>
      </div>
    </div>
  `).join("");
  root.querySelectorAll(".crypto-history-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || 0);
      refreshCryptoInvoice(id, { scroll: true }).catch((e) => setLocalError("cryptoSubmitHint", e));
    });
  });
  root.querySelectorAll(".receipt-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openReceiptModal(String(btn.getAttribute("data-kind") || ""), Number(btn.getAttribute("data-id") || 0))
        .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });
}

async function createCryptoInvoice() {
  if (isCryptoInvoicePending(state.cryptoCurrentInvoice)) {
    renderCryptoInvoice(state.cryptoCurrentInvoice, { open: true });
    return;
  }
  const amount_toman = parsePositiveInt(getVal("cryptoAmountInput"));
  const network = String(getVal("cryptoNetworkSelect") || "").toUpperCase();
  if (!amount_toman) throw new Error("مبلغ شارژ را وارد کنید.");
  if (!network) throw new Error("شبکه پرداخت را انتخاب کنید.");
  const option = cryptoOption(network);
  if (!option) {
    throw new Error("شبکه انتخاب‌شده در تنظیمات پرداخت فعال نیست.");
  }
  setHint("cryptoSubmitHint", "در حال دریافت نرخ لحظه‌ای و صدور فاکتور...");
  try {
    const invoice = await apiFetch("/mini-api/crypto/deposits", {
      method: "POST",
      body: { amount_toman, network },
    });
    renderCryptoInvoice(invoice, { open: true });
    setHint("cryptoSubmitHint", "");
    setCryptoInvoiceHint("فاکتور صادر شد. مبلغ و شبکه را پیش از پرداخت کنترل کنید.", "success");
    triggerLightHaptic("success");
    await refreshWallet();
  } catch (err) {
    setCryptoInvoiceView(false);
    setHint("cryptoSubmitHint", localizeApiError(err?.message || err), "error");
    await refreshWallet().catch(() => {});
    if (isCryptoInvoicePending(state.cryptoCurrentInvoice)) {
      renderCryptoInvoice(state.cryptoCurrentInvoice, { open: true });
    }
    throw err;
  }
}

async function refreshCryptoInvoice(invoiceId, { scroll = false, open = true, silent = false } = {}) {
  if (state.cryptoRefreshBusy) return;
  const id = Number(invoiceId || state.cryptoCurrentInvoice?.id || 0);
  if (!id) throw new Error("فاکتور رمزارز انتخاب نشده است.");
  state.cryptoRefreshBusy = true;

  const btn = getEl("refreshCryptoInvoiceBtn");
  const originalText = btn ? String(btn.textContent || "بررسی فوری پرداخت") : "بررسی فوری پرداخت";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "در حال بررسی...";
  }

  try {
    if (!silent) setCryptoInvoiceHint("در حال بررسی شبکه...", "pending");
    const invoice = await apiFetch(`/mini-api/crypto/deposits/${id}`);
    renderCryptoInvoice(invoice, { open });
    if (scroll) {
      setDepositMode("crypto");
      getEl("cryptoInvoiceBox")?.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    if (String(invoice.status || "").toUpperCase() === "CREDITED") {
      setCryptoInvoiceHint("پرداخت تایید شد و کیف پول شارژ شد.", "success");
      triggerLightHaptic("success");
    } else if (!silent && isCryptoInvoicePending(invoice)) {
      setCryptoInvoiceHint("هنوز تراکنش تاییدشده‌ای برای این فاکتور مشاهده نشده است.", "pending");
    }
    await refreshWallet();
  } finally {
    state.cryptoRefreshBusy = false;
    const currentBtn = getEl("refreshCryptoInvoiceBtn");
    if (currentBtn) {
      currentBtn.disabled = false;
      currentBtn.textContent = originalText;
    }
  }
}

async function submitCryptoTxHash(invoiceId) {
  const id = Number(invoiceId || 0);
  const tx_hash = getVal("cryptoTxHashInput");
  if (!tx_hash) throw new Error("هش تراکنش را وارد کنید.");
  const btn = getEl("submitCryptoTxHashBtn");
  const originalText = btn ? String(btn.textContent || "ثبت هش تراکنش") : "ثبت هش تراکنش";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "در حال ثبت...";
  }
  try {
    setCryptoInvoiceHint("در حال ثبت هش تراکنش...", "pending");
    const invoice = await apiFetch(`/mini-api/crypto/deposits/${id}/tx-hash`, {
      method: "POST",
      body: { tx_hash },
    });
    state.cryptoTxHashDraft = "";
    renderCryptoInvoice(invoice);
    state.cryptoTxDetailsOpen = true;
    setCryptoInvoiceHint("هش تراکنش ثبت شد و در بررسی خودکار قرار گرفت.", "success");
  } finally {
    const currentBtn = getEl("submitCryptoTxHashBtn");
    if (currentBtn) {
      currentBtn.disabled = false;
      currentBtn.textContent = originalText;
    }
  }
}

function drawWithdrawRequests(payload) {
  const root = getEl("withdrawRequestsList");
  if (!root) return;

  const items = Array.isArray(payload?.items) ? payload.items.slice(0, HISTORY_LIST_LIMIT) : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">درخواست برداشتی ثبت نشده است.</div>';
    return;
  }

  root.innerHTML = items
    .map((w) => {
      const rejectionReason = String(w?.rejection_reason || "").trim();
      const rejectionHtml = String(w?.status || "").toUpperCase() === "REJECTED" && rejectionReason
        ? `<div class="withdraw-user-rejection-reason"><strong>دلیل رد:</strong> ${safeText(rejectionReason)}</div>`
        : "";
      return `
        <div class="item">
          <h3>برداشت #${w.id}</h3>
          <p>وضعیت: ${safeText(withdrawStatusLabel(w.status))} | مبلغ: ${toman(w.amount || 0)}</p>
          <div class="meta">زمان ثبت: ${safeText(formatFaDateTime(w.created_at))}</div>
          ${rejectionHtml}
          <div class="admin-item-actions">
            <button class="small-btn receipt-open-btn" data-kind="withdraw" data-id="${safeText(w.id)}" type="button">رسید برداشت</button>
          </div>
        </div>
      `;
    })
    .join("");

  root.querySelectorAll(".receipt-open-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      openReceiptModal(String(btn.getAttribute("data-kind") || ""), Number(btn.getAttribute("data-id") || 0))
        .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });
}

function drawWinTimeline() {
  const root = getEl("cardsWinsTimeline");
  const filterEl = getEl("winsGameFilter");
  if (!root || !filterEl) return;

  const wins = (state.walletTxs || []).filter((tx) => {
    const r = String(tx?.reason || "").toUpperCase();
    return r === "PRIZE_ROW" || r === "PRIZE_COL";
  });

  const gameIds = [...new Set(wins.map((w) => Number(w?.ref_id || 0)).filter((x) => x > 0))].sort((a, b) => b - a);
  const prev = String(filterEl.value || "all");
  filterEl.innerHTML = `<option value="all">همه بازی‌ها</option>${gameIds
    .map((gid) => `<option value="${gid}">بازی ${gameDisplayRef(gid)}</option>`)
    .join("")}`;
  if (prev && (prev === "all" || gameIds.includes(Number(prev)))) {
    filterEl.value = prev;
  }
  const selected = String(filterEl.value || "all");

  const filtered = wins
    .filter((w) => (selected === "all" ? true : Number(w?.ref_id || 0) === Number(selected)))
    .slice(0, HISTORY_LIST_LIMIT);

  if (!filtered.length) {
    root.innerHTML = '<div class="empty">بردی برای نمایش وجود ندارد.</div>';
    return;
  }

  root.innerHTML = filtered
    .map((w) => {
      const kind = winnerKindLabelByReason(String(w.reason || ""), w.game_rule || "LEGACY");
      const gid = Number(w.ref_id || 0);
      return `
        <div class="history-item clickable" data-game-id="${gid}" data-tx-id="${Number(w.id || 0)}">
          <strong>${safeText(kind)} | ${safeText(toman(w.amount || 0))}</strong>
          <div class="history-meta">
            بازی: ${gid > 0 ? `#${gid}` : "-"}<br />
            زمان: ${safeText(formatFaDateTime(w.created_at))}
          </div>
          <div class="admin-item-actions">
            <button class="small-btn receipt-open-btn" data-kind="prize" data-id="${safeText(w.id)}" type="button">رسید جایزه</button>
          </div>
          <div class="history-open-hint">برای مشاهده جزئیات برد لمس کنید</div>
        </div>
      `;
    })
    .join("");

  root.querySelectorAll(".history-item.clickable").forEach((row) => {
    row.addEventListener("click", () => {
      const gameId = Number(row.getAttribute("data-game-id") || "0");
      if (!gameId) return;
      openHistoryModalForGame(gameId, { source: "wins" }).catch((e) => renderCardsPullHint(localizeApiError(e?.message || e), "error"));
    });
  });
  root.querySelectorAll(".receipt-open-btn").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      openReceiptModal(String(btn.getAttribute("data-kind") || ""), Number(btn.getAttribute("data-id") || 0))
        .catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });
}


let walletLiveRefreshTimer = null;
let walletLiveRefreshBusy = false;

function isMiniAppVisible() {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

async function refreshWalletLiveSnapshot() {
  if (walletLiveRefreshBusy) return;
  if (!isMiniAppVisible()) return;

  walletLiveRefreshBusy = true;
  try {
    if (typeof refreshWallet === "function") {
      await refreshWallet();
    }

    // Refresh deposit lists too, so approved/pending status updates without reopen.
    if (typeof refreshDepositHistory === "function") {
      await refreshDepositHistory();
    } else if (typeof refreshDeposits === "function") {
      await refreshDeposits();
    }
  } catch (err) {
    console.warn("wallet live refresh failed:", err);
  } finally {
    walletLiveRefreshBusy = false;
  }
}

function startWalletLiveRefresh() {
  if (walletLiveRefreshTimer) return;

  // First refresh shortly after mini app loads.
  setTimeout(() => {
    refreshWalletLiveSnapshot();
  }, 1200);

  // Then keep it fresh while the mini app is open.
  walletLiveRefreshTimer = setInterval(() => {
    refreshWalletLiveSnapshot();
  }, 5000);

  window.addEventListener("focus", () => {
    refreshWalletLiveSnapshot();
  });

  document.addEventListener("visibilitychange", () => {
    if (isMiniAppVisible()) {
      refreshWalletLiveSnapshot();
    }
  });
}


async function refreshWallet() {
  const [
    balanceSettled,
    txsSettled,
    depositsSettled,
    withdrawsSettled,
    destinationsSettled,
    cryptoOptionsSettled,
    cryptoDepositsSettled,
  ] = await Promise.allSettled([
    apiFetch("/mini-api/me/wallet"),
    apiFetch(`/mini-api/me/wallet/txs?limit=${HISTORY_LIST_LIMIT}`),
    apiFetch(`/mini-api/me/deposits?limit=${HISTORY_LIST_LIMIT}`),
    apiFetch(`/mini-api/me/withdraws?limit=${HISTORY_LIST_LIMIT}`),
    apiFetch("/mini-api/deposit-destinations"),
    apiFetch("/mini-api/crypto/options"),
    apiFetch(`/mini-api/crypto/deposits?limit=${HISTORY_LIST_LIMIT}`),
  ]);

  const balance = balanceSettled.status === "fulfilled" ? balanceSettled.value : state.walletCache.balance;
  const txs = txsSettled.status === "fulfilled" ? txsSettled.value : state.walletCache.txs;
  const deposits = depositsSettled.status === "fulfilled" ? depositsSettled.value : state.walletCache.deposits;
  const withdraws = withdrawsSettled.status === "fulfilled" ? withdrawsSettled.value : state.walletCache.withdraws;
  // Payment method visibility is security-sensitive UX: never reuse stale availability.
  const destinations = destinationsSettled.status === "fulfilled"
    ? destinationsSettled.value
    : { items: [], instructions: "دریافت وضعیت کارت‌به‌کارت ناموفق بود؛ دوباره تلاش کنید." };
  const cryptoOptions = cryptoOptionsSettled.status === "fulfilled"
    ? cryptoOptionsSettled.value
    : { enabled: false, options: [] };
  const cryptoDeposits = cryptoDepositsSettled.status === "fulfilled" ? cryptoDepositsSettled.value : state.walletCache.cryptoDeposits;

  if (balanceSettled.status === "fulfilled") state.walletCache.balance = balanceSettled.value;
  if (txsSettled.status === "fulfilled") state.walletCache.txs = txsSettled.value;
  if (depositsSettled.status === "fulfilled") state.walletCache.deposits = depositsSettled.value;
  if (withdrawsSettled.status === "fulfilled") state.walletCache.withdraws = withdrawsSettled.value;
  if (destinationsSettled.status === "fulfilled") state.walletCache.destinations = destinationsSettled.value;
  if (cryptoOptionsSettled.status === "fulfilled") state.walletCache.cryptoOptions = cryptoOptionsSettled.value;
  if (cryptoDepositsSettled.status === "fulfilled") state.walletCache.cryptoDeposits = cryptoDepositsSettled.value;

  if (balance || txs) {
    drawWallet(balance || { balance: 0 }, txs || []);
    updateHeaderWallet(Number(balance?.balance || 0));
  }
  if (deposits) drawDepositRequests(deposits);
  if (withdraws) drawWithdrawRequests(withdraws);
  if (destinations) drawDepositDestinations(destinations);
  if (cryptoOptions) drawCryptoOptions(cryptoOptions);
  if (cryptoDeposits) drawCryptoDeposits(cryptoDeposits);
  drawWinTimeline();
  refreshNotifications({ silent: true }).catch(() => {});
}

function drawDepositDestinations(payload) {
  const el = getEl("depositDestinationSelect");
  const copyBtn = getEl("copyDepositCardBtn");
  if (!el) return;

  const items = Array.isArray(payload?.items) ? payload.items : [];
  state.depositDestinations = items;
  el.hidden = items.length <= 1;
  const prev = getVal("depositDestinationSelect");

  if (!items.length) {
    el.innerHTML = '<option value="">کارت مقصدی موجود نیست</option>';
    el.classList.remove("has-selection");
    if (copyBtn) copyBtn.disabled = true;
    setHint("depositDestinationHint", String(payload?.instructions || "هیچ کارت مقصد فعالی در سیستم تعریف نشده است."));
    syncDepositMethodAvailability();
    return;
  }

  el.innerHTML = items
    .map((it) => {
      const label = `${it.title} | ${ltrIsolateText(maskCard(it.card_number))}`;
      return `<option value="${safeText(it.id)}">${safeText(label)}</option>`;
    })
    .join("");

  if (prev && items.some((it) => String(it.id) === prev)) {
    el.value = prev;
  } else {
    el.value = String(items[0].id || "");
  }
  if (copyBtn) copyBtn.disabled = false;
  renderDepositDestinationHint();
  syncDepositMethodAvailability();
}

let purchaseInFlight = false;
let purchasedGameId = 0;
let walletReturnGameId = 0;

function renderGameJourney() {
  const id = Number(state.selectedGameId || 0);
  const root = getEl("gameJourney");
  if (root) root.hidden = !id;
  if (getEl("journeyGameLabel")) getEl("journeyGameLabel").textContent = id ? `مسیر بازی ${gameDisplayRef(id)}` : "";
  if (getEl("purchaseComplete")) getEl("purchaseComplete").hidden = !purchasedGameId || purchasedGameId !== id;
}

function bindGameJourney() {
  getEl("journeyGames")?.addEventListener("click", () => {
    switchToView("games");
    getEl("gamesTitle").scrollIntoView({behavior:"smooth",block:"start"});
    getEl("refreshGamesBtn").focus({preventScroll:true});
  });
  for (const id of ["journeyCards", "purchaseCards"]) getEl(id)?.addEventListener("click", () => {
    const gid = id === "purchaseCards" ? purchasedGameId : state.selectedGameId;
    openMyCardsForGame(gid).catch(err => showToast(localizeApiError(err.message), "error"));
  });
  getEl("purchaseLive")?.addEventListener("click", () => openLiveBarGame(purchasedGameId).catch(err => showToast(localizeApiError(err.message), "error")));
  getEl("journeyWallet")?.addEventListener("click", () => {
    walletReturnGameId = Number(state.selectedGameId || 0);
    selectWalletFlow("deposit");
    getEl("walletGameReturn").hidden = !walletReturnGameId;
    getEl("walletGameReturnLabel").textContent = `پس از شارژ، به بازی ${gameDisplayRef(walletReturnGameId)} برگردید؛ خرید خودکار انجام نمی‌شود.`;
    switchToView("wallet");
    getEl("walletGameReturn").scrollIntoView({behavior:"smooth",block:"start"});
  });
  getEl("walletReturnToGame")?.addEventListener("click", () => openLiveBarGame(walletReturnGameId, {buy:true}).catch(err => showToast(localizeApiError(err.message), "error")));
}

async function buySelectedGame() {
  if (purchaseInFlight) return;
  purchaseInFlight = true;
  const purchasedId = Number(state.selectedGameId || 0);
  const revision = liveSelectionRevision;
  const account = state.currentUserId;
  const stillSelected = () => liveSelectionIsCurrent(purchasedId, revision, account);
  getEl("buyCardsBtn").disabled = true;
  try {
  if (!state.selectedGameId) {
    throw new Error("ابتدا یک بازی را انتخاب کنید.");
  }
  const qty = parsePositiveInt(getVal("buyQtyInput"));
  if (!qty || qty < 1 || qty > 50) {
    throw new Error("تعداد کارت نامعتبر است.");
  }

  const unitPrice = selectedGameCardPrice();
  const totalPrice = unitPrice > 0 ? unitPrice * qty : 0;
  if (totalPrice > 0) {
    setHint("buyStatusHint", "در حال بررسی موجودی کیف پول...");
    const wallet = await apiFetch("/mini-api/me/wallet");
    const balance = Number(wallet?.balance || 0);
    state.walletCache.balance = wallet;
    updateHeaderWallet(balance);
    if (balance < totalPrice) {
      throw new Error(buyInsufficientBalanceMessage({ balance, totalPrice, qty, unitPrice }));
    }
  }

  if (!stillSelected() || isTerminalLiveStatus(liveStatus(state.gameSnapshots.get(purchasedId)))) throw new Error("بازی انتخاب‌شده تغییر کرد؛ خرید را برای بازی موردنظر دوباره بررسی کنید.");
  setHint("buyStatusHint", "در حال خرید کارت...");
  const res = await apiFetch(`/mini-api/games/${purchasedId}/buy`, {
    method: "POST",
    body: { qty, idempotency_key: idem("buy") },
  });
  await Promise.allSettled([refreshWallet(), refreshCards(), stillSelected() ? openLiveGame(purchasedId, {announce:false}) : Promise.resolve()]);
  if (!stillSelected() || isTerminalLiveStatus(liveStatus(state.gameSnapshots.get(purchasedId)))) return;
  purchasedGameId = purchasedId;
  getEl("purchaseCompleteText").textContent = `خرید ثبت شد · بازی ${gameDisplayRef(purchasedId)} · شماره خرید ${res.purchase_id}`;
  renderGameJourney();
  if (Number(state.selectedGameId) === purchasedId) {
    setHint("buyStatusHint", `خرید موفق بود. شماره خرید: ${res.purchase_id}`, "success");
    getEl("purchaseCards").focus({preventScroll:true});
  }
  } finally {
    purchaseInFlight = false;
    const snapshot = state.gameSnapshots.get(Number(state.selectedGameId));
    getEl("buyCardsBtn").disabled = liveStatus(snapshot) !== "LOBBY";
  }
}


function safeClearReceiptPreview() {
  const box = getEl("receiptPreview");
  if (box) {
    box.classList.add("hidden");
    box.innerHTML = "";
  }

  if (state?.receiptPreviewUrl) {
    try { URL.revokeObjectURL(state.receiptPreviewUrl); } catch (_) {}
    state.receiptPreviewUrl = null;
  }
}

async function prepareReceiptFileForUpload(file) {
  if (!file) throw new Error("فایل رسید را انتخاب کنید.");

  const originalSize = Number(file.size || 0);
  const type = String(file.type || "").toLowerCase();
  const name = String(file.name || "receipt");

  // PDF را تغییر نمی‌دهیم؛ فقط حجمش را کنترل می‌کنیم.
  if (type === "application/pdf" || name.toLowerCase().endsWith(".pdf")) {
    if (originalSize > 10 * 1024 * 1024) {
      throw new Error("حجم PDF زیاد است. لطفاً فایل رسید را کمتر از ۱۰ مگابایت ارسال کنید.");
    }
    return file;
  }

  if (!type.startsWith("image/")) {
    throw new Error("فقط عکس یا PDF رسید قابل قبول است.");
  }

  // عکس‌های کوچک را دست نمی‌زنیم.
  if (originalSize > 0 && originalSize <= 1024 * 1024) {
    return file;
  }

  const objectUrl = URL.createObjectURL(file);

  try {
    const img = await new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => resolve(null);
      image.src = objectUrl;
    });

    if (!img) {
      if (originalSize > 20 * 1024 * 1024) {
        throw new Error("حجم عکس رسید زیاد است. لطفاً یک اسکرین‌شات سبک‌تر ارسال کنید.");
      }
      return file;
    }

    const maxSide = 1280;
    const width = Number(img.naturalWidth || img.width || 0);
    const height = Number(img.naturalHeight || img.height || 0);

    if (!width || !height) {
      return file;
    }

    const scale = Math.min(1, maxSide / Math.max(width, height));
    const targetW = Math.max(1, Math.round(width * scale));
    const targetH = Math.max(1, Math.round(height * scale));

    const canvas = document.createElement("canvas");
    canvas.width = targetW;
    canvas.height = targetH;

    const ctx = canvas.getContext("2d");
    if (!ctx) return file;

    ctx.drawImage(img, 0, 0, targetW, targetH);

    const blob = await new Promise((resolve) => {
      canvas.toBlob(resolve, "image/jpeg", 0.72);
    });

    if (!blob || !blob.size) {
      return file;
    }

    // اگر فشرده‌سازی واقعاً بهتر نبود، همان فایل اصلی را بفرست.
    if (originalSize > 0 && blob.size >= originalSize) {
      return file;
    }

    const baseName = name.replace(/\.[^.]+$/, "") || "receipt";
    return new File([blob], `${baseName}.jpg`, { type: "image/jpeg" });
  } finally {
    try { URL.revokeObjectURL(objectUrl); } catch (_) {}
  }
}


// Keep the deposit ID across receipt-upload retries: never create a second
// payment request merely because uploading its supporting receipt failed.
// Unknown create responses intentionally fail closed until history is checked.
let pendingBankDeposit = null;
let pendingWithdrawRequest = null;

async function existingDepositHasReceipt(depositId) {
  try {
    const history = await apiFetch("/mini-api/me/deposits?limit=100");
    return (history?.items || []).some(row =>
      Number(row?.id) === Number(depositId) && row?.receipt_uploaded === true
    );
  } catch (_) {
    return false;
  }
}

async function submitDepositWithReceipt() {
  const amount = parsePositiveInt(getVal("depositAmountInput"));
  const destination_id = getVal("depositDestinationSelect") || null;
  const fileInput = getEl("depositReceiptFileInput");
  const file = fileInput?.files?.[0];

  if (!amount || amount <= 0) throw new Error("مبلغ واریز نامعتبر است.");
  if (!destination_id) throw new Error("کارت مقصد را انتخاب کنید.");
  if (!file) throw new Error("برای ثبت واریز، ابتدا عکس رسید را انتخاب کنید.");
  // This two-request API rejects files over 10 MiB even though its legacy
  // error text says 50 MiB. Enforce the real per-route limit here.
  if (Number(file.size || 0) > 10 * 1024 * 1024)
    throw new Error("حجم رسید بیشتر از ۱۰ مگابایت است. عکس کوچک‌تری انتخاب کنید.");

  if (pendingBankDeposit &&
      (pendingBankDeposit.amount !== amount ||
       pendingBankDeposit.destination_id !== destination_id)) {
    throw new Error("درخواست قبلی هنوز در حال پیگیری است. مبلغ و کارت مقصد را تغییر ندهید؛ ابتدا رسید همان درخواست را ارسال کنید.");
  }
  if (!pendingBankDeposit) {
    pendingBankDeposit = { amount, destination_id, depositId: 0,
                           creationStarted: false, uploadAttempted: false };
  }
  if (!pendingBankDeposit.creationStarted) {
    pendingBankDeposit.creationStarted = true;
    setHint("depositSubmitHint", "در حال ثبت واریزی...");
    let created;
    try {
      created = await apiFetch("/mini-api/deposits", {
        method: "POST", body: { amount, destination_id },
      });
    } catch (error) {
      // The server might have committed before the response was lost.
      throw new Error("وضعیت ثبت واریز مشخص نیست. پیش از تلاش دوباره، «پیگیری و تاریخچه پول» را بررسی کنید تا درخواست تکراری ثبت نشود.");
    }
    pendingBankDeposit.depositId = Number(created?.id || 0);
  }
  const depositId = pendingBankDeposit.depositId;
  if (!depositId) throw new Error("شناسه درخواست واریز مشخص نیست. تاریخچه را بررسی کنید و درخواست تازه ثبت نکنید.");

  let receiptUploaded = pendingBankDeposit.uploadAttempted &&
    await existingDepositHasReceipt(depositId);
  if (!receiptUploaded) {
    setHint("depositSubmitHint", "در حال ارسال رسید برای درخواست #{id}...".replace("{id}", String(depositId)));
    const formData = new FormData();
    formData.append("receipt", file, file.name || "receipt.jpg");
    pendingBankDeposit.uploadAttempted = true;
    try {
      await apiFetch(`/mini-api/deposits/${depositId}/receipt`, {
        method: "POST", body: formData,
      });
      receiptUploaded = true;
    } catch (error) {
      receiptUploaded = await existingDepositHasReceipt(depositId);
      if (!receiptUploaded) {
        throw new Error("درخواست واریز #{id} ساخته شده، ولی رسید ارسال نشده است. همین دکمه را دوباره بزنید تا فقط رسید همان درخواست ارسال شود.".replace("{id}", String(depositId)));
      }
    }
  }

  pendingBankDeposit = null;
  if (fileInput) fileInput.value = "";
  setVal("depositAmountInput", "");
  if (typeof clearReceiptPreview === "function") clearReceiptPreview();
  else if (typeof safeClearReceiptPreview === "function") safeClearReceiptPreview();
  setHint("depositSubmitHint",
    "درخواست {id} و عکس رسید ثبت شد. در انتظار بررسی.".replace("{id}", String(toFaDigits(depositId))), "success");
  await Promise.allSettled([
    refreshWallet(),
    typeof refreshDepositHistory === "function" ? refreshDepositHistory() : Promise.resolve(),
    typeof refreshDeposits === "function" ? refreshDeposits() : Promise.resolve(),
  ]);
}

async function createWithdraw() {
  const amount = parsePositiveInt(getVal("withdrawAmountInput"));
  const full_name = getVal("withdrawFullNameInput");
  const ibanRaw = toEnglishDigits(getVal("withdrawIbanInput")).replace(/\s+/g, "").toUpperCase();
  const iban = ibanRaw || null;
  const card_number = toEnglishDigits(getVal("withdrawCardInput")).replace(/\D/g, "").slice(0, 16);
  const account_number_raw = toEnglishDigits(getVal("withdrawAccountInput")).replace(/[^\d]/g, "").slice(0, 20);
  const account_number = account_number_raw || null;

  if (!amount || amount <= 0) throw new Error("مبلغ برداشت نامعتبر است.");
  if (!full_name) throw new Error("نام و نام خانوادگی الزامی است.");
  if (card_number.length !== 16) throw new Error("شماره کارت را کامل بنویسید. ۱۶ رقم است.");

  const signature = JSON.stringify({amount, full_name, iban, card_number, account_number});
  if (pendingWithdrawRequest) {
    throw new Error(pendingWithdrawRequest.signature === signature
      ? "یک درخواست برداشت با نتیجه نامشخص وجود دارد. ابتدا تاریخچه را بررسی کنید؛ ارسال مجدد از این فرم مسدود است." : "اطلاعات برداشت را در حین بررسی درخواست قبلی تغییر ندهید. ابتدا وضعیت درخواست قبلی را بررسی کنید.");
  }
  // The backend's idempotency mechanism is a recent-PENDING match, not a
  // durable unique-key guarantee. A lost response must NEVER auto-retry.
  pendingWithdrawRequest = {signature, key: idem("withdraw")};
  setHint("withdrawSubmitHint", "در حال ثبت برداشت...");
  let res;
  try {
    res = await apiFetch("/mini-api/withdraws", {
      method: "POST",
      body: {amount, full_name, iban, card_number, account_number,
             idempotency_key: pendingWithdrawRequest.key},
    });
  } catch (error) {
    throw new Error("وضعیت ثبت برداشت مشخص نیست. پیش از تلاش دوباره، تاریخچه برداشت را بررسی کنید؛ درخواست تازه نفرستید.");
  }
  pendingWithdrawRequest = null;
  setVal("withdrawAmountInput", "");
  setVal("withdrawFullNameInput", "");
  setVal("withdrawIbanInput", "");
  setVal("withdrawCardInput", "");
  setVal("withdrawAccountInput", "");
  renderWithdrawPreview();
  setHint("withdrawSubmitHint",
    "درخواست {id} ثبت شد. در انتظار بررسی.".replace("{id}", String(toFaDigits(res.id))), "success");
  await refreshWallet();
}

function selectedAdminGameId() {
  return Number(state.admin?.selectedGameId || 0);
}

function getAdminGameById(gameId) {
  const gid = Number(gameId || 0);
  if (!gid) return null;
  const mp = state.admin?.gamesById;
  if (!mp || typeof mp.get !== "function") return null;
  return mp.get(gid) || null;
}


function adminLiveLinkForGame(gameId) {
  const gid = Number(gameId || state.admin?.selectedGameId || 0);
  if (!gid) return "";
  const g = getAdminGameById(gid);
  return String(
    g?.live_link_url ||
      g?.live_url ||
      g?.live_link ||
      state.admin?.liveLinksByGame?.get(gid) ||
      ""
  ).trim();
}

function updateAdminCreateGroupVisibility() {
  const isSuper = Boolean(state.admin?.isSuper);
  const input = getEl("adminCreateGroupIdInput");
  const hint = getEl("adminCreateGroupHint");
  const label = getEl("adminCreateGroupLabel");

  const targets = new Set();
  [input, hint, label].forEach((el) => {
    if (!el) return;
    targets.add(el.closest(".form-field") || el.closest(".field") || el.parentElement || el);
  });

  targets.forEach((el) => {
    if (!el) return;
    el.classList.toggle("hidden", !isSuper);
    el.classList.toggle("admin-super-only-field", true);
  });

  if (input) {
    input.readOnly = !isSuper;
    input.disabled = !isSuper;
  }
}

function resetAdminCreateState() {
  state.admin.create = {
    groupId: null,
    topics: [],
    enforceTopic: false,
    selectedTopicId: null,
  };
}

function setAdminCreateTopic(topicId, { silent = false } = {}) {
  const create = state.admin?.create || {};
  const normalized = Number(topicId || 0);
  create.selectedTopicId = normalized > 0 ? Math.trunc(normalized) : null;
  state.admin.create = create;
  setVal("adminCreateTopicIdInput", create.selectedTopicId == null ? "" : String(create.selectedTopicId));

  const root = getEl("adminCreateTopics");
  if (root) {
    root.querySelectorAll(".topic-chip").forEach((btn) => {
      const tid = Number(btn.getAttribute("data-topic-id") || "0");
      btn.classList.toggle("active", create.selectedTopicId != null && tid === create.selectedTopicId);
    });
  }

  if (!silent && create.selectedTopicId != null) {
    const selected = Array.isArray(create.topics)
      ? create.topics.find((it) => Number(it?.topic_id || 0) === Number(create.selectedTopicId))
      : null;
    if (selected) {
      setHint("adminCreateHintMsg", `تاپیک ${adminCreateTopicTitle(selected)} انتخاب شد.`, "success");
    }
  }
}

function renderAdminCreateTopics() {
  const root = getEl("adminCreateTopics");
  if (!root) return;

  const topics = Array.isArray(state.admin?.create?.topics) ? state.admin.create.topics : [];
  if (!topics.length) {
    root.innerHTML = '<div class="empty">تاپیک‌های بازی در تنظیمات ربات تعریف نشده‌اند.</div>';
    setAdminCreateTopic(null, { silent: true });
    return;
  }

  root.innerHTML = topics
    .map((it) => {
      const tid = Number(it?.topic_id || 0);
      const title = safeText(adminCreateTopicTitle(it));
      return `<button class="price-chip topic-chip" type="button" data-topic-id="${tid}">${title}</button>`;
    })
    .join("");

  root.querySelectorAll(".topic-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tid = Number(btn.getAttribute("data-topic-id") || "0");
      if (!tid) return;
      setAdminCreateTopic(tid);
    });
  });

  const hasCurrent = topics.some((it) => Number(it?.topic_id || 0) === Number(state.admin.create.selectedTopicId || 0));
  if (state.admin.create.selectedTopicId == null || !hasCurrent) {
    setAdminCreateTopic(Number(topics[0]?.topic_id || 0), { silent: true });
  } else {
    setAdminCreateTopic(state.admin.create.selectedTopicId, { silent: true });
  }
}

async function refreshAdminCreateOptions() {
  if (!state.admin.enabled) return;

  const out = await apiFetch("/mini-api/admin/games/create-options");
  const groupId = parseIntegerStrict(out?.group_id);
  const topics = Array.isArray(out?.topics) ? out.topics : [];
  const enforceTopic = Boolean(out?.enforce_topic);

  state.admin.create.groupId = groupId;
  state.admin.create.topics = topics;
  state.admin.create.enforceTopic = enforceTopic;

  const groupInput = getEl("adminCreateGroupIdInput");
  if (groupId != null) {
    setVal("adminCreateGroupIdInput", String(groupId));
    if (groupInput) groupInput.setAttribute("readonly", "readonly");
  } else {
    if (!getVal("adminCreateGroupIdInput")) {
      setVal("adminCreateGroupIdInput", "");
    }
    if (groupInput) groupInput.removeAttribute("readonly");
  }

  const groupHint = getEl("adminCreateGroupHint");
  if (groupHint) {
    groupHint.textContent =
      groupId != null
        ? `گروه مقصد از تنظیمات ربات دریافت شد: ${groupId}`
        : "گروه مقصد در تنظیمات بک‌اند ثبت نشده است.";
  }

  renderAdminCreateTopics();
  updateAdminCreateGroupVisibility();
}

function syncAdminCreateFormFromGame(gameId) {
  const g = getAdminGameById(gameId);
  if (!g) return;
  setVal("adminCreateGroupIdInput", String(g.tg_group_id || ""));
  setAdminCreateTopic(g.tg_topic_id == null ? null : Number(g.tg_topic_id), { silent: true });
  setVal("adminCreateCardPriceInput", String(g.card_price || ""));
  const ratePercent = Number(g.commission_rate ?? 0.10) * 100;
  setVal("adminCreateCommissionInput", String(Number.isFinite(ratePercent) ? ratePercent : 10));
}

let adminWorkspace = "overview";
const ADMIN_WORKSPACES = new Set(["overview", "games", "finance", "users", "monitoring", "super"]);

function syncAdminWorkspaceAccess() {
  const root = getEl("view-admin");
  if (!root) return;
  const allowed = Boolean(state.authReady && state.admin.enabled);
  const canSuper = allowed && Boolean(state.admin.canManageSuperSettings);
  if (!allowed || (adminWorkspace === "super" && !canSuper)) adminWorkspace = "overview";
  const nav = getEl("adminWorkspaceNav");
  if (nav) nav.hidden = !allowed;
  for (const button of root.querySelectorAll("[data-admin-category]")) {
    const category = button.dataset.adminCategory;
    button.hidden = category === "super" && !canSuper;
    button.setAttribute("aria-pressed", String(allowed && category === adminWorkspace));
  }
  for (const panel of root.querySelectorAll("[data-admin-workspace]")) {
    panel.hidden = !allowed || panel.dataset.adminWorkspace !== adminWorkspace ||
      (panel.dataset.adminWorkspace === "super" && !canSuper);
  }
  getEl("superAdminSection")?.classList.toggle("hidden", !canSuper);
  getEl("adminOpsSuperJump")?.classList.toggle("hidden", !canSuper);
}

function showAdminWorkspace(category) {
  if (!state.authReady || !state.admin.enabled || !ADMIN_WORKSPACES.has(category) ||
      (category === "super" && !state.admin.canManageSuperSettings)) return false;
  adminWorkspace = category;
  syncAdminWorkspaceAccess();
  return true;
}

const ADMIN_QUICK_TARGETS_V2 = {
  adminOpsDashboard: null,
  adminGamesList: "MANUAL",
  adminDrawModeShell: "MANUAL",
  adminAutopilotList: "AUTO",
  adminDepositsList: null,
  adminWithdrawsList: null,
  adminCryptoDepositsList: null,
  adminUsersSearchInput: null,
  adminRiskAlertsList: null,
  adminAuditLogsList: null,
  superAdminSection: null,
};

function jumpToAdminSectionV2(id) {
  if (!state.admin.enabled) return;
  if (!Object.prototype.hasOwnProperty.call(ADMIN_QUICK_TARGETS_V2, id)) return;
  if (id === "superAdminSection" && !state.admin.canManageSuperSettings) return;
  const mode = ADMIN_QUICK_TARGETS_V2[id];
  const target = getEl(id);
  if (!target) {
    showToast("این بخش در نسخه فعلی در دسترس نیست.", "error");
    return;
  }
  const workspace = target.closest("[data-admin-workspace]");
  if (!workspace || !showAdminWorkspace(workspace.dataset.adminWorkspace)) return;
  if (mode) setAdminGameMode(mode);
  const details = target.closest("details");
  if (details) details.open = true;
  const surface = details || target.closest(".cards-box") || target;
  surface.scrollIntoView({ behavior: "smooth", block: "start" });
}


function showSuperAdminPanelV13(panelId, options = {}) {
  if (!state.admin?.canManageSuperSettings) return false;
  const root = getEl("superAdminSection");
  if (!root) return false;
  const tabs = Array.from(root.querySelectorAll("[data-super-panel-tab]"));
  const panels = Array.from(root.querySelectorAll("[data-super-panel]"));
  if (!panels.some((panel) => panel.id === panelId) || !showAdminWorkspace("super")) return false;
  root.open = true;
  for (const panel of panels) panel.hidden = panel.id !== panelId;
  let selected = null;
  for (const tab of tabs) {
    const active = tab.getAttribute("data-super-panel-tab") === panelId;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    if (active) selected = tab;
  }
  if (options.focusTab && selected) selected.focus();
  return true;
}

function wireAdminQuickNavigationV2() {
  document.querySelectorAll("[data-admin-jump]").forEach((button) => {
    button.addEventListener("click", () => {
      jumpToAdminSectionV2(button.getAttribute("data-admin-jump") || "");
    });
  });
  document.querySelectorAll("[data-super-panel-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      showSuperAdminPanelV13(tab.getAttribute("data-super-panel-tab") || "");
    });
    tab.addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      const tabs = Array.from(document.querySelectorAll("[data-super-panel-tab]"));
      const index = tabs.indexOf(tab);
      if (index < 0) return;
      event.preventDefault();
      let next = index;
      if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      else next = (index + ((event.key === "ArrowLeft" || event.key === "ArrowDown") ? 1 : -1) + tabs.length) % tabs.length;
      showSuperAdminPanelV13(tabs[next].getAttribute("data-super-panel-tab") || "", { focusTab: true });
    });
  });
  document.querySelectorAll("[data-super-open]").forEach((button) => {
    button.addEventListener("click", () => {
      showSuperAdminPanelV13(button.getAttribute("data-super-open") || "");
    });
  });
  document.querySelectorAll("[data-super-target]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!state.admin?.canManageSuperSettings) return;
      const id = button.getAttribute("data-super-target") || "";
      if (!["superCryptoWalletSection", "superBankCardsSection", "superAdminFilterInput"].includes(id)) return;
      const target = getEl(id);
      if (!target) return;
      const panel = target.closest("[data-super-panel]");
      if (panel) showSuperAdminPanelV13(panel.id);
      if (target.matches("details")) target.open = true;
      const innerDetails = target.closest("details");
      if (innerDetails) innerDetails.open = true;
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      if (id === "superAdminFilterInput") target.focus();
    });
  });
}

function syncAdminSelectedGameListV2() {
  const selected = Number(state.admin?.selectedGameId || 0);
  const root = getEl("adminGamesList");
  if (!root) return;
  root.querySelectorAll(".admin-game-list-item-v2").forEach((item) => {
    const gid = Number(item.getAttribute("data-game-id") || 0);
    const active = gid > 0 && gid === selected;
    item.classList.toggle("is-selected", active);
    const button = item.querySelector(".admin-select-game-btn");
    if (button) {
      button.textContent = active ? "انتخاب‌شده" : "انتخاب بازی";
      button.setAttribute("aria-pressed", String(active));
    }
  });
}

function setAdminSelectedGame(gameId, statusText = "") {
  state.admin.selectedGameId = Number(gameId || 0);
  syncAdminSelectedGameListV2();
  const meta = getEl("adminSelectedGameMeta");
  if (!meta) return;
  if (!state.admin.selectedGameId) {
    meta.textContent = "هیچ بازی انتخاب نشده";
    updateAdminActionButtons();
    return;
  }
  meta.textContent = statusText
    ? `بازی #${state.admin.selectedGameId} | ${statusText}`
    : `بازی #${state.admin.selectedGameId}`;
  syncAdminCreateFormFromGame(state.admin.selectedGameId);
  updateAdminActionButtons();
  openLiveGame(state.admin.selectedGameId, { announce: false }).catch((err) => console.warn("[mini] admin game snapshot hydrate failed", err));
  refreshAdminAutoDraw(state.admin.selectedGameId).catch((err) => console.warn("[mini] auto draw state failed", err));
}

function updateAdminActionButtons() {
  const gid = Number(state.admin?.selectedGameId || 0);
  const g = gid ? getAdminGameById(gid) : null;
  const status = String(g?.status || "").toUpperCase();
  const canManage = g?.can_manage !== false;
  const gatedActions = new Set([
    "adminStartBtn", "adminCloseLobbyBtn", "adminCallBtn", "adminUndoBtn",
    "adminDrawModeManualBtn", "adminDrawModeAutoBtn",
    "adminAutoDrawPauseBtn", "adminAutoDrawResumeBtn",
    "adminSendLiveBtn", "adminClearLiveBtn", "adminSetLiveBtn",
  ]);

  const setBtn = (id, enabled, title) => {
    const btn = getEl(id);
    if (!btn) return;
    const allowed = Boolean(enabled) && (canManage || !gatedActions.has(id));
    btn.disabled = !allowed;
    btn.classList.toggle("is-disabled", !allowed);
    const hint = !canManage && gatedActions.has(id)
      ? "شما مجوز مدیریت این بازی را ندارید."
      : title;
    if (hint) btn.setAttribute("title", hint);
    else btn.removeAttribute("title");
  };

  const hasGame = gid > 0;
  const isLobby = status === "LOBBY";
  const isRunning = status === "RUNNING";
  const autoDraw = state.admin?.autoDrawByGame?.get(gid) || null;
  const autoStatus = String(autoDraw?.auto_status || autoDraw?.status || "STOPPED").toUpperCase();
  const drawMode = String(autoDraw?.draw_mode || "").toUpperCase();
  const drawLocked = Boolean(autoDraw?.locked);
  const validDrawMode = drawMode === "MANUAL" || drawMode === "AUTO";

  const hasLiveLink = Boolean(adminLiveLinkForGame(gid));

  setBtn("adminStartBtn", hasGame && isLobby && validDrawMode, !validDrawMode ? "قبل از شروع، حالت اعلام عدد را انتخاب کنید." : "شروع فقط برای بازی در لابی فعال است.");
  setBtn("adminCloseLobbyBtn", hasGame && isLobby, hasGame ? "لغو فقط پیش از شروع بازی مجاز است." : "ابتدا بازی را انتخاب کنید.");
  setBtn("adminCallBtn", hasGame && isRunning && drawMode === "MANUAL", drawMode === "AUTO" ? "این بازی روی حالت خودکار قفل شده است." : "اعلام عدد فقط برای بازی دستی در حال اجرا مجاز است.");
  setBtn("adminUndoBtn", hasGame && isRunning && drawMode === "MANUAL", drawMode === "AUTO" ? "Undo در بازی خودکار قفل‌شده مجاز نیست." : "حذف آخرین عدد فقط برای بازی دستی در حال اجرا مجاز است.");
  setBtn("adminDrawModeManualBtn", hasGame && isLobby && !drawLocked, "حالت دستی فقط پیش از شروع قابل انتخاب است.");
  setBtn("adminDrawModeAutoBtn", hasGame && isLobby && !drawLocked, "حالت خودکار و فاصله فقط پیش از شروع قابل انتخاب است.");
  setBtn("adminAutoDrawPauseBtn", hasGame && isRunning && drawMode === "AUTO" && autoStatus === "RUNNING", "توقف موقت حالت خودکار؛ ترتیب اعداد تغییر نمی‌کند.");
  setBtn("adminAutoDrawResumeBtn", hasGame && isRunning && drawMode === "AUTO" && autoStatus === "PAUSED", "ادامه همان ترتیب قفل‌شده.");

  const intervalEl = getEl("adminAutoDrawInterval");
  if (intervalEl) intervalEl.disabled = !(hasGame && isLobby && !drawLocked && canManage);
  setBtn("adminSendLiveBtn", hasGame && hasLiveLink, hasLiveLink ? "ارسال لینک لایو به خریداران کارت همین بازی." : "ابتدا لینک لایو را ثبت کنید.");
  setBtn("adminClearLiveBtn", hasGame && hasLiveLink, hasLiveLink ? "حذف لینک لایو ثبت‌شده برای این بازی." : "لینک لایو ثبت نشده است.");
  setBtn("adminSetLiveBtn", hasGame, hasGame ? "ثبت یا ویرایش لینک پخش زنده همین بازی." : "ابتدا بازی را انتخاب کنید.");
}

function requireAdminGameStatus(allowedStatuses, actionLabel) {
  const gid = requireAdminSelectedGame();
  const g = getAdminGameById(gid);
  const status = String(g?.status || "").toUpperCase();
  const allowed = new Set((allowedStatuses || []).map((x) => String(x).toUpperCase()));
  if (allowed.size && !allowed.has(status)) {
    const current = status ? statusLabel(status) : "نامشخص";
    throw new Error(`${actionLabel} برای وضعیت فعلی بازی مجاز نیست. وضعیت فعلی: ${current}`);
  }
  return { gid, game: g, status };
}


async function refreshAdminBootstrap() {
  try {
    const me = await apiFetch("/mini-api/admin/me");
    state.admin.enabled = Boolean(me?.is_admin);
    state.admin.isSuper = Boolean(me?.is_super_admin);
    state.admin.canManageSuperSettings = Boolean(me?.can_manage_super_settings);
    state.admin.roles = Array.isArray(me?.roles) ? me.roles : [];
    state.admin.ownTgUserId = Number(me?.tg_user_id || 0);
    updateHeaderRoleBadge();
    setAdminNavVisible(state.admin.enabled);
    const roleEl = getEl("adminRoleText");
    if (roleEl) roleEl.textContent = adminRoleBadgeText();
    const superSection = getEl("superAdminSection");
    if (superSection) superSection.classList.toggle("hidden", !state.admin.canManageSuperSettings);
    getEl("adminOpsSuperJump")?.classList.toggle("hidden", !state.admin.canManageSuperSettings);
    updateAdminCreateGroupVisibility();
    if (state.admin.enabled) {
      await Promise.allSettled([refreshAdminCreateOptions(), refreshAdminPanel()]);
      subscribeAdminSocket();
    }
  } catch (err) {
    state.admin.enabled = false;
    state.admin.isSuper = false;
    state.admin.canManageSuperSettings = false;
    state.admin.roles = [];
    state.admin.ownTgUserId = 0;
    updateHeaderRoleBadge();
    state.admin.cryptoSettings = null;
    state.admin.selectedGameId = 0;
    state.admin.gamesById = new Map();
    state.admin.autoDrawByGame = new Map();
    state.admin.users.selectedTgUserId = 0;
    state.admin.users.lastQuery = "";
    state.admin.users.reportMode = "none";
    state.admin.users.recentIds = [];
    state.admin.superAdminsCache = [];
    renderAdminUsersRecent();
    state.admin.users.profile = null;
    resetAdminCreateState();
    renderAdminCreateTopics();
    setHint("adminCreateHintMsg", "");
    const roleEl = getEl("adminRoleText");
    if (roleEl) roleEl.textContent = "دسترسی ادمین فعال نیست.";
    setAdminNavVisible(false);
    console.warn("[mini] admin bootstrap failed", err);
  }
}

// System-generated game clocks use server-authored schedule values. The
// client never starts/ends games or calls numbers when the timer reaches zero.
let systemGameClockTicker = null;
let systemGameClockLastSync = 0;
let systemGameClockRows = [];
const systemLobbyClosePending = new Set();
let systemGameClockRuntimeReady = false;
let systemGameDrawWorkerReady = false;
let systemGameClockOffsetMs = 0;
let systemClockRefreshSequence = 0;
let autopilotMaintenanceRuntime = null;
let autopilotMaintenanceBusy = false;
let autopilotMaintenanceEpoch = 0;

function systemGameClockView(game, now = Date.now() + systemGameClockOffsetMs) {
  const status = String(game.status || "").toUpperCase();
  const scheduled = parseApiDate(game.scheduled_start_at).getTime();
  const interval = Math.max(0, Number(game.draw_interval_seconds || 0));
  if (status === "RUNNING") {
    if (game.draw_mode === "MANUAL") return { kind: "running", label: "شماره‌خوان دستی", secs: null };
    if (!systemGameDrawWorkerReady) return { kind: "waiting", label: "شماره‌خوان سرور غیرفعال است", secs: null };
    return { kind: "running", label: interval ? "در حال اعلام اعداد • هر " + toFaDigits(interval) + " ثانیه" : "بازی در حال اجرا", secs: null };
  }
  if (status !== "LOBBY") return { kind: "ended", label: "پایان یافته", secs: null };
  if (autopilotMaintenanceRuntime?.maintenance_paused === true) return { kind: "waiting", label: "توقف موقت زمان‌بند برای تعمیرات", secs: null };
  if (!systemGameClockRuntimeReady) return { kind: "waiting", label: "زمان‌بند خودکار غیرفعال است", secs: null };
  if (!Number.isFinite(scheduled)) return { kind: "waiting", label: "در انتظار حداقل بازیکن", secs: null };
  if (!game.countdown_enabled) return { kind: "waiting", label: "در انتظار آمادگی بازی", secs: null };
  const remaining = Math.max(0, Math.ceil((scheduled - now) / 1000));
  return remaining > 0
    ? { kind: remaining <= 10 ? "urgent" : "counting", label: "زمان تا شروع", secs: remaining }
    : { kind: "pending", label: "زمان شروع رسیده • در انتظار تأیید سرور", secs: 0 };
}

function canCloseSystemLobby(game) {
  return Boolean(game?.can_manage === true &&
    String(game.execution_source || "").toUpperCase() === "SYSTEM" &&
    String(game.status || "").toUpperCase() === "LOBBY" &&
    Number.isSafeInteger(Number(game.id)) && Number(game.id) > 0);
}

async function closeSystemLobby(gid) {
  const game = systemGameClockRows.find(row => Number(row.id) === gid);
  if (!canCloseSystemLobby(game) || systemLobbyClosePending.has(gid)) return;
  const rawReason = window.prompt("علت عمومی لغو بازی خودکار #" + gid + " (در گروه منتشر می‌شود؛ بدون اطلاعات شخصی):");
  if (rawReason == null) return;
  const reason = rawReason.trim();
  if (reason.length < 3 || reason.length > 200) {
    showToast("علت لغو باید بین ۳ تا ۲۰۰ کاراکتر باشد.", "error");
    return;
  }
  const estimate = toman(Number(game.sold_amount || 0));
  if (!window.confirm("لغو بازی خودکار #" + gid + "؟\nمبلغ فروش فعلی: " +
      estimate + "\nتمام خریدهای ثبت‌شده تا لحظه لغو طبق محاسبه سرور بازپرداخت می‌شوند.\nاگر سطح فعال باشد، بازی بعدی ممکن است خودکار ساخته شود.")) return;
  systemLobbyClosePending.add(gid);
  renderSystemGameClocks();
  try {
    const out = await apiFetch("/mini-api/admin/games/" + gid + "/close-lobby", {
      method: "POST",
      body: { cancel_reason: reason, idempotency_key: idem("mini_system_close_lobby") },
    });
    if (out?.ok !== true || String(out?.game?.status || "").toUpperCase() !== "ENDED") {
      throw new Error("لغو بازی توسط سرور تأیید نشد.");
    }
    systemGameClockRows = systemGameClockRows.filter(row => Number(row.id) !== gid);
    const st = out.refund_notify || {};
    const reported = st.refund_total;
    if (typeof reported !== "number" || reported < Number(game.sold_amount || 0)) {
      showToast("لغو بازی تأیید شد؛ جزئیات بازپرداخت باید در گزارش مالی بررسی شود.", "error");
    } else if (st.notification_status_unknown === true) {
      showToast("لغو و بازپرداخت ثبت شد؛ وضعیت ارسال اعلان نامشخص است. گزارش را بررسی کنید.", "error");
    } else {
      showToast("بازی لغو شد؛ بازپرداخت گزارش‌شده: " + toman(reported) +
        " | اعلان ناموفق: " + Number(st.notify_failed || 0), "success");
    }
  } catch (err) {
    showToast(localizeApiError(err?.message || err), "error");
  } finally {
    // Reconcile after an ambiguous failure before allowing another operation.
    await Promise.allSettled([refreshSystemGameClocks(), refreshAdminGames(), refreshWallet(), refreshCards({ silent: true })]);
    systemLobbyClosePending.delete(gid);
    renderSystemGameClocks();
  }
}

function renderSystemGameClocks() {
  const root = getEl("adminSystemGameClocks");
  if (!root) return;
  if (!root.dataset.systemCloseBound) {
    root.dataset.systemCloseBound = "1";
    root.addEventListener("click", (ev) => {
      const btn = ev.target?.closest?.("[data-system-close]");
      if (!btn || btn.disabled) return;
      closeSystemLobby(Number(btn.dataset.systemClose)).catch(err => showToast(localizeApiError(err?.message || err), "error"));
    });
  }
  // A one-second timer must not destroy the button a manager is pressing.
  // Rebuild only for server-data/permission changes or a pending close.
  const signature = JSON.stringify([
    systemGameClockRows, systemGameClockRuntimeReady, systemGameDrawWorkerReady,
    [...systemLobbyClosePending].sort((a, b) => a - b),
  ]);
  if (!systemGameClockRows.length) {
    if (root.dataset.systemClockSignature !== signature) {
      root.innerHTML = '<div class="empty">فعلاً بازی سیستمی فعالی وجود ندارد.</div>';
      root.dataset.systemClockSignature = signature;
    }
    return;
  }
  const clockView = (game) => {
    const view = systemGameClockView(game);
    const total = Math.max(5, Number(game.countdown_seconds || 30));
    const frac = view.secs == null ? 0 : Math.max(0, Math.min(100, view.secs / total * 100));
    const digits = view.secs == null ? "—:—" :
      toFaDigits(String(Math.floor(view.secs / 60)).padStart(2, "0") + ":" + String(view.secs % 60).padStart(2, "0"));
    return { view, frac, digits };
  };
  if (root.dataset.systemClockSignature === signature) {
    const cards = root.querySelectorAll("[data-system-clock-id]");
    if (cards.length === systemGameClockRows.length) {
      cards.forEach((card, index) => {
        const { view, frac, digits } = clockView(systemGameClockRows[index]);
        card.className = "system-clock-card system-clock-" + view.kind;
        card.querySelector(".system-clock-status").textContent = view.label;
        card.querySelector(".system-clock-digits").textContent = digits;
        card.querySelector(".system-clock-fill").style.width = frac.toFixed(1) + "%";
      });
      return;
    }
  }
  root.dataset.systemClockSignature = signature;
  root.innerHTML = systemGameClockRows.map((game) => {
    const { view, frac, digits } = clockView(game);
    const gid = Number(game.id || 0);
    return '<div class="system-clock-card system-clock-' + view.kind + '" data-system-clock-id="' + gid + '">' +
      '<div class="system-clock-card-head"><strong>' + safeText(autopilotLevelLabel(game.game_level)) + ' • بازی ' + safeText(game.display_code || toFaDigits(gid)) +
      '</strong><span class="system-clock-status">' + safeText(view.label) + '</span></div>' +
      '<div class="system-clock-digits" role="timer" aria-label="شمارش معکوس شروع">' + safeText(digits) + '</div>' +
      '<div class="system-clock-track"><div class="system-clock-fill" style="width:' + frac.toFixed(1) + '%"></div></div>' +
      '<div class="system-clock-foot"><span>قیمت کارت: ' + safeText(toman(game.card_price || 0)) + '</span>' +
      '<span>' + (systemGameClockRuntimeReady ? "زمان‌بندی فعال" : "وضعیت زمان‌بند: غیرفعال یا نامشخص") + '</span></div>' +
      (canCloseSystemLobby(game) ? '<div class="admin-item-actions"><span class="meta">فروش فعلی: ' +
        safeText(toman(Number(game.sold_amount || 0))) + '</span><button type="button" class="small-btn" data-system-close="' +
        gid + '"' + (systemLobbyClosePending.has(gid) ? ' disabled' : '') + '>' +
        (systemLobbyClosePending.has(gid) ? "در حال بررسی..." : "لغو بازی و بازپرداخت") + '</button></div>' : '') + '</div>';
  }).join("");
}

const autopilotCheckLabels = {
  level_enabled: "فعال‌بودن سطح",
  runtime_enabled: "فعال‌بودن زمان‌بند سیستم",
  maintenance_clear: "عدم توقف زمان‌بند برای تعمیرات",
  auto_draw_worker: "روشن‌بودن شماره‌خوان",
  group_configured: "گروه تلگرام",
  topic_configured: "تاپیک سطح",
  system_user_valid: "حساب سیستمی معتبر",
  card_price_valid: "قیمت کارت",
  scheduler_auto: "ساخت خودکار",
  start_auto: "شروع خودکار",
  draw_auto: "اعلام اعداد خودکار",
};

function renderAutopilotReadiness(payload) {
  const root = getEl("adminAutopilotReadiness");
  if (!root) return;
  const levels = Array.isArray(payload?.levels) ? payload.levels : [];
  root.innerHTML = levels.map((item) => {
    const checks = Object.entries(item.checks || {});
    const missing = checks.filter(([, ok]) => !ok).map(([name]) => autopilotCheckLabels[name] || name);
    const active = item.active_game_id
      ? ' • بازی #' + safeText(toFaDigits(item.active_game_id)) + ' (' + safeText(statusLabel(item.active_game_status)) + ')' : '';
    const blocked = item.blocked_by_manual_game ? " • بازی دستی این سطح را اشغال کرده است" : "";
    return '<div class="system-clock-card">' +
      '<strong>' + safeText(autopilotLevelLabel(item.level)) + '</strong>' +
      '<div class="meta">' + (payload?.maintenance_paused === true ? 'توقف تعمیرات فعال است؛ ساخت و شروع خودکار متوقف شده' : item.existing_system_game ? 'بازی سیستمی فعال؛ ساخت بازی بعدی پس از پایان این دور' : item.ready_to_generate ? 'آماده ساخت بازی' : 'نیازمند تنظیم یا منتظر آزادشدن سطح') +
      active + blocked + '</div>' +
      '<div class="meta">' + (missing.length ? 'موارد باقی‌مانده: ' + safeText(missing.join('، ')) : 'تمام کنترل‌های پایه تأیید شدند') +
      '</div></div>';
  }).join("") || '<div class="empty">اطلاعات آمادگی زمان‌بند موجود نیست.</div>';
}

function renderAutopilotMaintenance() {
  const button = getEl("adminAutopilotMaintenanceBtn");
  const status = getEl("adminAutopilotMaintenanceStatus");
  const runtime = autopilotMaintenanceRuntime;
  const known = typeof runtime?.maintenance_paused === "boolean";
  const paused = known && runtime.maintenance_paused;
  if (status) {
    status.textContent = !known ? "وضعیت توقف از سرور تأیید نشده است." :
      paused ? "توقف موقت فعال است؛ ساخت و شروع خودکار متوقف شده‌اند." :
      runtime.runtime_enabled ? "زمان‌بند از نظر حالت تعمیرات آزاد است." : "توقف تعمیرات خاموش است؛ زمان‌بند سرور غیرفعال است.";
  }
  if (button) {
    button.disabled = autopilotMaintenanceBusy || !known || runtime?.can_manage_maintenance !== true;
    button.textContent = autopilotMaintenanceBusy ? "در حال ثبت و بررسی..." :
      paused ? "پایان تعمیرات و آزادسازی زمان‌بند" : "توقف موقت زمان‌بند خودکار";
  }
}

async function saveAutopilotMaintenance() {
  const previous = autopilotMaintenanceRuntime;
  if (autopilotMaintenanceBusy || previous?.can_manage_maintenance !== true ||
      typeof previous?.maintenance_paused !== "boolean") return;
  const paused = !previous.maintenance_paused;
  const warning = paused
    ? "ساخت بازی و شروع خودکار متوقف می‌شوند. بازی‌های در حال اجرا ادامه دارند. خرید کارت و بازی دستی قفل نمی‌شوند. ادامه می‌دهید؟"
    : "ساخت و شروع خودکار طبق تنظیمات قبلی هر سطح آزاد می‌شود. بازی‌های آماده از شمارش معکوس تازه شروع می‌شوند. ادامه می‌دهید؟";
  if (!window.confirm(warning)) return;

  autopilotMaintenanceBusy = true;
  autopilotMaintenanceEpoch += 1;
  renderAutopilotMaintenance();
  setHint("adminAutopilotMaintenanceHint", "در حال ثبت وضعیت در سرور...");
  try {
    const out = await apiFetch("/mini-api/admin/autopilot/maintenance", {
      method: "PUT", body: { paused },
    });
    if (out?.ok !== true || out?.paused !== paused) throw new Error("سرور وضعیت درخواستی را تأیید نکرد.");
    autopilotMaintenanceRuntime = { ...previous, maintenance_paused: paused };
    systemGameClockRuntimeReady = Boolean(previous.runtime_enabled) && !paused;
    const message = paused ? "توقف موقت زمان‌بند ثبت شد." : "توقف موقت برداشته شد.";
    setHint("adminAutopilotMaintenanceHint", message, "success");
    showToast(message, "success");
  } catch (err) {
    // A lost response may follow a committed transaction; never assume rollback.
    autopilotMaintenanceRuntime = null;
    systemGameClockRuntimeReady = false;
    const message = "نتیجه عملیات تأیید نشد؛ وضعیت دوباره از سرور خوانده می‌شود. " +
      localizeApiError(err?.message || err);
    setHint("adminAutopilotMaintenanceHint", message, "error");
    showToast(message, "error");
  } finally {
    autopilotMaintenanceBusy = false;
    autopilotMaintenanceEpoch += 1;
    renderAutopilotMaintenance();
    renderSystemGameClocks();
    await refreshSystemGameClocks().catch(() => {});
  }
}

async function refreshSystemGameClocks() {
  if (!state.admin?.enabled) return;
  const sequence = ++systemClockRefreshSequence;
  const epoch = autopilotMaintenanceEpoch;
  const [games, runtime, readiness] = await Promise.all([
    apiFetch("/mini-api/admin/games?status=LOBBY,RUNNING&limit=200").catch(() => null),
    apiFetch("/mini-api/admin/autopilot/runtime").catch(() => null),
    apiFetch("/mini-api/admin/autopilot/readiness").catch(() => null),
  ]);
  // Ignore out-of-order polls and snapshots started before a maintenance write.
  if (sequence !== systemClockRefreshSequence || epoch !== autopilotMaintenanceEpoch || autopilotMaintenanceBusy) return;
  autopilotMaintenanceRuntime = runtime;
  renderAutopilotMaintenance();
  renderAutopilotReadiness(readiness);
  // A game-list failure must not hide an independently confirmed maintenance
  // state or replace the last known list with a misleading empty view.
  if (games) {
    const serverTime = parseApiDate(games.server_now).getTime();
    if (Number.isFinite(serverTime)) systemGameClockOffsetMs = serverTime - Date.now();
    systemGameClockRows = (Array.isArray(games.items) ? games.items : [])
      .filter((game) => String(game.execution_source || "").toUpperCase() === "SYSTEM");
  }
  systemGameClockRuntimeReady = Boolean(runtime?.runtime_enabled) && runtime?.maintenance_paused !== true;
  systemGameDrawWorkerReady = Boolean(runtime?.auto_draw_enabled);
  systemGameClockLastSync = Date.now();
  renderSystemGameClocks();
  if (systemGameClockTicker == null) {
    systemGameClockTicker = setInterval(() => {
      if (document.hidden) return;
      renderSystemGameClocks();
      if (Date.now() - systemGameClockLastSync >= 15000) {
        systemGameClockLastSync = Date.now();
        refreshSystemGameClocks().catch(() => {});
      }
    }, 1000);
  }
}

function renderAdminGames(payload) {
  const root = getEl("adminGamesList");
  if (!root) return;
  const allItems = Array.isArray(payload?.items) ? payload.items : [];
  const items = allItems.filter(
    (g) => String(g?.execution_source || "ADMIN").toUpperCase() !== "SYSTEM"
  );
  state.admin.gamesById = new Map(items.map((g) => [Number(g?.id || 0), g]).filter(([gid]) => gid > 0));
  if (!items.length) {
    root.innerHTML = '<div class="empty">بازی دستی فعالی برای مدیریت وجود ندارد.</div>';
    setAdminSelectedGame(0);
    return;
  }

  root.innerHTML = items
    .map((g) => {
      const gid = Number(g?.id || 0);
      const status = safeText(statusLabel(g?.status));
      const canManage = Boolean(g?.can_manage);
      return `
        <div class="history-item admin-game-list-item-v2" data-game-id="${gid}">
          <div class="admin-game-list-title-v2">
            <strong>بازی <bdi>${safeText(g.display_code || toFaDigits(gid))}</bdi> | ${status}</strong>
            <span class="admin-game-rule-v2">${safeText(gameRuleUiMeta(g).label)}</span>
          </div>
          <div class="history-meta">
            قیمت کارت: ${safeText(toman(g?.card_price || 0))}<br />
            کمیسیون: ${safeText(toFaDigits(Number(g?.commission_rate || 0) * 100))}٪<br />
            جایزه: ${safeText(toman(g?.prize_pool || 0))}<br />
            گروه: ${safeText(String(g?.tg_group_id || "-"))}<br />
            تاپیک: ${safeText(g?.tg_topic_id == null ? "-" : String(g?.tg_topic_id))}<br />
            وضعیت لایو: ${g?.live_link_url ? "ثبت شده" : "ثبت نشده"}
          </div>
          <div class="admin-item-actions">
            <button class="small-btn admin-select-game-btn" data-game-id="${gid}" data-status="${status}" type="button" aria-pressed="false">انتخاب بازی</button>
            <button class="small-btn admin-open-game-btn" data-game-id="${gid}" type="button">مشاهده زنده همین بازی</button>
            ${canManage ? "" : '<span class="meta">بدون دسترسی مدیریت این بازی</span>'}
          </div>
        </div>
      `;
    })
    .join("");

  root.querySelectorAll(".admin-select-game-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      const status = String(btn.getAttribute("data-status") || "");
      if (!gid) return;
      setAdminSelectedGame(gid, status);
      const selectedGame = state.admin.gamesById.get(gid);
      if (selectedGame?.can_manage === false) {
        showToast("این بازی فقط قابل مشاهده است؛ مجوز اجرای عملیات مدیریتی نداری.", "error");
      } else {
        setAdminLocalHint("adminCallActionHint", `بازی ${gameDisplayRef(gid)} برای کنترل انتخاب شد.`, "success");
        jumpToAdminSectionV2("adminDrawModeShell");
      }
    });
  });

  root.querySelectorAll(".admin-open-game-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      if (!gid) return;
      setAdminSelectedGame(gid);
      openLiveBarGame(gid).catch((e) => showToast(localizeApiError(e?.message || e), "error"));
    });
  });

  const selected = selectedAdminGameId();
  if (!selected || !state.admin.gamesById.has(Number(selected))) {
    const first = Number(items[0]?.id || 0);
    if (first) {
      setAdminSelectedGame(first, statusLabel(items[0]?.status));
    } else {
      setAdminSelectedGame(0);
    }
  } else {
    syncAdminSelectedGameListV2();
  }
}

async function refreshAdminGames() {
  if (!state.admin.enabled) return;
  const groupId = parseIntegerStrict(state.admin?.create?.groupId);
  const qs = groupId != null ? `&tg_group_id=${encodeURIComponent(String(groupId))}` : "";
  const out = await apiFetch(`/mini-api/admin/games?status=LOBBY,RUNNING&limit=40${qs}`);
  renderAdminGames(out);
  updateAdminActionButtons();
  renderAdminCallQuickPanel();
  if (selectedAdminGameId()) await refreshAdminAutoDraw(selectedAdminGameId());
}

function closeDepositReceiptModal() {
  const modal = getEl("depositReceiptModal");
  if (modal) {
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
  }
  if (state.depositReceiptObjectUrl) {
    try { URL.revokeObjectURL(state.depositReceiptObjectUrl); } catch (_) {}
    state.depositReceiptObjectUrl = null;
  }
}

function depositReceiptMetaText(item, id) {
  if (!item) return `واریزی #${id}`;
  const user = item.tg_username || item.tg_user_id || item.user_id || "-";
  const parts = [
    `واریزی #${id}`,
    `مبلغ: ${toman(item.amount || 0)}`,
    `کاربر: ${user}`,
    item.destination_title ? `مقصد: ${item.destination_title}` : "",
  ].filter(Boolean);
  return parts.join(" | ");
}

function renderDepositReceiptActions(depositId, item) {
  const actions = getEl("depositReceiptModalActions");
  if (!actions) return;
  const status = String(item?.status || "").toUpperCase();
  const isPending = !status || status === "PENDING_REVIEW" || status === "PENDING";
  actions.innerHTML = isPending
    ? `
      <button id="depositReceiptApproveBtn" class="small-btn primary" type="button">تایید واریز</button>
      <button id="depositReceiptRejectBtn" class="small-btn danger" type="button">رد واریز</button>
      <button id="depositReceiptDismissBtn" class="small-btn" type="button">بستن</button>
    `
    : `
      <span class="meta">این واریزی در وضعیت ${safeText(depositStatusLabel(status))} است.</span>
      <button id="depositReceiptDismissBtn" class="small-btn" type="button">بستن</button>
    `;

  const approveBtn = getEl("depositReceiptApproveBtn");
  const rejectBtn = getEl("depositReceiptRejectBtn");
  const dismissBtn = getEl("depositReceiptDismissBtn");
  if (approveBtn) {
    approveBtn.addEventListener("click", () => adminApproveDeposit(depositId, { closeReceipt: true }).catch((e) => setAdminLocalError("adminActionHint", e)));
  }
  if (rejectBtn) {
    rejectBtn.addEventListener("click", () => {
      try {
        openDepositRejectModal(depositId, item, { fromReceipt: true });
      } catch (error) {
        setAdminLocalError("adminActionHint", error);
      }
    });
  }
  if (dismissBtn) {
    dismissBtn.addEventListener("click", closeDepositReceiptModal);
  }
}

async function openAdminDepositReceipt(depositId) {
  const id = Number(depositId || 0);
  if (!id) throw new Error("شناسه واریزی نامعتبر است.");

  const modal = getEl("depositReceiptModal");
  const title = getEl("depositReceiptModalTitle");
  const meta = getEl("depositReceiptModalMeta");
  const body = getEl("depositReceiptModalBody");
  const item = state.admin.depositsById?.get(id) || null;
  if (!modal || !title || !meta || !body) return;

  closeDepositReceiptModal();
  title.textContent = `رسید واریز #${id}`;
  meta.textContent = depositReceiptMetaText(item, id);
  body.innerHTML = '<div class="empty">در حال بارگذاری رسید...</div>';
  renderDepositReceiptActions(id, item);
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");

  try {
    const { blob, contentType, filename } = await apiBlobFetch(`/mini-api/admin/deposits/${id}/receipt`);
    const objectUrl = URL.createObjectURL(blob);
    state.depositReceiptObjectUrl = objectUrl;
    meta.textContent = depositReceiptMetaText(item, id);

    if (contentType.toLowerCase().startsWith("image/")) {
      body.innerHTML = `
        <div class="deposit-receipt-preview">
          <img src="${objectUrl}" alt="رسید واریز #${safeText(id)}" />
          <a class="small-btn" href="${objectUrl}" download="${safeText(filename || `deposit-${id}-receipt`)}">دانلود رسید</a>
        </div>
      `;
    } else {
      body.innerHTML = `
        <div class="deposit-receipt-file-box">
          <strong>رسید به صورت فایل دریافت شد.</strong>
          <span>نوع فایل: ${safeText(contentType || "-")}</span>
          <a class="small-btn primary" href="${objectUrl}" target="_blank" rel="noopener noreferrer" download="${safeText(filename || `deposit-${id}-receipt`)}">باز کردن / دانلود رسید</a>
        </div>
      `;
    }
  } catch (err) {
    const msg = String(err?.message || "دریافت رسید انجام نشد.");
    meta.textContent = "دریافت رسید ناموفق بود";
    body.innerHTML = `<div class="empty">${safeText(msg)}</div>`;
  }
}

function renderAdminDeposits(payload) {
  const root = getEl("adminDepositsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  state.admin.depositsById = new Map(items.map((item) => [Number(item?.id || 0), item]).filter(([id]) => id > 0));
  if (!items.length) {
    root.innerHTML = '<div class="empty">واریز در انتظار بررسی وجود ندارد.</div>';
    return;
  }

  root.innerHTML = items
    .map((d) => `
      <div class="history-item" data-admin-deposit-id="${safeText(d.id)}">
        <strong>واریزی #${safeText(d.id)} | ${safeText(depositStatusLabel(d.status))}</strong>
        <div class="history-meta">
          کاربر: ${safeText(d.tg_username || d.tg_user_id || d.user_id)}<br />
          مبلغ: ${safeText(toman(d.amount || 0))}<br />
          مقصد: ${safeText(d.destination_title || "-")}<br />
          زمان: ${safeText(formatFaDateTime(d.created_at))}
          ${d.rejection_reason ? `<br />دلیل رد: ${safeText(d.rejection_reason)}` : ""}
        </div>
        <div class="admin-item-actions">
          <button class="small-btn primary admin-dep-approve-btn" data-id="${safeText(d.id)}" type="button">تایید</button>
          <button class="small-btn danger admin-dep-reject-btn" data-id="${safeText(d.id)}" type="button">رد</button>
          ${d.receipt_uploaded ? `<button class="small-btn admin-dep-receipt-btn" data-id="${safeText(d.id)}" type="button">مشاهده رسید</button>` : ""}
        </div>
      </div>
    `)
    .join("");

  root.querySelectorAll(".admin-dep-approve-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      adminApproveDeposit(id).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });
  root.querySelectorAll(".admin-dep-reject-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      try {
        openDepositRejectModal(id, state.admin.depositsById?.get(id) || null);
      } catch (error) {
        setAdminLocalError("adminActionHint", error);
      }
    });
  });
  root.querySelectorAll(".admin-dep-receipt-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      openAdminDepositReceipt(id).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });
}

async function refreshAdminDeposits() {
  if (!state.admin.enabled) return;
  const out = await apiFetch("/mini-api/admin/deposits?status=PENDING_REVIEW&limit=40");
  renderAdminDeposits(out);
}

function renderAdminCryptoDeposits(payload) {
  const root = getEl("adminCryptoDepositsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">واریز رمزارزی نیازمند بررسی وجود ندارد.</div>';
    return;
  }
  root.innerHTML = items.map((item) => `
    <div class="history-item" data-admin-crypto-id="${safeText(item.id)}">
      <strong>فاکتور رمزارز #${safeText(item.id)} | ${safeText(cryptoStatusLabel(item.status))}</strong>
      <div class="history-meta">
        مبلغ کیف پول: ${safeText(toman(item.amount_toman || 0))}<br />
        مبلغ دریافتی: ${safeText(compactCryptoAmount(item.paid_amount_crypto || item.amount_crypto))} ${safeText(item.asset)}<br />
        شبکه: ${safeText(item.network)}<br />
        تراکنش: <span dir="ltr">${safeText(item.tx_hash || "-")}</span><br />
        توضیح: ${safeText(item.failure_reason || "-")}
      </div>
      <div class="admin-item-actions">
        <button class="small-btn primary admin-crypto-approve-btn" data-id="${safeText(item.id)}" type="button">تایید و شارژ</button>
        <button class="small-btn danger admin-crypto-reject-btn" data-id="${safeText(item.id)}" type="button">رد</button>
      </div>
    </div>
  `).join("");
  root.querySelectorAll(".admin-crypto-approve-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      adminApproveCryptoDeposit(Number(btn.getAttribute("data-id") || 0))
        .catch((e) => setLocalError("adminCryptoHint", e));
    });
  });
  root.querySelectorAll(".admin-crypto-reject-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      adminRejectCryptoDeposit(Number(btn.getAttribute("data-id") || 0))
        .catch((e) => setLocalError("adminCryptoHint", e));
    });
  });
}

async function refreshAdminCryptoDeposits() {
  if (!state.admin.enabled) return;
  const out = await apiFetch("/mini-api/admin/crypto/deposits?status=NEEDS_REVIEW&limit=40");
  renderAdminCryptoDeposits(out);
}

async function adminApproveCryptoDeposit(invoiceId) {
  const id = Number(invoiceId || 0);
  if (!id) throw new Error("شناسه فاکتور رمزارز نامعتبر است.");
  setHint("adminCryptoHint", "در حال تایید تراکنش و شارژ کیف پول...");
  await apiFetch(`/mini-api/admin/crypto/deposits/${id}/approve`, { method: "POST" });
  setHint("adminCryptoHint", `فاکتور رمزارز #${id} تایید و کیف پول شارژ شد.`, "success");
  await Promise.allSettled([refreshAdminCryptoDeposits(), refreshWallet()]);
}

async function adminRejectCryptoDeposit(invoiceId) {
  const id = Number(invoiceId || 0);
  if (!id) throw new Error("شناسه فاکتور رمزارز نامعتبر است.");
  const reason = window.prompt("علت رد واریز رمزارز را وارد کنید:");
  if (reason === null) return;
  const cleanReason = String(reason || "").trim();
  if (cleanReason.length < 3) throw new Error("علت رد باید حداقل ۳ کاراکتر باشد.");
  setHint("adminCryptoHint", "در حال رد واریز رمزارز...");
  await apiFetch(`/mini-api/admin/crypto/deposits/${id}/reject`, {
    method: "POST",
    body: { reason: cleanReason },
  });
  setHint("adminCryptoHint", `فاکتور رمزارز #${id} رد شد.`, "success");
  await refreshAdminCryptoDeposits();
}


function renderWithdrawWalletStatusLine(info, withdrawAmount = 0) {
  if (!info) return "وضعیت کیف پول هنوز بروزرسانی نشده است.";
  const balance = Number(info.wallet_balance || 0);
  const pendingOther = Number(info.pending_other || 0);
  const available = Number(info.available_for_this || 0);
  const req = Number(info.request_amount || withdrawAmount || 0);
  const ok = Boolean(info.can_approve);
  return `کیف پول: ${toman(balance)} | برداشت‌های دیگر در انتظار: ${toman(pendingOther)} | قابل تایید برای این برداشت: ${toman(available)} | مبلغ درخواست: ${toman(req)} | ${ok ? "مجاز برای تایید" : "نیازمند رد/بررسی"}`;
}


function renderWithdrawWalletStatusHtml(info) {
  if (!info) {
    return '<div class="withdraw-wallet-grid muted">برای دیدن موجودی، دکمه بروزرسانی کیف پول را بزنید.</div>';
  }
  const balance = Number(info.wallet_balance || 0);
  const pendingOther = Number(info.pending_other || 0);
  const available = Number(info.available_for_this || 0);
  const req = Number(info.request_amount || 0);
  const ok = Boolean(info.can_approve);
  return `
    <div class="withdraw-wallet-grid ${ok ? "ok" : "bad"}">
      <div><span>موجودی کیف پول</span><b>${safeText(toman(balance))}</b></div>
      <div><span>مبلغ این برداشت</span><b>${safeText(toman(req))}</b></div>
      <div><span>برداشت‌های دیگر در انتظار</span><b>${safeText(toman(pendingOther))}</b></div>
      <div><span>قابل تایید برای این برداشت</span><b>${safeText(toman(available))}</b></div>
      <div class="wide"><span>نتیجه</span><b>${ok ? "موجودی کافی است؛ تایید مجاز است" : "موجودی کافی نیست؛ رد یا بررسی کن"}</b></div>
    </div>
  `;
}

function setWithdrawWalletStatus(withdrawId, info) {
  const id = Number(withdrawId || 0);
  if (!id) return;
  state.adminWithdrawWalletStatus?.set(id, info);
  const el = getEl(`adminWdrWalletStatus${id}`);
  if (el) {
    el.innerHTML = renderWithdrawWalletStatusHtml(info);
    el.classList.toggle("ok", Boolean(info?.can_approve));
    el.classList.toggle("bad", !info?.can_approve);
  }
  const approveBtn = document.querySelector(`.admin-wdr-approve-btn[data-id="${id}"]`);
  if (approveBtn && info) {
    approveBtn.classList.toggle("needs-refresh", false);
    approveBtn.disabled = !Boolean(info.can_approve);
    approveBtn.title = info.can_approve
      ? "آخرین وضعیت کیف پول تایید شد؛ می‌توانید برداشت را تایید کنید."
      : "موجودی قابل تایید کافی نیست؛ قبل از اقدام بررسی کنید.";
  }
}


function renderAdminWithdraws(payload) {
  const root = getEl("adminWithdrawsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">برداشتی برای مدیریت وجود ندارد.</div>';
    return;
  }

  root.innerHTML = items
    .map((w) => {
      const id = Number(w.id || 0);
      const status = String(w.status || "").toUpperCase();
      const walletInfo = state.adminWithdrawWalletStatus?.get(id) || null;
      const canApproveFromWallet = Boolean(walletInfo?.can_approve);
      const userLabel = w.tg_username
        ? `@${safeText(String(w.tg_username).replace(/^@+/, ""))}`
        : safeText(w.tg_user_id || w.user_id || "-");
      const fullName = String(w.full_name || w.name || w.account_name || "").trim();
      const rejectionReason = String(w.rejection_reason || "").trim();
      const rejectionLine = status === "REJECTED" && rejectionReason
        ? `<br />دلیل رد: <b class="withdraw-rejection-reason">${safeText(rejectionReason)}</b>`
        : "";

      const actions = [];
      if (status === "PENDING") {
        actions.push(`<button class="small-btn admin-wdr-wallet-refresh-btn" data-id="${safeText(id)}" type="button">بروزرسانی کیف پول</button>`);
        actions.push(`<button class="small-btn primary admin-wdr-approve-btn ${canApproveFromWallet ? "" : "needs-refresh"}" data-id="${safeText(id)}" type="button" ${canApproveFromWallet ? "" : "disabled"} title="${canApproveFromWallet ? "آخرین وضعیت کیف پول تایید شد؛ می‌توانید برداشت را تایید کنید." : "ابتدا بروزرسانی کیف پول را بزنید."}">تایید</button>`);
        actions.push(`<button class="small-btn danger admin-wdr-reject-btn" data-id="${safeText(id)}" type="button">رد</button>`);
      }
      if (status === "APPROVED") {
        actions.push(`<button class="small-btn primary admin-wdr-paid-btn" data-id="${safeText(id)}" type="button">ثبت فیش پرداخت</button>`);
      }

      return `
        <div class="history-item admin-withdraw-item" data-admin-withdraw-id="${safeText(id)}">
          <strong>برداشت #${safeText(id)} | ${safeText(withdrawStatusLabel(w.status))}</strong>
          <div class="history-meta">
            کاربر: ${userLabel}<br />
            نام: ${safeText(fullName || "-")}<br />
            شناسه داخلی: ${safeText(w.user_id || "-")}<br />
            مبلغ: ${safeText(toman(w.amount || 0))}<br />
            کارت: ${safeText(w.card_number || "-")}<br />
            شبا: ${safeText(w.iban || "-")}<br />
            حساب: ${safeText(w.account_number || "-")}<br />
            پیگیری پرداخت: ${safeText(w.paid_tracking || "-")}<br />
            زمان: ${safeText(formatFaDateTime(w.created_at))}${rejectionLine}
          </div>
          <div id="adminWdrWalletStatus${safeText(id)}" class="withdraw-wallet-status">
            ${renderWithdrawWalletStatusHtml(walletInfo)}
          </div>
          <div class="admin-item-actions">${actions.join("")}</div>
        </div>
      `;
    })
    .join("");

  root.querySelectorAll(".admin-wdr-wallet-refresh-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      adminRefreshWithdrawWallet(id).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });

  root.querySelectorAll(".admin-wdr-approve-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      adminApproveWithdraw(id).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });

  root.querySelectorAll(".admin-wdr-reject-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      const item = items.find((entry) => Number(entry?.id || 0) === id) || null;
      try {
        openWithdrawRejectModal(id, item);
      } catch (e) {
        setAdminLocalError("adminActionHint", e);
      }
    });
  });

  root.querySelectorAll(".admin-wdr-paid-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-id") || "0");
      if (!id) return;
      adminPaidWithdraw(id).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });
}

async function refreshAdminWithdraws() {
  if (!state.admin.enabled) return;
  const out = await apiFetch("/mini-api/admin/withdraws?status=PENDING,APPROVED&limit=40");
  renderAdminWithdraws(out);
}

function latestAdminItem(items) {
  const arr = Array.isArray(items) ? items : [];
  let best = null;
  arr.forEach((it) => {
    const id = Number(it?.id || 0);
    if (!id) return;
    if (!best || id > Number(best.id || 0)) best = it;
  });
  return best;
}

async function checkAdminFinanceNotifications(options = {}) {
  if (!state.admin.enabled || state.admin.notify.checking) return;
  state.admin.notify.checking = true;
  const silent = Boolean(options.silent);
  try {
    const [depSettled, wdrSettled] = await Promise.allSettled([
      apiFetch("/mini-api/admin/deposits?status=PENDING_REVIEW&limit=5"),
      apiFetch("/mini-api/admin/withdraws?status=PENDING&limit=5"),
    ]);

    const depItems = depSettled.status === "fulfilled" && Array.isArray(depSettled.value?.items)
      ? depSettled.value.items
      : [];
    const wdrItems = wdrSettled.status === "fulfilled" && Array.isArray(wdrSettled.value?.items)
      ? wdrSettled.value.items
      : [];

    const latestDep = latestAdminItem(depItems);
    const latestWdr = latestAdminItem(wdrItems);
    const latestDepId = Number(latestDep?.id || 0);
    const latestWdrId = Number(latestWdr?.id || 0);

    const notices = [];
    if (latestDepId > Number(state.admin.notify.lastDepositId || 0)) {
      notices.push({
        kind: "deposit",
        id: latestDepId,
        title: `واریزی #${latestDepId} | ${toman(latestDep?.amount || 0)}`,
        meta: `کاربر: ${latestDep?.tg_username || latestDep?.tg_user_id || latestDep?.user_id || "-"} | لمس برای بررسی`,
        target_view: "admin",
        target_section: "deposits",
        target_type: "deposit_request",
        target_id: latestDepId,
        action: latestDep?.receipt_uploaded ? "open_receipt" : "highlight",
        route: {
          view: "admin",
          section: "deposits",
          target_type: "deposit_request",
          target_id: latestDepId,
          action: latestDep?.receipt_uploaded ? "open_receipt" : "highlight",
          meta: { user_id: Number(latestDep?.user_id || 0), tg_user_id: Number(latestDep?.tg_user_id || 0) },
        },
      });
      state.admin.notify.lastDepositId = latestDepId;
    }
    if (latestWdrId > Number(state.admin.notify.lastWithdrawId || 0)) {
      notices.push({
        kind: "withdraw",
        id: latestWdrId,
        title: `برداشت #${latestWdrId} | ${toman(latestWdr?.amount || 0)}`,
        meta: `نیاز به بررسی کیف پول | لمس برای مشاهده`,
        target_view: "admin",
        target_section: "withdraws",
        target_type: "withdraw_request",
        target_id: latestWdrId,
        action: "highlight",
        route: {
          view: "admin",
          section: "withdraws",
          target_type: "withdraw_request",
          target_id: latestWdrId,
          action: "highlight",
          meta: { user_id: Number(latestWdr?.user_id || 0), tg_user_id: Number(latestWdr?.tg_user_id || 0) },
        },
      });
      state.admin.notify.lastWithdrawId = latestWdrId;
    }

    if (latestDepId || latestWdrId) {
      saveAdminNotifySeen();
    }
    if (!silent && notices.length) {
      showAdminNotify(notices[notices.length - 1]);
    }
  } catch (_) {
    // Admin notifications are a UX layer; never break the mini-app.
  } finally {
    state.admin.notify.ready = true;
    state.admin.notify.checking = false;
  }
}

function parseAdminUsersSearchParams(raw) {
  const txt = toEnglishDigits(String(raw || "").trim());
  if (!txt) throw new Error("عبارت جستجو را وارد کنید.");
  const low = txt.toLowerCase();
  const p = new URLSearchParams();
  if (low.startsWith("gid:") || low.startsWith("game:") || low.startsWith("game_id:")) {
    p.set("game_id", String(parseIntegerStrict(txt.split(":").slice(1).join(":")) || 0));
  } else if (low.startsWith("dep:") || low.startsWith("deposit:") || low.startsWith("deposit_id:")) {
    p.set("deposit_id", String(parseIntegerStrict(txt.split(":").slice(1).join(":")) || 0));
  } else if (low.startsWith("wdr:") || low.startsWith("withdraw:") || low.startsWith("withdraw_id:")) {
    p.set("withdraw_id", String(parseIntegerStrict(txt.split(":").slice(1).join(":")) || 0));
  } else if (txt.startsWith("@")) {
    p.set("username", txt.slice(1));
  } else if (/^\d+$/.test(txt)) {
    p.set("tg_user_id", txt);
  } else {
    p.set("username", txt);
  }
  p.set("limit", "15");
  return p;
}

function adminUsersSelectedId() {
  return Number(state.admin?.users?.selectedTgUserId || 0);
}

function adminUsersEntryTypeLabel(entryType) {
  const key = String(entryType || "").trim().toLowerCase();
  if (key === "wallet_tx") return "تراکنش کیف پول";
  if (key === "deposit_request") return "درخواست واریز";
  if (key === "withdraw_request") return "درخواست برداشت";
  return key || "-";
}

function adminUsersMembershipLabel(membership) {
  const status = String(membership?.status || "").toUpperCase();
  if (status === "MEMBER") return "عضو گروه";
  if (status === "RESTRICTED") return "عضو محدودشده";
  if (status === "NOT_MEMBER") return "خارج از گروه";
  return "نامشخص";
}

function adminUsersMembershipClass(membership) {
  const status = String(membership?.status || "").toUpperCase();
  if (status === "MEMBER" || status === "RESTRICTED") return "is-ok";
  if (status === "NOT_MEMBER") return "is-danger";
  return "is-muted";
}

function adminUsersRolePills(roles) {
  const list = Array.isArray(roles) ? roles : [];
  if (!list.length) return '<span class="admin-mini-pill">USER</span>';
  return list
    .map((r) => `<span class="admin-mini-pill">${safeText(String(r || "USER"))}</span>`)
    .join("");
}

function renderAdminUsersSearchResults(payload) {
  const root = getEl("adminUsersSearchResults");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  const selected = adminUsersSelectedId();
  if (!items.length) {
    root.innerHTML = '<div class="empty">کاربری یافت نشد.</div>';
    return;
  }
  root.innerHTML = items
    .map((u) => {
      const tgid = Number(u?.tg_user_id || 0);
      const display = safeText(u?.display_name || u?.username || `کاربر ${tgid}`);
      const username = u?.username ? `@${safeText(u.username)}` : "-";
      const matchedBy = Array.isArray(u?.matched_by) ? u.matched_by : [];
      const matchedPills = matchedBy.length
        ? matchedBy.map((m) => `<span class="admin-mini-pill is-soft">${safeText(String(m || "-"))}</span>`).join("")
        : '<span class="admin-mini-pill is-soft">بدون منبع</span>';
      const rolePills = adminUsersRolePills(u?.roles);
      const selectedClass = selected > 0 && selected === tgid ? "is-selected" : "";
      return `
        <div class="history-item clickable admin-user-search-item ${selectedClass}" data-tg-id="${tgid}">
          <strong>${display}</strong>
          <div class="history-meta">
            TG ID: ${safeText(String(tgid))}<br />
            یوزرنیم: ${username}
          </div>
          <div class="admin-inline-chips">${rolePills}${matchedPills}</div>
          <div class="admin-item-actions">
            <button class="small-btn primary admin-user-open-btn" data-tg-id="${tgid}" type="button">باز کردن پروفایل</button>
          </div>
        </div>
      `;
    })
    .join("");
  root.querySelectorAll(".admin-user-search-item").forEach((item) => {
    item.addEventListener("click", () => {
      const tgid = Number(item.getAttribute("data-tg-id") || "0");
      if (!tgid) return;
      adminUsersOpenProfile(tgid).catch((e) => setLocalError("adminUsersHint", e));
    });
  });
  root.querySelectorAll(".admin-user-open-btn").forEach((btn) => {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const tgid = Number(btn.getAttribute("data-tg-id") || "0");
      if (!tgid) return;
      adminUsersOpenProfile(tgid).catch((e) => setLocalError("adminUsersHint", e));
    });
  });
}

function renderAdminUsersRecent() {
  const root = getEl("adminUsersRecent");
  if (!root) return;
  const ids = Array.isArray(state.admin?.users?.recentIds) ? state.admin.users.recentIds : [];
  root.classList.toggle("hidden", !ids.length);
  root.innerHTML = ids.length
    ? `<strong>کاربران اخیراً مشاهده‌شده</strong><div class="admin-item-actions">${ids.map((id) =>
        `<button class="small-btn admin-recent-user-btn" data-tg-id="${safeText(id)}" type="button">👤 ${safeText(toFaDigits(id))}</button>`
      ).join("")}</div>`
    : "";
  root.querySelectorAll(".admin-recent-user-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = Number(btn.getAttribute("data-tg-id") || 0);
      if (id) adminUsersOpenProfile(id).catch((e) => setLocalError("adminUsersHint", e));
    });
  });
}

function renderAdminUsersProfile(payload) {
  const root = getEl("adminUsersProfileBox");
  if (!root) return;
  const user = payload?.user || {};
  const stats = payload?.stats || {};
  const wallet = payload?.wallet || {};
  const restriction = payload?.restriction || {};
  const membership = payload?.membership || {};
  const roles = Array.isArray(payload?.roles) ? payload.roles : [];
  const tgid = Number(user?.tg_user_id || 0);
  const rolePills = adminUsersRolePills(roles);
  const isRestricted = Boolean(restriction?.active);
  const reportMode = String(state.admin?.users?.reportMode || "none");
  const membershipLabel = adminUsersMembershipLabel(membership);
  const membershipClass = adminUsersMembershipClass(membership);
  const restrictionText = isRestricted ? "محدود" : "آزاد";
  const restrictionClass = isRestricted ? "is-danger" : "is-ok";
  const walletBalance = Number(wallet?.balance || 0);
  const cardsPurchased = Number(stats?.cards_purchased || 0);
  const gamesParticipated = Number(stats?.games_participated || 0);
  const totalBuyAmount = Number(stats?.total_buy_amount || 0);
  const winsTotalAmount = Number(stats?.wins_total_amount || 0);
  const winsTotalCount = Number(stats?.wins_total_count || 0);
  const pendingWithdrawCount = Number(stats?.pending_withdraw_count || 0);
  const depositCount = Number(stats?.deposit_count || 0);
  const withdrawCount = Number(stats?.withdraw_count || 0);
  const lastActivityAt = formatFaDateTime(stats?.last_activity_at || user?.created_at);
  const lastWinAt = formatFaDateTime(stats?.last_win_at);
  const restrictedActions = Array.isArray(restriction?.actions) && restriction.actions.length
    ? restriction.actions.join("، ")
    : "بدون محدودیت";
  root.innerHTML = `
    <div class="history-item admin-user-profile-card">
      <div class="admin-user-profile-head">
        <div>
          <strong>${safeText(user?.display_name || user?.username || `کاربر ${tgid}`)}</strong>
          <div class="history-meta">
            TG ID: ${safeText(String(tgid))} | یوزرنیم: ${safeText(user?.username ? `@${user.username}` : "-")}
          </div>
        </div>
        <div class="admin-inline-chips">${rolePills}</div>
      </div>
      <div class="history-meta">
        <span class="admin-status-pill ${membershipClass}">عضویت گروه: ${safeText(membershipLabel)}</span>
        <span class="admin-status-pill ${restrictionClass}">وضعیت محدودیت: ${safeText(restrictionText)}</span>
      </div>
      <div class="admin-user-kpi-grid">
        <div class="admin-user-kpi"><div class="k">موجودی</div><div class="v">${safeText(toman(walletBalance))}</div></div>
        <div class="admin-user-kpi"><div class="k">کارت خریده</div><div class="v">${safeText(String(cardsPurchased))}</div></div>
        <div class="admin-user-kpi"><div class="k">بازی شرکت‌کرده</div><div class="v">${safeText(String(gamesParticipated))}</div></div>
        <div class="admin-user-kpi"><div class="k">جمع خرید</div><div class="v">${safeText(toman(totalBuyAmount))}</div></div>
        <div class="admin-user-kpi"><div class="k">تعداد برد</div><div class="v">${safeText(String(winsTotalCount))}</div></div>
        <div class="admin-user-kpi"><div class="k">جمع برد</div><div class="v">${safeText(toman(winsTotalAmount))}</div></div>
        <div class="admin-user-kpi"><div class="k">برداشت در انتظار</div><div class="v">${safeText(String(pendingWithdrawCount))}</div></div>
        <div class="admin-user-kpi"><div class="k">آخرین فعالیت</div><div class="v">${safeText(lastActivityAt)}</div></div>
      </div>
      <div class="admin-user-behavior-grid mt-12">
        <div>
          <span>رفتار مالی</span>
          <strong>${safeText(String(depositCount))} واریز | ${safeText(String(withdrawCount))} برداشت</strong>
        </div>
        <div>
          <span>محدودیت فعال</span>
          <strong>${safeText(restrictedActions)}</strong>
        </div>
        <div>
          <span>آخرین برد</span>
          <strong>${safeText(lastWinAt)}</strong>
        </div>
      </div>
      <div class="history-meta mt-12">
        برای بررسی دقیق‌تر، تاریخچه مالی یا بازی را باز کنید. هر عملیات مدیریتی در Audit ثبت می‌شود.
      </div>
      <div class="admin-action-block mt-12">
        <div class="admin-action-block-title">گزارش‌های کاربر</div>
        <div class="admin-item-actions">
          <button class="small-btn admin-user-fin-btn ${reportMode === "financial" ? "is-active" : ""}" data-tg-id="${tgid}" type="button">تاریخچه مالی</button>
          <button class="small-btn admin-user-games-btn ${reportMode === "games" ? "is-active" : ""}" data-tg-id="${tgid}" type="button">تاریخچه بازی</button>
          <button class="small-btn admin-user-report-clear-btn" type="button">پاکسازی گزارش</button>
        </div>
      </div>
      <div class="admin-action-block mt-12">
        <div class="admin-action-block-title">عملیات کنترلی</div>
        <div class="admin-item-actions">
          ${isRestricted ? "" : `<button class="small-btn danger admin-user-restrict-btn" data-tg-id="${tgid}" type="button">محدودسازی</button>`}
          ${isRestricted ? `<button class="small-btn admin-user-unrestrict-btn" data-tg-id="${tgid}" type="button">رفع محدودیت</button>` : ""}
          <button class="small-btn admin-user-adjust-btn" data-tg-id="${tgid}" type="button">اصلاح کیف پول</button>
        </div>
      </div>
      <div class="admin-action-block mt-12">
        <div class="admin-action-block-title">ارتباط با کاربر</div>
        <div class="admin-item-actions">
          <button class="small-btn admin-user-template-btn" data-tg-id="${tgid}" type="button">پیام آماده</button>
          <button class="small-btn primary admin-user-notify-btn" data-tg-id="${tgid}" type="button">پیام دستی</button>
        </div>
      </div>
      <div id="adminUsersReportArea" class="admin-users-report mt-12">
        <div class="empty">یک گزارش را انتخاب کنید.</div>
      </div>
    </div>
  `;
  root.querySelectorAll(".admin-user-fin-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersShowFinancial(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-games-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersShowGames(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-report-clear-btn").forEach((btn) => btn.addEventListener("click", () => {
    state.admin.users.reportMode = "none";
    renderAdminUsersReport(null);
    adminUsersRefreshReportModeUi();
  }));
  root.querySelectorAll(".admin-user-restrict-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersRestrict(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-unrestrict-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersUnrestrict(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-adjust-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersAdjustWallet(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-template-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersSendTemplate(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
  root.querySelectorAll(".admin-user-notify-btn").forEach((btn) => btn.addEventListener("click", () => adminUsersNotifyManual(Number(btn.getAttribute("data-tg-id") || "0")).catch((e) => setLocalError("adminUsersHint", e))));
}

function renderAdminUsersReport(payload = null) {
  const area = getEl("adminUsersReportArea");
  if (!area) return;
  if (!payload) {
    area.innerHTML = '<div class="empty">یک گزارش را انتخاب کنید.</div>';
    return;
  }
  const title = safeText(String(payload?.title || "گزارش"));
  const meta = safeText(String(payload?.meta || ""));
  const bodyHtml = String(payload?.bodyHtml || "");
  area.innerHTML = `
    <div class="admin-report-wrap">
      <div class="admin-report-head">
        <strong>${title}</strong>
        ${meta ? `<span class="meta">${meta}</span>` : ""}
      </div>
      <div class="admin-report-list">${bodyHtml || '<div class="empty">رکوردی وجود ندارد.</div>'}</div>
    </div>
  `;
}

function adminUsersRefreshReportModeUi() {
  const mode = String(state.admin?.users?.reportMode || "none");
  const root = getEl("adminUsersProfileBox");
  if (!root) return;
  root.querySelectorAll(".admin-user-fin-btn").forEach((btn) => {
    btn.classList.toggle("is-active", mode === "financial");
  });
  root.querySelectorAll(".admin-user-games-btn").forEach((btn) => {
    btn.classList.toggle("is-active", mode === "games");
  });
}

async function adminUsersOpenProfile(tgUserId, options = {}) {
  const silent = Boolean(options?.silent);
  const tgid = Number(tgUserId || 0);
  if (!tgid) throw new Error("شناسه کاربر نامعتبر است.");
  const previous = adminUsersSelectedId();
  if (previous !== tgid) {
    state.admin.users.reportMode = "none";
  }
  const profileRoot = getEl("adminUsersProfileBox");
  if (profileRoot && !silent) {
    profileRoot.innerHTML = `
      <div class="cards-skeleton">
        <div class="skeleton-line lg"></div>
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
      </div>
    `;
  }
  if (!silent) {
    setHint("adminUsersHint", `در حال بارگذاری پروفایل کاربر ${tgid}...`);
  }
  const out = await apiFetch(`/mini-api/admin/users/${tgid}/profile`);
  state.admin.users.selectedTgUserId = tgid;
  state.admin.users.profile = out;
  state.admin.users.recentIds = [
    tgid,
    ...(state.admin.users.recentIds || []).filter((id) => id !== tgid),
  ].slice(0, 6);
  renderAdminUsersRecent();
  renderAdminUsersProfile(out);
  adminUsersRefreshReportModeUi();
  const listRoot = getEl("adminUsersSearchResults");
  if (listRoot) {
    listRoot.querySelectorAll(".admin-user-search-item").forEach((el) => {
      const rowId = Number(el.getAttribute("data-tg-id") || "0");
      el.classList.toggle("is-selected", rowId === tgid);
    });
  }
  if (state.admin.users.reportMode === "financial") {
    await adminUsersShowFinancial(tgid, { silent });
  } else if (state.admin.users.reportMode === "games") {
    await adminUsersShowGames(tgid, { silent });
  }
  if (!silent) {
    setHint("adminUsersHint", `پروفایل کاربر ${tgid} بارگذاری شد.`, "success");
  }
}

async function adminUsersSearch() {
  const query = getVal("adminUsersSearchInput");
  setHint("adminUsersHint", "در حال جستجو...");
  const root = getEl("adminUsersSearchResults");
  if (root) {
    root.innerHTML = `
      <div class="cards-skeleton">
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
      </div>
    `;
  }
  const params = parseAdminUsersSearchParams(query);
  const out = await apiFetch(`/mini-api/admin/users/search?${params.toString()}`);
  state.admin.users.lastQuery = String(query || "").trim();
  renderAdminUsersSearchResults(out);
  const count = Number(out?.total || (Array.isArray(out?.items) ? out.items.length : 0));
  setHint("adminUsersHint", `نتیجه جستجو: ${count} مورد`, "success");
}

async function adminUsersRefreshSelected() {
  const tgid = adminUsersSelectedId();
  if (!tgid) throw new Error("ابتدا یک کاربر را از نتایج انتخاب کنید.");
  await adminUsersOpenProfile(tgid);
}

async function adminUsersShowFinancial(tgUserId, options = {}) {
  const silent = Boolean(options?.silent);
  const tgid = Number(tgUserId || 0);
  state.admin.users.reportMode = "financial";
  adminUsersRefreshReportModeUi();
  if (!silent) {
    renderAdminUsersReport({
      title: "تاریخچه مالی",
      meta: "در حال بارگذاری...",
      bodyHtml: `
        <div class="cards-skeleton">
          <div class="skeleton-line"></div>
          <div class="skeleton-line"></div>
          <div class="skeleton-line"></div>
        </div>
      `,
    });
  }
  const out = await apiFetch(`/mini-api/admin/users/${tgid}/financial-history?limit=20`);
  const timeline = Array.isArray(out?.timeline) ? out.timeline : [];
  if (!timeline.length) {
    renderAdminUsersReport({
      title: "تاریخچه مالی",
      meta: "۰ رکورد",
      bodyHtml: '<div class="empty">تاریخچه مالی ثبت نشده است.</div>',
    });
    return;
  }
  const html = timeline.slice(0, 12).map((it) => {
    const created = safeText(formatFaDateTime(it?.created_at));
    const typ = safeText(adminUsersEntryTypeLabel(it?.entry_type));
    const p = it?.payload || {};
    const amount = Number(p?.amount || 0);
    const amountText = Number.isFinite(amount) && amount !== 0 ? safeText(toman(Math.abs(amount))) : "-";
    const sign = amount > 0 ? "+" : amount < 0 ? "-" : "";
    const statusText =
      String(it?.entry_type || "").toLowerCase() === "deposit_request"
        ? depositStatusLabel(p?.status)
        : String(it?.entry_type || "").toLowerCase() === "withdraw_request"
          ? withdrawStatusLabel(p?.status)
          : safeText(String(p?.reason_label || p?.reason || "-"));
    return `
      <div class="history-item">
        <strong>${typ}</strong>
        <div class="history-meta">
          زمان: ${created}<br/>
          وضعیت/علت: ${safeText(statusText)}<br/>
          مبلغ: ${safeText(sign)}${amountText}
        </div>
      </div>
    `;
  }).join("");
  renderAdminUsersReport({
    title: "تاریخچه مالی",
    meta: `${timeline.length} رکورد اخیر`,
    bodyHtml: html,
  });
}

async function adminUsersShowGames(tgUserId, options = {}) {
  const silent = Boolean(options?.silent);
  const tgid = Number(tgUserId || 0);
  state.admin.users.reportMode = "games";
  adminUsersRefreshReportModeUi();
  if (!silent) {
    renderAdminUsersReport({
      title: "تاریخچه بازی",
      meta: "در حال بارگذاری...",
      bodyHtml: `
        <div class="cards-skeleton">
          <div class="skeleton-line"></div>
          <div class="skeleton-line"></div>
        </div>
      `,
    });
  }
  const out = await apiFetch(`/mini-api/admin/users/${tgid}/games-history?limit=20`);
  const items = Array.isArray(out?.items) ? out.items : [];
  const summary = out?.summary || {};
  if (!items.length) {
    renderAdminUsersReport({
      title: "تاریخچه بازی",
      meta: "۰ رکورد",
      bodyHtml: '<div class="empty">تاریخچه بازی ثبت نشده است.</div>',
    });
    return;
  }
  const html = items.slice(0, 12).map((g) => {
    const win = Number(g?.win?.wins_total_amount || 0);
    const winCol = Number(g?.win?.wins_col_amount || 0);
    const winRow = Number(g?.win?.wins_row_amount || 0);
    const winColCount = Number(g?.win?.wins_col_count || 0);
    const winRowCount = Number(g?.win?.wins_row_count || 0);
    const gameRule = String(g?.game_rule || "LEGACY").toUpperCase();
    const winRowLabel = gameRule === "FULL_CARD" ? "پرکردنی (۱۵ عدد)" : gameRule === "LINE" ? "خطی (۵ عدد)" : "تمام";
    const colHistoryLine = gameRule === "FULL_CARD" ? "" : `برد ${safeText(gameRule === "LINE" ? "تورنا (۳ عدد)" : "تورنا")}: ${safeText(String(winColCount))} | ${safeText(toman(winCol))}<br/>`;
    return `
      <div class="history-item">
        <strong>بازی #${safeText(String(g?.game_id || 0))}</strong>
        <div class="history-meta">
          وضعیت: ${safeText(statusLabel(g?.game_status || ""))}<br/>
          کارت: ${safeText(String(g?.cards_qty || 0))} | هزینه: ${safeText(toman(g?.total_spent || 0))}<br/>
          ${colHistoryLine}
          برد ${safeText(winRowLabel)}: ${safeText(String(winRowCount))} | ${safeText(toman(winRow))}<br/>
          مجموع برد: ${safeText(toman(win))}<br/>
          آخرین خرید: ${safeText(formatFaDateTime(g?.last_buy_at))}
        </div>
      </div>
    `;
  }).join("");
  renderAdminUsersReport({
    title: "تاریخچه بازی",
    meta: `بازی‌ها: ${safeText(String(summary?.games_participated || items.length))} | مجموع برد: ${safeText(toman(summary?.total_win_amount || 0))}`,
    bodyHtml: html,
  });
}

async function adminUsersRestrict(tgUserId) {
  const tgid = Number(tgUserId || 0);
  const reason = String(prompt("علت محدودسازی را وارد کنید:", "نقض قوانین") || "").trim();
  if (reason.length < 3) throw new Error("علت محدودسازی نامعتبر است.");
  const minutesRaw = String(prompt("مدت محدودسازی به دقیقه (اختیاری):", "") || "").trim();
  const actionsRaw = String(prompt("اکشن‌های محدود (BUY,DEPOSIT,WITHDRAW,ACTIVE_GAMES):", "BUY,DEPOSIT,WITHDRAW,ACTIVE_GAMES") || "").trim();
  const body = { reason };
  const minutes = parseIntegerStrict(minutesRaw);
  if (minutes != null && minutes > 0) body.minutes = Number(minutes);
  if (actionsRaw) {
    body.actions = actionsRaw.split(",").map((x) => String(x || "").trim().toUpperCase()).filter(Boolean);
  }
  await apiFetch(`/mini-api/admin/users/${tgid}/restrict`, { method: "POST", body });
  setHint("adminUsersHint", `کاربر ${tgid} محدود شد.`, "success");
  await adminUsersOpenProfile(tgid);
}

async function adminUsersUnrestrict(tgUserId) {
  const tgid = Number(tgUserId || 0);
  const reason = String(prompt("علت رفع محدودیت (اختیاری):", "رفع محدودیت توسط ادمین") || "").trim();
  await apiFetch(`/mini-api/admin/users/${tgid}/unrestrict`, { method: "POST", body: { reason: reason || null } });
  setHint("adminUsersHint", `محدودیت کاربر ${tgid} رفع شد.`, "success");
  await adminUsersOpenProfile(tgid);
}

async function adminUsersAdjustWallet(tgUserId) {
  const tgid = Number(tgUserId || 0);
  const amountRaw = String(prompt("مبلغ اصلاح (+50000 یا -20000):", "") || "").trim();
  const amount = Number(toEnglishDigits(amountRaw).replace(/[,٬،\s]/g, ""));
  if (!Number.isFinite(amount) || amount === 0) throw new Error("مبلغ اصلاح نامعتبر است.");
  const reason = String(prompt("علت اصلاح کیف پول:", "اصلاح کیف پول توسط ادمین") || "").trim();
  if (reason.length < 3) throw new Error("علت اصلاح کیف پول نامعتبر است.");
  if (!window.confirm(`اصلاح کیف پول کاربر ${tgid} به مبلغ ${toman(Math.trunc(amount))} انجام شود؟\nعلت: ${reason}`)) return;
  await apiFetch(`/mini-api/admin/users/${tgid}/wallet-adjust`, {
    method: "POST",
    body: { amount: Math.trunc(amount), reason, notify_user: true },
  });
  setHint("adminUsersHint", `کیف پول کاربر ${tgid} اصلاح شد.`, "success");
  await adminUsersOpenProfile(tgid);
}

async function adminUsersNotifyManual(tgUserId) {
  const tgid = Number(tgUserId || 0);
  const text = String(prompt("متن پیام خصوصی به کاربر:", "") || "").trim();
  if (text.length < 2) throw new Error("متن پیام نامعتبر است.");
  await apiFetch(`/mini-api/admin/users/${tgid}/notify`, {
    method: "POST",
    body: { text, parse_mode: "HTML", disable_notification: false },
  });
  setHint("adminUsersHint", `پیام خصوصی برای ${tgid} ارسال شد.`, "success");
}

async function adminUsersSendTemplate(tgUserId) {
  const tgid = Number(tgUserId || 0);
  const pick = String(
    prompt(
      "نوع پیام آماده را وارد کنید:\n1) deposit_reject\n2) withdraw_reject\n3) wallet_adjust\n4) restriction\n5) generic",
      "generic"
    ) || ""
  ).trim().toLowerCase();
  const map = { "1": "deposit_reject", "2": "withdraw_reject", "3": "wallet_adjust", "4": "restriction", "5": "generic" };
  const kind = map[pick] || pick || "generic";
  const reason = String(prompt("توضیح پیام (اختیاری):", "") || "").trim();
  let amount = null;
  if (kind === "wallet_adjust") {
    const amountRaw = String(prompt("مبلغ برای پیام آماده (اختیاری):", "") || "").trim();
    const n = Number(toEnglishDigits(amountRaw).replace(/[,٬،\s]/g, ""));
    if (Number.isFinite(n) && n !== 0) amount = Math.trunc(n);
  }
  const composed = await apiFetch(`/mini-api/admin/users/${tgid}/compose-message`, {
    method: "POST",
    body: { kind, reason: reason || null, amount },
  });
  const text = String(composed?.text || "").trim();
  if (!text) throw new Error("پیام آماده تولید نشد.");
  await apiFetch(`/mini-api/admin/users/${tgid}/notify`, {
    method: "POST",
    body: { text, parse_mode: "HTML", disable_notification: false },
  });
  setHint("adminUsersHint", `پیام آماده برای ${tgid} ارسال شد.`, "success");
}

async function refreshAdminUsersPanel(options = {}) {
  const silent = Boolean(options?.silent);
  if (!state.admin.enabled) return;
  const selected = adminUsersSelectedId();
  if (selected > 0) {
    if (!silent) {
      await adminUsersOpenProfile(selected, { silent: false });
    }
    return;
  }
  const lastQ = String(state.admin?.users?.lastQuery || "").trim();
  if (lastQ) {
    try {
      const params = parseAdminUsersSearchParams(lastQ);
      const out = await apiFetch(`/mini-api/admin/users/search?${params.toString()}`);
      renderAdminUsersSearchResults(out);
    } catch (_) {}
  }
}

function renderSuperAdminList(payload) {
  const root = getEl("superAdminList");
  if (!root) return;
  const all = Array.isArray(payload?.items) ? payload.items : [];
  state.admin.superAdminsCache = all;
  const query = toEnglishDigits(String(getVal("superAdminFilterInput") || "").trim().toLowerCase());
  const items = all.filter((a) => {
    const searchable = [a.first_name, a.username, a.tg_user_id, a.user_id, ...(a.roles || []), ...(a.roles || []).map(adminRoleLabel)]
      .map((value) => toEnglishDigits(String(value || "")).toLowerCase()).join(" ");
    return !query || searchable.includes(query) || Number(a.tg_user_id || 0) === state.admin.selectedAdminTgId;
  }).sort((a, b) => String(a.first_name || a.username || "").localeCompare(String(b.first_name || b.username || ""), "fa"));
  const summary = getEl("superAdminListSummary");
  if (summary) summary.textContent = `نمایش ${toFaDigits(items.length)} ادمین از ${toFaDigits(all.length)} مورد`;
  if (!items.length) {
    root.innerHTML = '<div class="empty">ادمینی مطابق جستجو یافت نشد.</div>';
    return;
  }
  root.innerHTML = items.map((a) => {
    const tgid = Number(a.tg_user_id || 0);
    if (!tgid) return "";
    return `
      <div class="history-item ${state.admin.selectedAdminTgId === tgid ? "is-selected" : ""}">
        <strong>${safeText(a.first_name || a.username || tgid)}</strong>
        <div class="history-meta">
          شناسه تلگرام: ${safeText(String(tgid))} ${a.username ? `| @${safeText(a.username)}` : ""}
        </div>
        <div class="admin-inline-chips">${(a.roles || []).map((role) => `
          <span class="admin-mini-pill">
            ${safeText(adminRoleLabel(role))}
            <button type="button" class="super-admin-revoke-inline" data-tg-id="${tgid}" data-role="${safeText(role)}" aria-label="حذف نقش ${safeText(adminRoleLabel(role))}">×</button>
          </span>`).join("")}</div>
        <div class="admin-item-actions">
          <button type="button" class="small-btn primary super-admin-select" data-tg-id="${tgid}">انتخاب برای مدیریت نقش</button>
          <button type="button" class="small-btn super-admin-profile" data-tg-id="${tgid}">پروفایل کاربر</button>
        </div>
      </div>`;
  }).join("");
  root.querySelectorAll(".super-admin-select").forEach((btn) => btn.addEventListener("click", () => {
    const tgid = Number(btn.getAttribute("data-tg-id") || 0);
    if (!tgid) return;
    state.admin.selectedAdminTgId = tgid;
    const found = (state.admin.superAdminsCache || []).find((item) => Number(item.tg_user_id) === tgid);
    const roleSelect = getEl("superAdminRoleSelect");
    if (roleSelect && found?.roles?.length) roleSelect.value = String(found.roles[0]);
    renderSuperAdminList({ items: state.admin.superAdminsCache || [] });
    const input = getEl("superAdminTgUserInput");
    if (input) {
      input.value = String(tgid);
      input.scrollIntoView({ behavior: "smooth", block: "center" });
      input.focus();
    }
    setHint("superAdminHint", `ادمین ${tgid} انتخاب شد. نقش و عملیات را بررسی و سپس تأیید کنید.`, "success");
  }));
  root.querySelectorAll(".super-admin-profile").forEach((btn) => btn.addEventListener("click", () => {
    const tgid = Number(btn.getAttribute("data-tg-id") || 0);
    if (!tgid) return;
    const section = getEl("adminUsersProfileBox")?.closest("details");
    if (section) section.open = true;
    adminUsersOpenProfile(tgid)
      .then(() => getEl("adminUsersProfileBox")?.scrollIntoView({ behavior: "smooth", block: "start" }))
      .catch((e) => setLocalError("adminUsersHint", e));
  }));
  root.querySelectorAll(".super-admin-revoke-inline").forEach((btn) => btn.addEventListener("click", () => {
    const tgid = Number(btn.dataset.tgId || 0);
    const role = String(btn.dataset.role || "");
    if (!tgid || !Object.prototype.hasOwnProperty.call(ADMIN_ROLE_LABELS, role)) return;
    superAdminRevokeRole(tgid, role).catch((e) => setLocalError("superAdminHint", e));
  }));
}

function renderSuperCryptoSettings(payload) {
  const settings = payload || {};
  state.admin.cryptoSettings = settings;
  const masterEnabled = Boolean(settings.master_enabled);
  const runtimeEnabled = Boolean(settings.runtime_enabled);
  const configured = Boolean(settings.configured);
  const effectiveEnabled = Boolean(settings.enabled);
  renderSuperCryptoAddresses(settings);
  const networks = Array.isArray(settings.networks)
    ? settings.networks.map((item) => `${item.asset || ""} / ${item.network || ""}`).filter(Boolean)
    : [];

  const statusEl = getEl("superCryptoStatusText");
  if (statusEl) {
    if (!masterEnabled) {
      statusEl.textContent = "کلید اصلی سرور خاموش است؛ ابتدا .env.prod را تنظیم کنید.";
    } else if (!configured) {
      statusEl.textContent = "آدرس دریافت ثبت نشده؛ از بخش مقاصد واریز آن را اضافه کنید.";
    } else {
      statusEl.textContent = `${effectiveEnabled ? "فعال برای کاربران" : "غیرفعال برای کاربران"} | شبکه‌ها: ${networks.join("، ") || "-"}`;
    }
    statusEl.dataset.state = effectiveEnabled ? "on" : "off";
  }

  const button = getEl("superCryptoToggleBtn");
  if (!button) return;
  const canEnable = masterEnabled && configured;
  const nextEnabled = !runtimeEnabled;
  button.disabled = nextEnabled && !canEnable;
  button.dataset.nextEnabled = nextEnabled ? "true" : "false";
  button.setAttribute("aria-checked", runtimeEnabled ? "true" : "false");
  button.textContent = runtimeEnabled ? "خاموش کردن پرداخت کریپتو" : "روشن کردن پرداخت کریپتو";
  button.classList.toggle("danger", runtimeEnabled);
  button.classList.toggle("primary", !runtimeEnabled && canEnable);
}

async function refreshSuperCryptoSettings() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) return;
  const out = await apiFetch("/mini-api/admin/super/crypto-settings");
  renderSuperCryptoSettings(out);
  await refreshSuperCryptoProposals();
}

let selectedCryptoProposalNetwork = "";
let selectedCryptoCurrentAddress = "";

async function refreshSuperCryptoProposals() {
  const root = getEl("superCryptoProposalsList");
  if (!root || !state.admin.canManageSuperSettings) return;
  const payload = await apiFetch("/mini-api/admin/super/crypto-address-proposals");
  root.replaceChildren();
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    root.textContent = "درخواستی برای تغییر آدرس ثبت نشده است.";
    return;
  }
  items.forEach((item) => {
    const box = document.createElement("div");
    box.className = "history-item";
    const heading = document.createElement("strong");
    heading.textContent = String(item.network) + " · در انتظار بررسی";
    const address = document.createElement("code");
    address.textContent = String(item.address || "");
    address.className = "admin-crypto-address";
    const detail = document.createElement("p");
    detail.className = "hint";
    detail.textContent = "صرفاً درخواست ثبت شده است؛ آدرس کاربران و اسکنر بدون تغییر هستند.";
    const inspect = document.createElement("button");
    inspect.type = "button";
    inspect.className = "small-btn";
    inspect.textContent = "بررسی آمادگی تغییر آدرس";
    inspect.addEventListener("click", async () => {
      inspect.disabled = true;
      try {
        const report = await apiFetch(
          "/mini-api/admin/super/crypto-address-readiness?network=" +
          encodeURIComponent(String(item.network || ""))
        );
        const summary = document.createElement("p");
        summary.className = "hint";
        summary.textContent = "فاکتور باز: " + toFaDigits(report.open_invoices || 0) +
          " | منقضی/لغوشده اخیر: " + toFaDigits(report.recent_closed_invoices || 0) +
          " | بررسی دستی: " + toFaDigits(report.needs_manual_review || 0) +
          " | کل فاکتورهای آدرس فعلی: " + toFaDigits(report.historical_invoices || 0) +
          " | اعمال تغییر فقط پس از کنترل مجوز سرور، فاکتورها و تأیید نهایی انجام می‌شود";
        const previous = box.querySelector(".crypto-rotation-readiness");
        if (previous) previous.remove();
        summary.classList.add("crypto-rotation-readiness");
        box.append(summary);
      } catch (e) {
        setLocalError("superCryptoProposalHint", e);
      } finally {
        inspect.disabled = false;
      }
    });
    box.append(heading, address, detail, inspect);
    const history = document.createElement("button");
    history.type = "button";
    history.className = "small-btn";
    history.textContent = "بررسی سابقه بدون تغییر موجودی";
    history.addEventListener("click", async () => {
      history.disabled = true;
      try {
        const report = await apiFetch("/mini-api/admin/super/crypto-address-history-review?network=" +
          encodeURIComponent(String(item.network || "")));
        const summary = document.createElement("p");
        summary.className = "hint crypto-history-review";
        const status = report.status === "NO_HISTORY" ? "سابقه‌ای برای این آدرس ثبت نشده" :
          report.status === "REVIEWED_NO_DISCREPANCY" ? "در پاسخ دریافت‌شده مغایرتی دیده نشد" :
          "بررسی کامل نشد یا مورد حل‌نشده وجود دارد";
        summary.textContent = status + " | فاکتورها: " + toFaDigits(report.historical_invoices || 0) +
          " | تراکنش‌های بدون انتساب: " + toFaDigits(report.unassigned_transfers || 0) +
          " | تأییدنشده: " + toFaDigits(report.unconfirmed_transfers || 0) +
          " | این بررسی مجوز تغییر آدرس یا پرداخت نیست.";
        const previous = box.querySelector(".crypto-history-review");
        if (previous) previous.remove();
        box.append(summary);
      } catch (e) {
        setLocalError("superCryptoProposalHint", e);
      } finally {
        history.disabled = false;
      }
    });
    box.append(history);
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "small-btn";
    cancel.textContent = "لغو همین درخواست";
    cancel.addEventListener("click", async () => {
      if (!window.confirm("درخواست تغییر " + item.network + " به آدرس " + item.address + " لغو شود؟ آدرس فعال تغییری نمی‌کند.")) return;
      cancel.disabled = true;
      try {
        await apiFetch("/mini-api/admin/super/crypto-address-proposals/cancel", {
          method: "POST", body: {network: item.network, expected_address: item.address,
            expected_created_at: item.created_at, confirmation: "CANCEL_PENDING_CRYPTO_ADDRESS"},
        });
        await refreshSuperCryptoProposals();
        setHint("superCryptoProposalHint", "درخواست لغو شد؛ آدرس فعال تغییری نکرد.");
      } catch (error) { setLocalError("superCryptoProposalHint", error); }
      finally { cancel.disabled = false; }
    });
    box.append(cancel);
    if (payload.activation_supported === true &&
        Number.isInteger(item.expected_version) && item.expected_version >= 1 &&
        item.expected_current_address) {
      const activate = document.createElement("button");
      activate.type = "button";
      activate.className = "small-btn danger";
      activate.textContent = "فعال‌سازی فقط در دیتابیس آزمایشی";
      activate.addEventListener("click", async () => {
        const network = String(item.network || "");
        const proposedAddress = String(item.address || "");
        const currentAddress = String(item.expected_current_address || "");
        const version = Number(item.expected_version);
        if (!window.confirm("فقط محیط آزمایشی مستقل: تغییر " + network +
          " از نسخه " + version + " به آدرس جدید انجام شود؟")) return;
        const typed = window.prompt("برای تأیید فعال‌سازی آزمایشی، عبارت TEST " +
          network + " را وارد کنید.");
        if (typed !== "TEST " + network) return;
        activate.disabled = true;
        try {
          await apiFetch("/mini-api/admin/super/crypto-address-activate-experimental", {
            method: "POST",
            body: {
              network,
              expected_version: version,
              expected_current_address: currentAddress,
              proposed_address: proposedAddress,
              confirmation: "ACTIVATE_CRYPTO_ADDRESS_DISPOSABLE_ONLY",
            },
          });
          await refreshSuperCryptoSettings();
          setHint("superCryptoProposalHint",
            "تغییر آدرس فقط در دیتابیس آزمایشی ثبت شد؛ Production تغییری نکرد.");
        } catch (e) {
          setLocalError("superCryptoProposalHint", e);
          activate.disabled = false;
        }
      });
      box.append(activate);
    }
    if (payload.production_activation_supported === true &&
        Number.isInteger(item.expected_version) && item.expected_current_address) {
      const liveButton = document.createElement("button");
      liveButton.type = "button";
      liveButton.className = "small-btn danger";
      liveButton.textContent = "فعال‌سازی واقعی آدرس جدید";
      liveButton.disabled = Boolean(state.admin.cryptoSettings?.runtime_enabled);
      liveButton.addEventListener("click", async () => {
        liveButton.disabled = true;
        try {
        const network = String(item.network || "");
        const previous = String(item.expected_current_address || "");
        const proposed = String(item.address || "");
        const report = await apiFetch(
          "/mini-api/admin/super/crypto-address-readiness?network=" +
          encodeURIComponent(network)
        );
        if (["open_invoices", "recent_closed_invoices", "needs_manual_review"].some(key => Number(report[key] || 0) > 0)) {
          setHint("superCryptoProposalHint",
            "تغییر مسدود است: فاکتور باز یا حل‌نشده روی آدرس فعلی وجود دارد.");
          return;
        }
        if (!window.confirm("تغییر واقعی مقصد واریز " + network +
          " از " + previous + " به " + proposed + "؟ واریز باید خاموش باشد.")) return;
        if (window.prompt("عبارت ACTIVATE " + network + " را وارد کنید:") !==
            "ACTIVATE " + network) return;
          await apiFetch("/mini-api/admin/super/crypto-address-activate-production", {
            method: "POST",
            body: {
              network,
              expected_version: Number(item.expected_version),
              expected_current_address: previous,
              proposed_address: proposed,
              confirmation: "ACTIVATE_PRODUCTION_CRYPTO_DESTINATION",
            },
          });
          await refreshSuperCryptoSettings();
          setHint("superCryptoProposalHint",
            "آدرس تغییر کرد و واریز همچنان غیرفعال مانده است.");
        } catch (e) {
          setLocalError("superCryptoProposalHint", e);
        } finally {
          liveButton.disabled = Boolean(state.admin.cryptoSettings?.runtime_enabled);
        }
      });
      box.append(liveButton);
    }
    root.append(box);
  });
}

function openCryptoProposalEditor(network, currentAddress) {
  if (!state.admin.canManageSuperSettings) return;
  selectedCryptoProposalNetwork = String(network || "").toUpperCase();
  selectedCryptoCurrentAddress = String(currentAddress || "").trim();
  const editor = getEl("superCryptoProposalEditor");
  if (!editor) return;
  getEl("superCryptoWalletSection").open = true;
  editor.classList.remove("hidden");
  getEl("superCryptoProposalNetwork").textContent = "شبکه: " + selectedCryptoProposalNetwork +
    (selectedCryptoCurrentAddress ? " | تغییر آدرس" : " | افزودن آدرس اولیه");
  const input = getEl("superCryptoProposedAddress");
  if (input) { input.value = ""; input.focus(); }
}

function closeCryptoProposalEditor() {
  selectedCryptoProposalNetwork = "";
  selectedCryptoCurrentAddress = "";
  const editor = getEl("superCryptoProposalEditor");
  editor?.classList.add("hidden");
  const input = getEl("superCryptoProposedAddress");
  if (input) input.value = "";
}

async function submitCryptoProposal() {
  if (!state.admin.canManageSuperSettings) throw new Error("دسترسی سوپرادمین لازم است.");
  if (!state.admin.cryptoSettings?.address_management_enabled)
    throw new Error("مدیریت آدرس‌ها هنوز در Backend فعال نیست.");
  const address = String(getVal("superCryptoProposedAddress") || "").trim();
  const network = selectedCryptoProposalNetwork;
  const previous = selectedCryptoCurrentAddress;
  if (!network || !address) throw new Error("شبکه و آدرس را تکمیل کنید.");
  if (previous && address === previous)
    throw new Error("آدرس جدید نباید با آدرس فعلی یکسان باشد.");
  const initial = !previous;
  const action = initial
    ? "افزودن آدرس اولیه " + network + " (پرداخت خاموش می‌ماند)"
    : "ثبت درخواست تغییر آدرس " + network + " (هنوز فعال نمی‌شود)";
  if (!window.confirm(action + "؟")) return;
  const button = getEl("superCryptoProposalSubmitBtn");
  if (button) button.disabled = true;
  try {
    if (initial) {
      await apiFetch("/mini-api/admin/super/crypto-address-initialize-production", {
        method: "POST",
        body: {
          network, address,
          confirmation: "ADD_NEW_CRYPTO_DESTINATION_WITH_PAYMENTS_OFF",
        },
      });
    } else {
      await apiFetch("/mini-api/admin/super/crypto-address-proposals", {
        method: "POST",
        body: {
          network, address, expected_current_address: previous,
          confirmation: "REQUEST_ADDRESS_CHANGE",
        },
      });
    }
    closeCryptoProposalEditor();
    await refreshSuperCryptoSettings();
    setHint(
      "superCryptoProposalHint",
      initial
        ? "آدرس اولیه ثبت شد؛ واریز رمزارزی همچنان خاموش است."
        : "درخواست تغییر ثبت شد؛ برای اعمال واقعی ابتدا پرداخت را خاموش و تأیید نهایی را انجام دهید.",
      "success"
    );
  } finally {
    if (button) button.disabled = false;
  }
}


function renderSuperCryptoAddresses(payload) {
  const root = getEl("superCryptoAddressesList");
  if (!root) return;
  root.replaceChildren();
  const networks = Array.isArray(payload?.networks) ? payload.networks : [];
  if (!networks.length) {
    root.textContent = "هیچ آدرس معتبر TRON یا TON در سرور یافت نشد.";
    return;
  }
  networks.forEach((network) => {
    const card = document.createElement("div");
    card.className = "history-item";
    const title = document.createElement("strong");
    title.textContent = String(network.asset || "-") + " / " + String(network.network || "-");
    const address = document.createElement("code");
    address.className = "admin-crypto-address";
    address.textContent = String(network.address || "تنظیم نشده");
    const hint = document.createElement("div");
    hint.className = "history-meta";
    hint.textContent = "خوانده‌شده از تنظیمات سرور؛ تغییر از این صفحه فعلاً غیرفعال است تا فاکتورها و اسکنر بلاک‌چین ناسازگار نشوند.";
    const requestBtn = document.createElement("button");
    requestBtn.type = "button";
    requestBtn.className = "small-btn";
    requestBtn.textContent = network.address ? "✏️ تغییر آدرس" : "➕ افزودن آدرس";
    requestBtn.disabled = !Boolean(payload?.address_management_enabled);
    requestBtn.addEventListener("click", () =>
      openCryptoProposalEditor(String(network.network || ""), String(network.address || ""))
    );
    hint.textContent = !payload?.address_management_enabled
      ? "تغییر آدرس فعلاً قفل است؛ باید قابلیت مدیریت امن روی سرور فعال شود."
      : !network.address
      ? "آدرس اولیه را اضافه کنید؛ پرداخت تا تأیید جداگانه خاموش می‌ماند."
      : network.requires_bootstrap
      ? "ابتدا نسخه آدرس را آماده‌سازی کنید؛ آدرس فعال هنوز از سرور خوانده می‌شود."
      : "تغییر آدرس نیازمند ثبت درخواست، خاموش‌بودن پرداخت و تأیید نهایی است.";
    card.append(title, address, hint, requestBtn);
    if (payload?.production_rotation_enabled && network.requires_bootstrap) {
      const prep = document.createElement("button");
      prep.type = "button";
      prep.className = "small-btn";
      prep.textContent = "آماده‌سازی نسخه آدرس بدون تغییر مقصد";
      prep.disabled = Boolean(payload.runtime_enabled);
      prep.addEventListener("click", async () => {
        const net = String(network.network || "");
        const address = String(network.address || "");
        if (!window.confirm("آماده‌سازی آدرس " + net + "؟ واریز باید خاموش باشد.")) return;
        prep.disabled = true;
        try {
          await apiFetch("/mini-api/admin/super/crypto-address-prepare-production", {
            method: "POST",
            body: {
              network: net, expected_current_address: address,
              confirmation: "PREPARE_PRODUCTION_CRYPTO_DESTINATION",
            },
          });
          await refreshSuperCryptoSettings();
        } catch (e) {
          setLocalError("superCryptoProposalHint", e);
          prep.disabled = false;
        }
      });
      card.append(prep);
    }
    root.append(card);
  });
}

function renderSuperBankDestinations() {
  const root = getEl("superBankCardsList");
  if (!root) return;
  root.replaceChildren();
  const cards = Array.isArray(state.admin.bankDestinations) ? state.admin.bankDestinations : [];
  if (!cards.length) {
    root.textContent = "کارت مقصدی وجود ندارد. گزینه «افزودن کارت» را انتخاب کنید.";
    return;
  }
  cards.forEach((card) => {
    const box = document.createElement("div");
    box.className = "history-item";
    const title = document.createElement("strong");
    title.textContent = String(card.title || card.bank_name || "کارت مقصد");
    const meta = document.createElement("div");
    meta.className = "history-meta";
    meta.textContent = String(card.bank_name || "بانک نامشخص") + " | "
      + maskCard(card.card_number) + " | "
      + (card.is_active ? "فعال برای واریز" : "غیرفعال");
    const btn = document.createElement("button");
    btn.className = "small-btn";
    btn.type = "button";
    btn.textContent = "ویرایش / وضعیت کارت";
    btn.addEventListener("click", () => openSuperBankCardEditor(card));
    box.append(title, meta, btn);
    root.append(box);
  });
}

function openSuperBankCardEditor(item = null) {
  if (!state.admin.canManageSuperSettings) return;
  const editor = getEl("superBankCardsEditor");
  if (!editor) return;
  state.admin.bankDestinationEditingId = String(item?.id || "");
  getEl("superBankCardsSection").open = true;
  editor.classList.remove("hidden");
  const title = getEl("superBankCardsEditorTitle");
  if (title) title.textContent = item ? "ویرایش کارت مقصد" : "افزودن کارت غیرفعال";
  setVal("superBankCardTitle", String(item?.title || ""));
  setVal("superBankCardNumber", String(item?.card_number || ""));
  setVal("superBankCardBankName", String(item?.bank_name || ""));
  setVal("superBankCardAccountName", String(item?.account_name || ""));
  setVal("superBankCardIban", String(item?.iban || ""));
  setVal("superBankCardAccountNumber", String(item?.account_number || ""));
  const active = getEl("superBankCardActive");
  if (active) {
    active.checked = Boolean(item?.is_active);
    active.disabled = !item;
  }
  getEl("superBankCardDeleteBtn")?.classList.toggle("hidden", !item || Boolean(item?.is_active));
  setHint("superBankCardsHint", item ? "هر تغییر نیازمند تأیید نهایی است." : "کارت جدید ابتدا غیرفعال ثبت می‌شود.");
}

function closeSuperBankCardEditor() {
  state.admin.bankDestinationEditingId = "";
  getEl("superBankCardsEditor")?.classList.add("hidden");
}

function bankCardEditPayload() {
  return {
    expected_revision: String(state.admin.bankDestinationsRevision || ""),
    title: String(getVal("superBankCardTitle") || "").trim(),
    bank_name: String(getVal("superBankCardBankName") || "").trim(),
    account_name: String(getVal("superBankCardAccountName") || "").trim(),
    card_number: toEnglishDigits(String(getVal("superBankCardNumber") || "")).replace(/[\s-]+/g, ""),
    iban: toEnglishDigits(String(getVal("superBankCardIban") || "")).trim(),
    account_number: toEnglishDigits(String(getVal("superBankCardAccountNumber") || "")).trim(),
    is_active: Boolean(getEl("superBankCardActive")?.checked),
  };
}

async function refreshSuperBankDestinations() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) return;
  const out = await apiFetch("/mini-api/admin/super/deposit-destinations");
  state.admin.bankDestinations = Array.isArray(out?.items) ? out.items : [];
  state.admin.bankDestinationsRevision = String(out?.revision || "");
  renderSuperBankDestinations();
}

async function saveSuperBankDestination() {
  if (!state.admin.canManageSuperSettings) throw new Error("این عملیات فقط برای سوپرادمین است.");
  const id = String(state.admin.bankDestinationEditingId || "");
  const form = bankCardEditPayload();
  if (!/^[0-9]{16,19}$/.test(form.card_number)) {
    throw new Error("شماره کارت باید ۱۶ تا ۱۹ رقم باشد.");
  }
  if (!form.expected_revision) throw new Error("ابتدا فهرست کارت‌ها را بارگذاری کنید.");
  if (id && !state.admin.bankDestinations.some((x) => String(x.id) === id)) {
    throw new Error("کارت انتخاب‌شده پیدا نشد؛ فهرست را تازه‌سازی کنید.");
  }
  const operation = id ? "ویرایش کارت" : "افزودن کارت غیرفعال";
  const risk = id ? (form.is_active ? "این کارت پس از ذخیره برای واریز کاربران فعال خواهد بود." : "این کارت غیرفعال خواهد شد.")
    : "کارت جدید ابتدا غیرفعال خواهد بود.";
  if (!window.confirm(operation + " " + maskCard(form.card_number) + "؟\n" + risk)) return;
  const button = getEl("superBankCardSaveBtn");
  if (button) button.disabled = true;
  try {
    const endpoint = "/mini-api/admin/super/deposit-destinations";
    await apiFetch(id ? endpoint + "/" + encodeURIComponent(id) : endpoint, {
      method: id ? "PUT" : "POST", body: form,
    });
    closeSuperBankCardEditor();
    await Promise.allSettled([
      refreshSuperBankDestinations(), refreshSuperBankDepositSettings(), refreshWallet()
    ]);
    setHint("superBankCardsHint", "اطلاعات کارت ذخیره شد و فهرست تازه‌سازی شد.", "success");
  } finally {
    if (button) button.disabled = false;
  }
}

async function deleteSuperBankDestination() {
  const id = String(state.admin.bankDestinationEditingId || "");
  const card = state.admin.bankDestinations.find((x) => String(x.id) === id);
  if (!card || card.is_active) throw new Error("ابتدا کارت را غیرفعال کنید.");
  if (!window.confirm("حذف کارت غیرفعال " + maskCard(card.card_number) + "؟")) return;
  const button = getEl("superBankCardDeleteBtn");
  if (button) button.disabled = true;
  try {
    await apiFetch("/mini-api/admin/super/deposit-destinations/" + encodeURIComponent(id), {
      method: "DELETE", body: { expected_revision: state.admin.bankDestinationsRevision },
    });
    closeSuperBankCardEditor();
    await Promise.allSettled([
      refreshSuperBankDestinations(), refreshSuperBankDepositSettings(), refreshWallet()
    ]);
    setHint("superBankCardsHint", "کارت غیرفعال حذف شد.", "success");
  } finally {
    if (button) button.disabled = false;
  }
}

function renderSuperBankDepositSettings(payload) {
  const settings = payload || {};
  state.admin.bankDepositSettings = settings;
  const runtimeEnabled = Boolean(settings.runtime_enabled);
  const effectiveEnabled = Boolean(settings.enabled);
  const total = Number(settings.total_destinations_count || 0);
  const active = Number(settings.active_destinations_count || 0);

  const statusEl = getEl("superBankDepositStatusText");
  if (statusEl) {
    statusEl.textContent = `${effectiveEnabled ? "فعال برای کاربران" : "غیرفعال برای کاربران"} | کارت فعال: ${active} از ${total}`;
    statusEl.dataset.state = effectiveEnabled ? "on" : "off";
  }

  const button = getEl("superBankDepositToggleBtn");
  if (!button) return;
  const canEnable = active > 0;
  const nextEnabled = !runtimeEnabled;
  button.disabled = nextEnabled && !canEnable;
  button.dataset.nextEnabled = nextEnabled ? "true" : "false";
  button.setAttribute("aria-checked", runtimeEnabled ? "true" : "false");
  button.textContent = runtimeEnabled ? "خاموش کردن کارت‌به‌کارت" : "روشن کردن کارت‌به‌کارت";
  button.classList.toggle("danger", runtimeEnabled);
  button.classList.toggle("primary", !runtimeEnabled && canEnable);
}

async function refreshSuperBankDepositSettings() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) return;
  try {
    const out = await apiFetch("/mini-api/admin/super/bank-deposit-settings");
    renderSuperBankDepositSettings(out);
    setHint("superBankDepositHint", "");
  } catch (e) {
    const statusEl = getEl("superBankDepositStatusText");
    if (statusEl) {
      statusEl.textContent = "دریافت وضعیت ناموفق بود؛ از دکمه یا ربات سوپرادمین استفاده کن.";
      statusEl.dataset.state = "off";
    }
    const button = getEl("superBankDepositToggleBtn");
    if (button) {
      button.disabled = true;
      button.dataset.nextEnabled = "";
      button.setAttribute("aria-checked", "false");
      button.textContent = "وضعیت نامشخص؛ دوباره تلاش کنید";
      button.classList.add("danger");
      button.classList.remove("primary");
    }
    setLocalError("superBankDepositHint", e);
  }
}

async function toggleSuperBankDepositSettings() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) {
    throw new Error("این عملیات فقط برای سوپرادمین مجاز است.");
  }
  const button = getEl("superBankDepositToggleBtn");
  const enabled = String(button?.dataset?.nextEnabled || "false") === "true";
  if (!window.confirm((enabled ? "فعال‌سازی " : "غیرفعال‌سازی ") + "واریز کارت‌به‌کارت" + " برای کاربران؟\nاین تغییر مستقیماً روی امکان ثبت واریز جدید تأثیر می‌گذارد.")) return;
  if (button) button.disabled = true;
  setHint(
    "superBankDepositHint",
    enabled ? "در حال فعال‌سازی واریز کارت بانکی..." : "در حال غیرفعال‌سازی واریز کارت بانکی..."
  );
  try {
    const out = await apiFetch("/mini-api/admin/super/bank-deposit-settings", {
      method: "PUT",
      body: { enabled },
    });
    renderSuperBankDepositSettings(out);
    setHint(
      "superBankDepositHint",
      enabled
        ? "واریز کارت بانکی برای کاربران فعال شد."
        : "ساخت واریزی کارت بانکی جدید متوقف شد؛ درخواست‌های قبلی همچنان قابل بررسی هستند.",
      "success"
    );
    await refreshWallet();
  } finally {
    if (button && state.admin.bankDepositSettings) {
      renderSuperBankDepositSettings(state.admin.bankDepositSettings);
    } else if (button) {
      button.disabled = false;
    }
  }
}

async function toggleSuperCryptoSettings() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) {
    throw new Error("این عملیات فقط برای سوپرادمین مجاز است.");
  }
  const button = getEl("superCryptoToggleBtn");
  const enabled = String(button?.dataset?.nextEnabled || "false") === "true";
  if (!window.confirm((enabled ? "فعال‌سازی " : "غیرفعال‌سازی ") + "واریز رمزارزی" + " برای کاربران؟\nاین تغییر مستقیماً روی امکان ثبت واریز جدید تأثیر می‌گذارد.")) return;
  if (button) button.disabled = true;
  setHint(
    "superCryptoHint",
    enabled ? "در حال فعال‌سازی پرداخت ارز دیجیتال..." : "در حال غیرفعال‌سازی پرداخت ارز دیجیتال..."
  );
  try {
    const out = await apiFetch("/mini-api/admin/super/crypto-settings", {
      method: "PUT",
      body: { enabled },
    });
    renderSuperCryptoSettings(out);
    setHint(
      "superCryptoHint",
      enabled
        ? "پرداخت ارز دیجیتال برای کاربران فعال شد."
        : "صدور فاکتور جدید متوقف شد؛ فاکتورهای قبلی همچنان بررسی می‌شوند.",
      "success"
    );
    await refreshWallet();
  } finally {
    if (button && state.admin.cryptoSettings) {
      renderSuperCryptoSettings(state.admin.cryptoSettings);
    } else if (button) {
      button.disabled = false;
    }
  }
}

function renderSuperCryptoOpsResult(title, lines, ok) {
  const root = getEl("superCryptoOpsResult");
  if (!root) return;
  root.innerHTML = `
    <strong>${safeText(title)}</strong>
    <div>${(lines || []).map((line) => safeText(line)).join("<br />")}</div>
  `;
  root.dataset.state = ok ? "ok" : "warning";
  root.classList.remove("hidden");
}

async function checkSuperCryptoHealth() {
  setHint("superCryptoHint", "در حال بررسی سرویس‌های نرخ و شبکه...");
  const out = await apiFetch("/mini-api/admin/super/crypto-health");
  const failedRates = (out.rate_checks || [])
    .filter((item) => !item.ok)
    .map((item) => `${item.provider}/${item.asset}`);
  const failedChains = (out.chain_checks || [])
    .filter((item) => !item.ok)
    .map((item) => item.network);
  renderSuperCryptoOpsResult(
    "نتیجه سلامت سرویس‌ها",
    [
      `نرخ‌ها: ${out.rates_ok ? (failedRates.length ? `فعال با fallback؛ اختلال: ${failedRates.join("، ")}` : "سالم") : failedRates.join("، ") || "ناموفق"}`,
      `شبکه‌ها: ${out.chains_ok ? "سالم" : failedChains.join("، ") || "ناموفق"}`,
      `وضعیت نهایی: ${out.ok ? (out.degraded ? "فعال با کاهش افزونگی" : "سالم") : "نیازمند بررسی"}`,
    ],
    Boolean(out.ok && !out.degraded)
  );
  setHint("superCryptoHint", "بررسی سلامت تکمیل شد.", out.ok && !out.degraded ? "success" : "error");
}

async function checkSuperCryptoReconciliation() {
  setHint("superCryptoHint", "در حال تطبیق بلاک‌چین و دفتر کیف پول...");
  const out = await apiFetch("/mini-api/admin/super/crypto-reconciliation");
  renderSuperCryptoOpsResult(
    "تطبیق ۲۴ ساعت اخیر",
    [
      `فاکتور شارژشده: ${Number(out.credited_invoices_count || 0)} مورد`,
      `مجموع شارژ: ${toman(out.credited_toman_total || 0)}`,
      `تراکنش بدون فاکتور: ${Number(out.unmatched_onchain_count || 0)}`,
      `فاکتور بدون مشاهده زنجیره: ${Number(out.missing_onchain_count || 0)}`,
      `مغایرت کیف پول: ${Number(out.ledger_mismatch_count || 0)}`,
      `وضعیت نهایی: ${out.ok ? "سالم" : "نیازمند بررسی"}`,
    ],
    Boolean(out.ok)
  );
  setHint("superCryptoHint", "تطبیق تکمیل شد.", out.ok ? "success" : "error");
}

async function refreshSuperAdminList() {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) return;
  const out = await apiFetch("/mini-api/admin/super/admins");
  renderSuperAdminList(out);
}

function adminRoleLabel(role) {
  const key = String(role || "").trim().toUpperCase();
  return ADMIN_ROLE_LABELS[key] || key || "-";
}

function adminAuditActionLabel(action) {
  const key = String(action || "").trim();
  return ADMIN_AUDIT_ACTION_LABELS[key] || key || "-";
}

function adminRiskSeverityLabel(severity) {
  const key = String(severity || "").trim().toLowerCase();
  if (key === "danger" || key === "error") return "بحرانی";
  if (key === "warning") return "هشدار";
  if (key === "success") return "سالم";
  return "اطلاع";
}

function adminServiceStatusClass(service) {
  if (service?.ok === true) return "is-ok";
  if (service?.ok === false) return "is-bad";
  return "is-muted";
}

function adminServiceStatusLabel(service) {
  const raw = String(service?.status || "").trim().toUpperCase();
  if (service?.ok === true || raw === "OK") return "سالم";
  if (service?.ok === false || raw === "FAIL" || raw === "ERROR") return "خطا";
  if (raw === "MONITORED") return "در پایش سرور";
  return raw ? service.status : "در حال بررسی";
}

const ADMIN_OPS_POLL_INTERVAL_MS = 45_000;
let adminOpsPollTimer = null;
let adminOpsInFlight = null;
let adminOpsLastSuccessAt = 0;

function setAdminOpsDashboardStatus(status, message) {
  const label = getEl("adminOpsStatus");
  const updated = getEl("adminOpsUpdatedAt");
  const root = getEl("adminOpsDashboard");
  if (label) {
    label.textContent = message;
    label.dataset.state = status;
  }
  if (root) root.setAttribute("aria-busy", String(status === "loading"));
  if (updated) {
    updated.textContent = adminOpsLastSuccessAt
      ? "آخرین دریافت: " + new Date(adminOpsLastSuccessAt).toLocaleTimeString("fa-IR", {hour: "2-digit", minute: "2-digit"})
      : "هنوز به‌روزرسانی نشده";
  }
}

function renderAdminOpsDashboard(payload) {
  const root = getEl("adminOpsDashboard");
  if (!root) return;
  const counts = payload?.counts || {};
  const services = Array.isArray(payload?.system?.services) ? payload.system.services : [];
  const games = Array.isArray(payload?.active_games) ? payload.active_games : [];
  const pendingWithdraws = Number(counts.pending_withdraws || 0) + Number(counts.approved_withdraws || 0);
  const countCards = [
    ["بازی فعال", Number(payload?.active_games_total ?? games.length), "مشاهده و کنترل بازی‌ها", "adminGamesList", "🎲"],
    ...(payload?.finance_visible === false ? [] : [
      ["واریز در انتظار", Number(counts.pending_deposits || 0), "بازکردن صف رسیدها", "adminDepositsList", "↓"],
      ["برداشت در صف", pendingWithdraws, "مشاهده درخواست‌ها", "adminWithdrawsList", "↑"],
      ["کریپتو نیازمند بررسی", Number(counts.crypto_needs_review || 0), "بازکردن واریزهای رمزارز", "adminCryptoDepositsList", "◇"],
      ["هشدار ریسک ۲۴ساعت", Number(counts.risk_events_24h || 0), "مشاهده هشدارها", "adminRiskAlertsList", "!"],
    ]),
  ];
  const countHtml = countCards.map(([label, value, hint, target, icon]) =>
    '<button type="button" class="admin-ops-count admin-ops-count-v11 admin-ops-route-card" data-ops-target="' + safeText(target) + '" aria-label="' + safeText(label + "؛ " + hint) + '">' +
      '<span class="admin-ops-route-icon" aria-hidden="true">' + safeText(icon) + '</span>' +
      '<span>' + safeText(label) + '</span>' +
      '<strong>' + safeText(toFaDigits(Number.isFinite(value) ? value : 0)) + '</strong>' +
      '<small>' + safeText(hint) + ' <span aria-hidden="true">←</span></small>' +
    '</button>'
  ).join("");
  const servicesHtml = services.length ? services.map((svc, index) =>
    '<button type="button" class="admin-service-pill admin-ops-service-detail ' + adminServiceStatusClass(svc) +
      '" data-ops-service="' + index + '" aria-label="جزئیات سرویس ' + safeText(svc.title || svc.key || "-") + '">' +
      '<strong>' + safeText(svc.title || svc.key || "-") + '</strong>' +
      '<span>' + safeText(adminServiceStatusLabel(svc)) + '</span>' +
      '<small>مشاهده جزئیات ←</small>' +
    '</button>'
  ).join("") : '<div class="admin-ops-no-data-v11">اطلاعات وضعیت سرویس‌ها هنوز در دسترس نیست.</div>';
  const gamesHtml = games.length ? games.map((g) =>
    '<article class="admin-ops-game">' +
      '<strong>بازی #' + safeText(toFaDigits(g.id)) + ' | ' + safeText(statusLabel(g.status)) + '</strong>' +
      '<span>آخرین عدد: ' + safeText(g.last_number ?? "-") +
        ' | اعلام: ' + safeText(g.called_count || 0) + '/۹۰</span>' +
      '<span>کارت: ' + safeText(g.cards_count || 0) +
        ' | بازیکن: ' + safeText(g.players_count || 0) +
        ' | جایزه: ' + safeText(toman(g.prize_pool || 0)) + '</span>' +
      '<button class="small-btn admin-ops-open-game" data-game-id="' + safeText(g.id) +
        '" type="button">مشاهده بازی</button>' +
    '</article>'
  ).join("") : '<div class="admin-ops-no-data-v11">در حال حاضر بازی فعالی وجود ندارد. این وضعیت به معنی خطا نیست.</div>';

  root.innerHTML =
    '<section class="admin-ops-group-v11" aria-label="شاخص‌های اصلی">' +
      '<div class="admin-ops-section-title"><h4>شاخص‌های اصلی</h4><span>از اطلاعات سرور</span></div>' +
      '<div class="admin-ops-counts">' + countHtml + '</div>' +
    '</section>' +
    '<section class="admin-ops-group-v11" aria-label="سلامت زیرساخت">' +
      '<div class="admin-ops-section-title"><h4>وضعیت سرویس‌ها</h4><span>بر اساس گزارش API</span></div>' +
      '<div class="admin-ops-services">' + servicesHtml + '</div>' +
    '</section>' +
    '<section class="admin-ops-group-v11" aria-label="بازی‌های فعال">' +
      '<div class="admin-ops-section-title"><h4>بازی‌های فعال</h4><span>' +
      safeText(toFaDigits(games.length)) + ' بازی</span></div>' +
      '<div class="admin-ops-games">' + gamesHtml + '</div>' +
    '</section>';

  root.querySelectorAll(".admin-ops-route-card").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-ops-target") || "";
      jumpToAdminSectionV2(target);
    });
  });
  root.querySelectorAll(".admin-ops-service-detail").forEach((btn) => {
    btn.addEventListener("click", () => {
      const index = Number(btn.getAttribute("data-ops-service"));
      const svc = services[index];
      const detail = getEl("adminOpsServiceDetail");
      if (!svc || !detail) return;
      detail.hidden = false;
      detail.replaceChildren();
      const title = document.createElement("strong");
      title.textContent = String(svc.title || svc.key || "سرویس");
      const state = document.createElement("p");
      state.textContent = "وضعیت گزارش‌شده: " + String(adminServiceStatusLabel(svc));
      const note = document.createElement("small");
      note.textContent = "این نتیجه از پاسخ API دریافت شده است؛ برای تشخیص قطعی اختلال، لاگ سرور را بررسی کنید.";
      detail.append(title, state, note);
      detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });
  root.querySelectorAll(".admin-ops-open-game").forEach((btn) => {
    btn.addEventListener("click", () => {
      const gid = Number(btn.getAttribute("data-game-id") || "0");
      if (!gid) return;
      setAdminSelectedGame(gid);
      switchToView("games");
      openLiveGame(gid).catch((e) => setAdminLocalError("adminActionHint", e));
    });
  });
}

async function refreshAdminOpsDashboard() {
  if (!state.admin.enabled) return;
  if (adminOpsInFlight) return adminOpsInFlight;
  setAdminOpsDashboardStatus("loading", adminOpsLastSuccessAt ? "در حال دریافت اطلاعات تازه..." : "در حال بارگذاری داشبورد...");
  const request = (async () => {
    try {
      const out = await apiFetch("/mini-api/admin/ops-dashboard");
      if (!state.admin.enabled) return;
      renderAdminOpsDashboard(out);
      adminOpsLastSuccessAt = Date.now();
      setAdminOpsDashboardStatus("fresh", "اطلاعات به‌روز است");
    } catch (err) {
      setAdminOpsDashboardStatus("error", "ارتباط برقرار نشد؛ برای تلاش دوباره تازه‌سازی کنید.");
      const root = getEl("adminOpsDashboard");
      if (root && !adminOpsLastSuccessAt) {
        root.innerHTML = '<div class="admin-ops-error-v11" role="alert">نمایش داده‌ها موقتاً ممکن نیست. با دکمه تازه‌سازی دوباره تلاش کنید.</div>';
      }
      throw err;
    }
  })();
  adminOpsInFlight = request;
  try { await request; } finally { adminOpsInFlight = null; }
}

function startAdminOpsAutoRefresh() {
  if (adminOpsPollTimer) return;
  adminOpsPollTimer = setInterval(() => {
    if (!state.admin.enabled || !isAdminViewActive() || document.visibilityState === "hidden") return;
    refreshAdminOpsDashboard().catch(() => {});
  }, ADMIN_OPS_POLL_INTERVAL_MS);
}

function stopAdminOpsAutoRefresh() {
  if (adminOpsPollTimer) clearInterval(adminOpsPollTimer);
  adminOpsPollTimer = null;
}

function renderAdminAuditLogs(payload) {
  const root = getEl("adminAuditLogsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">لاگ عملیاتی ثبت نشده است.</div>';
    return;
  }
  root.innerHTML = items
    .map((item) => {
      const details = item?.details && typeof item.details === "object" ? item.details : {};
      const summaryParts = [];
      if (details.game_id) summaryParts.push(`بازی #${details.game_id}`);
      if (details.number) summaryParts.push(`عدد ${details.number}`);
      if (details.role) summaryParts.push(`نقش ${adminRoleLabel(details.role)}`);
      if (details.amount || details.amount_toman || details.requested_amount) {
        summaryParts.push(toman(details.amount || details.amount_toman || details.requested_amount));
      }
      return `
        <div class="history-item admin-audit-item" data-admin-audit-id="${safeText(item.id)}">
          <strong>${safeText(adminAuditActionLabel(item.action))}</strong>
          <div class="history-meta">
            ادمین/کاربر: ${safeText(item.actor_label || item.actor_tg_user_id || item.actor_user_id || "-")}<br />
            سطح: ${safeText(item.actor_scope || "-")}<br />
            هدف: ${safeText(item.target_type || "-")} #${safeText(item.target_id || "-")}<br />
            ${summaryParts.length ? `جزئیات: ${safeText(summaryParts.join(" | "))}<br />` : ""}
            زمان: ${safeText(formatFaDateTime(item.created_at))}
          </div>
        </div>
      `;
    })
    .join("");
}

async function refreshAdminAuditLogs() {
  if (!state.admin.enabled) return;
  const out = await apiFetch("/mini-api/admin/audit/logs?limit=70");
  renderAdminAuditLogs(out);
}

function renderAdminRiskAlerts(payload) {
  const root = getEl("adminRiskAlertsList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  if (!items.length) {
    root.innerHTML = '<div class="empty">هشدار ریسک فعالی دیده نشد.</div>';
    return;
  }
  root.innerHTML = items
    .map((item) => `
      <div class="history-item admin-risk-item severity-${safeText(String(item.severity || "info").toLowerCase())}" data-risk-target-type="${safeText(item.target_type || "")}" data-risk-target-id="${safeText(item.target_id || 0)}">
        <strong>${safeText(item.title || "-")} <span class="admin-risk-severity">${safeText(adminRiskSeverityLabel(item.severity))}</span></strong>
        <div class="history-meta">
          ${safeText(item.body || "-")}<br />
          هدف: ${safeText(item.target_type || "-")} ${item.target_id ? `#${safeText(item.target_id)}` : ""}<br />
          زمان: ${safeText(formatFaDateTime(item.created_at))}
        </div>
      </div>
    `)
    .join("");
}

async function refreshAdminRiskAlerts() {
  if (!state.admin.enabled) return;
  const out = await apiFetch("/mini-api/admin/risk-alerts");
  renderAdminRiskAlerts(out);
}

function autopilotLevelLabel(level) {
  const key = String(level || "").toUpperCase();
  return {
    LOW: "خطی ۱",
    MEDIUM: "خطی ۲",
    HIGH: "پرکردنی",
  }[key] || key || "-";
}

function autopilotModeLabel(mode) {
  return String(mode || "").toUpperCase() === "AUTO" ? "خودکار" : "دستی";
}

function setAdminGameMode(mode, options = {}) {
  const key = String(mode || "").toUpperCase() === "AUTO" ? "AUTO" : "MANUAL";
  const persist = options?.persist !== false;
  const manualSection = getEl("adminManualModeSection");
  const autoSection = getEl("adminAutoModeSection");
  const manualBtn = getEl("adminGameModeManualBtn");
  const autoBtn = getEl("adminGameModeAutoBtn");

  manualSection?.classList.toggle("hidden", key !== "MANUAL");
  autoSection?.classList.toggle("hidden", key !== "AUTO");
  manualBtn?.classList.toggle("active", key === "MANUAL");
  autoBtn?.classList.toggle("active", key === "AUTO");
  manualBtn?.setAttribute("aria-pressed", String(key === "MANUAL"));
  autoBtn?.setAttribute("aria-pressed", String(key === "AUTO"));

  if (persist) {
    try {
      localStorage.setItem("davarna_admin_game_mode", key);
    } catch (_) {}
  }

  if (key === "AUTO") {
    refreshAdminAutopilotConfig({ force: true }).catch(() => {});
  }
}

function restoreAdminGameMode() {
  let saved = "MANUAL";
  try {
    saved = String(localStorage.getItem("davarna_admin_game_mode") || "MANUAL").toUpperCase();
  } catch (_) {}
  setAdminGameMode(saved === "AUTO" ? "AUTO" : "MANUAL", { persist: false });
}

let adminAutopilotRefreshRequest = null;
let adminAutopilotConfigEpoch = 0;

function autopilotEditorSyncStatus(message = "") {
  const root = getEl("adminAutopilotList");
  if (!root) return;
  let status = getEl("adminAutopilotSyncStatus");
  if (!status) {
    status = document.createElement("div");
    status.id = "adminAutopilotSyncStatus";
    status.className = "meta";
    status.setAttribute("role", "status");
    root.before(status);
  }
  status.textContent = message;
  status.hidden = !message;
}

function renderAdminAutopilotConfig(payload) {
  const root = getEl("adminAutopilotList");
  if (!root) return;
  const items = Array.isArray(payload?.items) ? payload.items : [];
  const canEditCommission = Boolean(payload?.can_edit_commission);
  if (!items.length) {
    if (!root.querySelector("[data-autopilot-level]")) {
      root.innerHTML = '<div class="empty">تنظیمات بازی خودکار هنوز ایجاد نشده است.</div>';
    } else {
      autopilotEditorSyncStatus("تنظیمات تازه دریافت نشد؛ تغییرات واردشده شما حفظ شده است.");
    }
    return;
  }

  const staged = document.createElement("div");
  staged.innerHTML = items
    .map((item) => {
      const level = String(item?.level || "").toUpperCase();
      const enabled = Boolean(item?.enabled);
      const price = item?.card_price == null ? "" : String(item.card_price);
      const rate = Number(item?.commission_rate || 0) * 100;
      const drawInterval = Number(item?.draw_interval_seconds || 10);
      const repeatInterval = Math.max(Number(item?.repeat_interval_seconds ?? 60), Number(item?.cooldown_seconds ?? 0));
      const countdown = Number(item?.countdown_seconds || 30);
      const commissionDisabled = canEditCommission ? "" : "disabled";
      const statusText = enabled ? "فعال" : "غیرفعال";
      const priceText = price ? toman(Number(price)) : "قیمت تعریف نشده";

      return `
        <details class="autopilot-level-card ${enabled ? "is-enabled" : ""}" data-autopilot-level="${safeText(level)}">
          <summary class="autopilot-level-summary">
            <div class="autopilot-level-main">
              <span class="autopilot-level-dot" aria-hidden="true"></span>
              <div>
                <strong>${safeText(autopilotLevelLabel(level))}</strong>
                <small data-autopilot-status>${safeText(statusText)} • ${safeText(priceText)}</small>
              </div>
            </div>
            <div class="autopilot-level-quick">
              <span>هر ${safeText(toFaDigits(drawInterval))} ثانیه</span>
              <span>بازی بعدی ${safeText(toFaDigits(repeatInterval))} ثانیه</span>
            </div>
          </summary>

          <div class="autopilot-level-body">
            <div class="autopilot-mode-note">
              <strong>اجرای کامل توسط سیستم</strong>
              <span>ساخت، شروع، شماره‌خوانی و پایان بازی در این حالت خودکار است.</span>
            </div>

            <label class="autopilot-enable-row">
              <input id="autopilotEnabled_${safeText(level)}" type="checkbox" ${enabled ? "checked" : ""} />
              <span>
                <strong>فعال بودن این سطح</strong>
                <small>این کلید جداگانه ذخیره می‌شود. در حالت خاموش، سیستم برای این سطح بازی جدید نمی‌سازد.</small>
              </span>
            </label>

            <div class="admin-grid-two autopilot-primary-fields">
              <div>
                <label for="autopilotPrice_${safeText(level)}">قیمت هر کارت (تومان)</label>
                <input id="autopilotPrice_${safeText(level)}" type="text" inputmode="numeric"
                  value="${safeText(price)}" placeholder="مثلاً 5000" />
              </div>

              <div>
                <label for="autopilotDrawInterval_${safeText(level)}">فاصله اعلام اعداد</label>
                <select id="autopilotDrawInterval_${safeText(level)}">
                  ${(item.allowed_draw_intervals || DRAW_INTERVALS).map((value) => `
                    <option value="${value}" ${drawInterval === value ? "selected" : ""}>${toFaDigits(value)} ثانیه</option>
                  `).join("")}
                </select>
              </div>

              <div>
                <label for="autopilotCountdown_${safeText(level)}">شمارش معکوس شروع</label>
                <input id="autopilotCountdown_${safeText(level)}" type="text" inputmode="numeric"
                  value="${safeText(String(item?.countdown_seconds ?? 30))}" />
                <small class="field-help">۵ تا ۶۰۰ ثانیه پس از رسیدن به حداقل بازیکن؛ تغییر مدت آمادگی، تایمر آغازشده را جابه‌جا نمی‌کند.</small>
              </div>

              <div>
                <label for="autopilotRepeat_${safeText(level)}">استراحت تا ساخت بازی بعدی</label>
                <input id="autopilotRepeat_${safeText(level)}" type="text" inputmode="numeric"
                  value="${safeText(String(repeatInterval))}" />
                <small class="field-help">از پایان بازی قبلی تا ساخت دور بعدی این سطح، حداقل ۶۰ ثانیه.</small>
              </div>
            </div>

            <details class="autopilot-advanced">
              <summary>تنظیمات بیشتر</summary>
              <div class="admin-grid-two">
                <div>
                  <label for="autopilotAnnounce_${safeText(level)}">اعلان قبل از بازی</label>
                  <input id="autopilotAnnounce_${safeText(level)}" type="text" inputmode="numeric"
                    value="${safeText(String(item?.announce_before_seconds ?? 300))}" />
                  <small class="field-help">ثانیه</small>
                </div>

                <div>
                  <label for="autopilotRequirement_${safeText(level)}">شرط شروع خودکار</label>
                  <select id="autopilotRequirement_${safeText(level)}">
                    <option value="PLAYERS" ${(item.start_requirement || "PLAYERS") === "PLAYERS" ? "selected" : ""}>فقط بازیکنان</option>
                    <option value="CARDS" ${item.start_requirement === "CARDS" ? "selected" : ""}>فقط فروش کارت</option>
                    <option value="BOTH" ${item.start_requirement === "BOTH" ? "selected" : ""}>بازیکنان و فروش کارت</option>
                  </select>
                  <label for="autopilotMinCards_${safeText(level)}">حداقل مجموع کارت فروخته‌شده</label>
                  <input id="autopilotMinCards_${safeText(level)}" type="number" min="1" max="10000" value="${safeText(item.min_cards_sold ?? 2)}" />
                  <label for="autopilotMinPlayers_${safeText(level)}">حداقل بازیکن مجزا برای شروع خودکار</label>
                  <input id="autopilotMinPlayers_${safeText(level)}" type="text" inputmode="numeric"
                    value="${safeText(String(item.min_unique_players ?? ""))}" />
                  <small class="field-help">هر خریدار یک نفر حساب می‌شود. تغییر حد نصاب، مهلت آمادگی لابی این سطح را از نو محاسبه می‌کند.</small>
                </div>

                <div>
                  <label for="autopilotCommission_${safeText(level)}">کمیسیون (%)</label>
                  <input id="autopilotCommission_${safeText(level)}" type="text" inputmode="decimal"
                    value="${safeText(String(rate))}" ${commissionDisabled} />
                  <small class="field-help">${canEditCommission ? "برای بازی‌های جدید این سطح ذخیره می‌شود" : "امکان تغییر ندارید"}</small>
                </div>

              </div>
            </details>

            <div class="autopilot-save-row">
              <button
                class="small-btn primary"
                type="button"
                data-autopilot-save="${safeText(level)}"
                data-can-edit-commission="${canEditCommission ? "1" : "0"}"
              >
                ذخیره تنظیمات ${safeText(autopilotLevelLabel(level))}
              </button>
              <span class="meta">تاپیک: ${safeText(item?.topic_id == null ? "تعریف نشده" : String(item.topic_id))}</span>
            </div>
            <div id="adminAutopilotHint_${safeText(level)}" class="step-hint"></div>
          </div>
        </details>
      `;
    })
    .join("");

  // Reconcile by level. Polling must not replace a focused or unsaved form.
  const previous = new Map([...root.querySelectorAll("[data-autopilot-level]")]
    .map((card) => [card.dataset.autopilotLevel, card]));
  const signatures = new Map(items.map((item) =>
    [String(item.level || "").toUpperCase(), JSON.stringify([item, canEditCommission])]));
  if (!previous.size) root.replaceChildren();
  for (const next of [...staged.children]) {
    next.dataset.serverSignature = signatures.get(next.dataset.autopilotLevel) || "";
    const current = previous.get(next.dataset.autopilotLevel);
    if (!current) { root.append(next); continue; }
    if (current.dataset.dirty === "1" || current.dataset.saving === "1" ||
        current.contains(document.activeElement) || current.dataset.serverSignature === next.dataset.serverSignature) {
      // Preserve drafts without retaining a commission permission revoked by the server.
      const save = current.querySelector("[data-autopilot-save]");
      if (save) save.dataset.canEditCommission = canEditCommission ? "1" : "0";
      const commission = current.querySelector('[id^="autopilotCommission_"]');
      if (commission) commission.disabled = !canEditCommission;
      // The independent enable switch is not part of a retained settings draft.
      if (current.dataset.saving !== "1") {
        const serverEnabled = next.querySelector('[id^="autopilotEnabled_"]');
        if (serverEnabled) applyAdminAutopilotEnabled(current, serverEnabled.checked);
      }
      continue;
    }
    next.open = current.open;
    next.querySelector(".autopilot-advanced").open = current.querySelector(".autopilot-advanced").open;
    current.replaceWith(next);
  }
  root.dataset.autopilotDirty = root.querySelector('[data-dirty="1"]') ? "1" : "0";

  if (!root.dataset.autopilotEditorBound) {
    root.dataset.autopilotEditorBound = "1";

    const markDirty = (ev) => {
      const card = ev.target?.closest?.("[data-autopilot-level]");
      if (!card || ev.target?.id?.startsWith("autopilotEnabled_")) return;
      card.dataset.dirty = "1";
      card.dataset.editRevision = String(Number(card.dataset.editRevision || 0) + 1);
      root.dataset.autopilotDirty = "1";
    };
    root.addEventListener("input", markDirty);
    root.addEventListener("change", markDirty);
    root.addEventListener("change", (ev) => {
      const input = ev.target;
      if (!input?.id?.startsWith("autopilotEnabled_")) return;
      saveAdminAutopilotEnabled(input).catch((err) => {
        showToast(localizeApiError(err?.message || err), "error");
      });
    });

    root.addEventListener("click", (ev) => {
      const btn = ev.target?.closest?.("[data-autopilot-save]");
      if (!btn) return;
      const level = String(btn.dataset.autopilotSave || "").toUpperCase();
      const canEdit = String(btn.dataset.canEditCommission || "") === "1";
      saveAdminAutopilotLevel(level, canEdit, btn).catch((err) => {
        setHint(
          `adminAutopilotHint_${level}`,
          localizeApiError(err?.message || err || "خطا در ذخیره تنظیمات"),
          "error",
        );
      });
    });
  }
}

function applyAdminAutopilotEnabled(card, enabled) {
  const input = card.querySelector('[id^="autopilotEnabled_"]');
  if (!input) return;
  input.defaultChecked = enabled;
  input.checked = enabled;
  card.classList.toggle("is-enabled", enabled);
  const summary = card.querySelector("[data-autopilot-status]");
  if (summary) {
    summary.textContent = summary.textContent.replace(
      /^(فعال|غیرفعال)(?= • )/, enabled ? "فعال" : "غیرفعال"
    );
  }
}

async function saveAdminAutopilotEnabled(input) {
  const card = input.closest("[data-autopilot-level]");
  const key = String(card?.dataset.autopilotLevel || "").toUpperCase();
  if (!["LOW", "MEDIUM", "HIGH"].includes(key)) throw new Error("سطح بازی نامعتبر است.");
  const previous = input.defaultChecked;
  if (card.dataset.saving === "1") {
    input.checked = previous;
    return;
  }
  const enabled = input.checked;
  if (enabled === previous) return;

  // Preserve previous explicit activation semantics; disabling changes only enabled.
  const body = enabled
    ? { enabled: true, scheduler_mode: "AUTO", start_mode: "AUTO", draw_mode: "AUTO" }
    : { enabled: false };
  const button = card.querySelector("[data-autopilot-save]");
  const hintId = "adminAutopilotHint_" + key;
  card.dataset.saving = "1";
  input.disabled = true;
  if (button) button.disabled = true;
  setHint(hintId, "در حال ذخیره وضعیت سطح...");
  let message, type;
  try {
    const out = await apiFetch("/mini-api/admin/autopilot/config/" + key, {
      method: "PUT",
      body,
    });
    if (out?.ok !== true || out?.item?.enabled !== enabled ||
        String(out?.item?.level || "").toUpperCase() !== key) {
      throw new Error("سرور وضعیت درخواستی را تأیید نکرد.");
    }
    applyAdminAutopilotEnabled(card, enabled);
    message = enabled ? "سطح فعال شد." : "سطح غیرفعال شد.";
    type = "success";
  } catch (err) {
    applyAdminAutopilotEnabled(card, previous);
    message = "تأیید ذخیره ناموفق بود؛ وضعیت از سرور بازخوانی می‌شود. " +
      localizeApiError(err?.message || err);
    type = "error";
  } finally {
    adminAutopilotConfigEpoch += 1;
    card.dataset.saving = "0";
    input.disabled = false;
    if (button) button.disabled = false;
  }
  setHint(hintId, message, type);
  showToast(message, type);
  await refreshAdminAutopilotConfig({ afterSave: true });
}

async function saveAdminAutopilotLevel(level, canEditCommission, button = null) {
  const key = String(level || "").toUpperCase();
  if (!["LOW", "MEDIUM", "HIGH"].includes(key)) {
    throw new Error("سطح بازی نامعتبر است.");
  }

  const enabledInput = getEl(`autopilotEnabled_${key}`);
  const card = enabledInput?.closest("[data-autopilot-level]");
  if (card?.dataset.saving === "1") return;
  const price = parseIntegerStrict(getVal(`autopilotPrice_${key}`));
  const countdown = parseIntegerStrict(getVal(`autopilotCountdown_${key}`));
  const repeatInterval = parseIntegerStrict(getVal(`autopilotRepeat_${key}`));
  const minPlayers = parseIntegerStrict(getVal(`autopilotMinPlayers_${key}`));
  const announceBefore = parseIntegerStrict(getVal(`autopilotAnnounce_${key}`));
  const drawInterval = parseIntegerStrict(getVal(`autopilotDrawInterval_${key}`));

  if (price == null || price < 1000) throw new Error("قیمت کارت باید حداقل ۱,۰۰۰ تومان باشد.");
  if (countdown == null || countdown < 5) throw new Error("شمارش معکوس باید حداقل ۵ ثانیه باشد.");
  if (repeatInterval == null || repeatInterval < 60 || repeatInterval > 86400) throw new Error("استراحت بین دو بازی باید بین ۶۰ تا ۸۶۴۰۰ ثانیه باشد.");
  if (minPlayers == null || minPlayers < 1 || minPlayers > 2147483647) throw new Error("حداقل بازیکن باید یک عدد صحیح مثبت و قابل ذخیره باشد.");
  if (announceBefore == null || announceBefore < 10) throw new Error("زمان اعلان باید حداقل ۱۰ ثانیه باشد.");
  if (!DRAW_INTERVALS.includes(drawInterval)) throw new Error("فاصله اعلام اعداد نامعتبر است.");

  const payload = {
    card_price: price,
    countdown_seconds: countdown,
    announce_before_seconds: announceBefore,
    draw_interval_seconds: drawInterval,
  };

  // Keep both legacy values intact unless the displayed effective delay was edited.
  if (repeatInterval !== Number(getEl(`autopilotRepeat_${key}`).defaultValue)) {
    payload.repeat_interval_seconds = repeatInterval;
    payload.cooldown_seconds = 0;
  }
  const modeInput = getEl(`autopilotRequirement_${key}`);
  const cardsInput = getEl(`autopilotMinCards_${key}`);
  const minimumCards = parseIntegerStrict(cardsInput.value);
  if (!minimumCards || minimumCards < 1 || minimumCards > 10000) throw new Error("حداقل فروش کارت باید بین ۱ و ۱۰٬۰۰۰ باشد.");
  const savedMode = [...modeInput.options].find(option => option.defaultSelected)?.value;
  if (modeInput.value !== savedMode) payload.start_requirement = modeInput.value;
  if (minimumCards !== Number(cardsInput.defaultValue)) payload.min_cards_sold = minimumCards;
  const minInput = getEl(`autopilotMinPlayers_${key}`);
  if (minPlayers !== Number(minInput.defaultValue)) payload.min_unique_players = minPlayers;
  if (canEditCommission) {
    const rawRate = toEnglishDigits(String(getVal(`autopilotCommission_${key}`) || "")).trim().replace(",", ".");
    const percent = Number(rawRate);
    if (!Number.isFinite(percent) || percent < 0 || percent >= 100) {
      throw new Error("کمیسیون باید بین ۰ تا کمتر از ۱۰۰ درصد باشد.");
    }
    payload.commission_rate = percent / 100;
  }

  const hintId = `adminAutopilotHint_${key}`;
  const submittedRevision = card?.dataset.editRevision || "0";
  setHint(hintId, "در حال ذخیره...");
  if (card) card.dataset.saving = "1";
  if (button) button.disabled = true;
  if (enabledInput) enabledInput.disabled = true;

  try {
    await apiFetch(`/mini-api/admin/autopilot/config/${key}`, {
      method: "PUT",
      body: payload,
    });
    // A retained draft compares subsequent edits against the values just saved.
    if ("start_requirement" in payload) {
      for (const option of modeInput.options) option.defaultSelected = option.value === payload.start_requirement;
    }
    if ("min_cards_sold" in payload) cardsInput.defaultValue = String(minimumCards);
    if ("min_unique_players" in payload) minInput.defaultValue = String(minPlayers);
    if ("repeat_interval_seconds" in payload) getEl(`autopilotRepeat_${key}`).defaultValue = String(repeatInterval);
    adminAutopilotConfigEpoch += 1;
    const editedWhileSaving = (card?.dataset.editRevision || "0") !== submittedRevision;
    if (card) {
      card.dataset.saving = "0";
      if (!editedWhileSaving) card.dataset.dirty = "0";
    }
    await refreshAdminAutopilotConfig({ afterSave: true });
    setHint(hintId, editedWhileSaving ? "تنظیمات ارسال‌شده ذخیره شد؛ تغییرات جدید شما هنوز ذخیره نشده است." : "تنظیمات بازی خودکار ذخیره شد.", "success");
  } finally {
    if (card) card.dataset.saving = "0";
    if (button) button.disabled = false;
    if (enabledInput) enabledInput.disabled = false;
  }
}

async function refreshAdminAutopilotConfig(options = {}) {
  if (!state.admin.enabled) return;
  const root = getEl("adminAutopilotList");
  if (adminAutopilotRefreshRequest) {
    await adminAutopilotRefreshRequest;
    if (options.afterSave) return refreshAdminAutopilotConfig();
    return;
  }
  const epoch = adminAutopilotConfigEpoch;
  adminAutopilotRefreshRequest = (async () => {
    try {
      const out = await apiFetch("/mini-api/admin/autopilot/config");
      if (epoch !== adminAutopilotConfigEpoch) return;
      autopilotEditorSyncStatus();
      renderAdminAutopilotConfig(out);
    } catch (err) {
      const msg = localizeApiError(err?.message || err || "");
      autopilotEditorSyncStatus("بازخوانی انجام نشد؛ مقادیر واردشده حفظ شدند. " + msg);
      if (root && !root.querySelector("[data-autopilot-level]")) {
        root.innerHTML = '<div class="empty">دریافت تنظیمات ممکن نشد؛ دوباره بازخوانی کنید.</div>';
      }
    }
  })();
  try { await adminAutopilotRefreshRequest; }
  finally { adminAutopilotRefreshRequest = null; }
}

async function refreshAdminPanel(options = {}) {
  const silent = Boolean(options?.silent);
  if (!state.admin.enabled) return;
  await Promise.allSettled([
    ...(!silent ? [refreshAdminOpsDashboard()] : []),
    refreshAdminAutopilotConfig(),
    refreshSystemGameClocks(),
    refreshAdminCreateOptions(),
    refreshAdminGames(),
    refreshAdminRiskAlerts(),
    refreshAdminAuditLogs(),
    refreshAdminDeposits(),
    refreshAdminCryptoDeposits(),
    refreshAdminWithdraws(),
    refreshAdminUsersPanel({ silent }),
    refreshSuperAdminList(),
    refreshSuperCryptoSettings(),
    refreshSuperBankDepositSettings(),
    refreshSuperBankDestinations(),
  ]);
}

function requireAdminSelectedGame() {
  const gid = selectedAdminGameId();
  if (!gid) throw new Error("ابتدا یک بازی از لیست مدیریت انتخاب کنید.");
  return gid;
}

function parseIntegerStrict(raw) {
  const s = toEnglishDigits(String(raw || "")).trim();
  if (!s) return null;
  if (!/^-?\d+$/.test(s)) return null;
  const n = Number(s);
  return Number.isFinite(n) ? Math.trunc(n) : null;
}

async function adminCreateGame() {
  let groupId = parseIntegerStrict(getVal("adminCreateGroupIdInput"));
  if (groupId == null) {
    groupId = parseIntegerStrict(state.admin?.create?.groupId);
  }

  let topicId = parseIntegerStrict(getVal("adminCreateTopicIdInput"));
  if (topicId == null) {
    topicId = parseIntegerStrict(state.admin?.create?.selectedTopicId);
  }

  let cardPrice = parsePositiveInt(getVal("adminCreateCardPriceInput"));
  const commissionRaw = toEnglishDigits(String(getVal("adminCreateCommissionInput") || "")).trim().replace(",", ".");
  const commissionPercent = Number(commissionRaw);

  if (state.admin?.create?.enforceTopic && topicId == null) {
    throw new Error("ابتدا یکی از تاپیک‌های بازی را انتخاب کنید.");
  }
  if (groupId == null) throw new Error("شناسه گروه در تنظیمات مشخص نیست.");
  if (groupId === 0) throw new Error("شناسه گروه نامعتبر است.");
  if (topicId != null && topicId <= 0) throw new Error("شناسه تاپیک نامعتبر است.");
  if (!cardPrice || cardPrice <= 0) throw new Error("قیمت کارت باید بیشتر از صفر باشد.");
  if (!Number.isFinite(commissionPercent) || commissionPercent < 0 || commissionPercent >= 100) {
    throw new Error("کمیسیون باید بین ۰ تا کمتر از ۱۰۰ درصد باشد.");
  }

  setAdminCreateTopic(topicId, { silent: true });
  setHint("adminCreateHintMsg", "در حال ایجاد بازی جدید...");
  const body = {
    tg_group_id: Number(groupId),
    tg_topic_id: topicId == null ? null : Number(topicId),
    card_price: Number(cardPrice),
    commission_rate: commissionPercent / 100,
    source_game_id: null,
    idempotency_key: idem("mini_admin_create_game"),
  };
  const res = await apiFetch("/mini-api/admin/games/create", { method: "POST", body });
  const newGameId = Number(res?.game?.id || 0);
  const reused = Boolean(res?.reused_active);
  const activePrice = Number(res?.game?.card_price || 0);
  const activeCommission = Number(res?.game?.commission_rate ?? commissionPercent / 100) * 100;
  const requestedPrice = Number(res?.requested_card_price || cardPrice || 0);
  if (reused) {
    const reuseMsg =
      activePrice > 0 && requestedPrice > 0 && activePrice !== requestedPrice
        ? `برای این تاپیک، بازی فعال موجود بود (#${newGameId}) و قیمت کارت فعلی ${toman(activePrice)} است.`
        : `برای این تاپیک، بازی فعال موجود بود و همان بازی #${newGameId} انتخاب شد.`;
    setHint("adminCreateHintMsg", reuseMsg, "success");
  } else {
    setHint("adminCreateHintMsg", newGameId ? `بازی #${newGameId} با کمیسیون ${toFaDigits(activeCommission)}٪ ایجاد شد.` : "بازی جدید ایجاد شد.", "success");
  }

  await Promise.allSettled([refreshAdminGames(), refreshGames(), refreshAdminCreateOptions()]);
  if (newGameId) {
    const g = getAdminGameById(newGameId);
    setAdminSelectedGame(newGameId, statusLabel(g?.status || "LOBBY"));
  }
}

async function adminStartGame() {
  const { gid } = requireAdminGameStatus(["LOBBY"], "شروع بازی");
  const draw = adminAutoDrawState(gid) || {};
  const drawMode = String(draw.draw_mode || "").toUpperCase();
  if (drawMode !== "MANUAL" && drawMode !== "AUTO") {
    throw new Error("قبل از شروع بازی، حالت اعلام عدد را انتخاب کنید: دستی یا خودکار.");
  }
  setAdminLocalHint("adminCallActionHint", "در حال شروع بازی...");
  await apiFetch(`/mini-api/admin/games/${gid}/start`, {
    method: "POST",
    body: { idempotency_key: idem("mini_admin_start") },
  });
  setAdminLocalHint("adminCallActionHint", `بازی ${gameDisplayRef(gid)} شروع شد و حالت اعلام عدد قفل شد.`, "success");
  await Promise.allSettled([refreshAdminGames(), refreshAdminAutoDraw(gid), openLiveGame(gid)]);
}

// ADMIN_CALL_PHASE1_UX_START
function getAdminCalledNumbersForSelectedGame(gid) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  const game = gameId && state.admin?.gamesById ? state.admin.gamesById.get(gameId) : null;
  return getAdminCalledNumbersMerged(gameId);
}

function focusAdminCallNumberInput() {
  setTimeout(() => {
    const input = getEl("adminCallNumberInput");
    if (!input) return;
    input.focus({ preventScroll: true });
    input.select?.();
  }, 80);
}

function normalizeAdminCallNumberInput() {
  const input = getEl("adminCallNumberInput");
  if (!input) return;
  const digits = toEnglishDigits(input.value || "").replace(/\D/g, "").slice(0, 2);
  if (input.value !== digits) input.value = digits;
}
// ADMIN_CALL_PHASE1_UX_END

// ADMIN_CALL_STATE_FIX_V5_START
const adminCalledNumbersLocal = new Map();

function normalizeAdminCalledNumbers(numbers) {
  const out = [];
  for (const raw of Array.isArray(numbers) ? numbers : []) {
    const n = Number(raw);
    if (Number.isInteger(n) && n >= 1 && n <= 90 && !out.includes(n)) out.push(n);
  }
  return out;
}

function getAdminCalledNumbersFromGameState(gid) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  const game = gameId && state.admin?.gamesById ? state.admin.gamesById.get(gameId) : null;
  const raw = game?.called_numbers || game?.calledNumbers || game?.called || [];
  return normalizeAdminCalledNumbers(raw);
}

function getAdminCalledNumbersMerged(gid) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  const fromState = getAdminCalledNumbersFromGameState(gameId);
  const fromLocal = gameId && adminCalledNumbersLocal.has(gameId)
    ? normalizeAdminCalledNumbers(adminCalledNumbersLocal.get(gameId))
    : [];
  const merged = [];
  for (const n of [...fromState, ...fromLocal]) {
    if (!merged.includes(n)) merged.push(n);
  }
  return merged;
}

function setAdminCalledNumbersLocal(gid, numbers) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  if (!gameId) return;
  adminCalledNumbersLocal.set(gameId, normalizeAdminCalledNumbers(numbers));
}

function addAdminCalledNumberLocal(gid, number) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  const n = Number(number);
  if (!gameId || !Number.isInteger(n) || n < 1 || n > 90) return;
  const current = getAdminCalledNumbersMerged(gameId);
  if (!current.includes(n)) current.push(n);
  setAdminCalledNumbersLocal(gameId, current);
}

function popAdminCalledNumberLocal(gid) {
  const gameId = Number(gid || state.admin?.selectedGameId || 0);
  if (!gameId) return;
  const current = getAdminCalledNumbersMerged(gameId);
  if (!current.length) return;
  current.pop();
  setAdminCalledNumbersLocal(gameId, current);
}
// ADMIN_CALL_STATE_FIX_V5_END

// ADMIN_CALL_STATE_FIX_V6_START
function hydrateAdminCallPanelFromSnapshot(gameId, snapshot) {
  const gid = Number(gameId || state.admin?.selectedGameId || 0);
  if (!gid || !snapshot?.state) return;
  const called = Array.isArray(snapshot.state.called_numbers) ? snapshot.state.called_numbers : [];
  setAdminCalledNumbersLocal(gid, called);
  if (Number(state.admin?.selectedGameId || 0) === gid) renderAdminCallQuickPanel();
}
// ADMIN_CALL_STATE_FIX_V6_END



// ADMIN_CALL_KEYPAD_PHASE2_START
function setAdminCallNumberDraft(value) {
  const input = getEl("adminCallNumberInput");
  if (!input) return;
  const digits = toEnglishDigits(value || "").replace(/\D/g, "").slice(0, 2);
  input.value = digits;
  input.dispatchEvent(new Event("input", { bubbles: true }));
  focusAdminCallNumberInput();
}

function appendAdminCallDigit(digit) {
  const input = getEl("adminCallNumberInput");
  const current = toEnglishDigits(input?.value || "").replace(/\D/g, "");
  setAdminCallNumberDraft((current + String(digit || "")).slice(0, 2));
}

function renderAdminCallQuickPanel(options = {}) {
  const gid = Number(state.admin?.selectedGameId || 0);
  const calledNumbers = getAdminCalledNumbersMerged(gid);
  const count = calledNumbers.length;
  const percent = Math.round((count / 90) * 100);
  const last = count ? calledNumbers[count - 1] : null;
  const recent = count ? calledNumbers.slice(-5).reverse() : [];

  const lastEl = getEl("adminCallLastNumber");
  const recentEl = getEl("adminCallRecentNumbers");
  const progressEl = getEl("adminCallProgressCount");

  if (lastEl) lastEl.textContent = last ? String(last) : "-";
  if (recentEl) recentEl.textContent = recent.length ? recent.join("، ") : "-";
  if (progressEl) progressEl.textContent = `${count}/90 (${percent}%)`;

  if (options.fresh) markAdminLastNumberFresh();
}

function bindAdminCallKeypad() {
  const keypad = getEl("adminCallKeypad");
  if (!keypad || keypad.dataset.bound) return;
  keypad.dataset.bound = "1";
  keypad.addEventListener("click", (ev) => {
    const btn = ev.target?.closest?.("button");
    if (!btn) return;

    const digit = btn.getAttribute("data-admin-call-digit");
    if (digit !== null) {
      appendAdminCallDigit(digit);
      return;
    }

    if (btn.hasAttribute("data-admin-call-clear")) {
      setAdminCallNumberDraft("");
      return;
    }

    if (btn.hasAttribute("data-admin-call-backspace")) {
      const input = getEl("adminCallNumberInput");
      setAdminCallNumberDraft(String(input?.value || "").slice(0, -1));
    }
  });
}
// ADMIN_CALL_KEYPAD_PHASE2_END

// ADMIN_CALL_FINISH_PATCH_START
let adminUndoConfirmUntil = 0;

function markAdminLastNumberFresh() {
  const lastEl = getEl("adminCallLastNumber");
  if (!lastEl) return;
  lastEl.classList.remove("fresh");
  void lastEl.offsetWidth;
  lastEl.classList.add("fresh");
  setTimeout(() => lastEl.classList.remove("fresh"), 700);
}
// ADMIN_CALL_FINISH_PATCH_END

// ADMIN_WINNER_POPUP_V6_3_START
const adminWinnerNoticeSeen = new Set();
const adminWinnerQueue = [];
const ADMIN_WINNER_SEEN_STORAGE_KEY = "davarna_admin_winner_seen_v1";

function loadAdminWinnerSeenKeys() {
  try {
    const raw = localStorage.getItem(ADMIN_WINNER_SEEN_STORAGE_KEY);
    const keys = JSON.parse(raw || "[]");
    if (Array.isArray(keys)) keys.forEach((key) => adminWinnerNoticeSeen.add(String(key)));
  } catch (_) {}
}

function rememberAdminWinnerSeenKey(key) {
  if (!key) return;
  adminWinnerNoticeSeen.add(String(key));
  try {
    const keys = Array.from(adminWinnerNoticeSeen).slice(-80);
    localStorage.setItem(ADMIN_WINNER_SEEN_STORAGE_KEY, JSON.stringify(keys));
  } catch (_) {}
}

loadAdminWinnerSeenKeys();

function adminWinnerEventKey(event) {
  const payload = event?.payload || {};
  return String(
    event?.id ||
      event?.event_id ||
      `${event?.kind || ""}:${event?.game_id || state.selectedGameId || ""}:${payload.call_number || ""}:${normalizeIntList(payload.winner_user_ids || []).join("-")}:${normalizeIntList(payload.winner_card_ids || []).join("-")}`
  );
}

function adminWinnerEventKind(event) {
  const kind = String(event?.kind || "").toUpperCase();
  return kind === "PRIZE_ROW" || kind === "PRIZE_COL" ? kind : "";
}

function adminWinnerAmountParts(payload) {
  const total = Number(payload?.amount_total || 0);
  const amounts = Array.isArray(payload?.amounts_by_card)
    ? payload.amounts_by_card.map((x) => Number(x || 0)).filter((x) => x > 0)
    : [];
  return { total: Number.isSafeInteger(total) && total >= 0 ? total : null, amounts };
}

function adminWinnerUsersFromPayload(payload) {
  return experience.prizeRows(payload);
}

function adminWinnerUserLabel(user) {
  const name = String(user?.displayName || "").trim();
  const username = String(user?.username || "").trim();
  const userId = Number(user?.userId || 0);
  if (name && username && name !== `@${username}`) return `${name} (@${username})`;
  if (name) return name;
  if (username) return `@${username}`;
  return userId ? `شناسه ${toFaDigits(userId)}` : "نام ثبت نشده";
}

function closeAdminWinnerModal() {
  experience.closeDialog(getEl("adminWinnerModal"));
  const next = adminWinnerQueue.shift();
  if (next) showAdminWinnerPopup(next);
}

function hideAdminWinnerCardPanel() {
  const panel = getEl("adminWinnerCardPanel");
  const btn = getEl("adminWinnerCardBtn");
  const modal = getEl("adminWinnerModal");
  if (panel) {
    panel.classList.add("hidden");
    panel.innerHTML = "";
    panel.dataset.cardId = "";
  }
  if (btn) {
    btn.disabled = !Number(modal?.dataset.cardId || 0);
    btn.textContent = "مشاهده کارت برنده";
  }
}

function ensureAdminWinnerModal() {
  let modal = getEl("adminWinnerModal");
  if (modal) return modal;

  modal = document.createElement("div");
  modal.id = "adminWinnerModal";
  modal.className = "admin-winner-modal";
  modal.setAttribute("aria-hidden", "true");
  modal.innerHTML = `
    <div class="admin-winner-dialog glass" role="dialog" aria-modal="true" aria-labelledby="adminWinnerModalTitle">
      <button class="modal-close" type="button" data-admin-winner-action="close" aria-label="بستن">×</button>
      <h3 id="adminWinnerModalTitle">اعلان برنده</h3>
      <div id="adminWinnerModalBody" class="admin-winner-body"></div>
      <div class="admin-winner-actions">
        <button class="small-btn" type="button" data-admin-winner-action="copy">کپی مشخصات</button>
        <button id="adminWinnerCardBtn" class="small-btn primary" type="button" data-admin-winner-action="open-card">مشاهده کارت برنده</button>
        <button class="small-btn" type="button" data-admin-winner-action="open-game">مشاهده بازی</button>
        <button class="small-btn" type="button" data-admin-winner-action="close">بستن</button>
      </div>
    </div>`;
  document.body.appendChild(modal);

  modal.addEventListener("click", (ev) => {
    // Winner details remain until an explicit close action or Escape.

    const btn = ev.target?.closest?.("[data-admin-winner-action]");
    if (!btn) return;

    const action = btn.getAttribute("data-admin-winner-action");
    if (action === "close") {
      closeAdminWinnerModal();
      return;
    }

    if (action === "copy") {
      const text = modal.dataset.copyText || "";
      if (!text) return;
      copyTextToClipboard(text)
        .then(() => showToast("مشخصات برنده کپی شد.", "success"))
        .catch(() => showToast("کپی انجام نشد؛ دوباره تلاش کنید.", "error"));
      return;
    }

    if (action === "open-game") {
      const gid = Number(modal.dataset.gameId || 0);
      closeAdminWinnerModal();
      if (!gid) return;
      switchToView("games");
      setAdminSelectedGame(gid);
      openLiveGame(gid, { announce: false }).catch((err) => setAdminLocalError("adminActionHint", err));
      return;
    }

    if (action === "open-card") {
      const gid = Number(modal.dataset.gameId || 0);
      const cardId = Number(btn.dataset.cardId || modal.dataset.cardId || 0);
      if (!gid || !cardId) {
        setAdminLocalHint("adminActionHint", "شناسه کارت برنده برای نمایش موجود نیست.", "error");
        return;
      }
      openAdminWinnerCardModal(gid, cardId).catch((err) => setAdminLocalError("adminActionHint", err));
    }
  });

  return modal;
}

function showAdminWinnerPopup(event) {
  if (!state.admin?.enabled) return;

  const kind = adminWinnerEventKind(event);
  if (!kind) return;

  const key = `${state.currentUserId}:${adminWinnerEventKey(event)}`;
  if (!key || adminWinnerNoticeSeen.has(key)) return;
  if (getEl("adminWinnerModal")?.classList.contains("open")) {
    if (!adminWinnerQueue.some(item => adminWinnerEventKey(item) === adminWinnerEventKey(event))) adminWinnerQueue.push(event);
    return;
  }
  rememberAdminWinnerSeenKey(key);

  const payload = event?.payload || {};
  const gameId = Number(event?.game_id || state.selectedGameId || state.admin?.selectedGameId || 0);
  const callNumber = Number(payload?.call_number || 0);
  const { total } = adminWinnerAmountParts(payload);
  const winnerUsers = adminWinnerUsersFromPayload(payload);
  const kindLabel = experience.prizeLabel(kind, payload);
  const firstWinnerCardId = Number(
    winnerUsers.find((user) => Number(user?.cardId || 0) > 0)?.cardId ||
      normalizeIntList(payload?.winner_card_ids || [])[0] ||
      0
  );
  const winnerRows = winnerUsers.length
    ? winnerUsers
        .map((user) => {
          const label = adminWinnerUserLabel(user);
          const userId = Number(user?.userId || 0);
          const tgUserId = Number(user?.tgUserId || 0);
          const cardId = Number(user?.cardId || 0);
          const amount = Number(user?.amount || 0);
          return `<div class="admin-winner-row"><strong>بازیکن: ${safeText(label)}</strong><span>شناسه: ${safeText(userId || "-")}</span>${tgUserId ? `<span>تلگرام: ${safeText(tgUserId)}</span>` : ""}<span>کارت: ${safeText(cardId || "-")}</span>${Number.isSafeInteger(amount) && amount >= 0 ? `<span class="winner-share">سهم این کارت: ${safeText(toman(amount))}</span>` : ""}${cardId ? `<button class="small-btn" type="button" data-admin-winner-action="open-card" data-card-id="${safeText(cardId)}">مشاهده کارت #${safeText(cardId)}</button>` : ""}</div>`;
        })
        .join("")
    : '<div class="admin-winner-row">مشخصات و سهم برندگان قابل تأیید نیست؛ جزئیات بازی را بررسی کنید.</div>';

  const modal = ensureAdminWinnerModal();
  const body = getEl("adminWinnerModalBody");
  if (body) {
    body.innerHTML = `
      <div class="admin-winner-summary">
        <div><span>نوع برد</span><strong>${safeText(kindLabel || kind)}</strong></div>
        <div><span>بازی</span><strong>#${safeText(gameId || "-")}</strong></div>
        <div><span>عدد اعلامی</span><strong>${safeText(callNumber || "-")}</strong></div>
        <div><span>مبلغ کل</span><strong>${safeText(total ? toman(total) : "-")}</strong></div>
      </div>
      <p class="winner-settlement-note">مبالغ، سهم ثبت‌شده رویداد هستند؛ وضعیت تسویه از رسید مالی بررسی می‌شود.</p><div class="admin-winner-list">${winnerRows}</div>
      <div id="adminWinnerCardPanel" class="admin-winner-card-panel hidden"></div>`;
  }

  modal.dataset.gameId = String(gameId || "");
  modal.dataset.cardId = String(firstWinnerCardId || "");
  hideAdminWinnerCardPanel();
  const winnerCopyLines = winnerUsers.length
    ? winnerUsers.map((user, idx) => {
        const parts = [
          `بازیکن ${idx + 1}: ${adminWinnerUserLabel(user)}`,
          `شناسه کاربر: ${Number(user?.userId || 0) || "-"}`,
          Number(user?.tgUserId || 0) ? `شناسه تلگرام: ${Number(user.tgUserId)}` : "",
          `کارت: ${Number(user?.cardId || 0) || "-"}`,
          Number(user?.amount || 0) ? `سهم: ${toman(Number(user.amount))}` : "",
        ].filter(Boolean);
        return parts.join(" | ");
      })
    : ["بازیکن: -"];
  modal.dataset.copyText = [
    `نوع برد: ${kindLabel || kind}`,
    `بازی: #${gameId || "-"}`,
    `عدد اعلامی: ${callNumber || "-"}`,
    `مبلغ کل: ${total ? toman(total) : "-"}`,
    ...winnerCopyLines,
  ].join("\n");

  experience.openDialog(modal, closeAdminWinnerModal);
}

function pushAdminWinnerNotice(event) {
  showAdminWinnerPopup(event);
}
// ADMIN_WINNER_POPUP_V6_3_END

function adminAutoDrawState(gameId) {
  const gid = Number(gameId || state.admin?.selectedGameId || 0);
  return gid ? state.admin?.autoDrawByGame?.get(gid) || null : null;
}

function renderAdminAutoDraw() {
  const gid = Number(state.admin?.selectedGameId || 0);
  const data = adminAutoDrawState(gid) || {};
  const game = gid ? getAdminGameById(gid) : null;
  const gameStatus = String(game?.status || "").toUpperCase();
  const status = String(data.auto_status || data.status || "STOPPED").toUpperCase();
  const drawMode = String(data.draw_mode || "").toUpperCase();
  const locked = Boolean(data.locked);
  const isLobby = gameStatus === "LOBBY";
  const isRunning = gameStatus === "RUNNING";
  const validMode = drawMode === "MANUAL" || drawMode === "AUTO";
  const interval = Number(data.interval_seconds || getVal("adminAutoDrawInterval") || 10);
  const labels = { ARMED: "آماده شروع", RUNNING: "در حال اجرا", PAUSED: "متوقف موقت", STOPPED: "متوقف" };

  const shell = getEl("adminDrawModeShell");
  const emptyEl = getEl("adminDrawModeEmpty");
  const manualPanel = getEl("adminManualDrawPanel");
  const autoPanel = getEl("adminAutoDrawPanel");
  const startPanel = getEl("adminDrawStartPanel");
  const startSummary = getEl("adminDrawStartSummary");
  const startBtn = getEl("adminStartBtn");
  const statusEl = getEl("adminAutoDrawStatus");
  const remainingEl = getEl("adminAutoDrawRemaining");
  const countdownEl = getEl("adminAutoDrawCountdown");
  const intervalEl = getEl("adminAutoDrawInterval");
  const allowedIntervals = Array.isArray(data.allowed_intervals) ? data.allowed_intervals :
    DRAW_INTERVALS;
  if (intervalEl) [...intervalEl.options].forEach(option => { option.disabled = !allowedIntervals.includes(Number(option.value)); });
  const modeEl = getEl("adminDrawModeLabel");
  const lockEl = getEl("adminDrawModeLock");
  const commitmentEl = getEl("adminDrawCommitment");
  const manualBtn = getEl("adminDrawModeManualBtn");
  const autoBtn = getEl("adminDrawModeAutoBtn");

  if (shell) shell.classList.toggle("is-locked", locked || isRunning);
  if (emptyEl) emptyEl.classList.toggle("hidden", validMode);
  if (manualPanel) manualPanel.classList.toggle("hidden", drawMode !== "MANUAL");
  if (autoPanel) autoPanel.classList.toggle("hidden", drawMode !== "AUTO");
  if (startPanel) startPanel.classList.toggle("is-complete", isRunning || gameStatus === "ENDED");

  const paintModeCard = (btn, selected) => {
    if (!btn) return;
    btn.classList.toggle("is-selected", selected);
    btn.classList.toggle("is-inactive", validMode && !selected);
    const stateEl = btn.querySelector(".admin-draw-mode-state");
    if (stateEl) {
      stateEl.textContent = selected ? (locked || isRunning ? "قفل‌شده" : "انتخاب‌شده") : (locked || isRunning ? "غیرفعال" : "انتخاب");
    }
  };
  paintModeCard(manualBtn, drawMode === "MANUAL");
  paintModeCard(autoBtn, drawMode === "AUTO");

  if (statusEl) statusEl.textContent = drawMode === "MANUAL" ? "دستی" : (labels[status] || status);
  if (modeEl) modeEl.textContent = drawMode === "MANUAL" ? "دستی" : drawMode === "AUTO" ? `خودکار · ${interval} ثانیه` : "انتخاب نشده";
  if (lockEl) lockEl.textContent = locked || isRunning ? "قفل تا پایان بازی" : "قابل تغییر";
  if (commitmentEl) commitmentEl.textContent = data.sequence_commitment ? String(data.sequence_commitment).slice(0, 12) : "-";
  if (remainingEl) remainingEl.textContent = drawMode === "AUTO" && Number.isFinite(Number(data.remaining_count)) ? String(Number(data.remaining_count)) : "-";

  if (intervalEl && Number.isFinite(interval) && document.activeElement !== intervalEl) {
    intervalEl.value = String(interval);
  }

  document.querySelectorAll("[data-admin-auto-interval]").forEach((chip) => {
    const value = Number(chip.dataset.adminAutoInterval || 0);
    const selected = value === interval;
    const canChange = Boolean(gid && isLobby && !locked && drawMode === "AUTO" && allowedIntervals.includes(value));
    chip.hidden = !allowedIntervals.includes(value);
    chip.classList.toggle("is-selected", selected);
    chip.disabled = !canChange;
    chip.onclick = () => {
      if (!canChange || !intervalEl) return;
      intervalEl.value = String(value);
      adminSelectDrawMode("AUTO").catch((e) => setAdminLocalError("adminAutoDrawHint", e));
    };
  });

  if (startSummary) {
    if (!gid) startSummary.textContent = "ابتدا یک بازی را برای مدیریت انتخاب کنید.";
    else if (!validMode) startSummary.textContent = "ابتدا حالت اعلام عدد را انتخاب کنید.";
    else if (isLobby && drawMode === "MANUAL") startSummary.textContent = "حالت دستی آماده شروع است.";
    else if (isLobby && drawMode === "AUTO") startSummary.textContent = `حالت خودکار با فاصله ${interval} ثانیه آماده شروع است.`;
    else if (isRunning && drawMode === "MANUAL") startSummary.textContent = "بازی در حالت دستی در حال اجراست.";
    else if (isRunning && drawMode === "AUTO") startSummary.textContent = `بازی خودکار با فاصله ${interval} ثانیه در حال اجراست.`;
    else startSummary.textContent = "وضعیت بازی اجازه شروع دوباره نمی‌دهد.";
  }

  if (startBtn) {
    if (isLobby && drawMode === "MANUAL") startBtn.textContent = "شروع بازی · دستی";
    else if (isLobby && drawMode === "AUTO") startBtn.textContent = "شروع بازی · خودکار";
    else if (isRunning) startBtn.textContent = "بازی در حال اجرا";
    else startBtn.textContent = "شروع بازی";
  }

  if (countdownEl) {
    if (status !== "RUNNING" || !data.next_draw_at) {
      countdownEl.textContent = "--:--";
    } else {
      const remainingMs = Math.max(0, new Date(data.next_draw_at).getTime() - Date.now());
      const seconds = Math.ceil(remainingMs / 1000);
      countdownEl.textContent = `00:${String(seconds).padStart(2, "0")}`;
    }
  }

  updateAdminActionButtons();
}

async function refreshAdminAutoDraw(gameId) {
  const gid = Number(gameId || state.admin?.selectedGameId || 0);
  if (!state.admin.enabled || !gid) return;
  const data = await apiFetch(`/mini-api/admin/games/${gid}/auto-draw`);
  state.admin.autoDrawByGame.set(gid, data || {});
  if (Number(state.admin?.selectedGameId || 0) === gid) renderAdminAutoDraw();
}

async function adminSelectDrawMode(mode) {
  const { gid } = requireAdminGameStatus(["LOBBY"], "انتخاب حالت اعلام عدد");
  const drawMode = String(mode || "").toUpperCase();
  if (drawMode !== "MANUAL" && drawMode !== "AUTO") throw new Error("حالت اعلام عدد نامعتبر است.");
  const body = {
    draw_mode: drawMode,
    interval_seconds: drawMode === "AUTO" ? Number(getVal("adminAutoDrawInterval") || 10) : null,
  };
  setAdminLocalHint("adminAutoDrawHint", drawMode === "AUTO" ? "در حال آماده‌سازی ترتیب تصادفی و قفل امن..." : "در حال انتخاب حالت دستی...");
  const out = await apiFetch(`/mini-api/admin/games/${gid}/draw-mode`, { method: "PUT", body });
  state.admin.autoDrawByGame.set(gid, out || {});
  renderAdminAutoDraw();
  setAdminLocalHint("adminAutoDrawHint", drawMode === "AUTO" ? "حالت خودکار آماده شد؛ با شروع بازی، ترتیب و فاصله قفل می‌شوند." : "حالت دستی انتخاب شد؛ با شروع بازی این انتخاب قفل می‌شود.", "success");
  await refreshAdminGames();
}

async function adminAutoDrawAction(action) {
  const { gid } = requireAdminGameStatus(["RUNNING"], "کنترل حالت خودکار");
  if (action !== "pause" && action !== "resume") throw new Error("در بازی قفل‌شده فقط مکث یا ادامه مجاز است.");
  const actionText = action === "pause" ? "مکث" : "ادامه";
  setAdminLocalHint("adminAutoDrawHint", `در حال به‌روزرسانی حالت خودکار...`);
  const out = await apiFetch(`/mini-api/admin/games/${gid}/auto-draw/${action}`, { method: "POST" });
  state.admin.autoDrawByGame.set(gid, out?.auto_draw || {});
  renderAdminAutoDraw();
  setAdminLocalHint("adminAutoDrawHint", action === "pause" ? "اعلام خودکار موقتاً متوقف شد؛ ترتیب اعداد بدون تغییر باقی ماند." : "اعلام خودکار با همان ترتیب قبلی ادامه پیدا کرد.", "success");
  await Promise.allSettled([refreshAdminGames(), openLiveGame(gid)]);
}

async function adminCallNumber() {
  const { gid } = requireAdminGameStatus(["RUNNING"], "اعلام عدد");
  normalizeAdminCallNumberInput();

  const rawNumber = String(getVal("adminCallNumberInput") || "").trim();
  const number = Number(rawNumber || "0");

  if (!Number.isInteger(number) || number < 1 || number > 90) {
    focusAdminCallNumberInput();
    throw new Error("عدد اعلام باید بین 1 تا 90 باشد.");
  }

  if (getAdminCalledNumbersForSelectedGame(gid).includes(number)) {
    focusAdminCallNumberInput();
    throw new Error(`عدد ${number} قبلاً اعلام شده است.`);
  }

  setAdminLocalHint("adminCallActionHint", "در حال ثبت عدد...");
  if (!liveEventCursorKnown(gid)) {
    try {
      const currentSnap = await apiFetch(`/mini-api/games/${gid}/snapshot?events_limit=1`);
      markLiveEventCursor(gid, Number(currentSnap?.last_event_id || 0));
    } catch (_) {}
  }
  const previousCursor = getLiveEventCursor(gid);
  await apiFetch(`/mini-api/admin/games/${gid}/call`, {
    method: "POST",
    body: { number, idempotency_key: idem("mini_admin_call") },
  });

  addAdminCalledNumberLocal(gid, number);
  setVal("adminCallNumberInput", "");
  focusAdminCallNumberInput();
  renderAdminCallQuickPanel({ fresh: true });
  setAdminLocalHint("adminCallActionHint", `عدد ${number} برای بازی ${gameDisplayRef(gid)} ثبت شد.`, "success");
  await Promise.allSettled([
    refreshAdminGames(),
    openLiveGame(gid, { notifyFresh: true, notifyAfterId: previousCursor }),
    refreshCards({ silent: true }),
  ]);
}


async function adminUndoCall() {
  const { gid } = requireAdminGameStatus(["RUNNING"], "حذف آخرین عدد");
  const now = Date.now();
  if (!adminUndoConfirmUntil || adminUndoConfirmUntil < now) {
    adminUndoConfirmUntil = now + 5000;
    setAdminLocalHint("adminCallActionHint", "برای تایید حذف آخرین عدد، دوباره روی حذف بزن.", "pending");
    return;
  }
  adminUndoConfirmUntil = 0;
  setAdminLocalHint("adminCallActionHint", "در حال حذف آخرین عدد...");
  await apiFetch(`/mini-api/admin/games/${gid}/undo-last-call`, {
    method: "POST",
    body: { idempotency_key: idem("mini_admin_undo") },
  });
  setAdminLocalHint("adminCallActionHint", "آخرین عدد بازی با موفقیت حذف شد.", "success");
  await Promise.allSettled([refreshAdminGames(), openLiveGame(gid), refreshCards({ silent: true })]);
  popAdminCalledNumberLocal(gid);
  renderAdminCallQuickPanel();
}

async function adminCloseLobby() {
  const { gid } = requireAdminGameStatus(["LOBBY"], "لغو لابی");
  const reason = getVal("adminCancelReasonInput");
  if (!reason || reason.length < 3) throw new Error("علت لغو باید حداقل 3 کاراکتر باشد.");
  setAdminLocalHint("adminCloseLobbyHint", "در حال لغو بازی لابی...");
  const res = await apiFetch(`/mini-api/admin/games/${gid}/close-lobby`, {
    method: "POST",
    body: { cancel_reason: reason, idempotency_key: idem("mini_admin_close_lobby") },
  });
  setVal("adminCancelReasonInput", "");
  const st = res?.refund_notify || {};
  const usersCount = Number(st.refund_users_count || 0);
  const refundTotal = Number(st.refund_total || 0);
  const okCount = Number(st.notified_ok || 0);
  const failCount = Number(st.notify_failed || 0);
  const noTgCount = Number(st.no_tg_count || 0);
  let hint = "بازی لابی با موفقیت لغو شد.";
  if (usersCount > 0) {
    hint = `بازی لابی لغو شد. بازگشت وجه: ${usersCount} کاربر (${toman(refundTotal)}). پیام خصوصی: موفق ${okCount} | ناموفق ${failCount} | بدون شناسه ${noTgCount}.`;
  }
  setAdminLocalHint("adminCloseLobbyHint", hint, "success");
  await Promise.allSettled([refreshAdminGames(), refreshWallet(), refreshCards({ silent: true }), refreshAdminDeposits(), refreshAdminCryptoDeposits(), refreshAdminWithdraws()]);
}

async function adminSetLiveLink() {
  const gid = requireAdminSelectedGame();
  const url = getVal("adminLiveLinkInput");
  if (!url) throw new Error("لینک لایو را وارد کنید.");
  setAdminLocalHint("adminLiveActionHint", "در حال ثبت لینک لایو...");
  await apiFetch(`/mini-api/admin/games/${gid}/live-link`, {
    method: "PUT",
    body: { url },
  });
  state.admin.liveLinksByGame?.set(gid, String(url || "").trim());
  setAdminLocalHint("adminLiveActionHint", "لینک لایو بازی با موفقیت ثبت شد. اکنون می‌توانید آن را برای خریداران کارت ارسال کنید.", "success");
  await Promise.allSettled([refreshAdminGames(), openLiveGame(gid)]);
  setAdminSelectedGame(gid, statusLabel(getAdminGameById(gid)?.status || ""));
  updateAdminActionButtons();
}
async function adminSendLiveLink() {
  const gid = requireAdminSelectedGame();
  const g = getAdminGameById(gid);
  const liveUrl = adminLiveLinkForGame(gid);
  if (!liveUrl) throw new Error("ابتدا لینک لایو را ثبت کنید.");
  setAdminLocalHint("adminLiveActionHint", "در حال ارسال لینک لایو به خریداران کارت...");
  const res = await apiFetch(`/mini-api/admin/games/${gid}/live-link/send`, {
    method: "POST",
    body: { idempotency_key: idem("mini_admin_live_send") },
  });
  const participants = Number(res?.participants_count || 0);
  const okCount = Number(res?.notified_ok || 0);
  const failCount = Number(res?.notify_failed || 0);
  const noTgCount = Number(res?.no_tg_count || 0);
  const msg = `لینک لایو بازی ${gameDisplayRef(gid)} ارسال شد. خریداران: ${participants} | موفق: ${okCount} | ناموفق: ${failCount} | بدون شناسه: ${noTgCount}`;
  setAdminLocalHint("adminLiveActionHint", msg, okCount > 0 ? "success" : "error");
  await Promise.allSettled([refreshAdminGames(), openLiveGame(gid)]);
}


async function adminClearLiveLink() {
  const gid = requireAdminSelectedGame();
  setAdminLocalHint("adminLiveActionHint", "در حال حذف لینک لایو...");
  await apiFetch(`/mini-api/admin/games/${gid}/live-link`, { method: "DELETE" });
  state.admin.liveLinksByGame?.delete(gid);
  setAdminLocalHint("adminLiveActionHint", "لینک لایو حذف شد.", "success");
  updateAdminActionButtons();
  await Promise.allSettled([refreshAdminGames(), openLiveGame(gid)]);
}

async function adminApproveDeposit(depositId, options = {}) {
  await apiFetch(`/mini-api/admin/deposits/${Number(depositId)}/approve`, {
    method: "POST",
    body: { idempotency_key: idem("mini_admin_dep_approve") },
  });
  setAdminLocalHint("adminActionHint", `واریزی #${depositId} تایید شد.`, "success");
  if (options.closeReceipt) closeDepositReceiptModal();
  await Promise.allSettled([refreshAdminDeposits(), refreshWallet()]);
}

async function adminRejectDeposit(depositId, reason) {
  const cleanReason = String(reason || "").trim();
  if (cleanReason.length < 3 || cleanReason.length > 500) {
    throw new Error("دلیل رد واریز باید بین ۳ تا ۵۰۰ کاراکتر باشد.");
  }
  return apiFetch(`/mini-api/admin/deposits/${Number(depositId)}/reject`, {
    method: "POST",
    body: { reason: cleanReason },
  });
}


async function adminRefreshWithdrawWallet(withdrawId) {
  const id = Number(withdrawId || 0);
  if (!id) throw new Error("شناسه برداشت نامعتبر است.");
  setAdminLocalHint("adminActionHint", "در حال بروزرسانی کیف پول...");
  const info = await apiFetch(`/mini-api/admin/withdraws/${id}/wallet-status`);
  setWithdrawWalletStatus(id, info);
  setAdminLocalHint(
    "adminActionHint",
    info?.can_approve ? "کیف پول بروزرسانی شد؛ تایید مجاز است." : "موجودی قابل تایید کافی نیست.",
    info?.can_approve ? "success" : "error"
  );
  return info;
}


async function adminApproveWithdraw(withdrawId) {
  const info = await adminRefreshWithdrawWallet(withdrawId);
  if (!info?.can_approve) throw new Error("موجودی قابل تایید برای این برداشت کافی نیست. درخواست را رد یا دوباره بررسی کنید.");
  await apiFetch(`/mini-api/admin/withdraws/${Number(withdrawId)}/approve`, {
    method: "POST",
    body: { idempotency_key: idem("mini_admin_wdr_approve") },
  });
  setAdminLocalHint("adminActionHint", `برداشت #${withdrawId} تایید شد.`, "success");
  await Promise.allSettled([refreshAdminWithdraws(), refreshWallet()]);
}

let withdrawRejectModalWithdrawId = 0;
let withdrawRejectModalItem = null;
let withdrawRejectModalBound = false;
let withdrawRejectSubmitting = false;
let financeRejectModalKind = "withdraw";
let financeRejectFromReceipt = false;
let withdrawRejectPresetNodes = null;

const DEPOSIT_REJECTION_PRESETS = [
  ["🧾 رسید ناخوانا", "تصویر یا اطلاعات رسید خوانا نیست. لطفاً تصویر واضحی از رسید ارائه کنید."],
  ["🏦 واریز تأیید نشد", "واریز موردنظر در گردش حساب مقصد تأیید نشد. لطفاً اطلاعات تراکنش را بررسی کنید."],
  ["💳 اطلاعات نامطابق", "شماره پیگیری یا مشخصات واریز با درخواست ثبت‌شده مطابقت ندارد. لطفاً اطلاعات صحیح را ارسال کنید."],
  ["🔁 رسید تکراری", "این رسید قبلاً برای درخواست دیگری ثبت شده است. لطفاً رسید معتبر و متفاوت ارائه کنید."],
  ["✏️ نیاز به اصلاح", "اطلاعات ثبت‌شده برای بررسی این واریز کافی نیست. لطفاً پس از اصلاح اطلاعات درخواست جدید ثبت کنید."],
];

function setWithdrawRejectHint(text, kind = "") {
  const el = getEl("withdrawRejectHint");
  if (!el) return;
  el.textContent = String(text || "");
  el.classList.remove("success", "error", "pending");
  if (kind) el.classList.add(kind);
}

function updateWithdrawRejectFormState() {
  const input = getEl("withdrawRejectReasonInput");
  const submitBtn = getEl("withdrawRejectSubmitBtn");
  const countEl = getEl("withdrawRejectReasonCount");
  const reason = String(input?.value || "").trim();
  const rawLength = String(input?.value || "").length;

  if (countEl) countEl.textContent = toFaDigits(Math.min(rawLength, 500));
  if (submitBtn) submitBtn.disabled = withdrawRejectSubmitting || reason.length < 3 || reason.length > 500;

  document.querySelectorAll("#withdrawRejectPresets .withdraw-reject-preset").forEach((btn) => {
    const preset = String(btn.getAttribute("data-reason") || "").trim();
    btn.classList.toggle("is-selected", Boolean(preset) && preset === reason);
  });
}

function closeWithdrawRejectModal() {
  if (withdrawRejectSubmitting) return;
  const modal = getEl("withdrawRejectModal");
  if (modal) {
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
  }
  withdrawRejectModalWithdrawId = 0;
  withdrawRejectModalItem = null;
  financeRejectModalKind = "withdraw";
  financeRejectFromReceipt = false;
  const receipt = getEl("depositReceiptModal");
  if (receipt?.classList.contains("open")) receipt.setAttribute("aria-hidden", "false");
  const input = getEl("withdrawRejectReasonInput");
  if (input) input.value = "";
  setWithdrawRejectHint("");
  updateWithdrawRejectFormState();
}

function bindWithdrawRejectModalOnce() {
  if (withdrawRejectModalBound) return;
  const modal = getEl("withdrawRejectModal");
  const closeBtn = getEl("withdrawRejectCloseBtn");
  const cancelBtn = getEl("withdrawRejectCancelBtn");
  const submitBtn = getEl("withdrawRejectSubmitBtn");
  const input = getEl("withdrawRejectReasonInput");
  const presetRoot = getEl("withdrawRejectPresets");
  if (!modal || !input || !submitBtn || !presetRoot) return;
  withdrawRejectModalBound = true;
  withdrawRejectPresetNodes = [...presetRoot.children].map((node) => node.cloneNode(true));

  if (closeBtn) closeBtn.addEventListener("click", closeWithdrawRejectModal);
  if (cancelBtn) cancelBtn.addEventListener("click", closeWithdrawRejectModal);

  if (modal) {
    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) closeWithdrawRejectModal();
    });
  }

  presetRoot.addEventListener("click", (event) => {
    const btn = event.target?.closest?.(".withdraw-reject-preset");
    if (!btn || !presetRoot.contains(btn)) return;
    const reason = String(btn.dataset.reason || "").trim();
    input.value = reason;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
    setWithdrawRejectHint("دلیل آماده انتخاب شد؛ در صورت نیاز متن را ویرایش کنید.", "pending");
    updateWithdrawRejectFormState();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && modal.classList.contains("open")) closeWithdrawRejectModal();
  });

  if (input) {
    input.addEventListener("input", () => {
      setWithdrawRejectHint("");
      updateWithdrawRejectFormState();
    });
  }

  if (submitBtn) {
    submitBtn.addEventListener("click", () => {
      submitWithdrawRejectModal().catch((e) => {
        setWithdrawRejectHint(e?.message || "ثبت دلیل رد ناموفق بود.", "error");
      });
    });
  }
}

function openWithdrawRejectModal(withdrawId, item = null) {
  return openFinanceRejectModal("withdraw", withdrawId, item);
}

function openDepositRejectModal(depositId, item = null, options = {}) {
  return openFinanceRejectModal("deposit", depositId, item, options);
}

function openFinanceRejectModal(kind, requestId, item = null, options = {}) {
  const id = Number(requestId || 0);
  if (!Number.isSafeInteger(id) || id <= 0) throw new Error("شناسه درخواست نامعتبر است.");
  if (withdrawRejectSubmitting) return;

  bindWithdrawRejectModalOnce();
  const modal = getEl("withdrawRejectModal");
  const input = getEl("withdrawRejectReasonInput");
  const submitBtn = getEl("withdrawRejectSubmitBtn");
  const presetsRoot = getEl("withdrawRejectPresets");
  if (!modal || !input || !submitBtn || !presetsRoot || !withdrawRejectModalBound) {
    throw new Error("پنجره ثبت دلیل رد در صفحه آماده نیست. مینی‌اپ را به‌روزرسانی کنید.");
  }

  const isDeposit = kind === "deposit";
  financeRejectModalKind = isDeposit ? "deposit" : "withdraw";
  financeRejectFromReceipt = Boolean(isDeposit && options.fromReceipt);
  withdrawRejectModalWithdrawId = id;
  withdrawRejectModalItem = item || null;
  withdrawRejectSubmitting = false;

  const title = getEl("withdrawRejectModalTitle");
  const summary = getEl("withdrawRejectSummary");
  const meta = getEl("withdrawRejectModalMeta");
  const reasonLabel = getEl("withdrawRejectReasonLabel");
  const warning = getEl("withdrawRejectWarningText");
  const presetTitle = getEl("withdrawRejectPresetsTitle");
  const kindLabel = isDeposit ? "واریز" : "برداشت";
  if (title) title.textContent = "رد " + kindLabel + " #" + toFaDigits(id);
  if (meta) meta.textContent = "دلیل انتخابی برای کاربر ارسال و در سابقه درخواست ثبت می‌شود.";
  if (reasonLabel) reasonLabel.textContent = "دلیل نهایی رد " + kindLabel;
  if (presetTitle) presetTitle.textContent = "دلایل آماده رد " + kindLabel;
  if (warning) warning.textContent = "پس از تأیید، " + kindLabel + " رد می‌شود و دلیل برای کاربر ارسال خواهد شد.";
  if (submitBtn) submitBtn.textContent = "تأیید رد " + kindLabel;
  input.value = "";
  input.placeholder = "دلیل رد " + kindLabel + " را بنویسید...";

  presetsRoot.replaceChildren();
  if (isDeposit) {
    DEPOSIT_REJECTION_PRESETS.forEach(([label, reason]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "withdraw-reject-preset";
      btn.dataset.reason = reason;
      btn.textContent = label;
      presetsRoot.appendChild(btn);
    });
  } else {
    (withdrawRejectPresetNodes || []).forEach((node) => presetsRoot.appendChild(node.cloneNode(true)));
  }

  if (summary) {
    const user = item?.tg_username
      ? "@" + String(item.tg_username).replace(/^@+/, "")
      : String(item?.tg_user_id || item?.user_id || "-");
    const name = String(item?.full_name || item?.destination_title || "-");
    summary.innerHTML =
      "<div><span>مبلغ</span><b>" + safeText(toman(item?.amount || 0)) + "</b></div>" +
      "<div><span>کاربر</span><b>" + safeText(user) + "</b></div>" +
      "<div class=\"wide\"><span>" + (isDeposit ? "مقصد" : "نام") +
      "</span><b>" + safeText(name) + "</b></div>";
  }

  setWithdrawRejectHint("یک دلیل آماده انتخاب کنید یا دلیل را به صورت دستی بنویسید.", "pending");
  updateWithdrawRejectFormState();

  const receipt = getEl("depositReceiptModal");
  if (financeRejectFromReceipt && receipt?.classList.contains("open")) {
    receipt.setAttribute("aria-hidden", "true");
  }
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  requestAnimationFrame(() => { try { input.focus(); } catch (_) {} });
}

async function adminRejectWithdraw(withdrawId, reason) {
  const cleanReason = String(reason || "").trim();
  if (cleanReason.length < 3) throw new Error("دلیل رد برداشت باید حداقل ۳ کاراکتر باشد.");
  if (cleanReason.length > 500) throw new Error("دلیل رد برداشت نباید بیشتر از ۵۰۰ کاراکتر باشد.");

  return apiFetch(`/mini-api/admin/withdraws/${Number(withdrawId)}/reject`, {
    method: "POST",
    body: { reason: cleanReason },
  });
}

async function submitWithdrawRejectModal() {
  const id = Number(withdrawRejectModalWithdrawId || 0);
  const kind = financeRejectModalKind;
  const fromReceipt = financeRejectFromReceipt;
  const isDeposit = kind === "deposit";
  const input = getEl("withdrawRejectReasonInput");
  const submitBtn = getEl("withdrawRejectSubmitBtn");
  const reason = String(input?.value || "").trim();
  const kindLabel = isDeposit ? "واریز" : "برداشت";

  if (!id) throw new Error("شناسه درخواست نامعتبر است.");
  if (reason.length < 3 || reason.length > 500) {
    throw new Error("دلیل رد باید بین ۳ تا ۵۰۰ کاراکتر باشد.");
  }
  if (withdrawRejectSubmitting) return;
  withdrawRejectSubmitting = true;
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "در حال ثبت...";
  }
  setWithdrawRejectHint("در حال ثبت دلیل و رد " + kindLabel + "...", "pending");

  try {
    const out = isDeposit ? await adminRejectDeposit(id, reason) : await adminRejectWithdraw(id, reason);
    const notifySent = Boolean(out?.user_notify?.sent);
    withdrawRejectSubmitting = false;
    closeWithdrawRejectModal();
    if (isDeposit && fromReceipt) closeDepositReceiptModal();

    const message = kindLabel + " #" + id + " رد شد" +
      (notifySent ? " و دلیل برای کاربر ارسال شد." : "؛ ارسال پیام تلگرام ناموفق بود، اما دلیل در سابقه ثبت شده است.");
    setAdminLocalHint("adminActionHint", message, notifySent ? "success" : "error");
    if (isDeposit) {
      await Promise.allSettled([refreshAdminDeposits(), refreshWallet()]);
    } else {
      await refreshAdminWithdraws();
    }
  } catch (error) {
    withdrawRejectSubmitting = false;
    if (submitBtn) submitBtn.textContent = "تأیید رد " + kindLabel;
    updateWithdrawRejectFormState();
    throw error;
  }
}

let withdrawProofModalWithdrawId = 0;
let withdrawProofSelectedFile = null;
let withdrawProofModalBound = false;

function withdrawProofAllowedImage(file) {
  if (!file) return true;
  const type = String(file.type || "").toLowerCase();
  const name = String(file.name || "").toLowerCase();
  const okType = type.startsWith("image/");
  const okExt = [".jpg", ".jpeg", ".png", ".webp"].some((ext) => name.endsWith(ext));
  if (!okType && !okExt) {
    throw new Error("فرمت تصویر فیش مجاز نیست. فقط JPG، PNG یا WEBP قابل قبول است.");
  }
  const maxBytes = 3 * 1024 * 1024;
  if (Number(file.size || 0) > maxBytes) {
    throw new Error("حجم تصویر فیش نباید بیشتر از ۳ مگابایت باشد.");
  }
  return true;
}

function closeWithdrawProofModal() {
  const modal = getEl("withdrawProofModal");
  if (modal) {
    modal.classList.remove("open");
    modal.setAttribute("aria-hidden", "true");
  }
  withdrawProofModalWithdrawId = 0;
  withdrawProofSelectedFile = null;
}

function setWithdrawProofHint(text, kind = "") {
  const el = getEl("withdrawProofHint");
  if (!el) return;
  el.textContent = String(text || "");
  el.classList.remove("success", "error", "pending");
  if (kind) el.classList.add(kind);
}

async function renderWithdrawProofPreview(file) {
  const preview = getEl("withdrawProofPreview");
  const nameEl = getEl("withdrawProofFileName");
  if (!preview) return;

  if (!file) {
    preview.classList.add("hidden");
    preview.innerHTML = "";
    if (nameEl) nameEl.textContent = "هیچ فایلی انتخاب نشده";
    return;
  }

  withdrawProofAllowedImage(file);
  if (nameEl) nameEl.textContent = `${file.name || "تصویر فیش"} - ${Math.ceil(Number(file.size || 0) / 1024)}KB`;

  const dataUrl = await readFileAsDataUrl(file);
  preview.innerHTML = `
    <div class="withdraw-proof-preview-card">
      <span>پیش‌نمایش فیش انتخاب‌شده</span>
      <img src="${dataUrl}" alt="پیش‌نمایش فیش پرداخت" />
    </div>
  `;
  preview.classList.remove("hidden");
  try {
    const modalCard = document.querySelector("#withdrawProofModal .withdraw-proof-modal-card");
    if (modalCard) {
      modalCard.scrollLeft = 0;
    }
    document.body.scrollLeft = 0;
    document.documentElement.scrollLeft = 0;
  } catch (_) {}
}

function bindWithdrawProofModalOnce() {
  if (withdrawProofModalBound) return;
  withdrawProofModalBound = true;

  const closeBtn = getEl("withdrawProofCloseBtn");
  const cancelBtn = getEl("withdrawProofCancelBtn");
  const submitBtn = getEl("withdrawProofSubmitBtn");
  const fileInput = getEl("withdrawProofFileInput");
  const modal = getEl("withdrawProofModal");

  if (closeBtn) closeBtn.addEventListener("click", closeWithdrawProofModal);
  if (cancelBtn) cancelBtn.addEventListener("click", closeWithdrawProofModal);

  if (modal) {
    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) closeWithdrawProofModal();
    });
  }

  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files && fileInput.files[0] ? fileInput.files[0] : null;
      try {
        withdrawProofSelectedFile = file;
        await renderWithdrawProofPreview(file);
        setWithdrawProofHint(file ? "تصویر فیش آماده ارسال است." : "", file ? "success" : "");
      } catch (e) {
        withdrawProofSelectedFile = null;
        fileInput.value = "";
        await renderWithdrawProofPreview(null);
        setWithdrawProofHint(e.message || "فایل فیش نامعتبر است.", "error");
      }
    });
  }

  if (submitBtn) {
    submitBtn.addEventListener("click", () => submitWithdrawProofModal().catch((e) => {
      setWithdrawProofHint(e.message || "ثبت فیش پرداخت ناموفق بود.", "error");
    }));
  }
}

function openWithdrawProofModal(withdrawId) {
  const id = Number(withdrawId || 0);
  if (!id) throw new Error("شناسه برداشت نامعتبر است.");

  bindWithdrawProofModalOnce();
  withdrawProofModalWithdrawId = id;
  withdrawProofSelectedFile = null;

  const modal = getEl("withdrawProofModal");
  const textInput = getEl("withdrawProofTextInput");
  const fileInput = getEl("withdrawProofFileInput");
  const submitBtn = getEl("withdrawProofSubmitBtn");
  const meta = getEl("withdrawProofModalMeta");

  if (textInput) textInput.value = "";
  if (fileInput) fileInput.value = "";
  if (submitBtn) {
    submitBtn.disabled = false;
    submitBtn.textContent = "ثبت نهایی پرداخت";
  }
  if (meta) {
    meta.textContent = `برداشت #${id} تایید شده و مبلغ از کیف پول کسر شده است. فیش پرداخت را به صورت متن یا تصویر ثبت کنید.`;
  }
  renderWithdrawProofPreview(null);
  setWithdrawProofHint("حداقل یکی از این دو مورد را وارد کنید: متن فیش یا تصویر فیش.", "pending");

  if (!modal) throw new Error("پنجره ثبت فیش در صفحه پیدا نشد.");
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  setTimeout(() => {
    try { textInput?.focus(); } catch (_) {}
  }, 50);
}

async function adminSaveWithdrawProof(withdrawId, proofText, file) {
  const body = { proof_text: String(proofText || "").trim() };
  if (file) {
    withdrawProofAllowedImage(file);
    body.filename = String(file.name || "withdraw-proof.jpg");
    body.content_type = String(file.type || "image/jpeg");
    body.data_base64 = await readFileAsDataUrl(file);
  }
  return apiFetch(`/mini-api/admin/withdraws/${Number(withdrawId)}/proof`, {
    method: "POST",
    body,
  });
}

async function submitWithdrawProofModal() {
  const id = Number(withdrawProofModalWithdrawId || 0);
  if (!id) throw new Error("شناسه برداشت نامعتبر است.");

  const textInput = getEl("withdrawProofTextInput");
  const submitBtn = getEl("withdrawProofSubmitBtn");
  const proofText = String(textInput?.value || "").trim();
  const file = withdrawProofSelectedFile || null;

  if (!proofText && !file) {
    throw new Error("برای ثبت پرداخت، متن فیش/کد پیگیری یا تصویر فیش الزامی است.");
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "در حال ثبت...";
  }
  setWithdrawProofHint("در حال ثبت فیش پرداخت و نهایی‌سازی برداشت...", "pending");

  try {
    await adminSaveWithdrawProof(id, proofText, file);
    const tracking = proofText || `image_receipt_${Date.now()}`;
    await apiFetch(`/mini-api/admin/withdraws/${id}/paid`, {
      method: "POST",
      body: { paid_tracking: tracking.slice(0, 128) },
    });

    setWithdrawProofHint("فیش پرداخت ثبت شد و برداشت پرداخت‌شده شد.", "success");
    closeWithdrawProofModal();
    await refreshAdminWithdraws();
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "ثبت نهایی پرداخت";
    }
  }
}

async function adminPaidWithdraw(withdrawId) {
  openWithdrawProofModal(withdrawId);
}

async function superAdminGrant() {
  const tgUserId = parseIntegerStrict(getVal("superAdminTgUserInput")) || 0;
  const role = String(getVal("superAdminRoleSelect") || "ADMIN").toUpperCase();
  if (!tgUserId) throw new Error("شناسه تلگرام معتبر وارد کنید.");
  if (!window.confirm(`نقش «${adminRoleLabel(role)}» به ادمین/کاربر ${tgUserId} داده شود؟`)) return;
  await apiFetch("/mini-api/admin/super/admins/grant", {
    method: "POST",
    body: { tg_user_id: tgUserId, role },
  });
  setHint("superAdminHint", `نقش ${adminRoleLabel(role)} برای ${tgUserId} ثبت شد.`, "success");
  await refreshSuperAdminList();
}

async function superAdminRevokeRole(tgUserId, role) {
  if (!state.admin.enabled || !state.admin.canManageSuperSettings) throw new Error("فقط سوپرادمین می‌تواند نقش‌ها را تغییر دهد.");
  const tgid = Number(tgUserId || 0);
  const selectedRole = String(role || "").toUpperCase();
  if (!tgid || !Object.prototype.hasOwnProperty.call(ADMIN_ROLE_LABELS, selectedRole)) {
    throw new Error("شناسه یا نقش نامعتبر است.");
  }
  if (tgid === state.admin.ownTgUserId) {
    throw new Error("برای جلوگیری از قطع دسترسی، نقش خودتان را از این بخش حذف نکنید.");
  }
  if (!window.confirm(`نقش «${adminRoleLabel(selectedRole)}» از کاربر ${tgid} حذف شود؟`)) return;
  const result = await apiFetch("/mini-api/admin/super/admins/revoke", {
    method: "POST",
    body: { tg_user_id: tgid, role: selectedRole },
  });
  state.admin.selectedAdminTgId = tgid;
  setVal("superAdminTgUserInput", String(tgid));
  setHint("superAdminHint",
    result?.removed ? `نقش ${adminRoleLabel(selectedRole)} حذف شد. برای حذف نقش بعدی از دکمه کنار همان نقش استفاده کن.`
      : "این نقش پیش از عملیات حذف شده بود؛ فهرست تازه شد.",
    "success");
  await refreshSuperAdminList();
}

async function superAdminRevoke() {
  const tgUserId = parseIntegerStrict(getVal("superAdminTgUserInput")) || 0;
  const role = String(getVal("superAdminRoleSelect") || "ADMIN").toUpperCase();
  if (!tgUserId) throw new Error("شناسه تلگرام معتبر وارد کنید.");
  await superAdminRevokeRole(tgUserId, role);
}

function isCardsViewActive() {
  const v = getEl("view-cards");
  return Boolean(v && v.classList.contains("active"));
}

function isAdminViewActive() {
  const v = getEl("view-admin");
  return Boolean(v && v.classList.contains("active"));
}

function switchToView(target, { skipCardsRefresh = false } = {}) {
  const views = {
    games: getEl("view-games"),
    cards: getEl("view-cards"),
    wallet: getEl("view-wallet"),
    admin: getEl("view-admin"),
  };

  const desired = Object.prototype.hasOwnProperty.call(views, target) ? target : "games";
  const normalized = desired === "admin" && (!state.authReady || !state.admin.enabled) ? "games" : desired;

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const isActive = btn.getAttribute("data-view") === normalized;
    btn.classList.toggle("active", isActive);
    if (isActive) btn.setAttribute("aria-current", "page");
    else btn.removeAttribute("aria-current");
  });

  Object.entries(views).forEach(([k, el]) => {
    if (!el) return;
    const isActive = k === normalized;
    el.classList.toggle("active", isActive);
    el.setAttribute("aria-hidden", String(!isActive));
  });

  if (normalized === "cards") {
    startCardsPolling();
    if (!skipCardsRefresh) refreshCards({ silent: true }).catch(() => {});
  } else {
    exitCardFocus(false);
    cardsTargetId = 0;
    stopCardsPolling();
  }

  if (normalized === "admin" && state.admin.enabled) {
    syncAdminWorkspaceAccess();
    startAdminOpsAutoRefresh();
    refreshAdminPanel().catch((e) => setBadge("error", e.message));
  } else {
    stopAdminOpsAutoRefresh();
  }
}

function wireNavigation() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.getAttribute("data-view") || "games";
      const previous = document.querySelector(".nav-btn.active")?.getAttribute("data-view") || "games";
      switchToView(target);
      if (target !== previous) {
        try { window.scrollTo({ top: 0, behavior: "auto" }); } catch (_) {}
      }
    });
  });
}

function applyTheme(theme) {
  const normalized = String(theme || "").toLowerCase() === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", normalized);
  localStorage.setItem("davarna_theme", normalized);

  const btn = getEl("themeBtn");
  if (btn) {
    const next = normalized === "dark" ? "روشن" : "تیره";
    const currentLabel = normalized === "dark" ? "تیره" : "روشن";
    btn.textContent = `◐ حالت ${currentLabel}`;
    btn.setAttribute("title", `تغییر به حالت ${next}`);
    btn.setAttribute("aria-label", `تغییر به حالت ${next}`);
  }
}

function wireTheme() {
  const btn = getEl("themeBtn");
  const saved = localStorage.getItem("davarna_theme");
  const tgTheme = tg?.colorScheme === "light" ? "light" : "dark";
  applyTheme(saved || tgTheme || "dark");
  if (!btn) return;

  btn.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(current === "dark" ? "light" : "dark");
  });
}

function wireWalletDynamic() {
  bind("withdrawAmountInput", "input", renderWithdrawPreview);
  bind("withdrawFullNameInput", "input", renderWithdrawPreview);

  bind("withdrawCardInput", "input", () => {
    const sanitized = toEnglishDigits(getVal("withdrawCardInput")).replace(/\D/g, "").slice(0, 16);
    setVal("withdrawCardInput", sanitized);
    renderWithdrawPreview();
  });

  bind("withdrawIbanInput", "input", () => {
    const sanitized = toEnglishDigits(getVal("withdrawIbanInput")).replace(/\s+/g, "").toUpperCase().slice(0, 26);
    setVal("withdrawIbanInput", sanitized);
    renderWithdrawPreview();
  });

  bind("withdrawAccountInput", "input", () => {
    const sanitized = toEnglishDigits(getVal("withdrawAccountInput")).replace(/[^\d]/g, "").slice(0, 20);
    setVal("withdrawAccountInput", sanitized);
    renderWithdrawPreview();
  });

  renderWithdrawPreview();
}


function configureDepositReceiptPicker() {
  const input = getEl("depositReceiptFileInput");
  const button = getEl("chooseDepositReceiptBtn");
  const hint = getEl("depositReceiptPickerHint");
  if (!input || !button) return;
  const mobile = /android|iphone|ipad|ipod|mobile/i.test(navigator.userAgent);
  input.accept = mobile ? "image/*" : "image/*,.pdf";
  button.textContent = mobile ? "انتخاب عکس رسید" : "انتخاب عکس یا فایل رسید";
  if (hint) hint.textContent = "عکس باید خوانا باشد و مبلغ پرداخت در آن دیده شود.";
  button.addEventListener("click", () => input.click());
}

function selectWalletFlow(target) {
  const isWithdraw = target === "withdraw";
  getEl("customerDepositFlow").hidden = isWithdraw;
  getEl("customerWithdrawFlow").hidden = !isWithdraw;
  document.querySelectorAll(".wallet-jump-btn").forEach(button => {
    const current = (button.dataset.target === "withdraw") === isWithdraw;
    button.classList.toggle("primary", current);
    button.setAttribute("aria-pressed", String(current));
  });
}

async function submitWalletRequest(buttonId, hintId, action) {
  const button = getEl(buttonId);
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    await action();
  } catch (error) {
    setLocalError(hintId, error);
  } finally {
    button.disabled = false;
  }
}

function wireWalletUxHelpers() {
  configureDepositReceiptPicker();
  document.querySelectorAll(".deposit-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      setDepositMode(btn.getAttribute("data-deposit-mode") || "bank");
      triggerLightHaptic("success");
    });
  });

  document.querySelectorAll(".wallet-jump-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectWalletFlow(btn.dataset.target);
      getEl(btn.getAttribute("aria-controls"))?.scrollIntoView({ block: "nearest" });
      triggerLightHaptic("success");
    });
  });

  document.querySelectorAll(".amount-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const amount = Number(btn.getAttribute("data-amount") || "0");
      if (!amount) return;
      setVal("depositAmountInput", String(amount));
      document.querySelectorAll(".amount-preset").forEach((b) => b.classList.remove("is-selected"));
      btn.classList.add("is-selected");
      setHint("depositSubmitHint", `مبلغ شارژ روی ${toman(amount)} تنظیم شد.`, "success");
      triggerLightHaptic("success");
    });
  });

  document.querySelectorAll(".crypto-amount-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const amount = Number(btn.getAttribute("data-amount") || "0");
      if (!amount) return;
      setVal("cryptoAmountInput", String(amount));
      document.querySelectorAll(".crypto-amount-preset").forEach((b) => b.classList.remove("is-selected"));
      btn.classList.add("is-selected");
      setHint("cryptoSubmitHint", `مبلغ شارژ روی ${toman(amount)} تنظیم شد.`, "success");
      triggerLightHaptic("success");
    });
  });

  document.querySelectorAll(".crypto-network-option").forEach((button) => {
    button.addEventListener("click", () => {
      if (button.disabled) return;
      selectCryptoNetwork(button.getAttribute("data-network") || "");
    });
  });

  getEl("cryptoAmountInput")?.addEventListener("input", () => {
    const current = parsePositiveInt(getVal("cryptoAmountInput"));
    document.querySelectorAll(".crypto-amount-preset").forEach((button) => {
      button.classList.toggle(
        "is-selected",
        Number(button.getAttribute("data-amount") || 0) === current
      );
    });
  });

  getEl("resumeCryptoInvoiceBtn")?.addEventListener("click", () => {
    const id = Number(state.cryptoCurrentInvoice?.id || 0);
    if (!id) return;
    refreshCryptoInvoice(id, { open: true }).catch((e) => setLocalError("cryptoSubmitHint", e));
  });

  const receiptInput = getEl("depositReceiptFileInput");
  if (receiptInput) {
    receiptInput.addEventListener("change", () => {
      const box = getEl("receiptPreview");
      if (!box) return;
      const file = receiptInput.files && receiptInput.files[0];
      if (state.receiptPreviewUrl) {
        try { URL.revokeObjectURL(state.receiptPreviewUrl); } catch (_) {}
        state.receiptPreviewUrl = null;
      }
      if (!file) {
        box.classList.add("hidden");
        box.innerHTML = "";
        return;
      }
      const name = safeText(file.name || "عکس رسید");
      if (String(file.type || "").startsWith("image/")) {
        state.receiptPreviewUrl = URL.createObjectURL(file);
        box.innerHTML = `<strong>عکس آمادهٔ ارسال است</strong><img src="${state.receiptPreviewUrl}" alt="پیش‌نمایش عکس رسید" />`;
      } else {
        box.innerHTML = `<strong>فایل آمادهٔ ارسال است</strong><bdi>${name}</bdi>`;
      }
      setHint("depositSubmitHint", "برای فرستادن رسید، ثبت واریز را بزنید.", "success");
      box.classList.remove("hidden");
      triggerLightHaptic("success");
    });
  }
}

function wireAdminCreateUi() {
  const row = getEl("adminPricePresetRow");
  if (row) {
    row.querySelectorAll(".price-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const price = parsePositiveInt(btn.getAttribute("data-price") || "");
        if (!price) return;
        setVal("adminCreateCardPriceInput", String(price));
        setHint("adminCreateHintMsg", `قیمت کارت روی ${toman(price)} تنظیم شد.`, "success");
      });
    });
  }

  renderAdminCreateTopics();
}

function wireAdminAccordion() {
  const items = Array.from(document.querySelectorAll("#view-admin .accordion-item"));
  if (!items.length) return;
  items.forEach((item) => {
    item.addEventListener("toggle", () => {
      if (!item.open) return;
      items.forEach((other) => {
        if (other !== item) other.open = false;
      });
    });
  });
}

async function boot() {
  if (tg) {
    tg.ready();
    tg.expand();
  }

  setSplashStatus("در حال بارگذاری رابط بازی...");
  localizeShell();
  localizeCardsShell();
  if (headerUserName) headerUserName.textContent = inferDisplayName();
  updateHeaderStatus();
  wireNavigation();
  wireAdminQuickNavigationV2();
  wireTheme();
  wireWalletDynamic();
  wireWalletUxHelpers();
  initSoundPreference();
  startAutopilotGameStartClockTicker();
  wireAdminCreateUi();
  wireAdminAccordion();
  wireAdminNotify();
  wireCardsPullToRefresh();
  loadNotificationReadIds();
  getEl("notificationFilters")?.addEventListener("click", event => {
    const button = event.target.closest("[data-filter]");
    if (button && INBOX_CATEGORIES[button.dataset.filter]) { inboxUi.filter = button.dataset.filter; renderNotificationCenter(); }
  });
  updateNotificationBadge();
  updateBuyActionState({ statusKey: "", myCardsCount: 0 });
  renderLiveLink({});
  const copyBtn = getEl("copyDepositCardBtn");
  if (copyBtn) copyBtn.disabled = true;

  bind("soundBtn", "click", toggleSound);
  loadEventCues();
  bind("startCue", "change", () => saveEventCue("start"));
  bind("numberCue", "change", () => saveEventCue("number"));
  bind("returnGameSelect", "change", () => renderReturnGames(returnGames));
  bind("returnGameCards", "click", () => openMyCardsForGame(getEl("returnGameSelect").value).catch(err => showToast(localizeApiError(err.message), "error")));
  bind("exitCardFocus", "click", () => exitCardFocus());
  bind("focusCardSelect", "change", () => renderFocusSnapshot(focusSnapshot));
  bind("cardFocus", "keydown", event => {
    if (event.key === "Escape") { event.stopPropagation(); exitCardFocus(); }
  });
  bind("countdownVibrationBtn", "click", toggleCountdownVibration);
  bind("gamesOverview", "click", event => {
    const button = event.target.closest("button[data-game-filter]");
    if (button) {
      selectedGameFilter = button.dataset.gameFilter;
      applyGameFilter();
    }
  });
  bind("notificationsBtn", "click", openNotificationCenter);
  bind("notificationCloseBtn", "click", closeNotificationCenter);
  bind("notificationMarkAllBtn", "click", markAllNotificationsRead);
  bind("notificationRefreshBtn", "click", () => refreshNotifications({ silent: false }).catch((e) => showToast(localizeApiError(e?.message || e), "error")));
  bind("refreshGamesBtn", "click", () => runManualRefresh("refreshGamesBtn", () => refreshGames({ manual: true })).catch(() => {}));
  bind("refreshCardsBtn", "click", () => runManualRefresh("refreshCardsBtn", () => refreshCards({ silent: false })).catch(() => {}));
  bind("refreshWalletBtn", "click", () => runManualRefresh("refreshWalletBtn", () => refreshWallet()).catch(() => {}));
  bind("refreshRecentResults", "click", () => refreshRecentResults());
  bindGameJourney();
  bind("buyCardsBtn", "click", () => buySelectedGame().catch((e) => setLocalError("buyStatusHint", e)));
  bind("submitDepositBtn", "click", () => submitWalletRequest("submitDepositBtn", "depositSubmitHint", submitDepositWithReceipt));
  bind("createCryptoInvoiceBtn", "click", () => createCryptoInvoice().catch((e) => setLocalError("cryptoSubmitHint", e)));
  bind("depositDestinationSelect", "change", renderDepositDestinationHint);
  bind("copyDepositCardBtn", "click", () => copySelectedDepositCard().catch((e) => setLocalError("depositDestinationHint", e)));
  bind("submitWithdrawBtn", "click", () => submitWalletRequest("submitWithdrawBtn", "withdrawSubmitHint", createWithdraw));
  bind("refreshAdminBtn", "click", () => runManualRefresh("refreshAdminBtn", () => refreshAdminPanel()).catch(() => {}));
  bind("adminOpsRefreshBtn", "click", () => runManualRefresh("adminOpsRefreshBtn", () => refreshAdminOpsDashboard()).catch(() => {}));
  bind("adminGameModeManualBtn", "click", () => setAdminGameMode("MANUAL"));
  bind("adminGameModeAutoBtn", "click", () => setAdminGameMode("AUTO"));
  restoreAdminGameMode();

  bind("adminAutopilotMaintenanceBtn", "click", () => saveAutopilotMaintenance().catch((err) => {
    showToast(localizeApiError(err?.message || err), "error");
  }));
  bind("adminAutopilotRefreshBtn", "click", () =>
    runManualRefresh("adminAutopilotRefreshBtn", () => {
      return refreshAdminAutopilotConfig({ force: true });
    }).catch(() => {})
  );
  bind("adminUsersSearchBtn", "click", () => adminUsersSearch().catch((e) => setLocalError("adminUsersHint", e)));
  bind("adminUsersRefreshBtn", "click", () => adminUsersRefreshSelected().catch((e) => setLocalError("adminUsersHint", e)));
  bind("adminUsersSearchInput", "keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    adminUsersSearch().catch((e) => setLocalError("adminUsersHint", e));
  });
  bind("adminCreateBtn", "click", () =>
    adminCreateGame().catch((e) => {
      setHint("adminCreateHintMsg", String(e.message || ""), "error");
    })
  );
  bind("adminCallBtn", "click", () => adminCallNumber().catch((e) => setAdminLocalError("adminCallActionHint", e)));
  bind("adminUndoBtn", "click", () => adminUndoCall().catch((e) => setAdminLocalError("adminCallActionHint", e)));
  bind("adminDrawModeManualBtn", "click", () => adminSelectDrawMode("MANUAL").catch((e) => setAdminLocalError("adminAutoDrawHint", e)));
  bind("adminDrawModeAutoBtn", "click", () => adminSelectDrawMode("AUTO").catch((e) => setAdminLocalError("adminAutoDrawHint", e)));
  bind("adminAutoDrawPauseBtn", "click", () => adminAutoDrawAction("pause").catch((e) => setAdminLocalError("adminAutoDrawHint", e)));
  bind("adminAutoDrawResumeBtn", "click", () => adminAutoDrawAction("resume").catch((e) => setAdminLocalError("adminAutoDrawHint", e)));
  const adminCallInput = getEl("adminCallNumberInput");
  if (adminCallInput && !adminCallInput.dataset.phase1UxBound) {
    adminCallInput.dataset.phase1UxBound = "1";
    adminCallInput.addEventListener("input", normalizeAdminCallNumberInput);
    adminCallInput.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      ev.preventDefault();
      adminCallNumber().catch((e) => setAdminLocalError("adminCallActionHint", e));
    });
  }
  bindAdminCallKeypad();
  renderAdminCallQuickPanel();
  bind("adminStartBtn", "click", () => adminStartGame().catch((e) => setAdminLocalError("adminCallActionHint", e)));
  bind("adminCloseLobbyBtn", "click", () => adminCloseLobby().catch((e) => setAdminLocalError("adminCloseLobbyHint", e)));
  bind("adminSetLiveBtn", "click", () => adminSetLiveLink().catch((e) => setAdminLocalError("adminLiveActionHint", e)));
  bind("adminSendLiveBtn", "click", () => adminSendLiveLink().catch((e) => setAdminLocalError("adminLiveActionHint", e)));
  bind("adminClearLiveBtn", "click", () => adminClearLiveLink().catch((e) => setAdminLocalError("adminLiveActionHint", e)));
  bind("superAdminFilterInput", "input", () => renderSuperAdminList({ items: state.admin.superAdminsCache || [] }));
  bind("superAdminListRefreshBtn", "click", () =>
    runManualRefresh("superAdminListRefreshBtn", () => refreshSuperAdminList()).catch((e) => setLocalError("superAdminHint", e))
  );
  bind("superAdminGrantBtn", "click", () => superAdminGrant().catch((e) => setLocalError("superAdminHint", e)));
  bind("superAdminRevokeBtn", "click", () => superAdminRevoke().catch((e) => setLocalError("superAdminHint", e)));
  bind("superBankCardsRefreshBtn", "click", () => refreshSuperBankDestinations().catch((e) => setLocalError("superBankCardsHint", e)));
  bind("superBankCardsNewBtn", "click", () => openSuperBankCardEditor());
  bind("superBankCardCancelBtn", "click", closeSuperBankCardEditor);
  bind("superBankCardSaveBtn", "click", () => saveSuperBankDestination().catch((e) => setLocalError("superBankCardsHint", e)));
  bind("superBankCardDeleteBtn", "click", () => deleteSuperBankDestination().catch((e) => setLocalError("superBankCardsHint", e)));
  bind("superCryptoAddressesRefreshBtn", "click", () => refreshSuperCryptoSettings().catch((e) => setLocalError("superCryptoHint", e)));
  bind("superCryptoProposalCancelBtn", "click", closeCryptoProposalEditor);
  bind("superCryptoProposalSubmitBtn", "click", () => submitCryptoProposal().catch((e) => setLocalError("superCryptoProposalHint", e)));
  bind("superCryptoToggleBtn", "click", () => toggleSuperCryptoSettings().catch((e) => setLocalError("superCryptoHint", e)));
  bind("superBankDepositToggleBtn", "click", () => toggleSuperBankDepositSettings().catch((e) => setLocalError("superBankDepositHint", e)));
  bind("superCryptoHealthBtn", "click", () => checkSuperCryptoHealth().catch((e) => setLocalError("superCryptoHint", e)));
  bind("superCryptoReconcileBtn", "click", () => checkSuperCryptoReconciliation().catch((e) => setLocalError("superCryptoHint", e)));
  bind("winsGameFilter", "change", drawWinTimeline);
  bind("winnerCloseBtn", "click", closeWinnerModal);
  bind("winnerDismissBtn", "click", closeWinnerModal);
  bind("winnerWalletBtn", "click", () => {
    closeWinnerModal();
    switchToView("wallet");
  });
  bind("historyCloseBtn", "click", closeHistoryModal);
  const winnerModal = getEl("winnerModal");
  if (winnerModal) {
    winnerModal.addEventListener("click", (e) => {
      // An accidental backdrop tap must not dismiss winner details.
    });
  }
  const historyModal = getEl("historyModal");
  if (historyModal) {
    historyModal.addEventListener("click", (e) => {
      if (e.target === historyModal) closeHistoryModal();
    });
  }
  bind("depositReceiptCloseBtn", "click", closeDepositReceiptModal);
  bind("receiptModalCloseBtn", "click", closeReceiptModal);
  const depositReceiptModal = getEl("depositReceiptModal");
  if (depositReceiptModal) {
    depositReceiptModal.addEventListener("click", (e) => {
      if (e.target === depositReceiptModal) closeDepositReceiptModal();
    });
  }
  const receiptModal = getEl("receiptModal");
  if (receiptModal) {
    receiptModal.addEventListener("click", (e) => {
      if (e.target === receiptModal) closeReceiptModal();
    });
  }

  let authOk = false;
  try {
    setSplashStatus("در حال اتصال امن به حساب شما...");
    if (restoreMiniSession()) {
      authOk = true;
      setBadge("success", "متصل شد");
    } else {
      await exchangeSession();
      authOk = true;
    }
  } catch (err) {
    clearMiniSession();
    state.authReady = false;
    setBadge("error", String(err.message || "خطای احراز هویت"));
  }

  if (!authOk) return;
  tracking.openLinked();

  startMiniSocket();
  setSplashStatus("در حال دریافت بازی‌ها و کیف پول...");
  loadAdminNotifySeen();
  await refreshAdminBootstrap();
  await Promise.allSettled([refreshGames(), refreshCards({ silent: false }), refreshWallet()]);
  if (state.admin.enabled) {
    checkAdminFinanceNotifications({ silent: false }).catch(() => {});
  }
  startGlobalRefresh();
  setInterval(() => renderAdminAutoDraw(), 1000);

  const rawGameLink = new URLSearchParams(window.location.search).get("game_id") || "";
  const current = document.querySelector(".nav-btn.active")?.getAttribute("data-view") || "games";
  switchToView(current);
  if (rawGameLink) {
    try {
      await openForumGameLink(rawGameLink);
    } catch (_) {
      setHint("liveActionHint", "این بازی در دسترس نیست؛ فهرست بازی‌ها را بررسی کنید.", "error");
    }
  }
  setSplashStatus("آماده بازی هستید");
  setTimeout(hideSplash, 260);
}


window.addEventListener("beforeunload", () => {
  stopAdminOpsAutoRefresh();
  stopCryptoCountdown();
  clearCryptoQrObjectUrl();
  stopMiniSocket();
  stopEventPolling();
  stopCardsPolling();
  stopGlobalRefresh();
});
const tracking = initTracking({apiFetch, getAccount: () => state.currentUserId});
boot().catch((err) => {
  setBadge("error", String(err.message || "خطای داخلی"));
  setSplashStatus("خطا در آماده‌سازی. لطفاً دوباره تلاش کنید.");
  setTimeout(hideSplash, 900);
});


try {
  startWalletLiveRefresh();
} catch (err) {
  console.warn("startWalletLiveRefresh failed:", err);
}
