// File: app/src/main/assets/ui/app.js
// Version: v30.2
// Date: 2026-12-17

import { Chessboard, FEN, COLOR, INPUT_EVENT_TYPE } from "./vendor/cm-chessboard/Chessboard.js";
import { Arrows, ARROW_TYPE } from "./vendor/cm-chessboard/extensions/arrows/Arrows.js";
import { Markers, MARKER_TYPE } from "./vendor/cm-chessboard/extensions/markers/Markers.js";

const EXPECTED_SCHEMA = 1;
const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const MIN_USER_MOVES = 3;

const WIN_LABELS = {
  "1d": "1 день",
  "2d": "2 дня",
  "7d": "7 дней",
  "30d": "30 дней",
  "90d": "90 дней",
  "365d": "365 дней",
};

const PATTERN_LABELS = {
  blunder: "Грубый зевок (тактика)",
  positional: "Позиционная ошибка",
  lost_piece: "Потеря фигуры",
  lost_queen: "Зевок ферзя",
  allowed_opponent_mate: "Пропущенный мат соперника",
  missed_own_mate: "Упущенный свой мат",
  time_trouble: "Цейтнотная ошибка",
  endgame: "Ошибка в эндшпиле",
};

function labelPattern(tag) {
  if (!tag) return "Грубый зевок";
  return PATTERN_LABELS[tag] || String(tag).replace(/_/g, " ");
}

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function unwrapGlobal(val, fallback) {
  if (val && typeof val === "object" && val.data !== undefined) return val.data;
  return val !== undefined && val !== null ? val : fallback;
}

function safeJsonParse(raw, fallback) {
  if (Array.isArray(raw) || (raw && typeof raw === "object")) return raw;
  if (typeof raw !== "string" || !raw.trim()) return fallback;
  try {
    return JSON.parse(raw);
  } catch (_) {
    return fallback;
  }
}

// Совместимые обёртки для разных версий chess.min.js
function createChess(fen) {
  if (!window.Chess) return null;
  try {
    return fen ? new window.Chess(fen) : new window.Chess();
  } catch (_) {
    return new window.Chess();
  }
}

function loadPgnSafe(c, pgn) {
  if (!c || !pgn) return false;
  try {
    if (typeof c.load_pgn === "function") return c.load_pgn(pgn, { sloppy: true });
    if (typeof c.loadPgn === "function") return c.loadPgn(pgn);
  } catch (_) {}
  return false;
}

function chessGameOver(c) {
  if (!c) return false;
  if (typeof c.game_over === "function") return c.game_over();
  if (typeof c.isGameOver === "function") return c.isGameOver();
  return false;
}

function chessCheckmate(c) {
  if (!c) return false;
  if (typeof c.in_checkmate === "function") return c.in_checkmate();
  if (typeof c.isCheckmate === "function") return c.isCheckmate();
  return false;
}

function normalizeUciWithChess(fen, moveStr) {
  if (!moveStr) return "";
  const trimmed = String(moveStr).trim();
  if (/^[a-h][1-8][a-h][1-8][qrbnQRBN]?$/.test(trimmed)) return trimmed.toLowerCase();
  const c = createChess(fen);
  if (c) {
    try {
      const mv = c.move(trimmed);
      if (mv) return `${mv.from}${mv.to}${mv.promotion || ""}`;
    } catch (_) {}
  }
  return trimmed;
}

const state = {
  activeTab: "overview",
  activeWindow: "1d",
  windowsCache: {},
  globals: { coach: {}, openings: [], progress: { blocks: [] }, opponents: { rating_buckets: [] } },
  dailyDeck: [],
  deck: [],
  deckFilterLabel: null,
  taskIdx: 0,
  trainerMode: "B",
  taskStartMs: 0,
  timerHandle: null,
  replyTimeout: null,
  currentFen: START_FEN,
  expectedBestUci: "",
  stepNum: 1,
  stepFailedOnce: false,
  solvedLine: [],
  busyChecking: false,
  soundEnabled: true,
  compactMode: false,
  sessionDirty: false,
  charts: {},
  board: null,
  chess: null,
  rev: {
    board: null,
    game: null,
    blunders: [],
    plies: [],
    plyIdx: 0,
    evalHistory: [],
  },
  spar: {
    board: null,
    chess: null,
    active: false,
    thinking: false,
    gameSeq: 0,
    startFen: START_FEN,
    userColor: "white",
    timeControl: "1+0",
    incSec: 0,
    elo: 2550,
    mode: "standard",
    myClock: 60,
    oppClock: 60,
    turnStartMs: 0,
    clockTimer: null,
    movesData: [],
    sanList: [],
  },
};

// --- ЗВУК ---
const soundFiles = {
  move: new Audio("vendor/sound/Move.mp3"),
  capture: new Audio("vendor/sound/Capture.mp3"),
  success: new Audio("vendor/sound/GenericNotify.mp3"),
  error: new Audio("vendor/sound/Error.mp3"),
};

function playSound(name) {
  if (!state.soundEnabled) return;
  const audio = soundFiles[name];
  if (audio) {
    audio.currentTime = 0;
    audio.play().catch(() => playBeepFallback(name));
  } else {
    playBeepFallback(name);
  }
}

function playBeepFallback(name) {
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = name === "success" ? 660 : name === "error" ? 190 : 340;
    gain.gain.value = 0.06;
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.09);
  } catch (_) {}
}

function api() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function createBoardInstance(elId) {
  const el = document.getElementById(elId);
  if (!el || !Chessboard) return null;
  return new Chessboard(el, {
    position: FEN.start,
    assetsUrl: "./vendor/cm-chessboard/",
    style: { cssClass: "default", showCoordinates: true, borderType: "thin" },
    extensions: [{ class: Arrows }, { class: Markers }],
  });
}

function clearOverlays(board) {
  if (!board) return;
  board.removeArrows();
  board.removeMarkers();
}

function drawArrow(board, uci, type) {
  if (!board || !uci || uci.length < 4) return;
  board.addArrow(type, uci.slice(0, 2), uci.slice(2, 4));
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-btn[data-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-view").forEach((v) => {
    v.classList.toggle("active", v.id === `view-${tabName}`);
  });

  if (tabName === "review") {
    ensureReviewBoard();
    if (state.rev.plies.length) {
      requestAnimationFrame(() => renderReviewPly(state.rev.plyIdx));
    }
  } else if (tabName === "sparring") {
    ensureSparringBoard();
    refreshSparringHistory();
  } else if (tabName === "trainer" && state.board && state.currentFen) {
    requestAnimationFrame(() => state.board.setPosition(state.currentFen, false));
  }
}

// Аппаратная кнопка «Назад» на Android (вызывается из MainActivity.kt)
window.__handleAndroidBack = function () {
  const drawer = document.getElementById("detail-drawer");
  if (drawer && drawer.classList.contains("open")) {
    closeDrawer();
    return true;
  }
  if (state.activeTab !== "overview") {
    switchTab("overview");
    return true;
  }
  return false;
};

async function loadAllData(preserveTrainerTask) {
  const [windowsMap, coach, openings, progress, opponentsGlobal, deck] = await Promise.all([
    api().get_all_windows(),
    api().get_global("coach"),
    api().get_global("openings"),
    api().get_global("progress"),
    api().get_global("opponents"),
    api().get_trainer_deck(false),
  ]);

  state.windowsCache = windowsMap || {};
  state.globals = {
    coach: unwrapGlobal(coach, {}),
    openings: unwrapGlobal(openings, []),
    progress: unwrapGlobal(progress, { blocks: [] }),
    opponents: unwrapGlobal(opponentsGlobal, { rating_buckets: [] }),
  };

  state.dailyDeck = (deck || []).map((t) => ({
    ...t,
    played_uci: normalizeUciWithChess(t.fen, t.played_uci),
    best_uci: normalizeUciWithChess(t.fen, t.best_uci),
  }));

  if (!preserveTrainerTask || !state.deck.length) {
    if (!state.deckFilterLabel) {
      state.deck = [...state.dailyDeck];
      renderDeckPills();
      if (state.deck.length > 0) loadTask(Math.min(state.taskIdx, state.deck.length - 1));
    }
  }

  renderCoachBanner();
  renderProgressChart();
  renderOpeningsTable();
  renderRatingBuckets();
  await selectWindow(state.activeWindow);
}

window.__reloadAllData = async function () {
  await loadAllData(true);
  playSound("success");
};

async function bootstrap() {
  if (!api()) {
    setTimeout(bootstrap, 80);
    return;
  }

  if (window.AndroidBridge) {
    const dbGrp = document.getElementById("db-actions-group");
    if (dbGrp) dbGrp.style.display = "flex";
  }

  state.board = createBoardInstance("trainer-board");
  bindEvents();
  await loadAllData(false);

  if (state.deck.length === 0) {
    document.getElementById("trainer-header").textContent = "Колода пуста — нажмите «↻ Новая колода»";
    document.getElementById("trainer-feedback").textContent =
      "Выберите дебют/паттерн ошибки либо нажмите «↻ Новая колода» для загрузки задач.";
  }
}

// --- СВЕТОФОР СЕССИИ И ОКНА ---
function renderSessionBanner(sess) {
  const banner = document.getElementById("session-banner");
  const titleEl = document.getElementById("session-status-text");
  const metaEl = document.getElementById("session-meta-text");
  if (!banner || !titleEl || !metaEl) return;

  const status = sess?.status || "green";
  banner.className = `session-banner ${status}`;
  titleEl.textContent = sess?.status_text || "🟢 НОРМА: данных по текущей сессии нет";

  if (!sess || !sess.games) {
    metaEl.textContent = "Сессия = партии с перерывом < 30 мин";
    return;
  }
  const activeTxt = sess.active ? "АКТИВНА" : `пауза ${sess.idle_min} мин`;
  metaEl.textContent =
    `Сессия: ${sess.games} парт. (${activeTxt}) • Лаги: ${sess.lag_games} (${sess.lag_pct}%) • ` +
    `Ср. лаг: ${sess.avg_lag_sec} с (пик ${sess.max_move_freeze_sec} с) • Флаги: ${sess.timeouts} (+3.0: ${sess.timeouts_plus3})`;
}

async function selectWindow(winKey) {
  state.activeWindow = winKey;
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.win === winKey);
  });

  const snap = state.windowsCache[winKey];
  if (snap) {
    if (snap.schema_version && snap.schema_version !== EXPECTED_SCHEMA) {
      document.getElementById("alerts-box").innerHTML =
        `<div class="alert-item danger">Несовпадение версии схемы (${escapeHtml(snap.schema_version)} ≠ ${EXPECTED_SCHEMA}). Нажмите «Обновить».</div>`;
    } else {
      const kpi = snap.kpi || {};
      const contours = snap.contours || {};
      const band = snap.acpl_band || {};

      document.getElementById("blade-badge").textContent = kpi.blade || "⚔️ Форма";
      document.getElementById("meta-stamp").textContent = `${WIN_LABELS[winKey] || winKey} • ${snap.n_games || 0} парт.`;
      document.getElementById("kpi-rating").textContent = kpi.rating ?? "—";
      document.getElementById("kpi-home").textContent = `Дом: ${kpi.home_rating ?? "—"}`;
      document.getElementById("kpi-combr").textContent = kpi.combr ?? "—";
      document.getElementById("kpi-window-label").textContent = `${WIN_LABELS[winKey] || winKey} (n=${snap.n_games ?? 0})`;
      document.getElementById("kpi-perf").textContent = kpi.perf ?? "—";
      document.getElementById("kpi-winpct").textContent = `Очки: ${kpi.win_pct ?? "—"}%`;
      document.getElementById("kpi-acpl").textContent = kpi.acpl_median ?? "—";
      document.getElementById("kpi-acpl-avg").textContent = `Ср: ${kpi.acpl_avg ?? "—"}`;
      document.getElementById("kpi-std").textContent = `StdDev: ${band.std ?? "—"}`;

      const delta = Number(kpi.delta || 0);
      const deltaEl = document.getElementById("kpi-delta");
      deltaEl.textContent = `${delta > 0 ? "+" : ""}${delta}`;
      deltaEl.className = "kpi-value " + (Math.abs(delta) <= 20 ? "c-green" : Math.abs(delta) <= 60 ? "c-amber" : "c-red");

      document.getElementById("kpi-hunter").textContent = contours.hunter_index ?? "—";
      document.getElementById("kpi-hunter-pct").textContent = `Охотник: ${contours.hunter_pct ?? "—"}% партий`;

      renderSessionBanner(snap.session || {});

      document.getElementById("alerts-box").innerHTML = (snap.alerts || [])
        .map((a) => `<div class="alert-item ${escapeHtml(a.level)}">${escapeHtml(a.text)}</div>`)
        .join("");

      const p10 = Number(band.p10 || 20);
      const p50 = Number(band.p50 || 40);
      const p90 = Number(band.p90 || 90);
      document.getElementById("band-fill").style.left = `${Math.min(85, Math.max(2, (p10 / 120) * 100))}%`;
      document.getElementById("band-fill").style.right = `${Math.min(92, Math.max(5, 100 - (p90 / 120) * 100))}%`;
      document.getElementById("band-median").style.left = `${Math.min(95, Math.max(5, (p50 / 120) * 100))}%`;
      document.getElementById("acpl-band-text").textContent = `P10: ${p10} | P50: ${p50} | P90: ${p90}`;

      document.getElementById("contour-diffs").textContent = `ΔGS: ${contours.d_gs ?? 0} | ΔAS: ${contours.d_as ?? 0}`;
      document.getElementById("contour-pills").innerHTML = `
        <div class="contour-pill"><span class="c-label">GameR (Мысль)</span><span class="c-val">${contours.game_r ?? "—"}</span></div>
        <div class="contour-pill"><span class="c-label">SpeedR (Темп)</span><span class="c-val">${contours.speed_r ?? "—"}</span></div>
        <div class="contour-pill"><span class="c-label">AggrR (Натиск)</span><span class="c-val">${contours.aggr_r ?? "—"}</span></div>
        <div class="contour-pill"><span class="c-label">StateR (Устойч.)</span><span class="c-val">${contours.state_r ?? "—"}</span></div>
      `;

      updateRadarChart([
        contours.game_r || 2500,
        contours.speed_r || 2500,
        contours.aggr_r || 2500,
        contours.state_r || 2500,
      ]);

      renderMiddlegame(snap.middlegame || {});
      renderPsychology(snap.psychology || {});
      renderTime(snap.time || {}, snap.n_games || 0, snap.middlegame || {});
    }
  }

  if (api()) {
    const [oppRes, gamesRes] = await Promise.all([
      api().get_opponents_by_window(winKey),
      api().get_recent_games(winKey, 80),
    ]);
    renderOpponentsTable(oppRes || { min_games: 3, max_pct: 35, items: [] }, winKey);
    renderRecentGames(gamesRes || [], winKey);
  }
}

// --- ГРАФИКИ ---
function updateRadarChart(values) {
  if (!window.Chart) return;
  const labels = ["GameR", "SpeedR", "AggrR", "StateR"];
  const minVal = Math.floor((Math.min(...values) - 80) / 50) * 50;
  const maxVal = Math.ceil((Math.max(...values) + 80) / 50) * 50;

  if (!state.charts.radar) {
    state.charts.radar = new Chart(document.getElementById("chart-radar"), {
      type: "radar",
      data: {
        labels,
        datasets: [{
          label: "Контуры",
          data: values,
          backgroundColor: "rgba(98, 153, 36, 0.25)",
          borderColor: "#629924",
          pointBackgroundColor: "#fff",
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          r: {
            min: Math.max(1200, minVal),
            max: Math.min(3250, maxVal),
            ticks: { color: "#8b8987", backdropColor: "transparent", stepSize: 100 },
            grid: { color: "#363431" },
            pointLabels: { color: "#bababa", font: { size: 12 } },
          },
        },
      },
    });
  } else {
    state.charts.radar.options.scales.r.min = Math.max(1200, minVal);
    state.charts.radar.options.scales.r.max = Math.min(3250, maxVal);
    state.charts.radar.data.datasets[0].data = values;
    state.charts.radar.update();
  }
}

function renderProgressChart() {
  if (!window.Chart) return;
  const blocks = state.globals.progress?.blocks || [];
  if (state.charts.progress) {
    state.charts.progress.data.labels = blocks.map((b) => b.block);
    state.charts.progress.data.datasets[0].data = blocks.map((b) => b.avg_rating);
    state.charts.progress.update();
    return;
  }
  state.charts.progress = new Chart(document.getElementById("chart-progress"), {
    type: "line",
    data: {
      labels: blocks.map((b) => b.block),
      datasets: [{
        label: "Средний рейтинг блока",
        data: blocks.map((b) => b.avg_rating),
        borderColor: "#26c2a3",
        backgroundColor: "rgba(38, 194, 163, 0.12)",
        tension: 0.25,
        fill: true,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { ticks: { color: "#8b8987" }, grid: { color: "#2b2926" } },
        y: { ticks: { color: "#8b8987" }, grid: { color: "#2b2926" } },
      },
    },
  });
}

function renderSfLines(containerId, lines, board, onPick) {
  const el = document.getElementById(containerId);
  if (!el) return;
  if (!lines || !lines.length) {
    el.style.display = "none";
    el.innerHTML = "";
    return;
  }
  el.style.display = "flex";
  el.innerHTML = lines
    .map(
      (ln, i) => `<div class="sf-line-row" data-sf-idx="${i}">
        <span class="sf-score">${escapeHtml(ln.score_text)}</span>
        <span class="sf-pv"><b>#${ln.rank}</b> ${escapeHtml(ln.pv_line || ln.first_san)}</span>
      </div>`
    )
    .join("");
  el.querySelectorAll(".sf-line-row").forEach((row) => {
    row.onclick = () => {
      const ln = lines[Number(row.dataset.sfIdx)];
      if (!ln) return;
      clearOverlays(board);
      drawArrow(board, ln.first_uci, ARROW_TYPE.default);
      if (typeof onPick === "function") onPick(ln);
    };
  });
}

// --- УМНЫЙ ТРЕНАЖЁР БЕЗ СБРОСА ПОЗИЦИИ (MultiPV=3) ---
function updateTrainerEval(barPct, text) {
  if (barPct !== undefined && barPct !== null) {
    document.getElementById("trainer-eval-fill").style.height = `${barPct}%`;
  }
  if (text !== undefined && text !== null) {
    document.getElementById("trainer-eval-badge").textContent = text;
  }
}

async function launchFilteredTrainer(eco, side, pattern, filterTitle) {
  if (!api()?.get_positions_by_filter) return;
  const rawTasks = await api().get_positions_by_filter(eco || null, side || null, pattern || null, 20, false, false);
  const tasks = (rawTasks || []).map((t) => ({
    ...t,
    played_uci: normalizeUciWithChess(t.fen, t.played_uci),
    best_uci: normalizeUciWithChess(t.fen, t.best_uci),
  }));
  if (!tasks.length) {
    alert(`По фильтру «${filterTitle}» позиций не найдено.`);
    return;
  }
  state.deck = tasks;
  state.deckFilterLabel = filterTitle;
  closeDrawer();
  switchTab("trainer");
  renderDeckPills();
  loadTask(0);
}

async function loadFreshDeck() {
  const btn = document.getElementById("btn-fresh-deck");
  btn.disabled = true;
  try {
    const rawTasks = await api().get_trainer_deck(true);
    const tasks = (rawTasks || []).map((t) => ({
      ...t,
      played_uci: normalizeUciWithChess(t.fen, t.played_uci),
      best_uci: normalizeUciWithChess(t.fen, t.best_uci),
    }));
    if (!tasks.length) {
      alert("В базе не осталось нерешённых задач — попробуй фильтры по дебютам или паттернам.");
      return;
    }
    state.dailyDeck = tasks;
    state.deck = [...tasks];
    state.deckFilterLabel = null;
    renderDeckPills();
    loadTask(0);
    playSound("success");
  } finally {
    btn.disabled = false;
  }
}

function resetToDailyDeck() {
  state.deck = [...state.dailyDeck];
  state.deckFilterLabel = null;
  renderDeckPills();
  if (state.deck.length > 0) loadTask(0);
}

function updateTrainerMeta(task) {
  const stepInfo = state.trainerMode === "B" ? ` • Ход ${state.stepNum} из ${MIN_USER_MOVES}+` : "";
  const lineStr = state.solvedLine.length ? ` • [${state.solvedLine.join(" ")}]` : "";
  document.getElementById("trainer-meta").textContent =
    `${labelPattern(task.pattern_tag)} • потеря ${task.cp_loss} cp${stepInfo}${lineStr}`;
}

function loadTask(idx) {
  if (!state.deck.length) return;
  clearInterval(state.timerHandle);
  clearTimeout(state.replyTimeout);
  state.busyChecking = false;

  state.taskIdx = (idx + state.deck.length) % state.deck.length;
  const task = state.deck[state.taskIdx];

  state.currentFen = task.fen;
  state.expectedBestUci = task.best_uci;
  state.stepNum = 1;
  state.stepFailedOnce = false;
  state.solvedLine = [];

  const prefix = state.deckFilterLabel ? `[${state.deckFilterLabel}] ` : "";
  const slotTxt = task.slot_index ? ` (слот #${task.slot_index})` : "";
  document.getElementById("trainer-header").textContent =
    `${prefix}Позиция ${state.taskIdx + 1} из ${state.deck.length}${slotTxt}`;

  updateTrainerMeta(task);
  renderSfLines("trainer-sf-lines", [], state.board);

  const sideColor = task.side === "b" ? COLOR.black : COLOR.white;
  state.chess = createChess(task.fen);

  clearOverlays(state.board);
  state.board.setOrientation(sideColor);
  state.board.setPosition(task.fen, true);
  updateTrainerEval(50 + (task.side === "w" ? 18 : -18), "—");

  renderDeckPills();
  state.taskStartMs = performance.now();

  if (state.trainerMode === "A") startModeA(task);
  else startModeB(task);
}

function attachUserBoardInput(task) {
  if (!state.board) return;
  const curTurnColor = state.chess?.turn?.() === "b" ? COLOR.black : (task.side === "b" ? COLOR.black : COLOR.white);
  state.board.disableMoveInput();
  state.board.enableMoveInput((event) => {
    if (state.busyChecking) return false;
    if (event.type === INPUT_EVENT_TYPE.moveInputStarted) {
      if (state.chess) {
        const piece = state.chess.get(event.squareFrom);
        if (!piece || piece.color !== state.chess.turn()) return false;
      }
      return true;
    }
    if (event.type === INPUT_EVENT_TYPE.validateMoveInput) {
      let uci = `${event.squareFrom}${event.squareTo}`;
      if (state.chess) {
        const piece = state.chess.get(event.squareFrom);
        const isPromo = piece && piece.type === "p" && (event.squareTo[1] === "8" || event.squareTo[1] === "1");
        const moveObj = state.chess.move({
          from: event.squareFrom,
          to: event.squareTo,
          promotion: isPromo ? "q" : undefined,
        });
        if (!moveObj) return false;
        if (isPromo) uci += "q";
      }
      handleModeBMove(task, uci);
      return true;
    }
  }, curTurnColor);
}

function startModeB(task) {
  document.getElementById("mode-a-controls").style.display = "none";
  const fb = document.getElementById("trainer-feedback");
  fb.className = "alert-item info";
  fb.textContent = `Ход ${task.side === "w" ? "белых" : "чёрных"}. Найди сильнейшее продолжение (серия от ${MIN_USER_MOVES} ходов).`;

  attachUserBoardInput(task);
  state.timerHandle = setInterval(() => {
    document.getElementById("trainer-timer").textContent = `${((performance.now() - state.taskStartMs) / 1000).toFixed(1)}с`;
  }, 100);
}

async function handleModeBMove(task, userUci) {
  state.busyChecking = true;
  state.board.disableMoveInput();
  state.sessionDirty = true;

  const fb = document.getElementById("trainer-feedback");
  fb.className = "alert-item info";
  fb.textContent = "⏳ Проверка хода (MultiPV=3)...";

  const res = await api().evaluate_trainer_step(
    state.currentFen,
    userUci,
    state.expectedBestUci,
    state.stepNum,
    MIN_USER_MOVES
  );

  updateTrainerEval(res.eval_bar_pct, res.eval_text);

  // Неверный ход: НЕ сбрасываем серию к шагу 1 — оставляем текущую позицию и сразу разрешаем повтор
  if (!res.is_correct) {
    state.chess = createChess(state.currentFen);
    await state.board.setPosition(state.currentFen, false);
    clearOverlays(state.board);
    drawArrow(state.board, userUci, ARROW_TYPE.danger);
    if (res.best_uci) drawArrow(state.board, res.best_uci, ARROW_TYPE.default);

    const bestLabel = res.best_san ? `${res.best_san} (${res.best_uci})` : res.best_uci;
    const pvSuffix = res.pv_line ? ` • Линия: ${res.pv_line}` : "";
    const isRepeat = state.stepNum === 1 && userUci === task.played_uci;
    playSound("error");

    fb.className = isRepeat ? "alert-item danger" : "alert-item warn";
    fb.textContent = isRepeat
      ? `❌ Повтор своей ошибки (${res.user_san || userUci})! Сильнее ${bestLabel}${pvSuffix} — попробуй снова прямо здесь.`
      : `⚠️ На ходе №${state.stepNum} сыграно ${res.user_san || userUci}, сильнее ${bestLabel}${pvSuffix} — можно переиграть ход.`;

    if (!state.stepFailedOnce) {
      state.stepFailedOnce = true;
      const elapsed = Math.round(performance.now() - state.taskStartMs);
      const st = isRepeat ? "repeated_blunder" : "failed";
      task.status = st;
      renderDeckPills();
      await api().save_trainer_result(task.fen, task.best_uci, "B", st, userUci, elapsed);
    }

    state.busyChecking = false;
    attachUserBoardInput(task);
    return;
  }

  // Верный ход
  playSound("move");
  clearOverlays(state.board);
  drawArrow(state.board, userUci, ARROW_TYPE.default);
  state.solvedLine.push(`${state.stepNum}. ${res.user_san || userUci}`);

  if (res.finished || !res.fen_after_opp || !res.opp_uci) {
    clearInterval(state.timerHandle);
    state.busyChecking = false;
    const elapsed = Math.round(performance.now() - state.taskStartMs);

    playSound("success");
    state.board.addMarker(MARKER_TYPE.circle, userUci.slice(2, 4));
    task.status = "solved";
    const dItem = state.dailyDeck.find((d) => d.fen === task.fen);
    if (dItem) dItem.status = "solved";

    updateTrainerMeta(task);
    renderDeckPills();

    fb.className = "alert-item info";
    fb.textContent = `✅ ${res.finish_reason || `Решено за ${state.stepNum} ход(а)!`} (${(elapsed / 1000).toFixed(1)} с) • ${state.solvedLine.join(" ")}`;
    await api().save_trainer_result(task.fen, task.best_uci, "B", "solved", userUci, elapsed);
    return;
  }

  // Ответ соперника
  state.solvedLine.push(`...${res.opp_san || res.opp_uci}`);
  fb.className = "alert-item info";
  fb.textContent = `✅ Точно (${res.user_san || userUci}${res.alt_accepted ? " — равноценный" : ""})! Ответ: ${res.opp_san || res.opp_uci}...`;

  state.replyTimeout = setTimeout(async () => {
    playSound("move");
    state.currentFen = res.fen_after_opp;
    state.expectedBestUci = res.next_best_uci || "";
    state.stepNum += 1;
    state.stepFailedOnce = false;
    state.chess = createChess(state.currentFen);

    clearOverlays(state.board);
    renderSfLines("trainer-sf-lines", [], state.board);
    await state.board.setPosition(state.currentFen, true);
    drawArrow(state.board, res.opp_uci, ARROW_TYPE.danger);
    updateTrainerMeta(task);

    fb.textContent = `Соперник сыграл ${res.opp_san || res.opp_uci}. Найди ход №${state.stepNum}!`;
    state.busyChecking = false;
    attachUserBoardInput(task);
  }, 420);
}

function startModeA(task) {
  state.board.disableMoveInput();
  document.getElementById("mode-a-controls").style.display = "none";
  const fb = document.getElementById("trainer-feedback");
  fb.className = "alert-item warn";
  fb.textContent = "⚡ 3 секунды: найди угрозу / мотив без хода!";

  let left = 3.0;
  document.getElementById("trainer-timer").textContent = "3.0с";
  state.timerHandle = setInterval(() => {
    left = Math.max(0, left - 0.1);
    document.getElementById("trainer-timer").textContent = `${left.toFixed(1)}с`;
    if (left <= 0) {
      clearInterval(state.timerHandle);
      playSound("move");
      drawArrow(state.board, task.best_uci, ARROW_TYPE.default);
      fb.className = "alert-item info";
      fb.textContent = `Ответ: ${task.best_label || task.best_uci} (${labelPattern(task.pattern_tag)}). Оцени себя:`;
      document.getElementById("mode-a-controls").style.display = "flex";
    }
  }, 100);
}

function renderDeckPills() {
  const pillsHtml = state.deck
    .map((t, i) => `<button class="deck-pill ${i === state.taskIdx ? "active" : ""} ${escapeHtml(t.status || "")}" data-idx="${i}">${i + 1}</button>`)
    .join("");
  const resetBtn = state.deckFilterLabel
    ? `<button class="btn" id="btn-reset-deck" style="margin-left:6px;">↩ Колода дня (${state.dailyDeck.length})</button>`
    : "";
  const container = document.getElementById("deck-pills");
  container.innerHTML = pillsHtml + resetBtn;
  const rBtn = document.getElementById("btn-reset-deck");
  if (rBtn) rBtn.onclick = resetToDailyDeck;
}

// --- СПАРРИНГ СО STOCKFISH ---
function ensureSparringBoard() {
  if (!state.spar.board) {
    state.spar.board = createBoardInstance("sparring-board");
  }
}

function formatClock(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const r = s - m * 60;
  return `${String(m).padStart(2, "0")}:${r < 10 ? "0" : ""}${r.toFixed(1)}`;
}

function updateSparClocksUI() {
  const myEl = document.getElementById("spar-clock-me");
  const oppEl = document.getElementById("spar-clock-opp");
  if (!myEl || !oppEl) return;

  let myShow = state.spar.myClock;
  let oppShow = state.spar.oppClock;
  if (state.spar.active && state.spar.chess) {
    const isMyTurn = (state.spar.chess.turn() === "w") === (state.spar.userColor === "white");
    const elapsed = Math.max(0, (performance.now() - state.spar.turnStartMs) / 1000);
    if (isMyTurn) myShow = Math.max(0, myShow - elapsed);
    else oppShow = Math.max(0, oppShow - elapsed);

    myEl.className = `spar-clock mono ${isMyTurn ? "active" : ""} ${myShow < 10 ? "low" : ""}`;
    oppEl.className = `spar-clock mono ${!isMyTurn ? "active" : ""} ${oppShow < 10 ? "low" : ""}`;

    if (isMyTurn && myShow <= 0) {
      concludeSparring("0", "⏱ Флаг");
      return;
    }
  } else {
    myEl.className = "spar-clock mono";
    oppEl.className = "spar-clock mono";
  }
  myEl.textContent = formatClock(myShow);
  oppEl.textContent = formatClock(oppShow);
}

function renderSparMoves() {
  const el = document.getElementById("spar-moves");
  el.innerHTML = state.spar.sanList
    .map((san, idx) => {
      const prefix = idx % 2 === 0 ? `<span class="move-chip-num">${Math.floor(idx / 2) + 1}.</span>` : "";
      return `${prefix}<span class="move-chip">${escapeHtml(san)}</span>`;
    })
    .join("");
  el.scrollTop = el.scrollHeight;
}

async function startSparringGame() {
  ensureSparringBoard();
  clearInterval(state.spar.clockTimer);
  state.spar.gameSeq += 1;
  const seq = state.spar.gameSeq;

  const tc = document.getElementById("spar-tc").value;
  const elo = Number(document.getElementById("spar-elo").value);
  const mode = document.getElementById("spar-mode").value;
  const scenario = document.getElementById("spar-scenario").value;
  const colorPref = document.getElementById("spar-color").value;

  const [baseMinStr, incStr] = tc.split("+");
  const baseSec = Number(baseMinStr) * 60;
  const incSec = Number(incStr || 0);

  const setup = await api().start_sparring(scenario, colorPref);
  if (!setup || !setup.ok || seq !== state.spar.gameSeq) return;

  state.spar.active = true;
  state.spar.thinking = false;
  state.spar.startFen = setup.fen;
  state.spar.userColor = setup.user_color;
  state.spar.timeControl = tc;
  state.spar.incSec = incSec;
  state.spar.elo = elo;
  state.spar.mode = mode;
  state.spar.myClock = baseSec;
  state.spar.oppClock = baseSec;
  state.spar.movesData = [];
  state.spar.sanList = [];
  state.spar.chess = createChess(setup.fen);
  state.spar.turnStartMs = performance.now();

  document.getElementById("sparring-arena").style.display = "block";
  document.getElementById("spar-report").style.display = "none";
  document.getElementById("spar-title").textContent = `⚔️ ${setup.title || "Спарринг"} (${tc})`;
  document.getElementById("spar-opp-label").textContent = `Stockfish ${elo} (${mode === "predator" ? "Хищник" : "Классика"})`;
  document.getElementById("spar-me-label").textContent = `Ayrat_1986 (${setup.user_color === "white" ? "Белые" : "Чёрные"})`;
  document.getElementById("spar-status").className = "alert-item info";
  document.getElementById("spar-status").textContent = "Партия началась!";
  renderSparMoves();

  clearOverlays(state.spar.board);
  state.spar.board.setOrientation(setup.user_color === "black" ? COLOR.black : COLOR.white);
  state.spar.board.setPosition(setup.fen, false);
  updateSparClocksUI();

  state.spar.clockTimer = setInterval(updateSparClocksUI, 100);

  const isMyTurn = (state.spar.chess.turn() === "w") === (setup.user_color === "white");
  if (isMyTurn) attachSparringInput();
  else requestSparringEngineMove(seq);
}

function attachSparringInput() {
  if (!state.spar.board || !state.spar.active) return;
  const col = state.spar.userColor === "black" ? COLOR.black : COLOR.white;
  state.spar.board.disableMoveInput();
  state.spar.board.enableMoveInput((event) => {
    if (!state.spar.active || state.spar.thinking) return false;
    if (event.type === INPUT_EVENT_TYPE.moveInputStarted) {
      const piece = state.spar.chess.get(event.squareFrom);
      const myTurnChar = state.spar.userColor === "white" ? "w" : "b";
      return Boolean(piece && piece.color === myTurnChar && state.spar.chess.turn() === myTurnChar);
    }
    if (event.type === INPUT_EVENT_TYPE.validateMoveInput) {
      const piece = state.spar.chess.get(event.squareFrom);
      const isPromo = piece && piece.type === "p" && (event.squareTo[1] === "8" || event.squareTo[1] === "1");
      const mv = state.spar.chess.move({
        from: event.squareFrom,
        to: event.squareTo,
        promotion: isPromo ? "q" : undefined,
      });
      if (!mv) return false;
      const spent = Math.max(0.05, (performance.now() - state.spar.turnStartMs) / 1000);
      state.spar.myClock = Math.max(0, state.spar.myClock - spent) + state.spar.incSec;
      const uci = `${mv.from}${mv.to}${mv.promotion || ""}`;
      state.spar.movesData.push({ uci, time_spent: Number(spent.toFixed(2)), clock_left: Number(state.spar.myClock.toFixed(2)) });
      state.spar.sanList.push(mv.san);
      playSound(mv.captured ? "capture" : "move");
      clearOverlays(state.spar.board);
      drawArrow(state.spar.board, uci, ARROW_TYPE.default);
      renderSparMoves();
      state.spar.turnStartMs = performance.now();

      if (chessGameOver(state.spar.chess)) {
        const res = chessCheckmate(state.spar.chess) ? "1" : "0.5";
        const rsn = chessCheckmate(state.spar.chess) ? "# Мат" : "½ Ничья";
        concludeSparring(res, rsn);
      } else {
        requestSparringEngineMove(state.spar.gameSeq);
      }
      return true;
    }
  }, col);
}

async function requestSparringEngineMove(seq) {
  state.spar.thinking = true;
  state.spar.board.disableMoveInput();
  const statusEl = document.getElementById("spar-status");
  statusEl.textContent = "⏳ Ход Stockfish...";
  const t0 = performance.now();

  const res = await api().sparring_engine_move(state.spar.chess.fen(), state.spar.elo, state.spar.mode);
  if (!state.spar.active || seq !== state.spar.gameSeq) return;

  const spent = Math.max(0.05, (performance.now() - t0) / 1000);
  state.spar.oppClock = Math.max(0, state.spar.oppClock - spent) + state.spar.incSec;

  if (!res || !res.ok || !res.best_uci) {
    statusEl.className = "alert-item danger";
    statusEl.textContent = `Ошибка движка: ${res?.error || "нет хода"}`;
    state.spar.thinking = false;
    return;
  }

  const uci = res.best_uci;
  const mv = state.spar.chess.move({
    from: uci.slice(0, 2),
    to: uci.slice(2, 4),
    promotion: uci.length > 4 ? uci[4] : undefined,
  });
  if (!mv) {
    state.spar.thinking = false;
    attachSparringInput();
    return;
  }

  state.spar.movesData.push({ uci, time_spent: Number(spent.toFixed(2)), clock_left: Number(state.spar.oppClock.toFixed(2)) });
  state.spar.sanList.push(mv.san);
  playSound(mv.captured ? "capture" : "move");

  clearOverlays(state.spar.board);
  await state.spar.board.setPosition(state.spar.chess.fen(), true);
  drawArrow(state.spar.board, uci, ARROW_TYPE.danger);
  renderSparMoves();

  state.spar.thinking = false;
  state.spar.turnStartMs = performance.now();

  if (chessGameOver(state.spar.chess)) {
    const gRes = chessCheckmate(state.spar.chess) ? "0" : "0.5";
    const gRsn = chessCheckmate(state.spar.chess) ? "# Мат" : "½ Ничья";
    concludeSparring(gRes, gRsn);
  } else {
    statusEl.textContent = `Stockfish сыграл ${mv.san}. Твой ход!`;
    attachSparringInput();
  }
}

async function concludeSparring(result, reason) {
  if (!state.spar.active) return;
  state.spar.active = false;
  state.spar.thinking = false;
  clearInterval(state.spar.clockTimer);
  if (state.spar.board) state.spar.board.disableMoveInput();
  updateSparClocksUI();

  const statusEl = document.getElementById("spar-status");
  statusEl.className = result === "1" ? "alert-item info" : result === "0" ? "alert-item danger" : "alert-item warn";
  statusEl.textContent = `Партия завершена (${result === "1" ? "Победа" : result === "0" ? "Поражение" : "Ничья"} • ${reason}). Расчёт 4 контуров...`;
  playSound(result === "1" ? "success" : "error");

  const rep = await api().finish_sparring(
    state.spar.movesData,
    state.spar.startFen,
    state.spar.userColor,
    state.spar.timeControl,
    state.spar.elo,
    state.spar.mode,
    result,
    reason
  );

  const repBox = document.getElementById("spar-report");
  if (!rep || !rep.ok) {
    repBox.style.display = "block";
    repBox.innerHTML = `<div class="alert-item danger">Ошибка анализа: ${escapeHtml(rep?.error || "неизвестно")}</div>`;
    return;
  }

  statusEl.textContent = `Готово: ${reason} • CombR партии: ${rep.comb_r}`;
  repBox.style.display = "block";
  repBox.innerHTML = `
    <div class="spar-report-card">
      <div style="color:#fff; font-weight:700; font-size:13px;">Послематчевый расчёт 4 контуров (CombR: ${rep.comb_r})</div>
      <div class="spar-report-grid">
        <div class="spar-stat"><span>GameR</span><b>${rep.game_r}</b></div>
        <div class="spar-stat"><span>SpeedR</span><b>${rep.speed_r}</b></div>
        <div class="spar-stat"><span>AggrR</span><b>${rep.aggr_r}</b></div>
        <div class="spar-stat"><span>StateR</span><b>${rep.state_r}</b></div>
        <div class="spar-stat"><span>ACPL (без &lt;10с)</span><b>${rep.acpl}</b></div>
        <div class="spar-stat"><span>Ср. темп</span><b>${rep.avg_time} с</b></div>
        <div class="spar-stat"><span>Индекс Охотника</span><b>${rep.hunter_index}</b></div>
        <div class="spar-stat"><span>ΔGS / ΔAS</span><b>${rep.d_gs} / ${rep.d_as}</b></div>
      </div>
    </div>
  `;
  await refreshSparringHistory();
}

async function refreshSparringHistory() {
  if (!api()?.get_sparring_history) return;
  const rows = await api().get_sparring_history(20);
  const tbody = document.getElementById("spar-history-tbody");
  if (!rows || !rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="kpi-sub">Пока нет сыгранных спаррингов.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const dtStr = new Date(Number(r.played_at) * 1000).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
      const modeShort = r.mode === "predator" ? "Хищник" : "Класс.";
      const cls = r.result === "1" ? "c-green" : r.result === "0" ? "c-red" : "";
      return `<tr>
        <td class="mono">${dtStr}</td>
        <td class="mono">${escapeHtml(r.time_control)}</td>
        <td>${r.stockfish_elo} (${modeShort})</td>
        <td class="num ${cls}">${escapeHtml(r.result)}</td>
        <td class="num"><b>${r.comb_r}</b></td>
        <td class="num mono">${r.acpl} / ${r.avg_time}с</td>
      </tr>`;
    })
    .join("");
}

// --- ОСТАЛЬНЫЕ ВКЛАДКИ ---
function renderCoachBanner() {
  const c = state.globals.coach || {};
  document.getElementById("coach-mantra").textContent = c.mantra || "Держи темп и упрощай при +3.0.";
  document.getElementById("coach-rules").innerHTML = (c.rules || []).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
}

function renderOpeningsTable() {
  const sideFilter = document.getElementById("opening-side-filter").value;
  const rows = (Array.isArray(state.globals.openings) ? state.globals.openings : []).filter(
    (o) => sideFilter === "all" || o.side === sideFilter
  );
  document.getElementById("openings-tbody").innerHTML = rows
    .map((o) => {
      const lineHtml = o.opening_line ? `<div class="kpi-sub mono">${escapeHtml(o.opening_line)}</div>` : "";
      return `<tr class="clickable" data-eco="${escapeHtml(o.eco)}" data-side="${escapeHtml(o.side)}" data-name="${escapeHtml(o.name || "")}" data-line="${escapeHtml(o.opening_line || "")}" data-games="${o.games}" data-score="${o.score_pct}" data-acpl="${o.avg_acpl}">
        <td class="mono">${escapeHtml(o.eco)}</td>
        <td><div>${escapeHtml(o.name || "—")}</div>${lineHtml}</td>
        <td>${o.side === "white" ? "Белые" : o.side === "black" ? "Чёрные" : escapeHtml(o.side)}</td>
        <td class="num">${o.games}</td>
        <td class="num ${o.score_pct < 42 ? "c-red" : o.score_pct >= 58 ? "c-green" : ""}">${o.score_pct}%</td>
        <td class="num">${o.avg_acpl}</td>
      </tr>`;
    })
    .join("");
}

async function openOpeningDrawer(dataset) {
  const { eco, side, name, line, games, score, acpl } = dataset;
  const sideRu = side === "white" ? "Белые" : side === "black" ? "Чёрные" : side;
  openDrawer(`${eco} • ${sideRu}`);

  const body = document.getElementById("drawer-body");
  body.innerHTML = `
    <div style="margin-bottom:4px; color:#fff; font-weight:600;">${escapeHtml(name || eco)}</div>
    ${line ? `<div class="mono kpi-sub" style="margin-bottom:12px;">${escapeHtml(line)}</div>` : ""}
    <div class="grid-3" style="margin-bottom:14px;">
      <div class="kpi-card"><div class="kpi-label">Партий</div><div class="kpi-value" style="font-size:20px;">${games}</div></div>
      <div class="kpi-card"><div class="kpi-label">Очки</div><div class="kpi-value" style="font-size:20px;">${score}%</div></div>
      <div class="kpi-card"><div class="kpi-label">Ср. ACPL</div><div class="kpi-value" style="font-size:20px;">${acpl}</div></div>
    </div>
    <button class="btn btn-primary" id="btn-train-opening" style="width:100%; margin-bottom:16px; padding:10px;">
      🎯 Отработать позиции из ${escapeHtml(eco)} в тренажёре
    </button>
    <div class="kpi-label" style="margin-bottom:8px;">Характерные ошибки в этой линии:</div>
    <div id="drawer-opening-positions">Загрузка позиций из базы...</div>
  `;

  document.getElementById("btn-train-opening").onclick = () => launchFilteredTrainer(eco, side, null, `${eco} (${sideRu})`);

  if (api()?.get_positions_by_filter) {
    const rawList = await api().get_positions_by_filter(eco, side, null, 8, false, false);
    const list = (rawList || []).map((t) => ({
      ...t,
      played_uci: normalizeUciWithChess(t.fen, t.played_uci),
      best_uci: normalizeUciWithChess(t.fen, t.best_uci),
    }));
    const listEl = document.getElementById("drawer-opening-positions");
    if (!list.length) {
      listEl.innerHTML = `<div class="alert-item info">В базе пока нет сохранённых зевков для ${escapeHtml(eco)} (${sideRu}).</div>`;
      return;
    }
    listEl.innerHTML = list
      .map(
        (p, i) => `<div class="alert-item warn" style="margin-bottom:8px; display:flex; justify-content:space-between; align-items:center; gap:8px;">
          <div>
            <div><b>#${i + 1}</b> • ${escapeHtml(labelPattern(p.pattern_tag))} (−${p.cp_loss} cp)</div>
            <div class="mono" style="font-size:12px; opacity:0.85;">Ход ${escapeHtml(p.played_label || p.played_uci)} вместо ${escapeHtml(p.best_label || p.best_uci)}</div>
          </div>
          <button class="btn" data-open-pos="${i}">На доску →</button>
        </div>`
      )
      .join("");
    listEl.querySelectorAll("button[data-open-pos]").forEach((btn) => {
      btn.onclick = () => {
        state.deck = list;
        state.deckFilterLabel = `${eco} (${sideRu})`;
        closeDrawer();
        switchTab("trainer");
        renderDeckPills();
        loadTask(Number(btn.dataset.openPos));
      };
    });
  }
}

function renderMiddlegame(mg) {
  const buckets = mg.buckets || {};
  const phases = mg.phases || {};
  const labels = Object.keys(buckets);
  const times = labels.map((k) => Number(buckets[k].avg_time || 0));
  const blunders = labels.map((k) => Number(buckets[k].blunders || 0));

  const bucketRowsHtml = labels
    .map(
      (k) => `<div style="display:flex; justify-content:space-between; padding:6px 0; border-bottom:1px solid var(--border); font-size:13px;">
        <span>Ходы <b>${escapeHtml(k)}</b>${k === "16-20" ? " (Час X)" : ""}</span>
        <span class="mono"><span class="c-amber">${(buckets[k].avg_time || 0).toFixed(2)} с</span> • <span class="c-red">${buckets[k].blunders || 0} зевков</span></span>
      </div>`
    )
    .join("");

  document.getElementById("mg-summary").innerHTML = `
    <div class="grid-2">
      <div class="kpi-card"><div class="kpi-label">Медиана 1-го зевка</div><div class="kpi-value">${mg.first_blunder_median_move || "—"} ход</div></div>
      <div class="kpi-card"><div class="kpi-label">Слив перевеса +3.0</div><div class="kpi-value c-amber">${mg.sliv_plus3_pct ?? 0}%</div></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label" style="margin-bottom:6px;">Темп по фазам партии (с/ход)</div>
      <div class="mono" style="font-size:13px; color:#fff;">
        Дебют: <b>${phases.opening ?? "—"}</b> • Миттельшпиль: <b>${phases.middlegame ?? "—"}</b> • Эндшпиль: <b>${phases.endgame ?? "—"}</b>
      </div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label" style="margin-bottom:6px;">Среднее время и зевки по стадиям (11–30)</div>
      ${bucketRowsHtml || "<div class='kpi-sub'>Нет данных по времени ходов.</div>"}
    </div>
  `;

  if (!window.Chart) return;
  if (state.charts.mg) {
    state.charts.mg.data.labels = labels;
    state.charts.mg.data.datasets[0].data = times;
    state.charts.mg.data.datasets[1].data = blunders;
    state.charts.mg.update();
    return;
  }
  state.charts.mg = new Chart(document.getElementById("chart-middlegame"), {
    type: "bar",
    data: {
      labels,
      datasets: [
        { label: "Ср. время (с)", data: times, backgroundColor: "#e69f00", yAxisID: "y1" },
        { label: "Зевки", data: blunders, backgroundColor: "#cc3333", yAxisID: "y" },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        x: { ticks: { color: "#8b8987" }, grid: { color: "#2b2926" } },
        y: { type: "linear", position: "left", title: { display: true, text: "Зевки", color: "#cc3333" }, ticks: { color: "#8b8987" }, grid: { color: "#2b2926" } },
        y1: { type: "linear", position: "right", suggestedMax: 6, title: { display: true, text: "Ср. время (с)", color: "#e69f00" }, ticks: { color: "#e69f00" }, grid: { drawOnChartArea: false } },
      },
    },
  });
}

function renderPsychology(psych) {
  const patterns = psych.patterns || {};
  const rawKeys = Object.keys(patterns);
  const ruLabels = rawKeys.map((k) => labelPattern(k));
  const counts = Object.values(patterns);
  const total = counts.reduce((acc, v) => acc + Number(v || 0), 0);

  const patternItemsHtml = rawKeys
    .map((key) => {
      const cnt = Number(patterns[key] || 0);
      const pct = total > 0 ? Math.round((100 * cnt) / total) : 0;
      const titleRu = labelPattern(key);
      return `<div style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:8px 10px; background:var(--bg); border:1px solid var(--border); border-radius:6px;">
        <div>
          <div style="color:#fff; font-weight:500;">${escapeHtml(titleRu)}</div>
          <div class="kpi-sub">${cnt} ошибок (${pct}%)</div>
        </div>
        <button class="btn btn-primary" data-train-pattern="${escapeHtml(key)}" data-pattern-title="${escapeHtml(titleRu)}">🎯 Тренировать</button>
      </div>`;
    })
    .join("");

  const box = document.getElementById("psych-summary");
  box.innerHTML = `
    <div class="grid-2">
      <div class="kpi-card"><div class="kpi-label">Первый зевок (медиана)</div><div class="kpi-value">${psych.first_blunder_move || "—"} ход</div></div>
      <div class="kpi-card"><div class="kpi-label">Каскад ошибок (≤5 ходов)</div><div class="kpi-value c-red">${psych.cascade_pct ?? 0}%</div></div>
    </div>
    <div style="display:flex; flex-direction:column; gap:8px;">
      ${patternItemsHtml || "<div class='kpi-sub'>В выбранном периоде ошибок по паттернам не зафиксировано.</div>"}
    </div>
  `;
  box.querySelectorAll("button[data-train-pattern]").forEach((btn) => {
    btn.onclick = () => launchFilteredTrainer(null, null, btn.dataset.trainPattern, btn.dataset.patternTitle);
  });

  if (!window.Chart) return;
  if (state.charts.patterns) {
    state.charts.patterns.data.labels = ruLabels;
    state.charts.patterns.data.datasets[0].data = counts;
    state.charts.patterns.update();
    return;
  }
  state.charts.patterns = new Chart(document.getElementById("chart-patterns"), {
    type: "doughnut",
    data: {
      labels: ruLabels,
      datasets: [{ data: counts, backgroundColor: ["#cc3333", "#e69f00", "#26c2a3", "#629924", "#8b8987", "#9b59b6"] }],
    },
    options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { labels: { color: "#bababa" } } } },
  });
}

function renderTime(t, nGames, mg) {
  const buckets = mg?.buckets || {};
  const stageCards = Object.keys(buckets)
    .map(
      (k) => `<div class="kpi-card">
        <div class="kpi-label">Ходы ${escapeHtml(k)}</div>
        <div class="kpi-value c-amber">${(buckets[k].avg_time || 0).toFixed(2)} с</div>
        <div class="kpi-sub">Зевков: ${buckets[k].blunders || 0}</div>
      </div>`
    )
    .join("");

  document.getElementById("time-summary").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Просрочки времени</div>
      <div class="kpi-value c-red">${t.timeout_pct ?? 0}%</div>
      <div class="kpi-sub">${t.timeout_count ?? 0} из ${nGames} • на +3.0: ${t.timeout_plus3_count ?? 0}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Среднее время на ход</div>
      <div class="kpi-value c-cyan">${t.avg_move_time ?? "—"} с</div>
      <div class="kpi-sub">По партиям без лагов</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Лаг-партии</div>
      <div class="kpi-value c-amber">${t.lag_pct ?? 0}%</div>
      <div class="kpi-sub">${t.lag_games ?? 0} парт. • ср. лаг ${t.avg_lag_sec ?? 0} с (пик ${t.max_freeze_sec ?? 0} с)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Влияние лага на результат</div>
      <div class="kpi-value" style="font-size:18px;">${t.win_no_lag_pct ?? 0}% vs ${t.win_lag_pct ?? 0}%</div>
      <div class="kpi-sub">Очки без лага vs с лагом</div>
    </div>
    ${stageCards}
  `;
}

function renderRatingBuckets() {
  const buckets = state.globals.opponents?.rating_buckets || [];
  const tbody = document.getElementById("opp-buckets-tbody");
  if (!tbody) return;
  if (!buckets.length) {
    tbody.innerHTML = `<tr><td colspan="3" class="kpi-sub">Нет данных.</td></tr>`;
    return;
  }
  tbody.innerHTML = buckets
    .map(
      (b) => `<tr>
        <td class="mono">${escapeHtml(b.bucket)}</td>
        <td class="num">${b.games}</td>
        <td class="num ${b.win_pct < 40 ? "c-red" : b.win_pct >= 55 ? "c-green" : ""}">${b.win_pct}%</td>
      </tr>`
    )
    .join("");
}

function renderOpponentsTable(oppData, winKey) {
  const list = oppData.items || [];
  const winTitle = WIN_LABELS[winKey] || winKey;
  const titleEl = document.getElementById("opponents-title");
  if (titleEl) {
    titleEl.textContent = `Неудобные соперники (${winTitle}, ≤ ${oppData.max_pct}%, N ≥ ${oppData.min_games})`;
  }
  const tbody = document.getElementById("opponents-tbody");
  if (!list.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="kpi-sub">За период «${winTitle}» неудобных соперников не найдено.</td></tr>`;
    return;
  }
  tbody.innerHTML = list
    .map(
      (o) => `<tr class="clickable" data-opp="${escapeHtml(o.opponent)}">
        <td><b>${escapeHtml(o.opponent)}</b> <span class="kpi-sub">(${o.wins}W/${o.draws}D/${o.losses}L)</span></td>
        <td class="num">${o.games}</td>
        <td class="num c-red">${o.score_pct}%</td>
        <td class="num">${o.avg_acpl}</td>
      </tr>`
    )
    .join("");
}

async function openOpponentDrawer(oppName) {
  const winTitle = WIN_LABELS[state.activeWindow] || state.activeWindow;
  openDrawer(`Соперник: ${oppName} (${winTitle})`);
  const body = document.getElementById("drawer-body");
  body.innerHTML = `<div class="kpi-sub">Загрузка партий...</div>`;

  const data = await api().get_opponent_games(oppName, state.activeWindow);
  const games = data.games || [];

  body.innerHTML = `
    <div class="grid-3" style="margin-bottom:14px;">
      <div class="kpi-card"><div class="kpi-label">Партий</div><div class="kpi-value" style="font-size:20px;">${data.total}</div></div>
      <div class="kpi-card"><div class="kpi-label">Счёт</div><div class="kpi-value" style="font-size:18px;">+${data.wins} =${data.draws} −${data.losses}</div></div>
      <div class="kpi-card"><div class="kpi-label">Очки %</div><div class="kpi-value c-red" style="font-size:20px;">${data.score_pct}%</div></div>
    </div>
    <div id="opp-games-list">
      ${games
        .map(
          (g) => `<div class="alert-item ${g.score_num === 0 ? "danger" : g.score_num === 1 ? "info" : "warn"}" style="margin-bottom:8px; display:flex; justify-content:space-between; align-items:center; gap:8px;">
            <div>
              <div><b>${escapeHtml(g.date_str)}</b> • ${g.my_color === "white" ? "Белые" : "Чёрные"} • <b>${escapeHtml(g.my_score)}</b> ${escapeHtml(g.reason_label || "")}</div>
              <div class="mono" style="font-size:12px; opacity:0.85;">Рейт.: ${g.opp_rating} • ACPL: ${g.acpl} • Зевков: ${g.blunders_count ?? 0}</div>
            </div>
            ${g.url ? `<button class="btn" data-inspect-game="${escapeHtml(g.url)}">Разбор →</button>` : ""}
          </div>`
        )
        .join("")}
    </div>
  `;

  body.querySelectorAll("button[data-inspect-game]").forEach((btn) => {
    btn.onclick = async () => {
      closeDrawer();
      switchTab("review");
      await loadGameReviewDetails(btn.dataset.inspectGame);
    };
  });
}

// --- ИНТЕРАКТИВНЫЙ РАЗБОР ПАРТИЙ ---
function ensureReviewBoard() {
  if (!state.rev.board) {
    state.rev.board = createBoardInstance("review-board");
  }
}

function renderRecentGames(games, winKey) {
  const winTitle = WIN_LABELS[winKey] || winKey;
  const titleEl = document.getElementById("review-list-title");
  if (titleEl) titleEl.textContent = `Партии за ${winTitle} (${games.length})`;
  const tbody = document.getElementById("recent-games-tbody");
  if (!games.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="kpi-sub">За период «${winTitle}» партий нет.</td></tr>`;
    return;
  }
  tbody.innerHTML = games
    .map(
      (g) => `<tr class="clickable" data-url="${escapeHtml(g.url || "")}">
        <td><div>${escapeHtml(g.opponent || "Соперник")}</div><div class="kpi-sub">${escapeHtml(g.date_str || "")}</div></td>
        <td class="num">${g.opp_rating || "—"}</td>
        <td class="num ${g.my_score === "1" ? "c-green" : g.my_score === "0" ? "c-red" : ""}"><b>${escapeHtml(g.my_score)}</b><div class="kpi-sub">${escapeHtml(g.reason_label || "")}</div></td>
        <td class="num">${g.acpl ?? "—"}</td>
      </tr>`
    )
    .join("");
}

function renderReviewEvalChart(evals) {
  if (!window.Chart) return;
  const ctx = document.getElementById("chart-review-eval");
  if (!ctx) return;
  const capped = (evals || []).map((v) => Math.max(-8, Math.min(8, Number(v) / 100)));
  const labels = capped.map((_, i) => i + 1);
  if (state.charts.revEval) {
    state.charts.revEval.data.labels = labels;
    state.charts.revEval.data.datasets[0].data = capped;
    state.charts.revEval.update();
    return;
  }
  state.charts.revEval = new Chart(ctx, {
    type: "line",
    data: {
      labels,
      datasets: [{
        label: "Оценка",
        data: capped,
        borderColor: "#26c2a3",
        backgroundColor: "rgba(38, 194, 163, 0.14)",
        fill: true,
        pointRadius: 0,
        tension: 0.2,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
      scales: {
        x: { display: false },
        y: { min: -8, max: 8, ticks: { color: "#8b8987" }, grid: { color: "#2b2926" } },
      },
    },
  });
}

function renderReviewPly(idx) {
  ensureReviewBoard();
  const plies = state.rev.plies;
  if (!plies.length) return;
  state.rev.plyIdx = Math.max(0, Math.min(idx, plies.length - 1));
  const cur = plies[state.rev.plyIdx];

  clearOverlays(state.rev.board);
  state.rev.board.setPosition(cur.fen, true);
  if (cur.uci) {
    const isBlunder = state.rev.blunders.some((b) => b.fen === cur.prevFen && b.played_uci === cur.uci);
    drawArrow(state.rev.board, cur.uci, isBlunder ? ARROW_TYPE.danger : ARROW_TYPE.default);
  }

  // Eval Bar по evalHistory если есть
  const evCp = cur.evalCp;
  if (evCp !== null && evCp !== undefined && !Number.isNaN(Number(evCp))) {
    const clamped = Math.max(-2500, Math.min(2500, Number(evCp)));
    const pct = 50 + 50 * (2 / (1 + Math.exp(-0.004 * clamped)) - 1);
    document.getElementById("review-eval-fill").style.height = `${pct.toFixed(1)}%`;
    document.getElementById("review-eval-badge").textContent = `${(Number(evCp) / 100 >= 0 ? "+" : "")}${(Number(evCp) / 100).toFixed(1)}`;
  } else {
    document.getElementById("review-eval-fill").style.height = "50%";
    document.getElementById("review-eval-badge").textContent = "—";
  }

  document.querySelectorAll("#review-moves .move-chip").forEach((ch) => {
    ch.classList.toggle("active", Number(ch.dataset.ply) === state.rev.plyIdx);
  });
  renderSfLines("review-sf-lines", [], state.rev.board);
}

async function loadGameReviewDetails(gameUrl) {
  ensureReviewBoard();
  const rev = await api().get_game_review(gameUrl);
  const gInfo = rev.game || {};
  state.rev.game = gInfo;
  state.rev.blunders = (rev.blunders || []).map((b) => ({
    ...b,
    played_uci: normalizeUciWithChess(b.fen, b.played_uci),
    best_uci: normalizeUciWithChess(b.fen, b.best_uci),
  }));

  document.getElementById("review-title").textContent = `${gInfo.opponent || "Партия"} (${gInfo.my_score || "—"})`;
  document.getElementById("review-meta").textContent = `${gInfo.reason_label || ""} • ${gInfo.date_str || ""} • ACPL: ${gInfo.acpl ?? "—"}`;

  const evalArr = safeJsonParse(gInfo.eval_history, []);
  state.rev.evalHistory = Array.isArray(evalArr) ? evalArr : [];
  renderReviewEvalChart(state.rev.evalHistory);

  // Собираем ходы из PGN
  const plies = [{ fen: START_FEN, prevFen: null, san: "Старт", uci: null, evalCp: 0 }];
  const c = createChess();
  if (c && gInfo.pgn && loadPgnSafe(c, gInfo.pgn)) {
    const hist = c.history({ verbose: true });
    const replay = createChess();
    hist.forEach((mv, i) => {
      const prevFen = replay.fen();
      replay.move(mv);
      plies.push({
        fen: replay.fen(),
        prevFen,
        san: mv.san,
        uci: `${mv.from}${mv.to}${mv.promotion || ""}`,
        evalCp: state.rev.evalHistory[i] !== undefined ? state.rev.evalHistory[i] : null,
      });
    });
  }
  state.rev.plies = plies;
  state.rev.board.setOrientation(gInfo.my_color === "black" ? COLOR.black : COLOR.white);

  const movesEl = document.getElementById("review-moves");
  movesEl.innerHTML = plies
    .map((p, i) => {
      if (i === 0) return `<span class="move-chip" data-ply="0">Старт</span>`;
      const num = i % 2 === 1 ? `<span class="move-chip-num">${Math.ceil(i / 2)}.</span>` : "";
      const isB = state.rev.blunders.some((b) => b.fen === p.prevFen && b.played_uci === p.uci);
      return `${num}<span class="move-chip ${isB ? "blunder" : ""}" data-ply="${i}">${escapeHtml(p.san)}</span>`;
    })
    .join("");
  movesEl.querySelectorAll(".move-chip").forEach((ch) => {
    ch.onclick = () => renderReviewPly(Number(ch.dataset.ply));
  });

  renderReviewPly(0);

  const container = document.getElementById("review-blunders");
  container.innerHTML =
    state.rev.blunders
      .map(
        (b, idx) => `<div class="alert-item danger" style="margin-bottom:8px; display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
          <div>Ход ${escapeHtml(b.ply || "?")}: <b>${escapeHtml(b.played_label || b.played_uci || "?")}</b> вместо <b>${escapeHtml(b.best_label || b.best_uci || "?")}</b> (${escapeHtml(labelPattern(b.pattern_tag))})</div>
          <div style="display:flex; gap:6px;">
            ${b.fen ? `<button class="btn" data-rev-jump="${idx}">На доску</button>` : ""}
            ${b.fen ? `<button class="btn btn-primary" data-rev-train="${idx}">В тренажёр →</button>` : ""}
          </div>
        </div>`
      )
      .join("") || "<div class='alert-item info'>Крупных зевков в базе по этой партии не зафиксировано.</div>";

  container.querySelectorAll("button[data-rev-jump]").forEach((btn) => {
    btn.onclick = () => {
      const b = state.rev.blunders[Number(btn.dataset.revJump)];
      if (!b || !b.fen) return;
      const plyIdx = state.rev.plies.findIndex((p) => p.prevFen === b.fen);
      if (plyIdx > 0) state.rev.plyIdx = plyIdx - 1;
      clearOverlays(state.rev.board);
      state.rev.board.setPosition(b.fen, true);
      if (b.played_uci) drawArrow(state.rev.board, b.played_uci, ARROW_TYPE.danger);
      if (b.best_uci) drawArrow(state.rev.board, b.best_uci, ARROW_TYPE.default);
    };
  });

  container.querySelectorAll("button[data-rev-train]").forEach((btn) => {
    btn.onclick = () => {
      const validList = state.rev.blunders.filter((x) => x.fen && x.best_uci);
      if (!validList.length) return;
      state.deck = validList;
      state.deckFilterLabel = "Разбор партии";
      switchTab("trainer");
      renderDeckPills();
      loadTask(Math.min(Number(btn.dataset.revTrain), validList.length - 1));
    };
  });
}

// --- СОБЫТИЯ ---
function bindEvents() {
  document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => selectWindow(btn.dataset.win));
  });

  document.getElementById("btn-compact").addEventListener("click", async () => {
    state.compactMode = !state.compactMode;
    document.body.classList.toggle("compact-mode", state.compactMode);
    await api().set_compact_mode(state.compactMode);
  });

  document.getElementById("btn-sound").addEventListener("click", () => {
    state.soundEnabled = !state.soundEnabled;
    document.getElementById("sound-label").textContent = state.soundEnabled ? "Звук: ВКЛ" : "Звук: ВЫКЛ";
  });

  const expBtn = document.getElementById("btn-export-db");
  if (expBtn) expBtn.addEventListener("click", () => window.AndroidBridge?.exportDatabase());
  const impBtn = document.getElementById("btn-import-db");
  if (impBtn) impBtn.addEventListener("click", () => window.AndroidBridge?.importDatabase());

  document.getElementById("btn-refresh").addEventListener("click", async (e) => {
    e.target.disabled = true;
    e.target.textContent = "⏳ Расчёт...";
    const res = await api().run_pipeline_async();
    if (!res.started) {
      e.target.disabled = false;
      e.target.textContent = "↻ Обновить";
      alert(res.error || "Не удалось запустить пайплайн");
    }
  });

  window.onPipelineFinished = async (res) => {
    const btn = document.getElementById("btn-refresh");
    btn.disabled = false;
    btn.textContent = "↻ Обновить";
    if (res.ok) await window.__reloadAllData();
    else alert("Ошибка пайплайна:\n" + (res.log || ""));
  };

  // Тренажёр
  document.getElementById("btn-mode-a").addEventListener("click", () => { state.trainerMode = "A"; loadTask(state.taskIdx); });
  document.getElementById("btn-mode-b").addEventListener("click", () => { state.trainerMode = "B"; loadTask(state.taskIdx); });
  document.getElementById("btn-fresh-deck").addEventListener("click", loadFreshDeck);
  document.getElementById("btn-flip").addEventListener("click", () => {
    if (state.board) state.board.setOrientation(state.board.getOrientation() === COLOR.white ? COLOR.black : COLOR.white);
  });
  document.getElementById("btn-hint").addEventListener("click", () => {
    const hintMove = state.expectedBestUci || state.deck[state.taskIdx]?.best_uci;
    if (hintMove && state.board) state.board.addMarker(MARKER_TYPE.frame, hintMove.slice(0, 2));
  });
  document.getElementById("btn-retry-task").addEventListener("click", () => {
    const task = state.deck[state.taskIdx];
    if (!task) return;
    state.chess = createChess(state.currentFen);
    clearOverlays(state.board);
    state.board.setPosition(state.currentFen, false);
    state.busyChecking = false;
    attachUserBoardInput(task);
    document.getElementById("trainer-feedback").className = "alert-item info";
    document.getElementById("trainer-feedback").textContent = `Позиция на ходе №${state.stepNum} готова к повторному ходу.`;
  });
  document.getElementById("btn-sf").addEventListener("click", async () => {
    const fen = state.currentFen || state.deck[state.taskIdx]?.fen || START_FEN;
    const fb = document.getElementById("trainer-feedback");
    fb.className = "alert-item info";
    fb.textContent = "⚙️ Stockfish считает 3 линии (глубина 16)...";
    const res = await api().analyze_position(fen, 16);
    if (res.ok) {
      updateTrainerEval(res.eval_bar_pct, res.eval_text);
      fb.textContent = `Stockfish: ${res.best_san || res.best_uci} • Оценка: ${res.eval_text}`;
      clearOverlays(state.board);
      drawArrow(state.board, res.best_uci, ARROW_TYPE.default);
      renderSfLines("trainer-sf-lines", res.lines || [], state.board);
    } else {
      fb.className = "alert-item danger";
      fb.textContent = `Ошибка Stockfish: ${res.error}`;
    }
  });
  document.getElementById("btn-prev-task").addEventListener("click", () => loadTask(state.taskIdx - 1));
  document.getElementById("btn-next-task").addEventListener("click", () => loadTask(state.taskIdx + 1));
  document.getElementById("deck-pills").addEventListener("click", (e) => {
    if (e.target.dataset.idx !== undefined) loadTask(Number(e.target.dataset.idx));
  });
  document.querySelectorAll("#mode-a-controls button").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const t = state.deck[state.taskIdx];
      const status = btn.dataset.rate;
      const elapsed = Math.round(performance.now() - state.taskStartMs);
      t.status = status;
      const dItem = state.dailyDeck.find((d) => d.fen === t.fen);
      if (dItem) dItem.status = status;
      state.sessionDirty = true;
      await api().save_trainer_result(t.fen, t.best_uci, "A", status, null, elapsed);
      loadTask(state.taskIdx + 1);
    });
  });

  // Спарринг
  document.getElementById("btn-spar-start").addEventListener("click", startSparringGame);
  document.getElementById("btn-spar-new").addEventListener("click", startSparringGame);
  document.getElementById("btn-spar-flip").addEventListener("click", () => {
    if (state.spar.board) state.spar.board.setOrientation(state.spar.board.getOrientation() === COLOR.white ? COLOR.black : COLOR.white);
  });
  document.getElementById("btn-spar-resign").addEventListener("click", () => concludeSparring("0", "🏳 Сдача"));
  document.getElementById("btn-spar-draw").addEventListener("click", () => concludeSparring("0.5", "½ Ничья"));

  // Дебюты / Соперники / Разбор
  document.getElementById("opening-side-filter").addEventListener("change", renderOpeningsTable);
  document.getElementById("openings-tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr");
    if (tr?.dataset.eco) openOpeningDrawer(tr.dataset);
  });
  document.getElementById("opponents-tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr");
    if (tr?.dataset.opp) openOpponentDrawer(tr.dataset.opp);
  });
  document.getElementById("recent-games-tbody").addEventListener("click", async (e) => {
    const tr = e.target.closest("tr");
    if (tr?.dataset.url) await loadGameReviewDetails(tr.dataset.url);
  });

  document.getElementById("btn-rev-start").addEventListener("click", () => renderReviewPly(0));
  document.getElementById("btn-rev-prev").addEventListener("click", () => renderReviewPly(state.rev.plyIdx - 1));
  document.getElementById("btn-rev-next").addEventListener("click", () => renderReviewPly(state.rev.plyIdx + 1));
  document.getElementById("btn-rev-end").addEventListener("click", () => renderReviewPly(state.rev.plies.length - 1));
  document.getElementById("btn-rev-flip").addEventListener("click", () => {
    if (state.rev.board) state.rev.board.setOrientation(state.rev.board.getOrientation() === COLOR.white ? COLOR.black : COLOR.white);
  });
  document.getElementById("btn-rev-sf").addEventListener("click", async () => {
    const cur = state.rev.plies[state.rev.plyIdx];
    if (!cur?.fen) return;
    const res = await api().analyze_position(cur.fen, 16);
    if (res.ok) {
      document.getElementById("review-eval-fill").style.height = `${res.eval_bar_pct}%`;
      document.getElementById("review-eval-badge").textContent = res.eval_text;
      clearOverlays(state.rev.board);
      drawArrow(state.rev.board, res.best_uci, ARROW_TYPE.default);
      renderSfLines("review-sf-lines", res.lines || [], state.rev.board);
    }
  });

  document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("drawer-backdrop").addEventListener("click", closeDrawer);

  document.addEventListener("keydown", (e) => {
    if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
    if (e.code === "Space" && state.activeTab === "trainer") {
      e.preventDefault();
      loadTask(state.taskIdx + 1);
    } else if (["Digit1", "Digit2", "Digit3", "Digit4", "Digit5", "Digit6"].includes(e.code)) {
      selectWindow(["1d", "2d", "7d", "30d", "90d", "365d"][Number(e.code.replace("Digit", "")) - 1]);
    } else if (e.code === "KeyF" && state.activeTab === "trainer") {
      document.getElementById("btn-flip").click();
    } else if (e.code === "KeyH" && state.activeTab === "trainer") {
      document.getElementById("btn-hint").click();
    } else if (e.code === "ArrowLeft" && state.activeTab === "review") {
      renderReviewPly(state.rev.plyIdx - 1);
    } else if (e.code === "ArrowRight" && state.activeTab === "review") {
      renderReviewPly(state.rev.plyIdx + 1);
    }
  });
}

function openDrawer(title) {
  document.getElementById("drawer-title").textContent = title || "Детали";
  document.getElementById("detail-drawer").classList.add("open");
  document.getElementById("drawer-backdrop").classList.add("open");
}

function closeDrawer() {
  document.getElementById("detail-drawer").classList.remove("open");
  document.getElementById("drawer-backdrop").classList.remove("open");
}

window.addEventListener("DOMContentLoaded", bootstrap);