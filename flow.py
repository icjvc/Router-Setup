"""Setup workflow, kept separate from Tkinter."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable

from router_client import (
    ANTENNA_OPTIONS,
    ANTENNA_VALUE_BY_LABEL,
    B525Client,
    DNS_OPTIONS,
    TARGET_PASSWORD,
    RouterError,
    make_snapshot,
)


def _antenna_value(label: str) -> int:
    if label in ANTENNA_VALUE_BY_LABEL:
        return ANTENNA_VALUE_BY_LABEL[label]
    # fallback
    for name, value in ANTENNA_OPTIONS:
        if name.lower() == (label or "").lower():
            return value
    return 1  # External


def _dns_label(label: str) -> str:
    allowed = {name for name, _m, _p, _s in DNS_OPTIONS}
    if label in allowed:
        return label
    # tolerate display aliases
    low = (label or "").strip().lower()
    for name in allowed:
        if name.lower() == low:
            return name
    if "cloudflare" in low:
        return "Cloudflare DNS"
    if "google" in low:
        return "Google DNS"
    return "Auto (ISP)"


class SetupFlow:
    def __init__(
        self,
        client: B525Client,
        emit: Callable[[dict], None],
        cancel: threading.Event,
        auto_setup: dict[str, Any] | None = None,
    ):
        self.client = client
        self.emit = emit
        self.cancel = cancel
        self.auto_setup = auto_setup
        self.current_step = 0

    def _step(self, index: int, state: str, detail: str = "") -> None:
        self.current_step = index
        self.emit({"type": "step", "index": index, "state": state, "detail": detail})

    def _message(self, text: str) -> None:
        self.emit({"type": "message", "text": text})

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise RouterError("Setup was cancelled.")

    def run(self) -> None:
        try:
            self._login()
            if self.auto_setup:
                self._check_config_step()
                self._band_step()
                self._antenna_step()
                self._dns_step()
            else:
                for index in (2, 3, 4, 5):
                    self._step(index, "skipped", "")
                self._message("Signed in. Live monitoring active.")
            self._signal_step()
            self.emit({"type": "complete", "ok": True})
        except RouterError as exc:
            self.emit(
                {
                    "type": "step",
                    "index": self.current_step,
                    "state": "error",
                    "detail": exc.message,
                }
            )
            self.emit({"type": "fatal", "message": str(exc), "code": exc.code})
        except Exception as exc:  # defensive: never lose an error in a frozen GUI
            message = f"Unexpected error: {exc}"
            if self.current_step:
                self.emit(
                    {
                        "type": "step",
                        "index": self.current_step,
                        "state": "error",
                        "detail": message,
                    }
                )
            self.emit({"type": "fatal", "message": message})

    # ------------------------------------------------------------------ steps
    def _login(self) -> None:
        self._step(1, "running", "Signing in…")
        self._message("Connecting to router…")
        self._check_cancel()
        self.client.login()
        self._step(1, "done", "")
        self._message("Signed in.")

    def _check_config_step(self) -> None:
        self._check_cancel()
        self._step(2, "running", "Checking configuration…")
        self._complete_factory_setup()
        # Read current state so the following steps act on fresh data.
        try:
            self.client.get_net_mode()
            self.client.get_antenna_set_type()
            self.client.get_dns_settings()
        except RouterError:
            pass
        self._step(2, "done", "")

    def _complete_factory_setup(self) -> None:
        self._check_cancel()
        if not self.client.needs_factory_setup():
            return
        self._step(2, "running", "Completing first-time setup…")
        self._message("Changing the admin and Wi-Fi passwords…")
        self.client.complete_factory_setup(
            "admin",
            TARGET_PASSWORD,
            apply_wifi=True,
            verify_wifi=True,
        )
        self._message("First-time setup completed.")

    def _band_step(self) -> None:
        self._check_cancel()
        preset = self.auto_setup or {}
        band_label = str(preset.get("band") or "Band 3 (1800 MHz)")
        band_code = str(preset.get("band_code") or "")
        self._step(3, "running", f"Locking {band_label}…")
        code = band_code
        if not code:
            options = self.client.get_band_options()
            for option in options:
                if option.get("label") == band_label:
                    code = str(option.get("code") or "")
                    break
            if not code:
                # try a loose match
                want = band_label.lower()
                for option in options:
                    if want in str(option.get("label", "")).lower():
                        code = str(option.get("code") or "")
                        band_label = str(option.get("label") or band_label)
                        break
        if not code:
            # safe fallback for default Band 3
            low = band_label.lower()
            if "1800" in low or "band 3" in low or "(b3)" in low:
                code = "07"  # LTE FDD 1800 (B3)
            else:
                raise RouterError(f"Could not find LTE band '{band_label}'.")
        result = self.client.set_net_mode(code)
        if result.get("applied"):
            self._message(f"{band_label} applied.")
        else:
            self._message(f"{band_label} was already configured.")
        # confirm serving band when it's Band 3; otherwise just wait briefly
        if code == "4" or "band 3" in band_label.lower():
            self.client.wait_for_band(3, timeout=60.0)
        else:
            # give the radio a moment to settle
            for _ in range(10):
                self._check_cancel()
                time.sleep(1)
        self._step(3, "done", "")

    def _antenna_step(self) -> None:
        self._check_cancel()
        preset = self.auto_setup or {}
        antenna_label = str(preset.get("antenna") or "External")
        value = _antenna_value(antenna_label)
        self._step(4, "running", f"Setting antenna to {antenna_label}…")
        self.client.set_antenna_type(value)
        self._step(4, "done", "")
        self._message(f"Antenna set to {antenna_label}.")

    def _dns_step(self) -> None:
        self._check_cancel()
        preset = self.auto_setup or {}
        dns_label = _dns_label(str(preset.get("dns") or "Auto (ISP)"))
        self._step(5, "running", f"Applying DNS: {dns_label}…")
        self.client.set_dns(dns_label)
        self._step(5, "done", "")
        self._message(f"DNS set to {dns_label}.")

    def _signal_step(self) -> None:
        self._check_cancel()
        self._step(6, "running", "Reading signal…")
        info: dict[str, str] = {}
        try:
            info = self.client.get_device_information()
        except RouterError:
            pass
        try:
            ssids = self.client.get_wlan_ssids()
        except RouterError:
            ssids = []
        try:
            snapshot = self.client.refresh_snapshot()
        except RouterError:
            # Right after sign-in (or after a band/Wi-Fi reset) the firmware may
            # still be initialising. Wait, renew the token, and retry once so
            # the dashboard is populated on the first attempt.
            self._check_cancel()
            self._message("Router is still initialising; retrying…")
            try:
                self.client.refresh_token()
            except RouterError:
                pass
            time.sleep(1.5)
            snapshot = self.client.refresh_snapshot()
        data = make_snapshot(
            info=info,
            signal=snapshot["signal"],
            net=snapshot.get("net"),
            antenna=snapshot.get("antenna"),
            antenna_set=snapshot.get("antenna_set"),
            ssids=ssids,
            devices=snapshot.get("devices"),
            dns_provider=snapshot.get("dns_provider"),
            updated=snapshot.get("updated"),
        )
        self.emit({"type": "summary", "data": data})
        self._step(6, "done", "")
        self._message("Live monitoring active.")
