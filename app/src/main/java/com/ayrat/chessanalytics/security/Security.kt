// File: app/src/main/java/com/ayrat/chessanalytics/security/Security.kt
// Version: v1.0
// Date: 2026-12-20

package com.ayrat.chessanalytics.security

import android.annotation.SuppressLint
import android.content.Context
import android.content.SharedPreferences
import android.os.Build
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import androidx.webkit.WebViewAssetLoader
import java.io.ByteArrayInputStream

/**
 * Безопасное хранилище секретов (GitHub-токен и т.п.).
 *
 * Ключи и значения шифруются мастер-ключом из Android Keystore
 * (на большинстве устройств — аппаратная защита). Даже при root-доступе
 * к файлам приложения токен не расшифровать без ключа из Keystore.
 */
class SecurePrefs(context: Context) {

    private val prefs: SharedPreferences

    init {
        val masterKey = MasterKey.Builder(context)
            .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
            .build()

        prefs = EncryptedSharedPreferences.create(
            context,
            PREFS_NAME,
            masterKey,
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
        )
    }

    fun getGitHubToken(): String? = prefs.getString(KEY_GITHUB_TOKEN, null)

    fun setGitHubToken(token: String) {
        prefs.edit().putString(KEY_GITHUB_TOKEN, token).apply()
    }

    fun hasGitHubToken(): Boolean =
        !prefs.getString(KEY_GITHUB_TOKEN, null).isNullOrBlank()

    fun clear() {
        prefs.edit().clear().apply()
    }

    companion object {
        private const val PREFS_NAME = "secure_prefs"
        private const val KEY_GITHUB_TOKEN = "github_token"
    }
}

/**
 * Укрепление WebView.
 *
 * UI построен на cm-chessboard/chess.js, поэтому JS отключить нельзя.
 * Вместо этого ограничиваем поверхность атаки:
 *  - запрет file:// и content://
 *  - запрет смешанного контента
 *  - Safe Browsing (Android 8+)
 *  - разрешён только заданный набор хостов (по умолчанию — appassets.androidplatform.net)
 *  - всё, что не отдал WebViewAssetLoader, блокируется HTTP 403
 */
object WebViewSecurity {

    private val BLOCKED_BODY = "Blocked by WebViewSecurity".toByteArray(Charsets.UTF_8)

    @SuppressLint("SetJavaScriptEnabled")
    fun harden(
        webView: WebView,
        assetLoader: WebViewAssetLoader,
        allowedHosts: Set<String>
    ) {
        val settings = webView.settings

        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true

        // Критично: никакого доступа к локальной ФС и content://
        settings.allowFileAccess = false
        settings.allowContentAccess = false
        settings.allowFileAccessFromFileURLs = false
        settings.allowUniversalAccessFromFileURLs = false

        // По плану синхронизации — без кэша
        settings.cacheMode = WebSettings.LOAD_NO_CACHE

        // Никакого смешанного контента (http внутри https)
        settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW

        // Геолокация, пароли, формы — не нужны
        settings.setGeolocationEnabled(false)
        settings.savePassword = false
        settings.saveFormData = false

        // Safe Browsing (Android 8.0+)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            settings.safeBrowsingEnabled = true
        }

        webView.webViewClient = object : WebViewClient() {

            override fun shouldInterceptRequest(
                view: WebView,
                request: WebResourceRequest
            ): WebResourceResponse? {
                val url = request.url
                val host = url.host ?: ""
                if (host !in allowedHosts) {
                    return blocked()
                }
                return assetLoader.shouldInterceptRequest(url) ?: blocked()
            }

            override fun shouldOverrideUrlLoading(
                view: WebView,
                request: WebResourceRequest
            ): Boolean {
                val host = request.url.host ?: ""
                // true = перехватить и не дать WebView грузить URL.
                // Разрешаем только свои хосты (внутренняя навигация SPA).
                return host !in allowedHosts
            }
        }
    }

    private fun blocked(): WebResourceResponse = WebResourceResponse(
        "text/plain",
        "utf-8",
        403,
        "Forbidden",
        emptyMap(),
        ByteArrayInputStream(BLOCKED_BODY)
    )
}
