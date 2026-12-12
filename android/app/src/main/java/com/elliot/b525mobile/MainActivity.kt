package com.elliot.b525mobile

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.os.Bundle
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
import org.json.JSONObject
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
    }

    private lateinit var webView: WebView
    private lateinit var connectivityManager: ConnectivityManager
    private val executor = Executors.newSingleThreadExecutor { runnable ->
        Thread(runnable, "b525-python").apply { isDaemon = true }
    }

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

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setBackgroundDrawable(ColorDrawable(Color.parseColor(BG_COLOR)))
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)

        connectivityManager = getSystemService(ConnectivityManager::class.java)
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
        applyInsets(root)

        // Initialize Python before the page's first bridge call. The executor is
        // single-threaded, so every call is queued behind this safely.
        executor.execute { initializePython() }

        requestWifiNetwork()
        webView.loadUrl(ASSET_URL)
    }

    private fun applyInsets(root: FrameLayout) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            // On older releases the platform's fitSystemWindows behavior keeps
            // the WebView clear of the status and navigation bars.
            return
        }
        window.setDecorFitsSystemWindows(false)
        root.setOnApplyWindowInsetsListener { _, insets ->
            val bars = insets.getInsets(
                WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout()
            )
            val ime = insets.getInsets(WindowInsets.Type.ime())
            webView.setPadding(
                bars.left,
                bars.top,
                bars.right,
                maxOf(bars.bottom, ime.bottom),
            )
            insets
        }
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
        requestShutdown()
        webView.removeJavascriptInterface("AndroidBridge")
        webView.destroy()
        executor.shutdown()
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
