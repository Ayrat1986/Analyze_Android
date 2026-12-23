// File: app/src/main/java/com/ayrat/chessanalytics/MainActivity.kt
// Version: v1.2
// Date: 2026-12-20

package com.ayrat.chessanalytics

import android.annotation.SuppressLint
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.webkit.ConsoleMessage
import android.webkit.JavascriptInterface
import android.webkit.JsResult
import android.webkit.WebChromeClient
import android.webkit.WebView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.webkit.WebViewAssetLoader
import com.ayrat.chessanalytics.security.SecurePrefs
import com.ayrat.chessanalytics.security.WebViewSecurity
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    companion object {
        private const val TAG = "ChessAnalytics"
        private const val WEB_TAG = "ChessWebConsole"
        private const val APP_HOST = "appassets.androidplatform.net"
        private const val APP_INDEX_URL = "https://$APP_HOST/assets/ui/index.html"
        private val LOGGED_METHODS = setOf(
            "sync_github_now",
            "rebuild_snapshots",
            "run_pipeline_async"
        )
    }

    private lateinit var webView: WebView
    private lateinit var pyModule: PyObject
    private lateinit var securePrefs: SecurePrefs
    private val executor = Executors.newCachedThreadPool()

    // Экспорт и импорт базы chess.db через системный проводник Android
    private val exportDbLauncher = registerForActivityResult(
        ActivityResultContracts.CreateDocument("application/x-sqlite3")
    ) { uri: Uri? ->
        if (uri != null) {
            val dbFile = File(filesDir, "data/chess.db")
            if (dbFile.exists()) {
                contentResolver.openOutputStream(uri)?.use { out ->
                    dbFile.inputStream().use { inp -> inp.copyTo(out) }
                }
                Toast.makeText(this, "База chess.db экспортирована", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private val importDbLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri: Uri? ->
        if (uri != null) {
            Toast.makeText(this, "Импорт и пересчёт витрин...", Toast.LENGTH_SHORT).show()
            executor.execute {
                try {
                    val dbFile = File(filesDir, "data/chess.db")
                    dbFile.parentFile?.mkdirs()
                    for (suffix in listOf("-wal", "-shm")) {
                        val wal = File(dbFile.absolutePath + suffix)
                        if (wal.exists()) wal.delete()
                    }
                    contentResolver.openInputStream(uri)?.use { inp ->
                        FileOutputStream(dbFile).use { out -> inp.copyTo(out) }
                    }

                    // Проверка, что это действительно SQLite-файл, а не подмена.
                    if (!isSqliteFile(dbFile)) {
                        dbFile.delete()
                        throw IllegalStateException("Файл не является базой SQLite")
                    }

                    val raw = pyModule.callAttr("dispatch", "rebuild_snapshots", "[]").toString()
                    Log.i(TAG, "import rebuild_snapshots -> $raw")
                    runOnUiThread {
                        Toast.makeText(this, "База и витрины обновлены!", Toast.LENGTH_SHORT).show()
                        webView.clearCache(true)
                        webView.reload()
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "import error", e)
                    runOnUiThread {
                        Toast.makeText(this, "Ошибка импорта: ${e.message}", Toast.LENGTH_LONG).show()
                    }
                }
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        window.statusBarColor = 0xFF161512.toInt()
        window.navigationBarColor = 0xFF1E1C19.toInt()

        securePrefs = SecurePrefs(this)

        prepareFilesFromAssets()

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        val py = Python.getInstance()
        pyModule = py.getModule("android_backend")

        val sfPath = File(applicationInfo.nativeLibraryDir, "libstockfish.so").absolutePath
        val token = securePrefs.getGitHubToken().orEmpty()
        Log.i(
            TAG,
            "onCreate: init_backend filesDir=${filesDir.absolutePath} " +
                "sfPath=$sfPath hasToken=${token.isNotEmpty()}"
        )
        pyModule.callAttr("init_backend", filesDir.absolutePath, sfPath, token)

        // Отладка WebView — только в debug-сборке.
        if (BuildConfig.DEBUG) {
            WebView.setWebContentsDebuggingEnabled(true)
        }

        webView = WebView(this)
        setContentView(webView)

        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

        WebViewSecurity.harden(
            webView = webView,
            assetLoader = assetLoader,
            allowedHosts = setOf(APP_HOST)
        )

        webView.clearCache(true)

        webView.webChromeClient = object : WebChromeClient() {
            override fun onJsAlert(
                view: WebView?,
                url: String?,
                message: String?,
                result: JsResult?
            ): Boolean {
                Log.w(TAG, "JS alert: $message")
                if (isFinishing || isDestroyed) {
                    result?.cancel()
                    return true
                }
                AlertDialog.Builder(this@MainActivity)
                    .setTitle("Analytics")
                    .setMessage(message ?: "")
                    .setPositiveButton("OK") { _, _ -> result?.confirm() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }

            override fun onJsConfirm(
                view: WebView?,
                url: String?,
                message: String?,
                result: JsResult?
            ): Boolean {
                Log.w(TAG, "JS confirm: $message")
                if (isFinishing || isDestroyed) {
                    result?.cancel()
                    return true
                }
                AlertDialog.Builder(this@MainActivity)
                    .setTitle("Analytics")
                    .setMessage(message ?: "")
                    .setPositiveButton("OK") { _, _ -> result?.confirm() }
                    .setNegativeButton("Отмена") { _, _ -> result?.cancel() }
                    .setOnCancelListener { result?.cancel() }
                    .show()
                return true
            }

            override fun onConsoleMessage(consoleMessage: ConsoleMessage?): Boolean {
                if (consoleMessage != null) {
                    val msg =
                        "${consoleMessage.message()} (${consoleMessage.sourceId()}:${consoleMessage.lineNumber()})"
                    when (consoleMessage.messageLevel()) {
                        ConsoleMessage.MessageLevel.ERROR -> Log.e(WEB_TAG, msg)
                        ConsoleMessage.MessageLevel.WARNING -> Log.w(WEB_TAG, msg)
                        else -> Log.d(WEB_TAG, msg)
                    }
                }
                return true
            }
        }

        webView.addJavascriptInterface(AndroidBridge(), "AndroidBridge")
        webView.loadUrl(APP_INDEX_URL)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                webView.evaluateJavascript(
                    "window.__handleAndroidBack && window.__handleAndroidBack()"
                ) { handled ->
                    if (handled != "true") {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })
    }

    private fun prepareFilesFromAssets() {
        // 1. Базу данных копируем только при первом запуске,
        //    чтобы не затирать обновления и прогресс.
        val targetDb = File(filesDir, "data/chess.db")
        if (!targetDb.exists()) {
            copyAssetFile("data/chess.db", targetDb)
        }
        // 2. Python-скрипты пайплайна копируем актуальные.
        copyAssetDir("py_project", filesDir)
    }

    private fun copyAssetDir(assetPath: String, destDir: File) {
        val entries = try {
            assets.list(assetPath) ?: return
        } catch (e: Exception) {
            Log.w(TAG, "copyAssetDir list failed: $assetPath", e)
            return
        }
        if (entries.isEmpty()) {
            copyAssetFile(assetPath, destDir)
            return
        }
        destDir.mkdirs()
        for (entry in entries) {
            copyAssetDir("$assetPath/$entry", File(destDir, entry))
        }
    }

    private fun copyAssetFile(assetPath: String, outFile: File) {
        try {
            outFile.parentFile?.mkdirs()
            assets.open(assetPath).use { inp ->
                FileOutputStream(outFile).use { out -> inp.copyTo(out) }
            }
        } catch (e: Exception) {
            Log.w(TAG, "copyAssetFile failed: $assetPath -> ${outFile.absolutePath}", e)
        }
    }

    /** Проверка magic-заголовка SQLite: первые 16 байт "SQLite format 3\0". */
    private fun isSqliteFile(file: File): Boolean {
        if (!file.exists() || file.length() < 16) return false
        val header = ByteArray(16)
        file.inputStream().use { inp ->
            val read = inp.read(header)
            if (read < 16) return false
        }
        val expected = "SQLite format 3\u0000".toByteArray(Charsets.US_ASCII)
        return header.contentEquals(expected)
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun callPython(callId: String, method: String, argsJson: String) {
            Log.d(TAG, "callPython -> id=$callId method=$method argsLen=${argsJson.length}")
            executor.execute {
                val resultJson = try {
                    val raw = pyModule.callAttr("dispatch", method, argsJson).toString()
                    if (method in LOGGED_METHODS) {
                        Log.i(TAG, "callPython <- id=$callId method=$method result=${raw.take(400)}")
                    }
                    raw
                } catch (e: Exception) {
                    Log.e(TAG, "callPython ERROR id=$callId method=$method", e)
                    JSONObject().put("error", e.message ?: e.toString()).toString()
                }
                val quoted = JSONObject.quote(resultJson)
                val safeCallId = JSONObject.quote(callId)
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        webView.evaluateJavascript(
                            "window.__resolveAndroidCall($safeCallId, $quoted);",
                            null
                        )
                    }
                }
            }
        }

        @JavascriptInterface
        fun exportDatabase() {
            runOnUiThread { exportDbLauncher.launch("chess_backup.db") }
        }

        @JavascriptInterface
        fun importDatabase() {
            runOnUiThread { importDbLauncher.launch(arrayOf("*/*")) }
        }

        /** Сохранить токен GitHub в зашифрованном хранилище и передать в Python. */
        @JavascriptInterface
        fun saveGitHubToken(token: String) {
            val clean = token.trim()
            executor.execute {
                try {
                    if (clean.isEmpty()) {
                        securePrefs.clear()
                    } else {
                        securePrefs.setGitHubToken(clean)
                    }
                    pyModule.callAttr("set_github_token", clean).toString()
                } catch (e: Exception) {
                    Log.e(TAG, "saveGitHubToken error", e)
                }
            }
        }

        @JavascriptInterface
        fun hasGitHubToken(): Boolean = securePrefs.hasGitHubToken()

        @JavascriptInterface
        fun clearGitHubToken() {
            executor.execute {
                try {
                    securePrefs.clear()
                    pyModule.callAttr("set_github_token", "").toString()
                } catch (e: Exception) {
                    Log.e(TAG, "clearGitHubToken error", e)
                }
            }
        }
    }

    fun notifyPipelineFinished(payloadJson: String) {
        runOnUiThread {
            if (!isFinishing && !isDestroyed) {
                webView.evaluateJavascript(
                    "window.onPipelineFinished && window.onPipelineFinished($payloadJson);",
                    null
                )
            }
        }
    }
}
