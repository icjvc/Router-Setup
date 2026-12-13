"""Chaquopy bridge between the Android WebView UI and the B525 router client.

The module deliberately keeps one B525Client instance for the whole Android
process.  Huawei routers lock the admin account after too many login attempts,
so every UI action reuses that single session and only signs in again when the
router invalidates it.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import time
import traceback
from typing import Any, Callable
from urllib.parse import urlparse

from router_client import (
    ANTENNA_OPTIONS,
    B525Client,
    BAND_OPTIONS,
    DEFAULT_URL,
    DNS_OPTIONS,
    TARGET_PASSWORD,
    AuthError,
    RouterError,
    active_band_code,
    dns_provider_label,
    _build_xml,
)

LOG = logging.getLogger("b525.bridge")

# Comes from the gitignored secrets_config.json bundled into the APK.
DEFAULT_PASSWORD = TARGET_PASSWORD
SETTINGS_FILE = "settings.json"
SESSION_FILE = "session.json"
LOG_FILE = "b525-mobile.log"

# Errors which normally mean "the modem is resetting after a band/antenna
# change" rather than "the user asked for something impossible".
RECOVERABLE_CODES = {"NETWORK", "125002", "125003", "108003"}
RECONNECT_TIMEOUT = 35.0
RECONNECT_POLL = 1.5
FACTORY_SETUP_MESSAGE = "Router is in factory-reset mode — run Auto Setup first."
_FACTORY_CHECK_SECONDS = 30.0
_factory_checked_at = 0.0
_factory_needs_setup = False

SETUP_STEPS = (
    ("login", "Sign in to router"),
    ("check", "Check router configuration"),
    ("band", "Lock selected LTE band"),
    ("antenna", "Set preferred antenna"),
    ("dns", "Apply preferred DNS"),
    ("signal", "Read signal quality"),
)

DEFAULT_BAND_LABEL = "LTE FDD 1800 (B3)"
DEFAULT_ANTENNA = "External"
DEFAULT_DNS = "Auto (ISP)"
DEFAULT_AUTO_SETUP_PRESET = {"band": DEFAULT_BAND_LABEL, "antenna": DEFAULT_ANTENNA, "dns": DEFAULT_DNS}

_PRESET_DNS_TO_CLIENT = {
    "Cloudflare (1.1.1.1)": "Cloudflare DNS",
    "Google (8.8.8.8)": "Google DNS",
}
_BAND_OPTIONS_BY_CODE = {option["code"]: option for option in BAND_OPTIONS}
_ANTENNA_VALUE_BY_LABEL = {label: value for label, value in ANTENNA_OPTIONS}

_state_lock = threading.RLock()
_job_lock = threading.RLock()

_preset: dict[str, str] | None = None


def _resolve_preset(preset: Any) -> dict[str, str]:
    if not isinstance(preset, dict):
        return dict(DEFAULT_AUTO_SETUP_PRESET)
    band = str(preset.get("band") or DEFAULT_BAND_LABEL)
    antenna = str(preset.get("antenna") or DEFAULT_ANTENNA)
    dns = str(preset.get("dns") or DEFAULT_DNS)
    return {"band": band, "antenna": antenna, "dns": dns}


def _band_code(band: str) -> str:
    for option in BAND_OPTIONS:
        if option["label"] == band or str(option["code"]) == str(band):
            return str(option["code"])
    low = str(band or "").lower()
    for option in BAND_OPTIONS:
        if low and (low in str(option.get("label", "")).lower() or str(option.get("label", "")).lower() in low):
            return str(option["code"])
    if "1800" in low or "band 3" in low or "(b3)" in low:
        return "07"
    return "07"


def _antenna_value(antenna: str) -> int:
    for label, value in ANTENNA_OPTIONS:
        if label == antenna:
            return value
    return _ANTENNA_VALUE_BY_LABEL[DEFAULT_ANTENNA]


def _dns_provider(dns: str) -> str:
    for label, _manual, _primary, _secondary in DNS_OPTIONS:
        if label == dns:
            return label
    return _PRESET_DNS_TO_CLIENT.get(dns, DEFAULT_DNS)


def _band_number(code: str) -> int | None:
    option = _BAND_OPTIONS_BY_CODE.get(code)
    if not option:
        return None
    label = str(option.get("label") or "")
    marker = label.find("(B")
    if marker < 0:
        return None
    rest = label[marker + 3:]
    end = rest.find(")")
    if end < 0:
        return None
    try:
        return int(rest[:end])
    except ValueError:
        return None

_files_dir = ""
_settings: dict[str, str] = {
    "base_url": DEFAULT_URL.rstrip("/"),
    "password": DEFAULT_PASSWORD,
}
_client: B525Client | None = None
_job: dict[str, Any] = {}
_job_thread: threading.Thread | None = None
_cancel = threading.Event()


class SetupCancelled(Exception):
    pass


# --------------------------------------------------------------------------- init
def init(files_dir: str) -> str:
    """Called once by MainActivity before the WebView loads."""
    global _files_dir
    _files_dir = files_dir
    try:
        os.makedirs(_files_dir, exist_ok=True)
    except OSError:
        pass
    _configure_logging()
    _load_settings()
    LOG.info("Bridge initialised in %s", _files_dir)
    return _ok(version="1.0")


def _configure_logging() -> None:
    if LOG.handlers:
        return
    LOG.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    try:
        handler = logging.FileHandler(
            os.path.join(_files_dir, LOG_FILE), encoding="utf-8"
        )
        handler.setFormatter(formatter)
        LOG.addHandler(handler)
    except OSError:
        pass
    stream = logging.StreamHandler()
    stream.setFormatter(formatter)
    LOG.addHandler(stream)


def _settings_path() -> str:
    return os.path.join(_files_dir, SETTINGS_FILE)


def _session_path() -> str:
    return os.path.join(_files_dir, SESSION_FILE)


def _load_settings() -> None:
    global _settings
    try:
        with open(_settings_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            base_url = _normalise_url(str(data.get("base_url") or DEFAULT_URL))
            password = str(data.get("password") or DEFAULT_PASSWORD)
            _settings = {"base_url": base_url, "password": password}
    except (OSError, ValueError):
        _settings = {"base_url": DEFAULT_URL.rstrip("/"), "password": DEFAULT_PASSWORD}


def _save_settings() -> None:
    temporary = _settings_path() + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(_settings, handle)
        os.replace(temporary, _settings_path())
    except OSError:
        LOG.exception("Could not save settings")


def _normalise_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        value = DEFAULT_URL
    if not value.startswith(("http://", "https://")):
        value = "http://" + value
    value = value.rstrip("/")
    parsed = urlparse(value)
    if not parsed.hostname:
        raise RouterError("Enter a valid router address, for example 192.168.8.1.")
    return value


def _candidates() -> list[str] | None:
    """Return an explicit password candidate, or None to let the client probe.

    For the default setup the client inspects the router landing page and only
    tries the password that firmware actually expects (admin for a factory
    router, the configured password for a configured router) instead of trying
    both.
    """
    password = _settings.get("password") or DEFAULT_PASSWORD
    if password == DEFAULT_PASSWORD:
        return None
    return [password]


# --------------------------------------------------------------------------- client
def _make_client() -> B525Client:
    global _client
    with _state_lock:
        if _client is not None:
            return _client
        _client = B525Client(
            _settings["base_url"],
            timeout=(3.0, 6.0),
            log=lambda message: LOG.info("%s", message),
            session_cache_path=_session_path(),
            use_session_cache=True,
        )
        return _client


def _factory_setup_state(client: B525Client) -> bool:
    """Return the cached "still needs first-time setup" flag.

    ``needs_factory_setup`` costs two extra requests, so the 2-second status
    poll must not repeat it.  The cache is invalidated whenever a session ends
    or Auto Setup finishes.
    """
    global _factory_checked_at, _factory_needs_setup
    now = time.monotonic()
    if _factory_checked_at and now - _factory_checked_at < _FACTORY_CHECK_SECONDS:
        return _factory_needs_setup
    try:
        _factory_needs_setup = bool(client.needs_factory_setup())
    except RouterError:
        _factory_needs_setup = False
    _factory_checked_at = now
    return _factory_needs_setup


def _invalidate_factory_state() -> None:
    global _factory_checked_at
    _factory_checked_at = 0.0


def _require_manual_edit_allowed(client: B525Client) -> None:
    """Block manual writes until Auto Setup has completed on a fresh router."""
    if _factory_setup_state(client):
        raise RouterError(FACTORY_SETUP_MESSAGE, "FACTORY")


def _close_client(logout: bool = True) -> None:
    global _client
    _invalidate_factory_state()
    client = _client
    _client = None
    if client is None:
        return
    try:
        if logout:
            client.logout()
    except Exception:
        LOG.debug("Logout failed", exc_info=True)
    try:
        client.close()
    except Exception:
        LOG.debug("Client close failed", exc_info=True)


def _ensure_login() -> B525Client:
    client = _make_client()
    if client.logged_in:
        return client
    cached = None
    if client.use_session_cache:
        try:
            cached = client._resume_cached_session()
        except Exception:
            cached = None
    if cached is not None:
        LOG.info("Reused the router session cache")
        return client
    client.login(_candidates())
    LOG.info("Signed in to the router")
    return client


def _recoverable(exc: RouterError) -> bool:
    if exc.code in RECOVERABLE_CODES:
        return True
    text = (exc.message or "").lower()
    needles = (
        "cannot reach",
        "timed out",
        "did not confirm",
        "still reports",
        "session expired",
        "login required",
        "connection aborted",
        "connection reset",
    )
    return any(needle in text for needle in needles)


def _wait_router_back(
    deadline: float,
    last_error: RouterError | None,
    cancellable: bool = False,
) -> None:
    """Poll SesTokInfo until the router answers again and refresh the token.

    Only the unauthenticated bootstrap endpoint is polled here.  Signing in is
    deliberately left to the resuming request: the modem can answer the web UI
    while its LTE stack is still restarting, and repeated login attempts during
    that window can trigger Huawei's 108010 temporary lockout.
    """
    while time.monotonic() < deadline:
        if cancellable and _cancel.is_set():
            raise SetupCancelled()
        time.sleep(RECONNECT_POLL)
        try:
            client = _make_client()
            # bootstrap() is a plain GET of api/webserver/SesTokInfo and works
            # without an authenticated session. It also captures the fresh
            # SesInfo cookie and verification token.
            client.bootstrap()
            LOG.info("Router answered again; resuming setup")
            return
        except AuthError:
            raise
        except RouterError as exc:
            if exc.code in {"108006", "108007", "108010"}:
                raise
            continue
        except Exception:
            LOG.debug("Reconnect probe failed", exc_info=True)
            continue
    code = last_error.code if last_error else "NETWORK"
    raise RouterError(
        "The router did not come back within 35 seconds. Move closer to the "
        "router, check that the SIM is seated, then try again.",
        code,
    )


def _execute_with_reconnect(
    step: Callable[[], Any],
    timeout: float = RECONNECT_TIMEOUT,
    cancellable: bool = False,
) -> Any:
    """Run a step, surviving the brief modem reset after a band/antenna write.

    Only Auto Setup passes ``cancellable=True``.  Manual actions must ignore the
    cancel flag left behind by a previous shutdown, otherwise a band or DNS
    change after the app resumes would abort with "Setup was cancelled".
    """
    deadline = time.monotonic() + timeout
    while True:
        if cancellable and _cancel.is_set():
            raise SetupCancelled()
        try:
            return step()
        except RouterError as exc:
            if cancellable and _cancel.is_set():
                raise SetupCancelled()
            if not _recoverable(exc):
                raise
            LOG.info("Recoverable router error: %s", exc)
            if cancellable:
                _job_reconnecting("Router reconnecting to network... waiting")
            _wait_router_back(deadline, exc, cancellable=cancellable)
            if cancellable:
                _job_reconnecting("Router is back — resuming setup...")
            deadline = time.monotonic() + timeout


# --------------------------------------------------------------------------- job
def _new_job() -> dict[str, Any]:
    return {
        "running": False,
        "ok": None,
        "progress": 0,
        "current": None,
        "message": "Ready.",
        "error": None,
        "error_code": None,
        "started": None,
        "finished": None,
        "steps": [
            {
                "id": step_id,
                "title": title,
                "state": "pending",
            }
            for step_id, title in SETUP_STEPS
        ],
    }


def _job_copy() -> dict[str, Any]:
    with _job_lock:
        if not _job:
            return _new_job()
        return copy.deepcopy(_job)


def _job_set(**changes: Any) -> None:
    with _job_lock:
        _job.update(changes)


def _job_step(step_id: str, state: str) -> None:
    with _job_lock:
        for index, step in enumerate(_job.get("steps", [])):
            if step.get("id") == step_id:
                step["state"] = state
                _job["current"] = step_id
                if state == "running":
                    _job["progress"] = max(_job.get("progress", 0), int(index * 20))
                elif state in {"done", "error", "skipped"}:
                    _job["progress"] = max(_job.get("progress", 0), int((index + 1) * 20))
                break


def _job_message(message: str) -> None:
    with _job_lock:
        _job["message"] = message


def _job_reconnecting(message: str) -> None:
    with _job_lock:
        _job["message"] = message
        for step in _job.get("steps", []):
            if step.get("id") == _job.get("current"):
                if step.get("state") not in {"done", "error"}:
                    step["state"] = "reconnecting"
                break


def _setup_start(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    global _job, _job_thread, _preset
    preset: dict[str, str] | None = None
    if _payload and isinstance(_payload, dict):
        candidate = _payload.get("preset")
        if isinstance(candidate, dict):
            preset = _resolve_preset(candidate)
    if preset is None:
        preset = dict(DEFAULT_AUTO_SETUP_PRESET)
    _preset = preset
    with _job_lock:
        if _job.get("running"):
            return _job_copy()
        _cancel.clear()
        _job = _new_job()
        _job.update(
            {
                "running": True,
                "ok": None,
                "progress": 0,
                "started": time.strftime("%H:%M:%S"),
                "message": "Starting auto setup...",
            }
        )
        _job_thread = threading.Thread(
            target=_run_setup, name="b525-auto-setup", daemon=True
        )
        _job_thread.start()
        return _job_copy()


def _run_setup() -> None:
    preset = _preset or dict(DEFAULT_AUTO_SETUP_PRESET)
    try:
        _run_step("login", _setup_login)
        _run_step("check", _setup_check_and_reconnect)
        _run_step("band", lambda: _setup_band(preset))
        _run_step("antenna", lambda: _setup_antenna(preset))
        _run_step("dns", lambda: _setup_dns(preset))
        _run_step("signal", _setup_signal)
        with _job_lock:
            _job.update(
                {
                    "running": False,
                    "ok": True,
                    "progress": 100,
                    "current": None,
                    "finished": time.strftime("%H:%M:%S"),
                    "message": "Auto setup complete. Live monitoring is active.",
                }
            )
        LOG.info("Auto setup complete")
    except SetupCancelled:
        with _job_lock:
            _job.update(
                {
                    "running": False,
                    "ok": False,
                    "error": "Setup was cancelled.",
                    "error_code": "CANCEL",
                    "finished": time.strftime("%H:%M:%S"),
                    "message": "Setup was cancelled.",
                }
            )
    except RouterError as exc:
        LOG.warning("Auto setup failed: %s", exc)
        with _job_lock:
            _job.update(
                {
                    "running": False,
                    "ok": False,
                    "error": exc.message,
                    "error_code": str(exc.code or ""),
                    "finished": time.strftime("%H:%M:%S"),
                    "message": exc.message,
                }
            )
            for step in _job.get("steps", []):
                if step.get("id") == _job.get("current"):
                    step["state"] = "error"
    except Exception as exc:  # defensive: never lose the reason in the UI
        LOG.exception("Unexpected auto setup failure")
        with _job_lock:
            _job.update(
                {
                    "running": False,
                    "ok": False,
                    "error": f"Unexpected error: {exc}",
                    "error_code": "APP",
                    "finished": time.strftime("%H:%M:%S"),
                    "message": f"Unexpected error: {exc}",
                }
            )
            for step in _job.get("steps", []):
                if step.get("id") == _job.get("current"):
                    step["state"] = "error"
    finally:
        # Auto Setup may have cleared the factory state; let the next status
        # poll re-check instead of trusting the pre-setup cache.
        _invalidate_factory_state()


def _run_step(step_id: str, function: Callable[[], Any]) -> None:
    _job_step(step_id, "running")
    _job_message("Working...")
    with _state_lock:
        detail = _execute_with_reconnect(function, cancellable=True)
    _job_step(step_id, "done")
    _job_message(detail or "Done.")


def _setup_login() -> str:
    client = _ensure_login()
    password = client.password or _settings["password"]
    if password == "admin":
        return "Signed in with the factory password. First-time setup runs next."
    return f"Signed in with {password}."


def _setup_check() -> str:
    client = _ensure_login()
    info = {}
    try:
        info = client.get_device_information()
    except RouterError:
        pass
    net = {}
    try:
        net = client.get_net_mode()
    except RouterError:
        pass
    model = info.get("DeviceName") or "B525s-65a"
    return f"{model} is configured. Mobile setup leaves Wi-Fi and the admin password unchanged."


def _wait_for_wifi_reconnect() -> None:
    """Poll SesTokInfo until the phone rejoins, then sign in with the new password."""
    _job_message("Waiting for Wi-Fi reconnect...")
    LOG.info("Waiting for Wi-Fi reconnect after the Wi-Fi key change")
    client = _make_client()
    deadline = time.monotonic() + 35.0
    while True:
        if _cancel.is_set():
            raise SetupCancelled()
        # One short SesTokInfo GET every 2 seconds; probe_router() does not
        # inherit the normal 3-attempt retry, so the deadline stays accurate.
        if client.probe_router():
            break
        if time.monotonic() >= deadline:
            raise RouterError(
                "The router did not come back after the Wi-Fi password change. "
                "Reconnect to its Wi-Fi with the new password and try again."
            )
        time.sleep(2.0)
    _job_message("Wi-Fi reconnected. Signing in again...")
    password = _settings.get("password") or DEFAULT_PASSWORD
    client.reconnect(password)
    LOG.info("Re-logged in with the new admin password after the Wi-Fi key change")


def _complete_factory_setup() -> str | None:
    client = _ensure_login()
    if not client.needs_factory_setup():
        return None
    _job_message("Completing first-time setup...")
    LOG.info("Factory router detected; completing first-time setup")
    password = _settings.get("password") or DEFAULT_PASSWORD
    client.complete_factory_setup(
        "admin",
        password,
        apply_wifi=True,
        verify_wifi=False,
    )
    _wait_for_wifi_reconnect()
    _invalidate_factory_state()
    return "First-time setup completed; admin password and Wi-Fi key updated."


def _setup_check_and_reconnect() -> str:
    completed = _complete_factory_setup()
    detail = _setup_check()
    return completed or detail


def _setup_band(preset: dict[str, Any] | None = None) -> str:
    client = _ensure_login()
    preset = _resolve_preset(preset)
    band_label = preset["band"]
    code = _band_code(band_label)
    option = _BAND_OPTIONS_BY_CODE.get(code) or {}
    label = str(option.get("label") or band_label)
    result = client.set_net_mode(code)
    applied = bool(result.get("applied"))
    band_number = _band_number(code)
    serving = None
    if band_number is not None:
        try:
            signal = client.wait_for_band(band_number, timeout=12.0)
            serving = (signal or {}).get("band")
        except RouterError:
            pass
    if serving == band_number:
        return f"{label} locked and confirmed as the serving band."
    if serving:
        return (
            f"{label} locked. The current cell reports "
            f"band B{serving}; coverage depends on the network."
        )
    if applied:
        return f"{label} locked. Waiting for the serving cell."
    return f"{label} was already configured."


def _setup_antenna(preset: dict[str, Any] | None = None) -> str:
    client = _ensure_login()
    preset = _resolve_preset(preset)
    antenna = preset["antenna"]
    value = _antenna_value(antenna)
    result = client.set_antenna_type(value)
    if result.get("external") is True:
        return f"{antenna} antenna confirmed on both ports."
    if result.get("applied"):
        return f"{antenna} antenna mode applied."
    return f"{antenna} antenna was already configured."


def _setup_dns(preset: dict[str, Any] | None = None) -> str:
    client = _ensure_login()
    preset = _resolve_preset(preset)
    dns_label = preset["dns"]
    provider = _dns_provider(dns_label)
    result = client.set_dns(provider)
    if result.get("applied"):
        return f"{dns_label} applied."
    return f"{dns_label} was already configured."


def _setup_signal() -> str:
    client = _ensure_login()
    signal = client.get_signal()
    monitoring = client.get_monitoring_status()
    rsrp = signal.get("rsrp")
    sinr = signal.get("sinr")
    band = signal.get("band")
    parts = []
    if band is not None:
        parts.append(f"B{band}")
    if rsrp is not None:
        parts.append(f"RSRP {rsrp:.0f} dBm")
    if sinr is not None:
        parts.append(f"SINR {sinr:.0f} dB")
    label = " · ".join(parts) or "Signal values read"
    network = monitoring.get("network_type_ex")
    if network == "1011":
        label += " · 4G+"
    elif network == "101":
        label += " · 4G"
    return label + "."


def setup_status(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"job": _job_copy()}


def setup_start(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"job": _setup_start(_payload)}


def setup_cancel(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    _cancel.set()
    return {"job": _job_copy()}


# --------------------------------------------------------------------------- reads
def _quick_status_locked() -> dict[str, Any]:
    client = _ensure_login()
    signal = client.get_signal()
    monitoring = client.get_monitoring_status()
    return {
        "signal": signal,
        "monitoring": monitoring,
        "updated": time.strftime("%H:%M:%S"),
        "serving_text": _serving_text(signal),
        "needs_factory_setup": _factory_setup_state(client),
    }


def _serving_text(signal: dict[str, Any]) -> str:
    band = signal.get("band")
    pci = signal.get("pci")
    cell_id = signal.get("cell_id")
    band_text = f"B{band}" if band is not None else "—"
    pci_text = str(pci) if pci not in (None, "") else "—"
    cell_text = str(cell_id) if cell_id not in (None, "") else "—"
    return f"Serving cell: {band_text} · PCI: {pci_text} · Cell ID: {cell_text}"


def _host_rows(devices: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for host in devices.get("hosts") or []:
        kind = str(host.get("kind") or "wifi")
        rows.append(
            {
                "name": str(host.get("HostName") or "Unknown device"),
                "ip": str(host.get("IpAddress") or "—"),
                "mac": str(host.get("MacAddress") or "—"),
                "kind": kind,
                "interface": "Wi-Fi" if kind == "wifi" else "Wired",
            }
        )
    return rows


def status(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    with _state_lock:
        return _quick_status_locked()


def snapshot(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    with _state_lock:
        client = _ensure_login()
        data = _quick_status_locked()
        network_lost = False

        def read(call: Callable[[], Any], default: Any) -> Any:
            # If the router vanished mid-snapshot, stop issuing the remaining
            # requests instead of stacking several 20-second timeouts.
            nonlocal network_lost
            if network_lost:
                return default
            try:
                return call()
            except RouterError as exc:
                if str(exc.code) == "NETWORK":
                    network_lost = True
                return default

        net: dict[str, str] = read(client.get_net_mode, {})
        antenna_set = read(client.get_antenna_set_type, None)
        antenna: dict[str, Any] = read(client.get_antenna_type, {})
        dns: dict[str, str] = read(client.get_dns_settings, {})
        info: dict[str, str] = read(client.get_device_information, {})
        ssids: list[dict[str, str]] = read(client.get_wlan_ssids, [])
        devices: dict[str, Any] = read(client.get_connected_devices, {})
        data.update(
            {
                "net": net,
                "band_code": active_band_code(net),
                "antenna_set": antenna_set,
                "antenna_external": antenna.get("external"),
                "dns": dns,
                "dns_provider": dns_provider_label(dns) if dns else "Auto (ISP)",
                "devices": devices,
                "hosts": _host_rows(devices),
                "model": info.get("DeviceName") or "B525s-65a",
                "firmware": info.get("SoftwareVersion") or "",
                "ssid": ssids[0].get("WifiSsid", "") if ssids else "",
                "band_options": [
                    {"code": option["code"], "label": option["label"]}
                    for option in BAND_OPTIONS
                ],
                "antenna_options": [
                    {"label": label, "value": value}
                    for label, value in ANTENNA_OPTIONS
                ],
                "dns_options": [label for label, _m, _p, _s in DNS_OPTIONS],
            }
        )
        return data


# --------------------------------------------------------------------------- writes
def set_band(payload: dict[str, Any]) -> dict[str, Any]:
    code = str(payload.get("code") or "")
    with _state_lock:
        client = _ensure_login()
        _require_manual_edit_allowed(client)
        result = _execute_with_reconnect(lambda: client.set_net_mode(code))
        return {
            "result": result,
            "status": _quick_status_locked(),
        }


def set_antenna(payload: dict[str, Any]) -> dict[str, Any]:
    value = int(payload.get("value"))
    with _state_lock:
        client = _ensure_login()
        _require_manual_edit_allowed(client)
        result = _execute_with_reconnect(lambda: client.set_antenna_type(value))
        return {"result": result}


def set_dns(payload: dict[str, Any]) -> dict[str, Any]:
    provider = str(payload.get("provider") or "")
    with _state_lock:
        client = _ensure_login()
        _require_manual_edit_allowed(client)
        result = _execute_with_reconnect(lambda: client.set_dns(provider))
        return {"result": result}


def reboot_router(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    with _state_lock:
        client = _ensure_login()
        _require_manual_edit_allowed(client)
        # Confirm the router is reachable before issuing the reboot, so a Wi-Fi
        # problem is not mistaken for a successful reboot.
        client.bootstrap()
        xml = _build_xml([("Control", "1")])
        try:
            response = client._request(
                "POST",
                "api/device/control",
                xml,
                content_type="application/x-www-form-urlencoded; charset=UTF-8",
                allow_relogin=False,
            )
            if (response.text or "").strip().upper() != "OK":
                raise RouterError("The router did not confirm the reboot request.")
        except RouterError as exc:
            # Huawei firmware sometimes drops the HTTP connection while it is
            # already restarting. The reachability check above makes that a
            # success signal rather than an error.
            if str(exc.code) != "NETWORK":
                raise
            LOG.info("Router closed the connection while rebooting")
        # The running session cannot survive a reboot, so drop the cached copy
        # before the client is closed.
        client.forget_cached_session()
        _close_client(logout=False)
        return {
            "message": "Router is rebooting. It will be back in about one minute."
        }


def get_settings(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "base_url": _settings["base_url"],
        "password": _settings["password"],
    }


def save_settings(payload: dict[str, Any]) -> dict[str, Any]:
    global _settings
    base_url = _normalise_url(str(payload.get("base_url") or ""))
    password = str(payload.get("password") or "").strip()
    if not password:
        raise RouterError("Enter the router admin password.")
    with _state_lock:
        base_changed = base_url != _settings["base_url"]
        # No point trying to log out through an address the user is replacing.
        _close_client(logout=not base_changed)
        _settings = {"base_url": base_url, "password": password}
        _save_settings()
    try:
        os.remove(_session_path())
    except OSError:
        pass
    return {"base_url": base_url, "password": password}


def shutdown(_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    _cancel.set()
    thread = _job_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)
    with _job_lock:
        if _job.get("running"):
            _job.update({"running": False, "ok": False, "message": "App paused."})
    with _state_lock:
        _close_client(logout=True)
    return {"ok": True}


# --------------------------------------------------------------------------- dispatch
_ACTIONS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "status": status,
    "snapshot": snapshot,
    "set_band": set_band,
    "set_antenna": set_antenna,
    "set_dns": set_dns,
    "reboot": reboot_router,
    "get_settings": get_settings,
    "save_settings": save_settings,
    "setup_start": setup_start,
    "setup_status": setup_status,
    "setup_cancel": setup_cancel,
    "shutdown": shutdown,
}


def _ok(**values: Any) -> dict[str, Any]:
    return {"ok": True, **values}


def call(action: str, payload: str = "") -> str:
    """Single entry point used by MainActivity's JavascriptInterface."""
    try:
        try:
            data = json.loads(payload) if payload else {}
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if action == "ping":
            return json.dumps(_ok(version="1.0"))
        handler = _ACTIONS.get(action)
        if handler is None:
            return json.dumps(
                {"ok": False, "error": f"Unknown action '{action}'.", "code": "APP"}
            )
        result = handler(data)
        return json.dumps(_ok(**result), ensure_ascii=False)
    except SetupCancelled:
        return json.dumps({"ok": False, "error": "Setup was cancelled.", "code": "CANCEL"})
    except RouterError as exc:
        LOG.info("Action %s failed: %s", action, exc)
        return json.dumps(
            {"ok": False, "error": exc.message, "code": str(exc.code or "")},
            ensure_ascii=False,
        )
    except Exception as exc:
        LOG.error("Action %s crashed:\n%s", action, traceback.format_exc())
        return json.dumps(
            {"ok": False, "error": f"Unexpected error: {exc}", "code": "APP"},
            ensure_ascii=False,
        )
