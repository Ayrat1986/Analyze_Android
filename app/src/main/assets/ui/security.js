// File: app/src/main/assets/ui/security.js
// Version: v1.0
// Date: 2026-12-20
//
// Автономный UI для управления GitHub-токеном.
// Не требует изменений в app.js: сам монтирует кнопку в сайдбар
// и модальное окно с полем ввода + статусом + кнопками Save/Clear.
//
// Мост (AndroidBridge) должен быть уже добавлен в WebView (см. MainActivity.kt v1.2):
//   - hasGitHubToken(): Boolean   (синхронный, из EncryptedSharedPreferences)
//   - saveGitHubToken(token): void (async, пишет в SecurePrefs + Python)
//   - clearGitHubToken(): void     (async, очищает SecurePrefs + Python)
// Python-метод (через pywebview-прокси):
//   - get_github_token_status(): { has_token, source }

(function () {
  "use strict";
  if (!window.AndroidBridge) return;

  const MODAL_ID = "token-settings-modal";
  const BTN_ID = "btn-token-settings";
  let wired = false;

  function createModal() {
    const existing = document.getElementById(MODAL_ID);
    if (existing) return existing;

    const modal = document.createElement("div");
    modal.id = MODAL_ID;
    modal.style.cssText = [
      "position:fixed", "inset:0", "z-index:10000",
      "background:rgba(0,0,0,0.75)",
      "display:none", "align-items:center", "justify-content:center",
      "padding:16px",
    ].join(";");

    modal.innerHTML = `
      <div style="background:#1e1c19;border:1px solid #3a3835;border-radius:8px;padding:20px;max-width:440px;width:100%;color:#bababa;font-family:inherit;">
        <div style="font-size:16px;color:#fff;font-weight:600;margin-bottom:12px;">🔑 GitHub токен</div>
        <div style="font-size:12px;margin-bottom:12px;color:#8b8987;line-height:1.5;">
          Нужен для скачивания private-репозитория и синхронизации базы.<br>
          Хранится в зашифрованном <b style="color:#bababa;">Android Keystore</b> (EncryptedSharedPreferences), не в config.json.
        </div>
        <div id="token-status-badge" style="padding:8px 12px;border-radius:4px;margin-bottom:12px;font-size:13px;">Проверка...</div>
        <label style="display:block;font-size:12px;margin-bottom:4px;color:#8b8987;">
          Токен (обычно начинается с <span class="mono">ghp_</span> или <span class="mono">github_pat_</span>)
        </label>
        <input id="token-input" type="password" autocomplete="off" autocapitalize="off" spellcheck="false"
               placeholder="ghp_..."
               style="width:100%;padding:10px;background:#161512;border:1px solid #3a3835;border-radius:4px;color:#fff;font-family:monospace;font-size:12px;margin-bottom:12px;box-sizing:border-box;" />
        <div style="display:flex;gap:8px;">
          <button id="token-save-btn" style="flex:1;padding:10px;background:#629924;color:#fff;border:none;border-radius:4px;cursor:pointer;font-weight:600;font-size:13px;">Сохранить</button>
          <button id="token-clear-btn" style="flex:1;padding:10px;background:#cc3333;color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:13px;">Очистить</button>
          <button id="token-close-btn" style="padding:10px 16px;background:#3a3835;color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:13px;">✕</button>
        </div>
        <div id="token-error" style="color:#cc3333;font-size:12px;margin-top:8px;min-height:16px;"></div>
        <div style="font-size:11px;color:#666;margin-top:12px;line-height:1.4;">
          Токен никуда не отправляется, кроме <span class="mono">raw.githubusercontent.com</span> при синхронизации.
          Если подозреваешь утечку — отзови его на <span class="mono">github.com/settings/tokens</span> и создай новый.
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    return modal;
  }

  function setStatus(state, text) {
    const el = document.getElementById("token-status-badge");
    if (!el) return;
    const styles = {
      ok:   { bg: "rgba(98,153,36,0.20)",  fg: "#8fcf4a" },
      warn: { bg: "rgba(230,159,0,0.20)",  fg: "#e69f00" },
      err:  { bg: "rgba(204,51,51,0.20)",  fg: "#ff6b6b" },
    };
    const s = styles[state] || styles.warn;
    el.style.background = s.bg;
    el.style.color = s.fg;
    el.textContent = text;
  }

  async function refreshStatus() {
    const errEl = document.getElementById("token-error");
    if (errEl) errEl.textContent = "";

    let hasKotlin = false;
    try { hasKotlin = Boolean(window.AndroidBridge.hasGitHubToken()); } catch (_) {}

    let hasPython = false;
    let source = "none";
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.get_github_token_status) {
        const st = await window.pywebview.api.get_github_token_status();
        hasPython = Boolean(st && st.has_token);
        source = (st && st.source) || "none";
      }
    } catch (_) {}

    if (hasKotlin || hasPython) {
      const srcMap = {
        secure: "Android Keystore (SecurePrefs)",
        config: "config.json (устаревший источник — перенеси в SecurePrefs)",
        none: "—",
      };
      setStatus("ok", `✅ Токен установлен • Источник: ${srcMap[source] || source}`);
    } else {
      setStatus("warn", "⚠️ Токен не установлен. Синхронизация private-репо не сработает.");
    }
  }

  function openModal() {
    const modal = createModal();
    modal.style.display = "flex";
    refreshStatus();
    setTimeout(() => {
      const inp = document.getElementById("token-input");
      if (inp) inp.focus();
    }, 50);
  }

  function closeModal() {
    const modal = document.getElementById(MODAL_ID);
    if (modal) modal.style.display = "none";
  }

  function wireModal() {
    if (wired) return;
    wired = true;

    const modal = createModal();

    modal.addEventListener("click", (e) => {
      if (e.target === modal) closeModal();
    });

    const closeBtn = document.getElementById("token-close-btn");
    if (closeBtn) closeBtn.onclick = closeModal;

    const saveBtn = document.getElementById("token-save-btn");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        const inp = document.getElementById("token-input");
        const errEl = document.getElementById("token-error");
        const token = (inp.value || "").trim();
        if (!token) {
          errEl.textContent = "Введи токен или нажми «Очистить».";
          return;
        }
        if (token.length < 20) {
          errEl.textContent = "Токен слишком короткий — похоже на опечатку.";
          return;
        }
        errEl.textContent = "";
        saveBtn.disabled = true;
        saveBtn.textContent = "Сохранение...";
        try {
          window.AndroidBridge.saveGitHubToken(token);
          inp.value = "";
          setTimeout(async () => {
            await refreshStatus();
            saveBtn.disabled = false;
            saveBtn.textContent = "Сохранить";
          }, 400);
        } catch (err) {
          errEl.textContent = "Ошибка сохранения: " + (err?.message || err);
          saveBtn.disabled = false;
          saveBtn.textContent = "Сохранить";
        }
      };
    }

    const clearBtn = document.getElementById("token-clear-btn");
    if (clearBtn) {
      clearBtn.onclick = async () => {
        const inp = document.getElementById("token-input");
        const errEl = document.getElementById("token-error");
        errEl.textContent = "";
        clearBtn.disabled = true;
        clearBtn.textContent = "Очистка...";
        try {
          window.AndroidBridge.clearGitHubToken();
          inp.value = "";
          setTimeout(async () => {
            await refreshStatus();
            clearBtn.disabled = false;
            clearBtn.textContent = "Очистить";
          }, 300);
        } catch (err) {
          errEl.textContent = "Ошибка очистки: " + (err?.message || err);
          clearBtn.disabled = false;
          clearBtn.textContent = "Очистить";
        }
      };
    }

    const inp = document.getElementById("token-input");
    if (inp) {
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          const saveBtnEl = document.getElementById("token-save-btn");
          if (saveBtnEl) saveBtnEl.click();
        }
      });
    }
  }

  function addSidebarButton() {
    if (document.getElementById(BTN_ID)) return;
    const sidebar = document.querySelector(".sidebar");
    if (!sidebar) return;

    const btn = document.createElement("button");
    btn.className = "nav-btn";
    btn.id = BTN_ID;
    btn.title = "Настройки GitHub-токена";
    btn.innerHTML = '<span class="nav-icon">🔑</span><span>GitHub токен</span>';
    btn.addEventListener("click", openModal);

    // Добавляем в новый nav-group в конец сайдбара
    const group = document.createElement("div");
    group.className = "nav-group";
    group.appendChild(btn);
    sidebar.appendChild(group);
  }

  function boot() {
    addSidebarButton();
    createModal();
    wireModal();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
