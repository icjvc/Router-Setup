package com.elliot.b525mobile

import android.annotation.SuppressLint
import android.app.Activity
import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.Settings
import android.util.Log
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import androidx.core.content.FileProvider
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Single-activity Android shell for the B525 dashboard.
 *
 * The UI is a local dark WebView. All router traffic goes through the proven
 * Python client behind a single-thread executor, which also guarantees that
 * only one login/session is ever active. The process is bound to the Wi-Fi
 * network on purpose: Samsung phones otherwise prefer mobile data as soon as
 * the router's Wi-Fi reports no internet during a band reset.
 */
class MainActivity : Activity() {

    companion object {
        private const val TAG = "B525Mobile"
        private const val ASSET_URL = "file:///android_asset/www/index.html"
        private const val BG_COLOR = "#161B17"
        private const val UPDATE_API =
            "https://api.github.com/repos/icjvc/Router-Setup/releases/latest"
        private const val RELEASES_URL =
            "https://github.com/icjvc/Router-Setup/releases/latest"
        private const val APK_ASSET_NAME = "B525-Mobile.apk"
    }

    private lateinit var webView: WebView
    private lateinit var connectivityManager: ConnectivityManager
    private lateinit var downloadManager: DownloadManager
    private val executor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "b525-python").apply { isDaemon = true }
    }
    private val updateExecutor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "b525-update").apply { isDaemon = true }
    }
    private val updateCheckRunning = AtomicBoolean(false)
    private val internetAvailable = AtomicBoolean(false)
    private var updateDownloadId = -1L
    private var updateDownloadPath: String? = null
    private var downloadReceiverRegistered = false

    @Volatile private var bridgeModule: PyObject? = null
    @Volatile private var pythonReady = false
    @Volatile private var pythonFailure: String? = null

    private var wifiNetwork: Network? = null
    private var wifiKnown = false
    private var wifiRequested = false
    private var pageLoaded = false
    @Volatile private var setupActive = false
    @Volatile private var overlayOpen = false

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            wifiNetwork = network
            wifiKnown = true
            bindTo(network)
            notifyWifi(true)
        }

        override fun onLost(network: Network) {
            if (wifiNetwork == network) {
                wifiNetwork = null
                connectivityManager.bindProcessToNetwork(null)
                notifyWifi(false)
            }
        }

        override fun onUnavailable() {
            wifiKnown = true
            notifyWifi(false)
        }

        override fun onCapabilitiesChanged(
            network: Network,
            networkCapabilities: NetworkCapabilities,
        ) {
            // Re-assert the binding, including after a Wi-Fi reconnect.
            if (wifiNetwork == network) {
                bindTo(network)
            }
        }
    }

    private val updateNetworkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            checkInternetForUpdates(network)
        }

        override fun onCapabilitiesChanged(
            network: Network,
            networkCapabilities: NetworkCapabilities,
        ) {
            checkInternetForUpdates(network, networkCapabilities)
        }

        override fun onLost(network: Network) {
            if (findInternetNetwork() == null) {
                internetAvailable.set(false)
            }
        }
    }

    /**
     * Re-arm the silent update check when internet connectivity appears, so a
     * phone that starts offline still notices a new release once it connects.
     */
    private fun checkInternetForUpdates(
        network: Network,
        capabilities: NetworkCapabilities? = null,
    ) {
        val caps = capabilities ?: connectivityManager.getNetworkCapabilities(network) ?: return
        val online =
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        if (online && internetAvailable.compareAndSet(false, true)) {
            checkForUpdates(true)
        }
    }

    private fun registerInternetCallback() {
        internetAvailable.set(findInternetNetwork() != null)
        try {
            val request = NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .build()
            connectivityManager.registerNetworkCallback(request, updateNetworkCallback)
        } catch (error: Exception) {
            Log.w(TAG, "Could not register the internet callback", error)
        }
    }

    private val downloadReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action != DownloadManager.ACTION_DOWNLOAD_COMPLETE) return
            val id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L)
            if (id <= 0L || id != updateDownloadId) return
            handleDownloadComplete(id)
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    @Suppress("DEPRECATION")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setBackgroundDrawable(ColorDrawable(Color.parseColor(BG_COLOR)))
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        window.statusBarColor = Color.parseColor(BG_COLOR)
        window.navigationBarColor = Color.parseColor(BG_COLOR)

        connectivityManager = getSystemService(ConnectivityManager::class.java)
        downloadManager = getSystemService(DownloadManager::class.java)
        bindExistingWifi()

        val root = FrameLayout(this).apply { setBackgroundColor(Color.parseColor(BG_COLOR)) }
        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor(BG_COLOR))
            overScrollMode = View.OVER_SCROLL_NEVER
            isVerticalScrollBarEnabled = true
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = true
                cacheMode = WebSettings.LOAD_DEFAULT
                setSupportZoom(false)
                builtInZoomControls = false
                mediaPlaybackRequiresUserGesture = true
                userAgentString = "$userAgentString B525Mobile/1.0"
            }
            addJavascriptInterface(Bridge(), "AndroidBridge")
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(
                    view: WebView,
                    request: WebResourceRequest,
                ): Boolean {
                    val url = request.url.toString()
                    // The dashboard is entirely local. Never let the WebView
                    // wander onto the router's web UI or the open internet.
                    return !url.startsWith("file:///android_asset/www/")
                }

                override fun onPageFinished(view: WebView, url: String) {
                    super.onPageFinished(view, url)
                    pageLoaded = true
                    notifyWifi(wifiNetwork != null)
                    notifyPythonState()
                }
            }
        }
        root.addView(
            webView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        setContentView(root)
        applySystemBarInsets(root)

        // Initialize Python before the page's first bridge call. The executor is
        // single-threaded, so every call is queued behind this safely.
        executor.execute { initializePython() }

        requestWifiNetwork()
        registerInternetCallback()
        webView.loadUrl(ASSET_URL)
    }

    @Suppress("DEPRECATION")
    private fun applySystemBarInsets(root: FrameLayout) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            // Android 10 and older already lay the content out below the
            // system bars, so no manual inset padding is needed.
            return
        }
        // Android 15 enforces edge-to-edge for targetSdk 35, so the insets are
        // applied to the root container. This keeps the whole WebView (and its
        // top bar) below the status bar instead of relying on WebView padding.
        window.setDecorFitsSystemWindows(false)
        root.setOnApplyWindowInsetsListener { view, insets ->
            val bars = insets.getInsets(
                WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()
            )
            val ime = insets.getInsets(WindowInsets.Type.ime())
            view.setPadding(
                bars.left,
                bars.top,
                bars.right,
                maxOf(bars.bottom, ime.bottom),
            )
            insets
        }
        root.requestApplyInsets()
    }

    private fun initializePython() {
        try {
            val module = Python.getInstance().getModule("router_bridge")
            bridgeModule = module
            val result = module.callAttr("init", filesDir.absolutePath).toString()
            val parsed = JSONObject(result)
            if (parsed.optBoolean("ok", false)) {
                pythonReady = true
                Log.i(TAG, "Python bridge ready in ${filesDir.absolutePath}")
            } else {
                pythonFailure = parsed.optString("error", "Python bridge failed to start.")
                Log.e(TAG, "Python init failed: $pythonFailure")
            }
        } catch (error: Throwable) {
            pythonFailure = error.message ?: error.javaClass.simpleName
            Log.e(TAG, "Python init crashed", error)
        }
        runOnUiThread { notifyPythonState() }
    }

    private fun notifyPythonState() {
        if (!pageLoaded) return
        val payload = JSONObject()
            .put("ready", pythonReady)
            .put("error", pythonFailure ?: JSONObject.NULL)
        webView.evaluateJavascript(
            "window.__pythonState && window.__pythonState($payload);",
            null,
        )
    }

    private fun requestWifiNetwork() {
        if (wifiRequested) return
        val request = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            // Deliberately not requiring NET_CAPABILITY_INTERNET: the router's
            // Wi-Fi loses internet for a moment when its LTE radio resets, but
            // the phone must stay bound to it instead of switching to 5G.
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .build()
        try {
            connectivityManager.requestNetwork(request, networkCallback)
            wifiRequested = true
        } catch (error: Exception) {
            Log.w(TAG, "Could not request the Wi-Fi network", error)
            wifiKnown = true
            notifyWifi(wifiNetwork != null)
        }
    }

    @SuppressLint("MissingPermission")
    private fun bindExistingWifi() {
        try {
            for (network in connectivityManager.allNetworks) {
                val caps = connectivityManager.getNetworkCapabilities(network) ?: continue
                if (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) {
                    wifiNetwork = network
                    wifiKnown = true
                    bindTo(network)
                    return
                }
            }
            // No Wi-Fi is connected at this instant. The persistent request
            // below will fire onAvailable as soon as the phone joins one.
            wifiKnown = true
        } catch (error: Exception) {
            Log.w(TAG, "Could not inspect existing networks", error)
        }
    }

    private fun bindTo(network: Network) {
        try {
            connectivityManager.bindProcessToNetwork(network)
        } catch (error: Exception) {
            Log.w(TAG, "bindProcessToNetwork failed", error)
        }
    }

    private fun notifyWifi(connected: Boolean) {
        runOnUiThread {
            if (!pageLoaded) return@runOnUiThread
            val script = "window.__wifiState && window.__wifiState($connected);"
            webView.evaluateJavascript(script, null)
        }
    }

    inner class Bridge {
        @JavascriptInterface
        fun call(action: String, payload: String, callbackId: String) {
            executor.execute {
                val response = invokePython(action, payload)
                deliver(callbackId, response)
            }
        }

        @JavascriptInterface
        fun setSetupActive(active: Boolean) {
            setupActive = active
        }

        @JavascriptInterface
        fun setOverlay(open: Boolean) {
            overlayOpen = open
        }

        @JavascriptInterface
        fun wifiState(): String {
            return JSONObject()
                .put("connected", wifiNetwork != null)
                .put("known", wifiKnown)
                .toString()
        }

        @JavascriptInterface
        fun openWifiSettings() {
            try {
                startActivity(Intent(Settings.ACTION_WIFI_SETTINGS))
            } catch (error: Exception) {
                Log.w(TAG, "Could not open Wi-Fi settings", error)
            }
        }
    }

    private fun invokePython(action: String, payload: String): String {
        if (!pythonReady) {
            val message = pythonFailure
                ?: "The Python engine is still starting. Please try again in a moment."
            return errorJson(message)
        }
        val module = bridgeModule ?: return errorJson("The Python engine is unavailable.")
        return try {
            module.callAttr("call", action, payload).toString()
        } catch (error: Throwable) {
            Log.e(TAG, "Python action '$action' failed", error)
            errorJson(error.message ?: "The Python action failed.")
        }
    }

    private fun deliver(callbackId: String, response: String) {
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            val quotedId = JSONObject.quote(callbackId)
            webView.evaluateJavascript(
                "window.__bridgeResult && window.__bridgeResult($quotedId, $response);",
                null,
            )
        }
    }

    private fun errorJson(message: String, code: String = "APP"): String {
        return JSONObject()
            .put("ok", false)
            .put("error", message)
            .put("code", code)
            .toString()
    }

    private fun requestShutdown() {
        if (!pythonReady) return
        executor.execute {
            try {
                bridgeModule?.callAttr("call", "shutdown", "{}")
            } catch (error: Throwable) {
                Log.w(TAG, "Python shutdown failed", error)
            }
        }
    }

    // ---------------------------------------------------------------- app updates

    @JavascriptInterface
    fun appVersion(): String = BuildConfig.VERSION_NAME

    @JavascriptInterface
    fun checkForUpdates(silent: Boolean) {
        if (!updateCheckRunning.compareAndSet(false, true)) return
        updateExecutor.execute { runUpdateCheck(silent) }
    }

    private fun runUpdateCheck(silent: Boolean) {
        val result = JSONObject()
            .put("silent", silent)
            .put("current", BuildConfig.VERSION_NAME)
        var connection: HttpURLConnection? = null
        try {
            val network = findInternetNetwork()
            if (network == null) {
                result.put("ok", false)
                result.put("errorKind", "offline")
                result.put(
                    "message",
                    "No internet connection is available. Connect to mobile data or a " +
                        "Wi-Fi network with internet, then try again.",
                )
                result.put("releaseUrl", RELEASES_URL)
            } else {
                connection = network.openConnection(URL(UPDATE_API)) as HttpURLConnection
                connection.requestMethod = "GET"
                connection.connectTimeout = 10000
                connection.readTimeout = 15000
                connection.setRequestProperty("Accept", "application/vnd.github+json")
                connection.setRequestProperty("X-GitHub-Api-Version", "2022-11-28")
                connection.setRequestProperty(
                    "User-Agent",
                    "B525-Mobile/${BuildConfig.VERSION_NAME}",
                )
                val status = connection.responseCode
                when {
                    status == HttpURLConnection.HTTP_NOT_FOUND -> {
                        result.put("ok", false)
                        result.put("errorKind", "private")
                        result.put(
                            "message",
                            "Update check is unavailable. The GitHub repository is private " +
                                "or the release was not found. Open the release page in a " +
                                "signed-in browser.",
                        )
                        result.put("releaseUrl", RELEASES_URL)
                    }

                    status == 403 || status == 429 -> {
                        result.put("ok", false)
                        result.put("errorKind", "rate_limit")
                        result.put(
                            "message",
                            "GitHub is temporarily limiting update checks. Try again later.",
                        )
                        result.put("releaseUrl", RELEASES_URL)
                    }

                    status != HttpURLConnection.HTTP_OK -> {
                        result.put("ok", false)
                        result.put("errorKind", "http")
                        result.put(
                            "message",
                            "GitHub returned an unexpected response ($status). Try again later.",
                        )
                        result.put("releaseUrl", RELEASES_URL)
                    }

                    else -> {
                        val body = connection.inputStream
                            .bufferedReader(Charsets.UTF_8)
                            .use { it.readText() }
                        val release = JSONObject(body)
                        val tag = release.optString("tag_name").trim()
                        check(tag.isNotEmpty()) {
                            "The latest GitHub release did not include a version tag."
                        }
                        val latestVersion = normalizeVersion(tag)
                        val currentVersion = normalizeVersion(BuildConfig.VERSION_NAME)
                        val available = compareVersions(latestVersion, currentVersion) > 0
                        val releaseUrl = release.optString("html_url").ifBlank { RELEASES_URL }
                        var apkUrl = ""
                        var fallbackApkUrl = ""
                        val assets = release.optJSONArray("assets")
                        if (assets != null) {
                            for (index in 0 until assets.length()) {
                                val asset = assets.optJSONObject(index) ?: continue
                                val name = asset.optString("name")
                                val downloadUrl = asset.optString("browser_download_url")
                                if (name == APK_ASSET_NAME) {
                                    apkUrl = downloadUrl
                                    break
                                }
                                if (fallbackApkUrl.isEmpty() && name.endsWith(".apk")) {
                                    fallbackApkUrl = downloadUrl
                                }
                            }
                        }
                        if (apkUrl.isEmpty()) apkUrl = fallbackApkUrl
                        result.put("ok", true)
                        result.put("available", available)
                        result.put("latest", tag)
                        result.put("latestVersion", latestVersion)
                        result.put("current", BuildConfig.VERSION_NAME)
                        result.put("url", apkUrl)
                        result.put("releaseUrl", releaseUrl)
                        result.put(
                            "message",
                            if (available) {
                                "B525 Mobile $tag is available. " +
                                    "You have v${BuildConfig.VERSION_NAME}."
                            } else {
                                "B525 Mobile is up to date " +
                                    "(v${BuildConfig.VERSION_NAME})."
                            },
                        )
                    }
                }
            }
        } catch (error: Exception) {
            result.put("ok", false)
            result.put("errorKind", "offline")
            result.put(
                "message",
                "Could not check for updates. The phone may be offline or the GitHub " +
                    "repository may be private.",
            )
            result.put("releaseUrl", RELEASES_URL)
            Log.w(TAG, "Update check failed", error)
        } finally {
            connection?.disconnect()
            updateCheckRunning.set(false)
        }
        notifyUpdateResult(result)
    }

    private fun normalizeVersion(value: String): String {
        val trimmed = value.trim().removePrefix("v").removePrefix("V")
        return trimmed.takeWhile { it.isDigit() || it == '.' }.trimEnd('.')
    }

    private fun compareVersions(left: String, right: String): Int {
        val leftParts = left.split('.').map { it.toIntOrNull() ?: 0 }
        val rightParts = right.split('.').map { it.toIntOrNull() ?: 0 }
        val size = maxOf(leftParts.size, rightParts.size)
        for (index in 0 until size) {
            val leftPart = leftParts.getOrElse(index) { 0 }
            val rightPart = rightParts.getOrElse(index) { 0 }
            if (leftPart != rightPart) return leftPart.compareTo(rightPart)
        }
        return 0
    }

    @Suppress("DEPRECATION")
    private fun findInternetNetwork(): Network? {
        var wifiValidated: Network? = null
        var anyValidated: Network? = null
        var cellularInternet: Network? = null
        var wifiInternet: Network? = null
        var anyInternet: Network? = null
        try {
            for (network in connectivityManager.allNetworks) {
                val capabilities = connectivityManager.getNetworkCapabilities(network) ?: continue
                if (!capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) {
                    continue
                }
                val isWifi = capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                val isValidated =
                    capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                if (isValidated) {
                    if (isWifi && wifiValidated == null) wifiValidated = network
                    if (anyValidated == null) anyValidated = network
                } else {
                    // Prefer cellular over an unvalidated Wi-Fi network: the app
                    // is normally bound to the router's Wi-Fi, which may have no
                    // internet while mobile data does.
                    if (!isWifi && cellularInternet == null) cellularInternet = network
                    if (isWifi && wifiInternet == null) wifiInternet = network
                    if (anyInternet == null) anyInternet = network
                }
            }
        } catch (error: Exception) {
            Log.w(TAG, "Could not inspect internet networks", error)
        }
        return wifiValidated ?: anyValidated ?: cellularInternet ?: wifiInternet ?: anyInternet
    }

    private fun notifyUpdateResult(result: JSONObject) {
        runOnUiThread {
            if (isFinishing || isDestroyed || !::webView.isInitialized) return@runOnUiThread
            val quoted = JSONObject.quote(result.toString())
            webView.evaluateJavascript(
                "window.__updateState && window.__updateState(JSON.parse($quoted));",
                null,
            )
        }
    }

    @JavascriptInterface
    fun downloadUpdate(url: String, version: String) {
        runOnUiThread { startUpdateDownload(url, version) }
    }

    private fun startUpdateDownload(url: String, version: String) {
        val parsed = Uri.parse(url)
        val host = parsed.host.orEmpty()
        val allowedHost =
            host == "github.com" ||
                host.endsWith(".github.com") ||
                host.endsWith(".githubusercontent.com")
        if (parsed.scheme != "https" || !allowedHost) {
            notifyDownload("error", "The update download link is not valid.")
            return
        }
        if (findInternetNetwork() == null) {
            notifyDownload("error", "No internet connection is available for the update download.")
            return
        }
        if (!packageManager.canRequestPackageInstalls()) {
            notifyDownload(
                "error",
                "Allow installs from B525 Mobile in Settings, then tap Download & Install again.",
            )
            openInstallPermissionSettings()
            return
        }

        val safeVersion = version.replace(Regex("[^A-Za-z0-9._-]"), "")
            .take(24)
            .ifBlank { "latest" }
        val fileName = "B525-Mobile-$safeVersion.apk"
        try {
            val directory = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
            if (directory != null) {
                val existing = File(directory, fileName)
                if (existing.exists()) existing.delete()
                updateDownloadPath = existing.absolutePath
            }
            registerDownloadReceiver()
            val request = DownloadManager.Request(parsed)
                .setTitle("B525 Mobile update")
                .setDescription("Downloading $version...")
                .setMimeType("application/vnd.android.package-archive")
                .setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED,
                )
                .setAllowedOverMetered(true)
                .setAllowedOverRoaming(false)
                .setDestinationInExternalFilesDir(
                    this,
                    Environment.DIRECTORY_DOWNLOADS,
                    fileName,
                )
            updateDownloadId = downloadManager.enqueue(request)
            notifyDownload("started", "Downloading B525 Mobile $version...")
        } catch (error: Exception) {
            Log.e(TAG, "Could not start the update download", error)
            unregisterDownloadReceiver()
            notifyDownload(
                "error",
                "Could not start the update download. Try the release page instead.",
            )
        }
    }

    @Suppress("DEPRECATION")
    private fun registerDownloadReceiver() {
        if (downloadReceiverRegistered) return
        val filter = IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(downloadReceiver, filter, Context.RECEIVER_EXPORTED)
        } else {
            registerReceiver(downloadReceiver, filter)
        }
        downloadReceiverRegistered = true
    }

    private fun unregisterDownloadReceiver() {
        if (!downloadReceiverRegistered) return
        try {
            unregisterReceiver(downloadReceiver)
        } catch (error: Exception) {
            Log.w(TAG, "Could not unregister the download receiver", error)
        }
        downloadReceiverRegistered = false
    }

    private fun handleDownloadComplete(id: Long) {
        var status = DownloadManager.STATUS_FAILED
        var reason = -1
        var uri: Uri? = null
        try {
            downloadManager.query(DownloadManager.Query().setFilterById(id)).use { cursor ->
                if (cursor.moveToFirst()) {
                    status = cursor.getInt(
                        cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS),
                    )
                    reason = cursor.getInt(
                        cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON),
                    )
                    if (status == DownloadManager.STATUS_SUCCESSFUL) {
                        uri = downloadManager.getUriForDownloadedFile(id)
                    }
                }
            }
        } catch (error: Exception) {
            Log.w(TAG, "Could not read the update download", error)
        }
        unregisterDownloadReceiver()
        updateDownloadId = -1L
        if (status == DownloadManager.STATUS_SUCCESSFUL && uri != null) {
            notifyDownload("complete", "Download complete. Opening the installer...")
            installUpdate(uri)
        } else {
            notifyDownload(
                "error",
                "The update download failed (code $reason). Try again or use the release page.",
            )
        }
    }

    private fun installUpdate(uri: Uri) {
        if (!packageManager.canRequestPackageInstalls()) {
            notifyDownload(
                "error",
                "Allow installs from B525 Mobile in Settings, then tap Download & Install again.",
            )
            openInstallPermissionSettings()
            return
        }
        // Share the downloaded APK through the FileProvider declared in the
        // manifest; Android 7+ forbids exposing file:// URIs to the installer.
        val path = updateDownloadPath
        val shareUri = if (path != null) {
            try {
                FileProvider.getUriForFile(this, "$packageName.fileprovider", File(path))
            } catch (error: Exception) {
                Log.e(TAG, "Could not share the downloaded APK", error)
                uri
            }
        } else {
            uri
        }
        try {
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(shareUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(intent)
        } catch (error: Exception) {
            Log.e(TAG, "Could not open the package installer", error)
            notifyDownload(
                "error",
                "Could not open the package installer. Open the downloaded APK from " +
                    "your Downloads notification.",
            )
        }
    }

    private fun openInstallPermissionSettings() {
        try {
            startActivity(
                Intent(
                    Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:$packageName"),
                ),
            )
        } catch (error: Exception) {
            try {
                startActivity(
                    Intent(
                        Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:$packageName"),
                    ),
                )
            } catch (fallback: Exception) {
                Log.w(TAG, "Could not open install permission settings", fallback)
            }
        }
    }

    private fun notifyDownload(state: String, message: String) {
        runOnUiThread {
            if (isFinishing || isDestroyed || !::webView.isInitialized) return@runOnUiThread
            val payload = JSONObject().put("state", state).put("message", message)
            val quoted = JSONObject.quote(payload.toString())
            webView.evaluateJavascript(
                "window.__downloadState && window.__downloadState(JSON.parse($quoted));",
                null,
            )
        }
    }

    @JavascriptInterface
    fun openReleasePage(url: String) {
        val target = url.ifBlank { RELEASES_URL }
        val parsed = Uri.parse(target)
        if (parsed.scheme != "https" || parsed.host != "github.com") return
        runOnUiThread {
            try {
                startActivity(
                    Intent(Intent.ACTION_VIEW, parsed)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                )
            } catch (error: Exception) {
                Log.w(TAG, "Could not open the release page", error)
            }
        }
    }

    private fun notifyPaused() {
        if (!pageLoaded) return
        webView.evaluateJavascript("window.__appPaused && window.__appPaused();", null)
    }

    private fun notifyResumed() {
        if (!pageLoaded) return
        webView.evaluateJavascript("window.__appResumed && window.__appResumed();", null)
    }

    override fun onStart() {
        super.onStart()
        notifyResumed()
    }

    override fun onStop() {
        notifyPaused()
        // Do not cancel an Auto Setup that is in the middle of a band reset just
        // because the screen locked. Normal backgrounding logs out cleanly so
        // the router never accumulates half-open admin sessions.
        if (!setupActive) {
            requestShutdown()
        }
        super.onStop()
    }

    override fun onDestroy() {
        if (wifiRequested) {
            try {
                connectivityManager.unregisterNetworkCallback(networkCallback)
            } catch (error: Exception) {
                Log.w(TAG, "Could not unregister the Wi-Fi callback", error)
            }
        }
        connectivityManager.bindProcessToNetwork(null)
        try {
            connectivityManager.unregisterNetworkCallback(updateNetworkCallback)
        } catch (error: Exception) {
            Log.w(TAG, "Could not unregister the internet callback", error)
        }
        unregisterDownloadReceiver()
        requestShutdown()
        webView.removeJavascriptInterface("AndroidBridge")
        webView.destroy()
        executor.shutdown()
        updateExecutor.shutdownNow()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        if (overlayOpen) {
            webView.evaluateJavascript(
                "window.__closeOverlay && window.__closeOverlay();",
                null,
            )
            return
        }
        super.onBackPressed()
    }
}
