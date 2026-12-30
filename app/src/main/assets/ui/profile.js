// File: app/src/main/assets/ui/profile.js
// Repo: Ayrat1986/Analyze_Android
// Version: v1.0
// Date: 2026-12-30
// Назначение: автономная панель «Профиль» (мультиюзер-вход).
// Не требует правок app.js/index.html кроме одной строки подключения.
// Работает через window.pywebview.api (прокси над AndroidBridge.callPython).

(function () {
  "use strict";

  const STATE = {
    ready: false,
    open: false,
    profile: { username: "", provider: "chesscom", time_class: "bullet" },
    status: "",
    busy: false,
  };

  const PROVIDERS = [
    { value: "chesscom", label: "Chess.com" },
    { value: "lichess", label: "Lichess" },
  ];

  const TIME_CLASSES = [
    { value: "bullet", label: "Bullet (1+0)" },
    { value: "blitz", label: "Blitz (3+2)" },
    { value: "rapid", label: "Rapid" },
  ];

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function esc(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setStatus(text) {
    STATE.status = text || "";
    const el = document.getElementById("profile-status-text");
    if (el) el.textContent = STATE.status;
  }

  function injectStyles() {
    if (document.getElementById("profile-styles")) return;
    const css = `
      #profile-fab {
        position: fixed; right: 14px; bottom: 14px; z-index: 9000;
        padding: 10px 14px; border-radius: 999px; border: 1px solid #3a3835;
        background: #262522; color: #e8e6e3; font-size: 13px; cursor: pointer;
        box-shadow: 0 4px 14px rgba(0,0,0,.45);
      }
      #profile-modal-backdrop {
        position: fixed; inset: 0; z-index: 9001; background: rgba(0,0,0,.55);
        display: none; align-items: center; justify-content: center; padding: 16px;
      }
      #profile-modal-backdrop.open { display: flex; }
      #profile-modal {
        width: 100%; max-width: 420px; background: #1e1c19; color: #e8e6e3;
        border: 1px solid #3a3835; border-radius: 12px; padding: 16px;
      }
      #profile-modal h3 { margin: 0 0 12px 0; font-size: 16px; }
      #profile-modal label { display: block; font-size: 12px; color: #9b9896; margin: 10px 0 4px; }
      #profile-modal input, #profile-modal select {
        width: 100%; padding: 9px; background: #262522; color: #e8e6e3;
        border: 1px solid #3a3835; border-radius: 8px; font-size: 14px;
      }
      #profile-modal .row { display: flex; gap: 8px; margin-top: 14px; }
      #profile-modal button {
        flex: 1; padding: 10px; border-radius: 8px; border: 1px solid #3a3835;
        background: #2e2c29; color: #e8e6e3; font-size: 13px; cursor: pointer;
      }
      #profile-modal button.primary { background: #4a6b3f; border-color: #4a6b3f; }
      #profile-modal button:disabled { opacity: .55; cursor: default; }
      #profile-status-text { margin-top: 10px; font-size: 12px; color: #9b9896; min-height: 16px; }
    `;
    const style = document.createElement("style");
    style.id = "profile-styles";
    style.textContent = css;
    document.head.appendChild(style);
  }

  function buildDom() {
    if (document.getElementById("profile-fab")) return;

    const fab = document.createElement("button");
    fab.id = "profile-fab";
    fab.textContent = "👤 Профиль";
    fab.addEventListener("click", () => toggleModal(true));
    document.body.appendChild(fab);

    const backdrop = document.createElement("div");
    backdrop.id = "profile-modal-backdrop";
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) toggleModal(false);
    });

    const providerOptions = PROVIDERS.map(
      (p) => `<option value="${p.value}">${esc(p.label)}</option>`
    ).join("");
    const tcOptions = TIME_CLASSES.map(
      (t) => `<option value="${t.value}">${esc(t.label)}</option>`
    ).join("");

    backdrop.innerHTML = `
      <div id="profile-modal">
        <h3>Профиль игрока</h3>
        <label for="profile-username">Ник на платформе</label>
        <input id="profile-username" type="text" placeholder="например: Ayrat_1986" autocomplete="off">
        <label for="profile-provider">Платформа</label>
        <select id="profile-provider">${providerOptions}</select>
        <label for="profile-time-class">Контроль времени</label>
        <select id="profile-time-class">${tcOptions}</select>
        <div class="row">
          <button id="profile-btn-save">Сохранить</button>
          <button id="profile-btn-run" class="primary">Пересчитать</button>
        </div>
        <div class="row">
          <button id="profile-btn-load">Загрузить снапшот</button>
          <button id="profile-btn-close">Закрыть</button>
        </div>
        <div id="profile-status-text"></div>
      </div>
    `;
    document.body.appendChild(backdrop);

    document.getElementById("profile-btn-close").addEventListener("click", () => toggleModal(false));
    document.getElementById("profile-btn-save").addEventListener("click", onSave);
    document.getElementById("profile-btn-run").addEventListener("click", onRun);
    document.getElementById("profile-btn-load").addEventListener("click", onLoadSnapshot);
  }

  function toggleModal(open) {
    STATE.open = !!open;
    const backdrop = document.getElementById("profile-modal-backdrop");
    if (backdrop) backdrop.classList.toggle("open", STATE.open);
    if (STATE.open) refreshFieldsFromState();
  }

  function refreshFieldsFromState() {
    const u = document.getElementById("profile-username");
    const p = document.getElementById("profile-provider");
    const t = document.getElementById("profile-time-class");
    if (u) u.value = STATE.profile.username || "";
    if (p) p.value = STATE.profile.provider || "chesscom";
    if (t) t.value = STATE.profile.time_class || "bullet";
  }

  function readFields() {
    const username = (document.getElementById("profile-username")?.value || "").trim();
    const provider = document.getElementById("profile-provider")?.value || "chesscom";
    const time_class = document.getElementById("profile-time-class")?.value || "bullet";
    return { username, provider, time_class };
  }

  function setBusy(busy) {
    STATE.busy = !!busy;
    ["profile-btn-save", "profile-btn-run", "profile-btn-load"].forEach((id) => {
      const b = document.getElementById(id);
      if (b) b.disabled = STATE.busy;
    });
  }

  async function onSave() {
    const a = api();
    if (!a) return;
    const { username, provider, time_class } = readFields();
    if (!username) {
      setStatus("Укажите ник.");
      return;
    }
    setBusy(true);
    setStatus("Сохранение профиля...");
    try {
      await a.set_user_profile(username, provider, time_class);
      STATE.profile = { username, provider, time_class };
      setStatus("Профиль сохранён.");
    } catch (e) {
      setStatus("Ошибка сохранения: " + (e?.message || e));
    } finally {
      setBusy(false);
    }
  }

  async function onRun() {
    const a = api();
    if (!a) return;
    const { username, provider, time_class } = readFields();
    if (!username) {
      setStatus("Укажите ник перед запуском.");
      return;
    }
    setBusy(true);
    setStatus("Запуск пересчёта...");
    try {
      const res = await a.trigger_user_pipeline(username, provider, time_class);
      const parsed = typeof res === "string" ? JSON.parse(res) : res;
      if (parsed && parsed.ok) {
        setStatus("Пересчёт запущен. Через 1–3 мин нажмите «Загрузить снапшот».");
      } else {
        setStatus("Ошибка запуска: " + (parsed?.error || "неизвестно"));
      }
    } catch (e) {
      setStatus("Ошибка запуска: " + (e?.message || e));
    } finally {
      setBusy(false);
    }
  }

  async function onLoadSnapshot() {
    const a = api();
    if (!a) return;
    const { username, provider, time_class } = readFields();
    if (!username) {
      setStatus("Укажите ник.");
      return;
    }
    setBusy(true);
    setStatus("Загрузка снапшота...");
    try {
      const res = await a.refresh_mobile_snapshot(username, provider, time_class);
      const parsed = typeof res === "string" ? JSON.parse(res) : res;
      if (parsed && parsed.ok) {
        setStatus("Снапшот загружен (user_id=" + parsed.user_id + ").");
        if (typeof window.__onMobileSnapshot === "function") {
          window.__onMobileSnapshot(parsed.snapshot);
        }
      } else {
        setStatus("Снапшот не получен: " + (parsed?.error || "неизвестно"));
      }
    } catch (e) {
      setStatus("Ошибка загрузки снапшота: " + (e?.message || e));
    } finally {
      setBusy(false);
    }
  }

  async function bootstrapProfile() {
    if (!api()) {
      setTimeout(bootstrapProfile, 80);
      return;
    }
    if (STATE.ready) return;
    STATE.ready = true;
    injectStyles();
    buildDom();
    try {
      const raw = await api().get_user_profile();
      const prof = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (prof && typeof prof === "object") {
        STATE.profile = {
          username: prof.username || "",
          provider: prof.provider || "chesscom",
          time_class: prof.time_class || "bullet",
        };
      }
    } catch (_) {
      // профиль ещё не задан — оставляем дефолт
    }
    refreshFieldsFromState();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrapProfile);
  } else {
    bootstrapProfile();
  }
})();