<!-- File: SECURITY.md -->
<!-- Version: v1.0 -->
<!-- Date: 2026-12-20 -->

# Security Policy

## Поддерживаемые версии

| Версия | Поддержка |
|--------|-----------|
| 30.x   | ✅        |
| < 30   | ❌        |

## Как сообщить об уязвимости

**Не открывай публичный Issue.** Используй приватный канал:

1. **GitHub Private Vulnerability Reporting** — вкладка **Security** → **Report a vulnerability**.
2. Если канал недоступен — напиши на `ayrat1986@users.noreply.github.com` с темой `[SECURITY] Analyze_Android`.

В сообщении укажи:
- версию APK и Android;
- шаги воспроизведения;
- ожидаемое и фактическое поведение;
- при наличии — PoC (без реальных токенов и персональных данных).

## Что в scope

- `Analyze_Android` (Kotlin, Python/Chaquopy, WebView, `libstockfish.so`).
- `.github/workflows/` (build-apk и другие).

## Что вне scope

- Уязвимости в самом Stockfish (сообщай апстриму).
- Уязвимости в `chess.com` / `lichess.org`.
- Атаки с физическим доступом к разблокированному устройству.
- Атаки, требующие root на устройстве.

## Наши обязательства

- Подтверждение получения — в течение 72 часов.
- Первичная оценка — в течение 7 дней.
- Публичное раскрытие — только после исправления и по согласованию с исследователем.

## Безопасность по умолчанию

- GitHub-токен хранится в `EncryptedSharedPreferences` (Android Keystore), не в `config.json`.
- WebView: `allowFileAccess=false`, `allowContentAccess=false`, Safe Browsing включён,
  смешанный контент запрещён, разрешён только хост `appassets.androidplatform.net`.
- Импорт `chess.db` проверяется по magic-заголовку SQLite.
- CI: `pull_request_target` не выполняет код из PR; `permissions` ограничены `contents: read`.
- `WebView.setWebContentsDebuggingEnabled` включается только в debug-сборке.
