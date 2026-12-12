"""Six-step setup workflow, kept separate from Tkinter."""
from __future__ import annotations

import threading
import time
from typing import Callable

from router_client import (
    B525Client,
    RouterError,
    TARGET_PASSWORD,
    TARGET_SSID,
    TARGET_WIFI_KEY,
    make_snapshot,
)


class SetupFlow:
    def __init__(self, client: B525Client, emit: Callable[[dict], None], cancel: threading.Event):
        self.client = client
        self.emit = emit
        self.cancel = cancel
        self.current_step = 0
        self.quick_setup = False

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
            if self.quick_setup:
                self._quick_setup_step()
                self._relogin_step()
                self._band_step()
                self._antenna_step()
            else:
                for index in (2, 3, 4, 5):
                    self._step(index, "skipped", "Skipped — the router is already configured.")
                self._message("Dashboard mode: router settings were left unchanged.")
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
        self._step(1, "running", "Contacting the router…")
        self._message("Connecting to 192.168.8.1…")
        self._check_cancel()
        self._message("Checking the saved session or signing in…")
        password = self.client.login()
        self.quick_setup = password == "admin"
        if self.quick_setup:
            detail = "Signed in with the default password (admin)."
        else:
            detail = "Signed in with admin1234 — dashboard mode."
        self._step(1, "done", detail)
        self._message(detail)

    def _quick_setup_step(self) -> None:
        self._check_cancel()
        if not self.quick_setup:
            self._step(2, "skipped", "Skipped — the router is already configured.")
            self._message("Quick Setup skipped because admin1234 is already active.")
            return

        self._step(2, "running", "Applying Quick Setup…")
        self._message("Enabling automatic firmware updates (03:00–05:00 idle window)…")
        try:
            config = self.client.set_autoupdate()
            self._message(
                f"Auto-update enabled (auto_update={config.get('auto_update', '1')})."
            )
        except RouterError as exc:
            # Auto-update is not critical; Wi-Fi and the admin password are.
            self._message(f"Auto-update could not be applied: {exc.message}")

        self._check_cancel()
        self._message(f"Setting 2.4 GHz Wi-Fi to {TARGET_SSID}…")
        self.client.set_wifi_24(TARGET_SSID, TARGET_WIFI_KEY)
        self._message("2.4 GHz Wi-Fi settings verified.")

        self._check_cancel()
        self._message("Changing the router admin password to admin1234…")
        current = self.client.password or "admin"
        self.client.change_password(current, TARGET_PASSWORD)
        self._message("Admin password changed.")

        self._step(
            2,
            "done",
            "2.4 GHz Wi-Fi, auto-update and admin password applied.",
        )

    def _relogin_step(self) -> None:
        self._check_cancel()
        if not self.quick_setup:
            self._step(3, "skipped", "Skipped — the current session is already authenticated.")
            return

        self._step(3, "running", "Signing in with the new password…")
        last_error: Exception | None = None
        for attempt in range(1, 31):
            self._check_cancel()
            try:
                self.client.reconnect(TARGET_PASSWORD)
                self._step(3, "done", "Signed in with admin1234.")
                self._message("Re-authentication succeeded.")
                return
            except RouterError as exc:
                last_error = exc
                if attempt in (1, 5, 10, 20, 30):
                    self._message(f"Waiting for the new password to take effect ({attempt}/30)…")
                time.sleep(2)
        raise RouterError(
            "The password was changed, but signing in with admin1234 failed. "
            "Check the router password and try again."
        ) from last_error

    def _band_step(self) -> None:
        self._check_cancel()
        self._step(4, "running", "Locking LTE Band 3 (1800 MHz)…")
        result = self.client.set_band_3()
        if result.get("applied"):
            self._message("Band 3 lock applied. Waiting for the LTE network…")
        else:
            self._message("Band 3 was already locked; verifying the serving band…")
        self._check_cancel()

        signal = self.client.wait_for_band(3, timeout=60.0)
        serving = (signal or {}).get("band")
        if serving == 3:
            self._step(4, "done", "Band 3 (1800 MHz) locked and confirmed.")
            self._message("Serving cell confirmed on LTE Band 3.")
        elif serving:
            self._step(
                4,
                "done",
                f"Band 3 locked; current serving band is {serving}.",
            )
            self._message(
                f"Band 3 is configured, but the current cell reports band {serving}. "
                "Coverage depends on the network."
            )
        else:
            self._step(4, "done", "Band 3 locked; no serving cell reported yet.")
            self._message("Band 3 is configured. The modem has not reported a serving band yet.")

    def _antenna_step(self) -> None:
        self._check_cancel()
        self._step(5, "running", "Setting both antenna ports to External…")
        result = self.client.set_antenna_external()
        external = result.get("external")
        if external is True:
            detail = "External antenna confirmed on both ports."
        elif external is None:
            detail = "External antenna applied; the router did not report port status."
        else:
            detail = "External antenna mode applied."
        self._step(5, "done", detail)
        self._message(detail)

    def _signal_step(self) -> None:
        self._check_cancel()
        self._step(6, "running", "Reading final signal values…")
        info: dict[str, str] = {}
        try:
            info = self.client.get_device_information()
        except RouterError:
            pass
        try:
            ssids = self.client.get_wlan_ssids()
        except RouterError:
            ssids = []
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
        self._step(6, "done", "Signal readings updated.")
        self._message("Live monitoring started. Router controls are ready.")
