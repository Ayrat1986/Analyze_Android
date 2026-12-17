package com.ayrat.chessanalytics

import android.annotation.SuppressLint
import android.net.Uri
import android.os.Bundle
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.webkit.WebViewAssetLoader
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var pyModule: PyObject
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
                    pyModule.callAttr("dispatch", "rebuild_snapshots", "[]")
                    runOnUiThread {
                        Toast.makeText(this, "База и витрины обновлены!", Toast.LENGTH_SHORT).show()
                        webView.clearCache(true)
                        webView.reload()
                    }
                } catch (e: Exception) {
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

        prepareFilesFromAssets()

        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        val py = Python.getInstance()
        pyModule = py.getModule("android_backend")

        val sfPath = File(applicationInfo.nativeLibraryDir, "libstockfish.so").absolutePath
        pyModule.callAttr("init_backend", filesDir.absolutePath, sfPath)

        webView = WebView(this)
        setContentView(webView)

        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = true
            cacheMode = WebSettings.LOAD_NO_CACHE
            mediaPlaybackRequiresUserGesture = false
        }
        webView.clearCache(true)

        webView.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(
                view: WebView,
                request: WebResourceRequest
            ): WebResourceResponse? {
                return assetLoader.shouldInterceptRequest(request.url)
            }
        }

        webView.addJavascriptInterface(AndroidBridge(), "AndroidBridge")
        webView.loadUrl("https://appassets.androidplatform.net/assets/ui/index.html")

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                webView.evaluateJavascript("window.__handleAndroidBack && window.__handleAndroidBack()") { handled ->
                    if (handled != "true") {
                        isEnabled = false
                        onBackPressedDispatcher.onBackPressed()
                    }
                }
            }
        })
    }

    private fun prepareFilesFromAssets() {
        // 1. Базу данных копируем только при первом запуске, чтобы не затирать обновления и прогресс
        val targetDb = File(filesDir, "data/chess.db")
        if (!targetDb.exists()) {
            copyAssetFile("data/chess.db", targetDb)
        }
        // 2. Python-скрипты пайплайна копируем актуальные
        copyAssetDir("py_project", filesDir)
    }

    private fun copyAssetDir(assetPath: String, destDir: File) {
        val entries = assets.list(assetPath) ?: return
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
        } catch (_: Exception) {
        }
    }

    inner class AndroidBridge {
        @JavascriptInterface
        fun callPython(callId: String, method: String, argsJson: String) {
            executor.execute {
                val resultJson = try {
                    pyModule.callAttr("dispatch", method, argsJson).toString()
                } catch (e: Exception) {
                    JSONObject.quote("{\"error\": \"${e.message}\"}")
                }
                val quoted = JSONObject.quote(resultJson)
                runOnUiThread {
                    webView.evaluateJavascript(
                        "window.__resolveAndroidCall('$callId', $quoted);",
                        null
                    )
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
    }

    fun notifyPipelineFinished(payloadJson: String) {
        runOnUiThread {
            webView.evaluateJavascript(
                "window.onPipelineFinished && window.onPipelineFinished($payloadJson);",
                null
            )
        }
    }
}