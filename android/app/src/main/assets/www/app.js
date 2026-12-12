"use strict";

(function () {
  var SETUP_STEPS = [
    { id: "login", title: "Sign in to router" },
    { id: "check", title: "Check router configuration" },
    { id: "band", title: "Lock selected LTE band" },
    { id: "antenna", title: "Set preferred antenna" },
    { id: "dns", title: "Apply preferred DNS" },
    { id: "signal", title: "Read signal quality" }
  ];

  var POLL_INTERVAL = 6000;
  var SNAPSHOT_TIMEOUT = 95000;
  var FILTER_KEY = "b525.deviceFilters";
  var PRESET_KEY = "b525.autoSetupPreset";
  var DEFAULT_BAND_LABEL = "LTE FDD 1800 (B3)";
  var DEFAULT_ANTENNA = "External";
  var DEFAULT_DNS = "Auto (ISP)";
  var ANTENNA_PRESET_OPTIONS = ["External", "Internal", "Auto", "Mix"];
  var DNS_PRESET_OPTIONS = ["Auto (ISP)", "Cloudflare (1.1.1.1)", "Google (8.8.8.8)"];

  var state = {
    isDomReady: false,
    pythonReady: false,
    pythonError: null,
    booted: false,
    setupStarted: false,
    setupRunning: false,
    cancelling: false,
    setupPollFailures: 0,
    setupTimer: null,
    statusTimer: null,
    statusBusy: false,
    snapshotBusy: false,
    lastSnapshotAt: 0,
    appVisible: !document.hidden,
    wifiKnown: false,
    wifiConnected: false,
    offline: false,
    pollFailures: 0,
    pauseUntil: 0,
    lockoutUntil: 0,
    lockoutTimer: null,
    rebootTimer: null,
    rebootRetries: 0,
    actionBusy: false,
    snapshot: null,
    settings: null,
    appVersion: "",
    update: null,
    updateChecking: false,
    bandOptions: [],
    bandDirty: false,
    filters: loadFilters(),
    netBannerSource: null,
    confirmResolver: null,
    toastTimer: null
  };

  var callCounter = 0;
  var pendingCalls = new Map();

  function $(id) {
    return document.getElementById(id);
  }

  function sleep(ms) {
    return new Promise(function (resolve) {
      setTimeout(resolve, ms);
    });
  }

  function clamp(value, low, high) {
    return Math.max(low, Math.min(high, value));
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      if (ch === "&") return "&amp;";
      if (ch === "<") return "&lt;";
      if (ch === ">") return "&gt;";
      if (ch === '"') return "&quot;";
      return "&#39;";
    });
  }

  function toNumber(value) {
    if (value === null || value === undefined || value === "") return null;
    var number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function clockSeconds() {
    var date = new Date();
    return [date.getHours(), date.getMinutes(), date.getSeconds()]
      .map(function (part) {
        return String(part).padStart(2, "0");
      })
      .join(":");
  }

  function loadFilters() {
    var filters = { wifi: true, wired: true };
    try {
      var raw = localStorage.getItem(FILTER_KEY);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          filters.wifi = parsed.wifi !== false;
          filters.wired = parsed.wired !== false;
        }
      }
    } catch (error) {
      // localStorage can be unavailable; defaults are fine.
    }
    return filters;
  }

  function saveFilters() {
    try {
      localStorage.setItem(FILTER_KEY, JSON.stringify(state.filters));
    } catch (error) {
      // Ignore storage failures.
    }
  }

  // -------------------------------------------------------------- auto setup preset
  function defaultAutoSetupPreset() {
    return { band: DEFAULT_BAND_LABEL, antenna: DEFAULT_ANTENNA, dns: DEFAULT_DNS };
  }

  function loadAutoSetupPreset() {
    var preset = defaultAutoSetupPreset();
    try {
      var raw = localStorage.getItem(PRESET_KEY);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          if (typeof parsed.band === "string" && parsed.band) preset.band = parsed.band;
          if (typeof parsed.antenna === "string" && parsed.antenna) preset.antenna = parsed.antenna;
          if (typeof parsed.dns === "string" && parsed.dns) preset.dns = parsed.dns;
        }
      }
    } catch (error) {
      // Ignore invalid stored presets.
    }
    return preset;
  }

  function saveAutoSetupPreset(preset) {
    try {
      localStorage.setItem(
        PRESET_KEY,
        JSON.stringify({ band: preset.band, antenna: preset.antenna, dns: preset.dns })
      );
    } catch (error) {
      // Ignore storage failures.
    }
  }

  function bandOptionEntries() {
    var entries = [];
    var seen = {};
    (state.bandOptions || []).forEach(function (option) {
      var label = option.label || option.code;
      if (seen[label]) return;
      seen[label] = true;
      entries.push({ label: label, value: label });
    });
    if (!seen[DEFAULT_BAND_LABEL]) {
      entries.unshift({ label: DEFAULT_BAND_LABEL, value: DEFAULT_BAND_LABEL });
    }
    return entries;
  }

  // -------------------------------------------------------------- bridge calls
  function hasBridge() {
    return (
      typeof window.AndroidBridge !== "undefined" &&
      window.AndroidBridge &&
      typeof window.AndroidBridge.call === "function"
    );
  }

  function callPython(action, payload, timeoutMs) {
    return new Promise(function (resolve, reject) {
      if (!hasBridge()) {
        reject(new Error("The Android bridge is unavailable. Reopen B525 Mobile."));
        return;
      }
      var callbackId = "req" + (++callCounter) + "-" + Date.now();
      var timer = setTimeout(function () {
        if (pendingCalls.delete(callbackId)) {
          reject(
            new Error(
              "The router took too long to respond. Check the Wi-Fi connection and try again."
            )
          );
        }
      }, timeoutMs || 60000);
      pendingCalls.set(callbackId, { resolve: resolve, reject: reject, timer: timer });
      try {
        window.AndroidBridge.call(action, JSON.stringify(payload || {}), callbackId);
      } catch (error) {
        pendingCalls.delete(callbackId);
        clearTimeout(timer);
        reject(error);
      }
    });
  }

  window.__bridgeResult = function (callbackId, response) {
    var item = pendingCalls.get(callbackId);
    if (!item) return;
    pendingCalls.delete(callbackId);
    clearTimeout(item.timer);
    var data = response;
    if (typeof data === "string") {
      try {
        data = JSON.parse(data);
      } catch (error) {
        data = { ok: false, error: "The app bridge returned an invalid response.", code: "APP" };
      }
    }
    if (!data || typeof data !== "object") {
      data = { ok: false, error: "The app bridge returned no response.", code: "APP" };
    }
    item.resolve(data);
  };

  function failFrom(response, fallback) {
    var error = new Error((response && response.error) || fallback || "The router request failed.");
    error.code = response && response.code ? String(response.code) : "";
    return error;
  }

  function isAuthCode(code) {
    return ["108001", "108006", "108010"].indexOf(String(code || "")) !== -1;
  }

  function noteAuthFailure(code, message) {
    var normalized = String(code || "");
    if (!isAuthCode(normalized)) return false;
    stopStatusPolling();
    state.offline = true;
    if (normalized === "108010") {
      state.lockoutUntil = Date.now() + 5 * 60 * 1000;
      clearTimeout(state.lockoutTimer);
      state.lockoutTimer = setTimeout(function () {
        updateSetupButtons();
      }, 5 * 60 * 1000);
      toast(
        "The router is temporarily locked after repeated sign-ins. Wait five minutes before trying again.",
        "error"
      );
    } else {
      toast(
        message ||
          "The router rejected the admin password. Open settings and check the password.",
        "error"
      );
    }
    updateConnectionPill();
    updateSetupButtons();
    return true;
  }

  // -------------------------------------------------------------- native events
  window.__pythonState = function (info) {
    if (info && typeof info === "object") {
      state.pythonReady = !!info.ready;
      state.pythonError = info.error || null;
    }
  };

  window.__wifiState = function (connected) {
    var wasKnown = state.wifiKnown;
    var wasConnected = state.wifiConnected;
    state.wifiKnown = true;
    state.wifiConnected = !!connected;
    if (!state.isDomReady) return;
    renderWifiUi();
    if (!connected) {
      stopStatusPolling();
      state.offline = true;
      updateConnectionPill();
      return;
    }
    if (wasKnown && !wasConnected && state.booted) {
      toast("Connected to the router's Wi-Fi.", "success");
    }
    if (state.setupRunning) {
      if (!state.setupTimer) scheduleSetupPoll(600);
      return;
    }
    if (state.booted && !state.actionBusy && Date.now() >= state.lockoutUntil) {
      var refresh = Date.now() - state.lastSnapshotAt > 10000;
      if (refresh) {
        refreshSnapshot({ quiet: true }).then(function (ok) {
          if (ok) startStatusPolling();
        });
      } else {
        startStatusPolling();
      }
    }
  };

  window.__appPaused = function () {
    pauseUi();
  };

  window.__appResumed = function () {
    resumeUi();
  };

  window.__closeOverlay = function () {
    if ($("confirmOverlay").classList.contains("open")) {
      settleConfirm(false);
    } else if ($("settingsOverlay").classList.contains("open")) {
      closeSettings();
    } else if ($("presetOverlay").classList.contains("open")) {
      closePreset();
    }
  };

  // -------------------------------------------------------------- boot
  async function pingPython() {
    if (!hasBridge()) {
      throw new Error("The app bridge is unavailable. Reopen B525 Mobile.");
    }
    var lastError = null;
    for (var attempt = 0; attempt < 2; attempt++) {
      try {
        var result = await callPython("ping", {}, 75000);
        if (result && result.ok) return result;
        lastError = failFrom(result, "The router engine did not start.");
        if (result && result.code === "APP") break;
      } catch (error) {
        lastError = error;
      }
      await sleep(800);
    }
    throw lastError || new Error("The router engine did not start.");
  }

  async function waitFor(predicate, timeoutMs) {
    var started = Date.now();
    while (!predicate() && Date.now() - started < timeoutMs) {
      await sleep(150);
    }
    return predicate();
  }

  async function boot() {
    state.isDomReady = true;
    bindEvents();
    renderStaticSteps();
    renderFilters();
    updateConnectionPill();
    syncWifiFromNative();

    try {
      await pingPython();
    } catch (error) {
      showSplashError(error.message || String(error));
      return;
    }

    state.pythonReady = true;
    hideSplash();
    state.appVersion = readAppVersion();
    updateVersionLabel();
    requestUpdateCheck(true);
    syncWifiFromNative();
    await waitFor(function () {
      return state.wifiKnown;
    }, 2500);
    state.booted = true;
    updateSetupButtons();
    updateConnectionPill();
    if (state.wifiConnected) {
      refreshSnapshot({ quiet: true }).then(function (ok) {
        if (ok) startStatusPolling();
        else startStatusPolling();
      });
    } else {
      setSetupIdleMessage("Connect to the router's Wi-Fi to start.");
    }
  }

  function hideSplash() {
    $("splash").classList.add("hidden");
  }

  function showSplashError(message) {
    $("splashText").textContent = message;
    $("splashSpinner").classList.add("hidden");
    $("splashRetry").classList.remove("hidden");
  }

  function syncWifiFromNative() {
    try {
      if (!hasBridge() || typeof window.AndroidBridge.wifiState !== "function") return;
      var raw = window.AndroidBridge.wifiState();
      var info = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (info && typeof info.known === "boolean") state.wifiKnown = info.known;
      if (info && typeof info.connected === "boolean") state.wifiConnected = info.connected;
    } catch (error) {
      // Fall through with the current state.
    }
    if (state.isDomReady) renderWifiUi();
  }

  // -------------------------------------------------------------- setup flow
  function nativeSetupActive(active) {
    try {
      if (window.AndroidBridge && typeof window.AndroidBridge.setSetupActive === "function") {
        window.AndroidBridge.setSetupActive(!!active);
      }
    } catch (error) {
      // Lifecycle hint only.
    }
  }

  function staticJob(running) {
    return {
      running: !!running,
      ok: null,
      progress: 0,
      started: null,
      finished: null,
      message: "",
      steps: SETUP_STEPS.map(function (step, index) {
        return {
          id: step.id,
          title: step.title,
          state: running && index === 0 ? "running" : "pending"
        };
      })
    };
  }

  function renderStaticSteps() {
    renderSteps(
      SETUP_STEPS.map(function (step) {
        return { id: step.id, title: step.title, state: "pending" };
      })
    );
  }

  function normalizeStepState(value) {
    var text = String(value || "");
    if (["pending", "running", "reconnecting", "done", "error", "skipped"].indexOf(text) !== -1) {
      return text;
    }
    return "pending";
  }

  function renderSteps(steps) {
    var list = $("setupSteps");
    if (!list) return;
    list.innerHTML = "";
    var source = Array.isArray(steps) && steps.length ? steps : staticJob(false).steps;
    source.forEach(function (step, index) {
      var stepState = normalizeStepState(step.state);
      var item = document.createElement("li");
      item.className = "step " + (stepState === "pending" ? "" : stepState);
      var dot = document.createElement("span");
      dot.className = "step-dot " + stepState;
      if (stepState === "done") dot.textContent = "✓";
      else if (stepState === "error") dot.textContent = "!";
      else if (stepState === "skipped") dot.textContent = "–";
      else if (stepState === "pending") dot.textContent = String(index + 1);

      var body = document.createElement("div");
      body.className = "step-body";
      var title = document.createElement("div");
      title.className = "step-title";
      title.textContent = step.title || (SETUP_STEPS[index] && SETUP_STEPS[index].title) || "Setup step";
      body.appendChild(title);

      item.appendChild(dot);
      item.appendChild(body);
      list.appendChild(item);
    });
  }

  function renderJob(job) {
    job = job || {};
    var steps =
      Array.isArray(job.steps) && job.steps.length ? job.steps : staticJob(false).steps;
    renderSteps(steps);

    var progress = clamp(Math.round(Number(job.progress) || 0), 0, 100);
    var bar = $("setupBar");
    bar.style.width = progress + "%";
    bar.classList.toggle("error", job.ok === false && !job.running);

    var label = "Not started";
    if (job.running) label = progress + "% complete";
    else if (job.ok === true) label = "Complete";
    else if (job.ok === false) {
      label = job.error_code === "CANCEL" ? "Cancelled" : "Needs attention";
    }
    $("setupProgressLabel").textContent = label;

    if (job.started && job.finished) {
      $("setupTiming").textContent = job.started + " – " + job.finished;
    } else if (job.started) {
      $("setupTiming").textContent = "Started " + job.started;
    } else {
      $("setupTiming").textContent = "";
    }

    if (job.message) {
      $("setupMessage").textContent = job.message;
    }

    var errorText = job.error && job.error_code !== "CANCEL" ? job.error : "";
    var errorBox = $("setupError");
    errorBox.classList.toggle("hidden", !errorText);
    errorBox.textContent = errorText;
    syncSetupBanner(job);
    updateConnectionPill();
  }

  function syncSetupBanner(job) {
    var reconnect = null;
    if (job && Array.isArray(job.steps)) {
      for (var index = 0; index < job.steps.length; index++) {
        if (normalizeStepState(job.steps[index].state) === "reconnecting") {
          reconnect = job.steps[index];
          break;
        }
      }
    }
    if (job && job.running && reconnect) {
      showNetBanner(
        "setup",
        "Router reconnecting to network... waiting",
        reconnect.detail || "The router is restarting its radio. Setup will resume automatically.",
        true
      );
    } else {
      hideNetBanner("setup");
    }
  }

  function setSetupIdleMessage(message) {
    if (!state.setupRunning) $("setupMessage").textContent = message;
  }

  function hideSetupError() {
    $("setupError").classList.add("hidden");
    $("setupError").textContent = "";
  }

  async function startSetup() {
    if (state.setupRunning || !state.pythonReady) return;
    if (state.actionBusy) {
      toast("Wait for the current router action to finish.", "warn");
      return;
    }
    if (state.wifiKnown && !state.wifiConnected) {
      setSetupIdleMessage("Connect to the router's Wi-Fi to start Auto Setup.");
      toast("Connect to the router's Wi-Fi first.", "warn");
      return;
    }
    if (Date.now() < state.lockoutUntil) {
      toast("The router is temporarily locked. Wait a few minutes before trying again.", "warn");
      return;
    }
    if (Date.now() < state.pauseUntil) {
      toast("The router is still restarting.", "warn");
      return;
    }

    state.setupStarted = true;
    state.setupRunning = true;
    state.cancelling = false;
    state.setupPollFailures = 0;
    var cancelButton = $("cancelBtn");
    cancelButton.textContent = "Cancel";
    cancelButton.disabled = false;
    nativeSetupActive(true);
    hideSetupError();

    var initial = staticJob(true);
    initial.message = "Starting setup...";
    renderJob(initial);
    updateSetupButtons();

    try {
      var result = await callPython("setup_start", { preset: loadAutoSetupPreset() }, 30000);
      if (!result.ok) throw failFrom(result, "Auto Setup could not start.");
      if (result.job) renderJob(result.job);
      scheduleSetupPoll();
    } catch (error) {
      state.setupRunning = false;
      state.cancelling = false;
      nativeSetupActive(false);
      var failed = staticJob(false);
      failed.ok = false;
      failed.message = error.message;
      failed.error = error.message;
      failed.error_code = error.code || "APP";
      renderJob(failed);
      toast(error.message || "Auto Setup could not start.", "error");
      updateSetupButtons();
    }
  }

  function scheduleSetupPoll(delay) {
    clearTimeout(state.setupTimer);
    state.setupTimer = setTimeout(pollSetup, delay == null ? 900 : delay);
  }

  async function pollSetup() {
    state.setupTimer = null;
    if (!state.setupRunning || !state.appVisible) return;
    try {
      var result = await callPython("setup_status", {}, 25000);
      if (!result.ok) throw failFrom(result, "Could not read the setup progress.");
      if (!state.setupRunning) return;
      state.setupPollFailures = 0;
      var job = result.job || {};
      renderJob(job);
      if (job.running) {
        scheduleSetupPoll(900);
      } else {
        finishSetup(job);
      }
    } catch (error) {
      state.setupPollFailures += 1;
      if (state.setupPollFailures <= 4) {
        showNetBanner(
          "setup",
          "Router reconnecting to network... waiting",
          "The router is restarting its radio. Setup will resume automatically.",
          true
        );
        scheduleSetupPoll(1800);
      } else {
        state.setupRunning = false;
        state.cancelling = false;
        nativeSetupActive(false);
        var failed = staticJob(false);
        failed.ok = false;
        failed.progress = 0;
        failed.message = "Lost contact with Auto Setup.";
        failed.error = error.message;
        failed.error_code = "APP";
        renderJob(failed);
        toast(error.message || "Lost contact with Auto Setup.", "error");
        updateSetupButtons();
      }
    }
  }

  function finishSetup(job) {
    clearTimeout(state.setupTimer);
    state.setupTimer = null;
    state.setupRunning = false;
    state.cancelling = false;
    state.setupPollFailures = 0;
    nativeSetupActive(false);
    renderJob(job || {});
    updateSetupButtons();

    var succeeded = !!(job && job.ok);
    if (succeeded) {
      hideNetBanner("setup");
      state.offline = false;
      toast("Auto Setup complete. Configuration applied.", "success");
      updateConnectionPill();
      refreshAfterSetup(0);
      return;
    }

    var cancelled = job && job.error_code === "CANCEL";
    var code = String((job && job.error_code) || "");
    hideNetBanner("setup");
    state.offline = true;
    if (!cancelled) {
      if (code === "108010") {
        state.lockoutUntil = Date.now() + 5 * 60 * 1000;
        clearTimeout(state.lockoutTimer);
        state.lockoutTimer = setTimeout(function () {
          updateSetupButtons();
        }, 5 * 60 * 1000);
        toast(
          "The router locked sign-ins after too many attempts. Wait five minutes before trying again.",
          "error"
        );
      } else if (isAuthCode(code)) {
        toast("The router rejected the admin password. Open settings and check it.", "error");
      } else {
        toast((job && job.error) || "Auto Setup failed.", "error");
      }
    }
    updateConnectionPill();
    updateSetupButtons();
    if (!cancelled && ["NETWORK", "108006", "108010", "CANCEL"].indexOf(code) === -1) {
      // The session usually still works when a band/antenna confirmation was
      // the only problem, so fetch the current live data once.
      refreshSnapshot({ quiet: true }).then(function (ok) {
        if (ok) startStatusPolling();
      });
    }
  }

  async function refreshAfterSetup(attempt) {
    var ok = await refreshSnapshot({ quiet: true });
    if (ok) {
      startStatusPolling();
      return;
    }
    if (attempt < 2 && state.wifiConnected && !state.setupRunning) {
      setTimeout(function () {
        refreshAfterSetup(attempt + 1);
      }, 6000);
    }
  }

  async function cancelSetup() {
    if (!state.setupRunning) return;
    state.cancelling = true;
    var button = $("cancelBtn");
    button.disabled = true;
    button.textContent = "Cancelling...";
    try {
      await callPython("setup_cancel", {}, 15000);
    } catch (error) {
      toast(error.message || "Could not cancel setup.", "error");
    }
    scheduleSetupPoll(500);
  }

  // -------------------------------------------------------------- live data
  function canPollRouter() {
    return (
      state.pythonReady &&
      state.booted &&
      state.appVisible &&
      state.wifiConnected &&
      !state.setupRunning &&
      !state.actionBusy &&
      Date.now() >= state.pauseUntil &&
      Date.now() >= state.lockoutUntil
    );
  }

  function startStatusPolling() {
    stopStatusPolling();
    if (!canPollRouter()) return;
    refreshStatus();
    state.statusTimer = setInterval(function () {
      if (canPollRouter()) refreshStatus();
    }, POLL_INTERVAL);
  }

  function stopStatusPolling() {
    if (state.statusTimer) {
      clearInterval(state.statusTimer);
      state.statusTimer = null;
    }
  }

  async function refreshStatus() {
    if (state.statusBusy || !canPollRouter()) return;
    state.statusBusy = true;
    try {
      var result = await callPython("status", {}, 26000);
      if (!result.ok) {
        if (noteAuthFailure(result.code, result.error)) return;
        throw failFrom(result, "The router did not respond.");
      }
      state.pollFailures = 0;
      state.offline = false;
      applyStatus(result);
      hideNetBanner("status");
      updateConnectionPill();
    } catch (error) {
      state.pollFailures += 1;
      state.offline = true;
      updateConnectionPill();
      if (state.pollFailures >= 2 && state.wifiConnected && !state.setupRunning) {
        showNetBanner(
          "status",
          "Router not responding",
          "Retrying automatically. Check the router's power and the phone's Wi-Fi connection.",
          true
        );
      }
    } finally {
      state.statusBusy = false;
    }
  }

  async function refreshSnapshot(options) {
    options = options || {};
    if (!state.pythonReady || state.snapshotBusy || state.setupRunning) return false;
    if (state.wifiKnown && !state.wifiConnected) {
      renderWifiUi();
      return false;
    }
    if (Date.now() < state.pauseUntil) return false;

    state.snapshotBusy = true;
    var refreshButton = $("refreshDevices");
    if (refreshButton) refreshButton.classList.add("spinning");
    try {
      var result = await callPython("snapshot", {}, SNAPSHOT_TIMEOUT);
      if (!result.ok) {
        if (noteAuthFailure(result.code, result.error)) return false;
        throw failFrom(result, "Could not read the router.");
      }
      state.snapshot = result;
      state.lastSnapshotAt = Date.now();
      state.offline = false;
      state.pollFailures = 0;
      applySnapshot(result);
      hideNetBanner("status");
      updateConnectionPill();
      return true;
    } catch (error) {
      state.offline = true;
      updateConnectionPill();
      if (!options.quiet) toast(error.message || "Could not read router data.", "error");
      if (state.wifiConnected) {
        showNetBanner(
          "status",
          "Router not responding",
          "Check the router's power and the phone's Wi-Fi connection, then refresh.",
          true
        );
      }
      return false;
    } finally {
      state.snapshotBusy = false;
      if (refreshButton) refreshButton.classList.remove("spinning");
    }
  }

  function applyStatus(payload) {
    if (!payload || typeof payload !== "object") return;
    renderSignal(payload.signal || {}, payload.monitoring || {});
    $("updatedAt").textContent = "Updated " + (payload.updated || clockSeconds());
  }

  function applySnapshot(payload) {
    applyStatus({
      signal: payload.signal || {},
      monitoring: payload.monitoring || {},
      updated: payload.updated
    });

    var model = payload.model || "Huawei B525";
    var firmware = payload.firmware ? " · " + payload.firmware : " · LTE router";
    $("modelLine").textContent = model + firmware;

    state.bandOptions = Array.isArray(payload.band_options) ? payload.band_options : [];
    var bandChoices = state.bandOptions.map(function (option) {
      return { value: option.code, label: option.label };
    });
    if (!state.bandDirty) {
      populateOptions($("bandSelect"), bandChoices, payload.band_code);
    }
    var activeBand = null;
    for (var index = 0; index < state.bandOptions.length; index++) {
      if (String(state.bandOptions[index].code) === String(payload.band_code)) {
        activeBand = state.bandOptions[index];
        break;
      }
    }
    var bandCurrent = $("bandCurrent");
    bandCurrent.textContent = activeBand ? shortBand(activeBand.label) : payload.band_code || "—";
    bandCurrent.title = activeBand ? activeBand.label : "";

    var antennaOptions = Array.isArray(payload.antenna_options)
      ? payload.antenna_options.map(function (option) {
          return { value: String(option.value), label: option.label };
        })
      : [];
    var antennaValue = "";
    if (payload.antenna_set !== null && payload.antenna_set !== undefined) {
      antennaValue = String(payload.antenna_set);
    } else if (payload.antenna_external === true) {
      antennaValue = "1";
    } else if (payload.antenna_external === false) {
      antennaValue = "2";
    }
    populateOptions($("antennaSelect"), antennaOptions, antennaValue);
    var antennaLabel = "—";
    for (var antennaIndex = 0; antennaIndex < antennaOptions.length; antennaIndex++) {
      if (antennaOptions[antennaIndex].value === antennaValue) {
        antennaLabel = antennaOptions[antennaIndex].label;
        break;
      }
    }
    $("antennaCurrent").textContent = antennaLabel;

    var dnsOptions = Array.isArray(payload.dns_options)
      ? payload.dns_options.map(function (provider) {
          return { value: provider, label: provider };
        })
      : [];
    var dnsProvider = payload.dns_provider || "Auto (ISP)";
    populateOptions($("dnsSelect"), dnsOptions, dnsProvider);
    $("dnsCurrent").textContent = dnsProvider;

    var devices = payload.devices || {};
    var hosts = Array.isArray(payload.hosts) ? payload.hosts : [];
    var wifiCount =
      devices.wireless !== null && devices.wireless !== undefined
        ? Number(devices.wireless)
        : hosts.filter(function (host) {
            return host.kind !== "wired";
          }).length;
    var wiredCount =
      devices.wired !== null && devices.wired !== undefined
        ? Number(devices.wired)
        : hosts.filter(function (host) {
            return host.kind === "wired";
          }).length;
    $("wifiCount").textContent = Number.isFinite(wifiCount) ? wifiCount : 0;
    $("wiredCount").textContent = Number.isFinite(wiredCount) ? wiredCount : 0;
    renderHosts(hosts);
  }

  function populateOptions(select, options, selectedValue) {
    if (!select || !Array.isArray(options) || !options.length) return;
    select.innerHTML = "";
    options.forEach(function (option) {
      var element = document.createElement("option");
      element.value = String(option.value);
      element.textContent = option.label;
      select.appendChild(element);
    });
    var desired = selectedValue === null || selectedValue === undefined ? "" : String(selectedValue);
    var matched = false;
    for (var index = 0; index < select.options.length; index++) {
      if (select.options[index].value === desired) {
        select.selectedIndex = index;
        matched = true;
        break;
      }
    }
    if (!matched) select.selectedIndex = 0;
  }

  function shortBand(label) {
    var text = String(label || "");
    var match = text.match(/\((B\d+)\)/);
    if (match) return match[1];
    if (text.length > 16) return text.slice(0, 15) + "…";
    return text || "—";
  }

  function deriveBars(rsrp) {
    if (rsrp === null) return 0;
    if (rsrp >= -85) return 5;
    if (rsrp >= -95) return 4;
    if (rsrp >= -105) return 3;
    if (rsrp >= -115) return 2;
    return 1;
  }

  function setMetric(key, value, goodThreshold, fairThreshold, minimum, maximum) {
    var hasValue = value !== null && Number.isFinite(value);
    var qualityElement = $(key + "Quality");
    var valueElement = $(key + "Value");
    var meterElement = $(key + "Meter");

    valueElement.textContent = hasValue ? String(Math.round(value)) : "—";
    var quality = "none";
    var qualityText = "No data";
    if (hasValue) {
      if (value >= goodThreshold) {
        quality = "good";
        qualityText = "Strong";
      } else if (value >= fairThreshold) {
        quality = "fair";
        qualityText = "Fair";
      } else {
        quality = "weak";
        qualityText = "Weak";
      }
    }
    qualityElement.className = "quality " + quality;
    qualityElement.textContent = qualityText;
    meterElement.className = "fill " + quality;
    var percentage = hasValue ? clamp(((value - minimum) / (maximum - minimum)) * 100, 0, 100) : 0;
    meterElement.style.width = percentage + "%";
  }

  function renderSignal(signal, monitoring) {
    signal = signal || {};
    monitoring = monitoring || {};
    var rsrp = toNumber(signal.rsrp);
    var rssi = toNumber(signal.rssi);
    var sinr = toNumber(signal.sinr);
    var rsrq = toNumber(signal.rsrq);

    setMetric("rsrp", rsrp, -85, -100, -140, -44);
    setMetric("rssi", rssi, -65, -75, -113, -51);
    setMetric("sinr", sinr, 12, 0, -20, 30);
    setMetric("rsrq", rsrq, -10, -15, -20, -3);

    var bars = toNumber(monitoring.signal_icon);
    if (bars === null || bars <= 0) bars = deriveBars(rsrp);
    bars = clamp(Math.round(bars), 0, 5);
    var spans = $("signalBars").children;
    for (var index = 0; index < spans.length; index++) {
      spans[index].classList.toggle("on", index < bars);
    }
    $("signalCaption").textContent = bars > 0 ? bars + " of 5 bars" : "Waiting for signal";

    var networkType = monitoring.network_type_ex ? String(monitoring.network_type_ex) : "";
    var hasSignal = bars > 0 || rsrp !== null;
    var badge = $("networkBadge");
    badge.classList.remove("plus", "idle");
    if (!hasSignal) {
      badge.textContent = "—";
      badge.classList.add("idle");
    } else if (networkType === "1011") {
      badge.textContent = "4G+";
      badge.classList.add("plus");
    } else {
      badge.textContent = "4G";
    }

    var band = toNumber(signal.band);
    var pci = signal.pci === null || signal.pci === undefined || signal.pci === "" ? "—" : String(signal.pci);
    var cellId =
      signal.cell_id === null || signal.cell_id === undefined || signal.cell_id === ""
        ? "—"
        : String(signal.cell_id);
    $("servingBand").textContent = band === null ? "—" : "B" + Math.round(band);
    $("servingPci").textContent = pci;
    $("servingPci").title = pci;
    $("servingCellId").textContent = cellId;
    $("servingCellId").title = cellId;
  }

  // -------------------------------------------------------------- devices
  function renderFilters() {
    var wifiOn = !!state.filters.wifi;
    var wiredOn = !!state.filters.wired;
    var wifiToggle = $("wifiToggle");
    var wiredToggle = $("wiredToggle");
    wifiToggle.classList.toggle("on", wifiOn);
    wifiToggle.classList.toggle("off", !wifiOn);
    wifiToggle.setAttribute("aria-pressed", wifiOn ? "true" : "false");
    wiredToggle.classList.toggle("on", wiredOn);
    wiredToggle.classList.toggle("off", !wiredOn);
    wiredToggle.setAttribute("aria-pressed", wiredOn ? "true" : "false");
  }

  function renderHosts(hosts) {
    var list = $("hostList");
    if (!list) return;
    list.innerHTML = "";
    if (!Array.isArray(hosts) || !hosts.length) {
      list.innerHTML = '<div class="empty-state">No devices are connected right now.</div>';
      return;
    }

    var wifiHosts = hosts.filter(function (host) {
      return host.kind !== "wired";
    });
    var wiredHosts = hosts.filter(function (host) {
      return host.kind === "wired";
    });
    var groups = 0;

    function addGroup(kind, label, entries) {
      if (!entries.length) return;
      var groupLabel = document.createElement("div");
      groupLabel.className = "host-group-label";
      groupLabel.textContent = label + " · " + entries.length;
      list.appendChild(groupLabel);
      entries.forEach(function (host) {
        list.appendChild(renderHost(host, kind));
      });
      groups += 1;
    }

    if (state.filters.wifi) addGroup("wifi", "Wi-Fi", wifiHosts);
    if (state.filters.wired) addGroup("wired", "Wired", wiredHosts);

    if (!groups) {
      list.innerHTML = '<div class="empty-state">Both device lists are hidden.</div>';
    }
  }

  function renderHost(host, kind) {
    var row = document.createElement("div");
    row.className = "host";

    var name = host.name || "Unknown device";
    var avatar = document.createElement("div");
    avatar.className = "host-avatar" + (kind === "wired" ? " wired" : "");
    avatar.textContent = (name.trim().charAt(0) || "?").toUpperCase();

    var body = document.createElement("div");
    body.className = "host-body";
    var nameElement = document.createElement("div");
    nameElement.className = "host-name";
    nameElement.textContent = name;
    nameElement.title = name;
    var metaParts = [];
    if (host.ip && host.ip !== "—") metaParts.push(host.ip);
    if (host.mac && host.mac !== "—") metaParts.push(host.mac);
    var metaElement = document.createElement("div");
    metaElement.className = "host-meta";
    metaElement.textContent = metaParts.join(" · ") || "No address reported";
    metaElement.title = metaElement.textContent;
    body.appendChild(nameElement);
    body.appendChild(metaElement);

    var badge = document.createElement("span");
    badge.className = "host-kind" + (kind === "wired" ? " wired" : "");
    badge.textContent = kind === "wired" ? "Wired" : "Wi-Fi";

    row.appendChild(avatar);
    row.appendChild(body);
    row.appendChild(badge);
    return row;
  }

  function toggleFilter(kind) {
    if (kind !== "wifi" && kind !== "wired") return;
    state.filters[kind] = !state.filters[kind];
    saveFilters();
    renderFilters();
    if (state.snapshot) {
      renderHosts(Array.isArray(state.snapshot.hosts) ? state.snapshot.hosts : []);
    }
  }

  // -------------------------------------------------------------- manual actions
  async function applyBand() {
    if (state.setupRunning || state.actionBusy) return;
    var select = $("bandSelect");
    var code = select.value;
    if (!code) {
      toast("Choose an LTE band first.", "warn");
      return;
    }
    var option = null;
    for (var index = 0; index < state.bandOptions.length; index++) {
      if (String(state.bandOptions[index].code) === String(code)) {
        option = state.bandOptions[index];
        break;
      }
    }
    var label = option ? option.label : code;
    var confirmed = await askConfirm(
      "Change LTE band?",
      'Lock "' + label + '"? The LTE radio restarts and the connection may drop for a few seconds.',
      "Apply band",
      false
    );
    if (!confirmed) return;

    var button = $("bandApply");
    state.actionBusy = true;
    updateSetupButtons();
    setButtonBusy(button, true, "Applying...", "Apply band");
    showNetBanner(
      "action",
      "Applying LTE band",
      "The router may briefly disappear while its radio restarts.",
      true
    );
    try {
      var result = await callPython("set_band", { code: code }, 100000);
      if (!result.ok) throw failFrom(result, "The LTE band was not applied.");
      state.bandDirty = false;
      if (result.status) applyStatus(result.status);
      var applied = result.result && result.result.applied;
      toast(applied ? "LTE band applied." : "That LTE band is already active.", "success");
      hideNetBanner("action");
      await refreshSnapshot({ quiet: true });
    } catch (error) {
      hideNetBanner("action");
      if (!noteAuthFailure(error.code, error.message)) {
        toast(error.message || "The LTE band was not applied.", "error");
      }
    } finally {
      state.actionBusy = false;
      setButtonBusy(button, false, "Applying...", "Apply band");
      updateSetupButtons();
      updateConnectionPill();
    }
  }

  async function applyAntenna() {
    if (state.setupRunning || state.actionBusy) return;
    var select = $("antennaSelect");
    var value = Number(select.value);
    if (!Number.isFinite(value)) {
      toast("Choose an antenna mode first.", "warn");
      return;
    }
    var label = select.options[select.selectedIndex] ? select.options[select.selectedIndex].textContent : "Antenna";
    var button = $("antennaApply");
    state.actionBusy = true;
    updateSetupButtons();
    setButtonBusy(button, true, "Applying...", "Apply antenna");
    showNetBanner("action", "Applying antenna setting", "The router is applying the selected antenna ports.", true);
    try {
      var result = await callPython("set_antenna", { value: value }, 65000);
      if (!result.ok) throw failFrom(result, "The antenna setting was not applied.");
      toast("Antenna mode set to " + label + ".", "success");
      hideNetBanner("action");
      await refreshSnapshot({ quiet: true });
    } catch (error) {
      hideNetBanner("action");
      if (!noteAuthFailure(error.code, error.message)) {
        toast(error.message || "The antenna setting was not applied.", "error");
      }
    } finally {
      state.actionBusy = false;
      setButtonBusy(button, false, "Applying...", "Apply antenna");
      updateSetupButtons();
      updateConnectionPill();
    }
  }

  async function applyDns() {
    if (state.setupRunning || state.actionBusy) return;
    var provider = $("dnsSelect").value;
    if (!provider) {
      toast("Choose a DNS provider first.", "warn");
      return;
    }
    var button = $("dnsApply");
    state.actionBusy = true;
    updateSetupButtons();
    setButtonBusy(button, true, "Applying...", "Apply DNS");
    showNetBanner("action", "Applying DNS setting", "The internet connection may blip for a moment.", true);
    try {
      var result = await callPython("set_dns", { provider: provider }, 80000);
      if (!result.ok) throw failFrom(result, "The DNS setting was not applied.");
      toast("DNS provider set to " + provider + ".", "success");
      hideNetBanner("action");
      await refreshSnapshot({ quiet: true });
    } catch (error) {
      hideNetBanner("action");
      if (!noteAuthFailure(error.code, error.message)) {
        toast(error.message || "The DNS setting was not applied.", "error");
      }
    } finally {
      state.actionBusy = false;
      setButtonBusy(button, false, "Applying...", "Apply DNS");
      updateSetupButtons();
      updateConnectionPill();
    }
  }

  async function refreshDevices() {
    if (state.setupRunning || state.actionBusy || !state.pythonReady) return;
    if (state.wifiKnown && !state.wifiConnected) {
      renderWifiUi();
      toast("Connect to the router's Wi-Fi first.", "warn");
      return;
    }
    var ok = await refreshSnapshot({ quiet: false });
    if (ok) startStatusPolling();
  }

  // -------------------------------------------------------------- updates
  function readAppVersion() {
    try {
      if (hasBridge() && typeof window.AndroidBridge.appVersion === "function") {
        return String(window.AndroidBridge.appVersion() || "");
      }
    } catch (error) {
      // The version label is optional.
    }
    return "";
  }

  function currentVersion() {
    if (state.update && state.update.current) return String(state.update.current);
    return state.appVersion || "";
  }

  function setUpdateStatus(text, kind) {
    var element = $("updateStatus");
    if (!element) return;
    element.textContent = text || "";
    element.className = "update-status" + (kind ? " " + kind : "");
  }

  function updateVersionLabel() {
    var version = currentVersion();
    setUpdateStatus("B525 Mobile" + (version ? " v" + version : ""), "");
  }

  function requestUpdateCheck(silent) {
    var button = $("checkUpdatesBtn");
    if (state.updateChecking) {
      if (!silent) {
        setButtonBusy(button, true, "Checking...", "Check for updates");
        setUpdateStatus("Checking GitHub releases...", "");
      }
      return;
    }
    if (!hasBridge() || typeof window.AndroidBridge.checkForUpdates !== "function") {
      if (!silent) {
        setUpdateStatus("Update checks are available in the Android app.", "warn");
      }
      return;
    }
    state.updateChecking = true;
    if (!silent) {
      setButtonBusy(button, true, "Checking...", "Check for updates");
      setUpdateStatus("Checking GitHub releases...", "");
    }
    try {
      window.AndroidBridge.checkForUpdates(!!silent);
    } catch (error) {
      state.updateChecking = false;
      if (!silent) {
        setButtonBusy(button, false, "Checking...", "Check for updates");
        setUpdateStatus("Could not start the update check.", "error");
        toast("Could not start the update check.", "error");
      }
    }
  }

  function renderUpdateUi(silent) {
    var info = state.update || {};
    var current = currentVersion();
    var banner = $("updateBanner");
    var link = $("openReleasePage");
    var available = !!(info.ok && info.available);

    banner.classList.toggle("hidden", !available);
    if (available) {
      $("updateBannerText").textContent =
        (info.latest || "A newer version") +
        " is available. You have v" +
        (current || "unknown") +
        ".";
      setUpdateStatus("Update available: " + (info.latest || "new version"), "ok");
      if (info.releaseUrl) link.dataset.url = info.releaseUrl;
      link.classList.add("hidden");
      if (!silent) {
        toast("B525 Mobile " + (info.latest || "update") + " is available.", "success");
      }
      return;
    }

    if (info.ok) {
      setUpdateStatus(
        "B525 Mobile is up to date" + (current ? " (v" + current + ")" : "") + ".",
        "ok"
      );
      link.classList.add("hidden");
      if (!silent) toast("B525 Mobile is up to date.", "success");
      return;
    }

    setUpdateStatus(
      info.message ||
        "Could not check for updates. The repository may be private, or the phone is offline.",
      "warn"
    );
    if (info.releaseUrl) {
      link.dataset.url = info.releaseUrl;
      link.classList.remove("hidden");
    } else {
      link.classList.add("hidden");
    }
    if (!silent) {
      toast(
        info.message || "Could not check for updates. The repository may be private or offline.",
        "warn"
      );
    }
  }

  function downloadUpdate() {
    var info = state.update || {};
    if (info.url && hasBridge() && typeof window.AndroidBridge.downloadUpdate === "function") {
      try {
        window.AndroidBridge.downloadUpdate(info.url, info.latest || "");
        setUpdateStatus("Starting update download...", "");
        return;
      } catch (error) {
        toast("Could not start the update download.", "error");
        return;
      }
    }
    openReleasePage(info.releaseUrl);
  }

  function openReleasePage(url) {
    var target =
      url || $("openReleasePage").dataset.url || "https://github.com/icjvc/Router-Setup/releases/latest";
    try {
      if (hasBridge() && typeof window.AndroidBridge.openReleasePage === "function") {
        window.AndroidBridge.openReleasePage(target);
        return;
      }
    } catch (error) {
      // Fall through to the browser.
    }
    window.open(target, "_blank");
  }

  window.__updateState = function (info) {
    state.updateChecking = false;
    state.update = info && typeof info === "object" ? info : null;
    setButtonBusy($("checkUpdatesBtn"), false, "Checking...", "Check for updates");
    renderUpdateUi(!!(info && info.silent));
  };

  window.__downloadState = function (info) {
    if (!info) return;
    if (info.state === "started") {
      setUpdateStatus(info.message || "Downloading update...", "");
    } else if (info.state === "complete") {
      setUpdateStatus("Download complete. Opening the installer...", "ok");
      toast("Download complete. Opening the installer...", "success");
    } else {
      var message = info.message || "The update download failed.";
      setUpdateStatus(message, "error");
      toast(message, "error");
    }
  };

  // -------------------------------------------------------------- settings
  async function openSettings() {
    if (state.setupRunning) {
      toast("Auto Setup is running. Wait for it to finish.", "warn");
      return;
    }
    if (state.actionBusy) {
      toast("Wait for the current router action to finish.", "warn");
      return;
    }
    hideSettingsError();
    openOverlay($("settingsOverlay"));
    if (state.update) renderUpdateUi(true);
    else updateVersionLabel();
    if (state.settings) fillSettings(state.settings);
    if (!state.pythonReady) {
      showSettingsError(state.pythonError || "The router engine is still starting.");
      return;
    }
    try {
      var result = await callPython("get_settings", {}, 20000);
      if (!result.ok) throw failFrom(result, "Could not read the saved settings.");
      state.settings = { base_url: result.base_url, password: result.password };
      fillSettings(state.settings);
    } catch (error) {
      showSettingsError(error.message || "Could not read the saved settings.");
    }
  }

  function fillSettings(settings) {
    if (!settings) return;
    $("routerUrl").value = settings.base_url || "http://192.168.8.1";
    $("routerPassword").value = settings.password || "";
  }

  function closeSettings() {
    closeOverlay($("settingsOverlay"));
    var password = $("routerPassword");
    password.type = "password";
    $("togglePassword").textContent = "Show";
  }

  function showSettingsError(message) {
    var box = $("settingsError");
    box.textContent = message || "Something went wrong.";
    box.classList.remove("hidden");
  }

  function hideSettingsError() {
    $("settingsError").classList.add("hidden");
    $("settingsError").textContent = "";
  }

  async function saveSettings() {
    if (state.setupRunning || state.actionBusy) {
      toast("Wait for the current router operation to finish.", "warn");
      return;
    }
    var baseUrl = $("routerUrl").value.trim();
    var password = $("routerPassword").value;
    if (!baseUrl) {
      showSettingsError("Enter the router address, for example 192.168.8.1.");
      return;
    }
    if (!password) {
      showSettingsError("Enter the router admin password.");
      return;
    }

    hideSettingsError();
    var button = $("saveSettings");
    setButtonBusy(button, true, "Saving...", "Save settings");
    try {
      var result = await callPython(
        "save_settings",
        { base_url: baseUrl, password: password },
        60000
      );
      if (!result.ok) throw failFrom(result, "The settings were not saved.");
      state.settings = { base_url: result.base_url, password: result.password };
      state.lastSnapshotAt = 0;
      state.pauseUntil = 0;
      state.offline = false;
      closeSettings();
      toast("Settings saved. Connecting with the new details...", "success");
      stopStatusPolling();
      var ok = await refreshSnapshot({ quiet: true });
      if (ok) {
        startStatusPolling();
      } else {
        toast("Settings saved, but the router could not be reached. Check the address and password.", "warn");
      }
    } catch (error) {
      showSettingsError(error.message || "The settings were not saved.");
    } finally {
      setButtonBusy(button, false, "Saving...", "Save settings");
    }
  }

  function togglePasswordVisibility() {
    var input = $("routerPassword");
    var button = $("togglePassword");
    if (input.type === "password") {
      input.type = "text";
      button.textContent = "Hide";
    } else {
      input.type = "password";
      button.textContent = "Show";
    }
  }

  async function rebootRouter() {
    if (state.setupRunning || state.actionBusy) {
      toast("Wait for the current router operation to finish.", "warn");
      return;
    }
    var confirmed = await askConfirm(
      "Reboot the router?",
      "All devices will disconnect for about a minute. Your settings and the locked LTE band are kept.",
      "Reboot router",
      true
    );
    if (!confirmed) return;
    closeSettings();
    showNetBanner("action", "Sending reboot command...", "Keep the phone on the router's Wi-Fi.", true);
    try {
      var result = await callPython("reboot", {}, 60000);
      if (!result.ok) throw failFrom(result, "The reboot command was not accepted.");
      startRebootPause();
      toast(result.message || "Router is rebooting.", "success");
    } catch (error) {
      hideNetBanner("action");
      toast(error.message || "Could not reboot the router.", "error");
    }
  }

  function startRebootPause() {
    state.pauseUntil = Date.now() + 70000;
    state.rebootRetries = 0;
    state.offline = true;
    stopStatusPolling();
    showNetBanner(
      "reboot",
      "Router is rebooting",
      "It should be back in about a minute. Reconnecting automatically.",
      true
    );
    updateConnectionPill();
    updateSetupButtons();
    clearTimeout(state.rebootTimer);
    state.rebootTimer = setTimeout(tryReconnectAfterReboot, 70000);
  }

  async function tryReconnectAfterReboot() {
    state.rebootTimer = null;
    state.pauseUntil = 0;
    updateSetupButtons();
    updateConnectionPill();
    if (!state.wifiConnected) {
      showNetBanner(
        "reboot",
        "Waiting for Wi-Fi",
        "Reconnect to the router's Wi-Fi; the app will then check the router.",
        true
      );
      return;
    }
    state.rebootRetries += 1;
    var ok = await refreshSnapshot({ quiet: true });
    if (ok) {
      hideNetBanner("reboot");
      toast("The router is back online.", "success");
      startStatusPolling();
      return;
    }
    if (state.rebootRetries < 4) {
      state.pauseUntil = Date.now() + 15000;
      showNetBanner(
        "reboot",
        "Router is still starting",
        "Trying again in a few seconds...",
        true
      );
      state.rebootTimer = setTimeout(tryReconnectAfterReboot, 15000);
    } else {
      showNetBanner(
        "status",
        "Router not responding",
        "Check the router's power, then tap the refresh button in the Devices card.",
        false
      );
    }
  }

  // -------------------------------------------------------------- overlays
  function openOverlay(element) {
    element.classList.add("open");
    element.setAttribute("aria-hidden", "false");
    syncOverlayFlag();
  }

  function closeOverlay(element) {
    element.classList.remove("open");
    element.setAttribute("aria-hidden", "true");
    syncOverlayFlag();
  }

  function syncOverlayFlag() {
    var open =
      $("settingsOverlay").classList.contains("open") ||
      $("confirmOverlay").classList.contains("open") ||
      $("presetOverlay").classList.contains("open");
    try {
      if (window.AndroidBridge && typeof window.AndroidBridge.setOverlay === "function") {
        window.AndroidBridge.setOverlay(open);
      }
    } catch (error) {
      // Lifecycle hint only.
    }
  }

  function askConfirm(title, text, okLabel, danger) {
    return new Promise(function (resolve) {
      if (state.confirmResolver) {
        state.confirmResolver(false);
        state.confirmResolver = null;
      }
      state.confirmResolver = resolve;
      $("confirmTitle").textContent = title;
      $("confirmText").textContent = text;
      var okButton = $("confirmOk");
      okButton.textContent = okLabel || "Confirm";
      okButton.className = "button " + (danger === false ? "primary" : "danger");
      openOverlay($("confirmOverlay"));
    });
  }

  function settleConfirm(value) {
    var resolve = state.confirmResolver;
    state.confirmResolver = null;
    closeOverlay($("confirmOverlay"));
    if (resolve) resolve(value);
  }

  function openPresetEditor() {
    var preset = loadAutoSetupPreset();
    var bandSelect = $("presetBand");
    var bandEntries = bandOptionEntries();
    bandSelect.innerHTML = "";
    bandEntries.forEach(function (entry) {
      var option = document.createElement("option");
      option.value = entry.value;
      option.textContent = entry.label;
      bandSelect.appendChild(option);
    });
    var desiredBand = preset.band || DEFAULT_BAND_LABEL;
    for (var bandIndex = 0; bandIndex < bandSelect.options.length; bandIndex++) {
      if (bandSelect.options[bandIndex].value === desiredBand) {
        bandSelect.selectedIndex = bandIndex;
        break;
      }
    }
    if (bandSelect.selectedIndex === -1) bandSelect.selectedIndex = 0;

    var antennaSelect = $("presetAntenna");
    antennaSelect.innerHTML = "";
    ANTENNA_PRESET_OPTIONS.forEach(function (label) {
      var option = document.createElement("option");
      option.value = label;
      option.textContent = label;
      if (label === (preset.antenna || DEFAULT_ANTENNA)) option.selected = true;
      antennaSelect.appendChild(option);
    });

    var dnsSelect = $("presetDns");
    dnsSelect.innerHTML = "";
    DNS_PRESET_OPTIONS.forEach(function (label) {
      var option = document.createElement("option");
      option.value = label;
      option.textContent = label;
      if (label === (preset.dns || DEFAULT_DNS)) option.selected = true;
      dnsSelect.appendChild(option);
    });

    openOverlay($("presetOverlay"));
  }

  function closePreset() {
    closeOverlay($("presetOverlay"));
  }

  function savePreset() {
    var band = $("presetBand").value;
    var antenna = $("presetAntenna").value;
    var dns = $("presetDns").value;
    var preset = {
      band: band || DEFAULT_BAND_LABEL,
      antenna: antenna || DEFAULT_ANTENNA,
      dns: dns || DEFAULT_DNS
    };
    saveAutoSetupPreset(preset);
    closePreset();
  }

  // -------------------------------------------------------------- banner / status
  function showNetBanner(source, title, text, spinner) {
    state.netBannerSource = source;
    $("netBannerTitle").textContent = title;
    $("netBannerText").textContent = text;
    $("netBannerSpinner").classList.toggle("hidden", spinner === false);
    $("netBanner").classList.remove("hidden");
  }

  function hideNetBanner(source) {
    if (source && !state.netBannerSource) return;
    if (source && state.netBannerSource && state.netBannerSource !== source) return;
    $("netBanner").classList.add("hidden");
    state.netBannerSource = null;
  }

  function renderWifiUi() {
    var disconnected = state.wifiKnown && !state.wifiConnected;
    $("wifiBanner").classList.toggle("hidden", !disconnected);
    updateConnectionPill();
    updateSetupButtons();
  }

  function updateConnectionPill() {
    if (!state.isDomReady) return;
    var text = "Starting";
    var kind = "";
    if (!state.pythonReady) {
      text = "Starting";
    } else if (state.wifiKnown && !state.wifiConnected) {
      text = "No Wi-Fi";
      kind = "bad";
    } else if (state.setupRunning) {
      text = "Configuring";
      kind = "busy";
    } else if (Date.now() < state.lockoutUntil) {
      text = "Locked";
      kind = "bad";
    } else if (Date.now() < state.pauseUntil) {
      text = "Restarting";
      kind = "busy";
    } else if (state.offline) {
      text = "Offline";
      kind = "bad";
    } else if (state.snapshot) {
      text = "Online";
      kind = "ok";
    } else {
      text = "Connected";
      kind = "ok";
    }
    $("connPill").className = "conn-pill " + kind;
    $("connText").textContent = text;
  }

  function updateSetupButtons() {
    if (!state.isDomReady) return;
    var setupButton = $("setupBtn");
    var cancelButton = $("cancelBtn");
    var running = state.setupRunning;
    setupButton.classList.toggle("hidden", running);
    cancelButton.classList.toggle("hidden", !running);

    if (running) {
      cancelButton.disabled = !!state.cancelling;
      cancelButton.textContent = state.cancelling ? "Cancelling..." : "Cancel";
      return;
    }

    var label = setupButton.querySelector("span");
    var now = Date.now();
    var reason = "";
    var text = "Run Auto Setup";
    if (!state.pythonReady) {
      reason = "The router engine is still starting.";
      text = "Starting...";
    } else if (state.wifiKnown && !state.wifiConnected) {
      reason = "Connect to the router's Wi-Fi first.";
    } else if (now < state.lockoutUntil) {
      reason = "The router is temporarily locked after repeated sign-ins.";
      text = "Router locked — wait";
    } else if (now < state.pauseUntil) {
      reason = "The router is restarting.";
      text = "Router restarting...";
    } else if (state.actionBusy) {
      reason = "A router setting is being applied.";
      text = "Working...";
    }
    if (label) label.textContent = text;
    setupButton.disabled = !!reason;
    setupButton.title = reason;
  }

  // -------------------------------------------------------------- pause / resume
  function pauseUi() {
    state.appVisible = false;
    stopStatusPolling();
    clearTimeout(state.setupTimer);
    state.setupTimer = null;
  }

  function resumeUi() {
    state.appVisible = true;
    if (!state.booted || !state.pythonReady) return;

    if (state.netBannerSource === "reboot" && Date.now() >= state.pauseUntil) {
      clearTimeout(state.rebootTimer);
      tryReconnectAfterReboot();
      return;
    }
    if (state.netBannerSource === "reboot" && !state.rebootTimer) {
      state.rebootTimer = setTimeout(tryReconnectAfterReboot, Math.max(1000, state.pauseUntil - Date.now()));
    }
    if (state.setupRunning) {
      scheduleSetupPoll(500);
      return;
    }
    if (state.wifiKnown && !state.wifiConnected) {
      renderWifiUi();
      return;
    }
    if (state.actionBusy || Date.now() < state.lockoutUntil) {
      updateConnectionPill();
      return;
    }
    if (Date.now() >= state.pauseUntil) {
      if (Date.now() - state.lastSnapshotAt > 15000) {
        refreshSnapshot({ quiet: true }).then(function (ok) {
          if (ok) startStatusPolling();
        });
      } else {
        startStatusPolling();
      }
    }
  }

  // -------------------------------------------------------------- misc UI
  function setButtonBusy(button, busy, busyLabel, idleLabel) {
    if (!button) return;
    button.disabled = busy;
    button.textContent = busy ? busyLabel : idleLabel;
  }

  function toast(message, kind) {
    var element = $("toast");
    if (!element) return;
    element.textContent = message || "";
    element.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () {
      element.className = "toast";
    }, kind === "error" ? 5200 : 3800);
  }

  // -------------------------------------------------------------- events
  function bindEvents() {
    $("setupBtn").addEventListener("click", function () {
      startSetup();
    });
    presetBtn.addEventListener("click", function () {
      openPresetEditor();
    });
    $("presetClose").addEventListener("click", function () {
      closePreset();
    });
    $("presetCancel").addEventListener("click", function () {
      closePreset();
    });
    $("presetSave").addEventListener("click", function () {
      savePreset();
    });
    $("cancelBtn").addEventListener("click", function () {
      cancelSetup();
    });
    $("settingsBtn").addEventListener("click", function () {
      openSettings();
    });
    $("settingsClose").addEventListener("click", function () {
      closeSettings();
    });
    $("wifiSettingsBtn").addEventListener("click", function () {
      try {
        window.AndroidBridge.openWifiSettings();
      } catch (error) {
        toast("Open the phone's Wi-Fi settings and reconnect to the router.", "warn");
      }
    });
    $("bandSelect").addEventListener("change", function () {
      state.bandDirty = true;
    });
    $("bandApply").addEventListener("click", function () {
      applyBand();
    });
    $("antennaApply").addEventListener("click", function () {
      applyAntenna();
    });
    $("dnsApply").addEventListener("click", function () {
      applyDns();
    });
    $("refreshDevices").addEventListener("click", function () {
      refreshDevices();
    });
    $("wifiToggle").addEventListener("click", function () {
      toggleFilter("wifi");
    });
    $("wiredToggle").addEventListener("click", function () {
      toggleFilter("wired");
    });
    $("saveSettings").addEventListener("click", function () {
      saveSettings();
    });
    $("rebootBtn").addEventListener("click", function () {
      rebootRouter();
    });
    $("checkUpdatesBtn").addEventListener("click", function () {
      requestUpdateCheck(false);
    });
    $("updateInstallBtn").addEventListener("click", function () {
      downloadUpdate();
    });
    $("openReleasePage").addEventListener("click", function () {
      openReleasePage(this.dataset.url);
    });
    $("togglePassword").addEventListener("click", function () {
      togglePasswordVisibility();
    });
    $("confirmOk").addEventListener("click", function () {
      settleConfirm(true);
    });
    $("confirmCancel").addEventListener("click", function () {
      settleConfirm(false);
    });
    $("confirmBackdrop").addEventListener("click", function () {
      settleConfirm(false);
    });
    var settingsBackdrop = document.querySelector('[data-close="settings"]');
    if (settingsBackdrop) {
      settingsBackdrop.addEventListener("click", function () {
        closeSettings();
      });
    }
    var presetBackdrop = document.querySelector('[data-close="preset"]');
    if (presetBackdrop) {
      presetBackdrop.addEventListener("click", function () {
        closePreset();
      });
    }
    $("splashRetry").addEventListener("click", function () {
      window.location.reload();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        window.__closeOverlay();
      }
    });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) pauseUi();
      else resumeUi();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    boot().catch(function (error) {
      if (state.isDomReady) {
        showSplashError(error.message || String(error));
      }
    });
  });
})();
