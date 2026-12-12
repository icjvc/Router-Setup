"""Read-only live probe for the Huawei B525.

This signs in (authentication POSTs) and only performs GET requests afterwards.
It never changes settings, reboots the router, or touches the LTE band.

Usage:
    python tools/probe_readonly.py
    set B525_ROUTER_URL=http://192.168.8.1
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from router_client import B525Client, RouterError  # noqa: E402


def show(title: str, values: dict | None) -> None:
    print(f"\n== {title} ==")
    if not values:
        print("(no data)")
        return
    for key, value in values.items():
        print(f"{key}: {value}")


def main() -> int:
    client = B525Client(log=lambda msg: print(f"[client] {msg}"))
    print(f"Router: {client.base_url}")
    print("READ-ONLY PROBE: no configuration writes will be made.")
    try:
        client.connect()
        password = client.login()
        print(f"Login: OK (using {password!r}, {'SCRAM' if client.scram_supported else 'legacy'})")
    except RouterError as exc:
        print(f"Login failed: {exc}")
        return 1

    try:
        state = client.state_login()
        show("state-login", {k: v for k, v in state.items() if k.lower() != "token"})
    except RouterError as exc:
        print(f"state-login: {exc}")

    try:
        info = client.get_device_information()
        show(
            "device-information",
            {
                key: info.get(key, "")
                for key in (
                    "DeviceName",
                    "SoftwareVersion",
                    "WebUIVersion",
                    "HardwareVersion",
                    "Classify",
                )
                if info.get(key)
            },
        )
    except RouterError as exc:
        print(f"device-information: {exc}")

    try:
        ssids = client.get_wlan_ssids()
        print("\n== WLAN SSIDs (2.4 GHz primary is index 0) ==")
        for index, entry in enumerate(ssids):
            print(
                f"{index}: SSID={entry.get('WifiSsid', '')!r} "
                f"enable={entry.get('WifiEnable', '?')} "
                f"auth={entry.get('WifiAuthmode', '?')} "
                f"wpapsk={entry.get('WifiWpapsk', '(absent)')!r}"
            )
    except RouterError as exc:
        print(f"WLAN settings: {exc}")

    try:
        show("net-mode", client.get_net_mode())
    except RouterError as exc:
        print(f"net-mode: {exc}")

    try:
        show("antenna-type", client.get_antenna_type())
    except RouterError as exc:
        print(f"antenna-type: {exc}")

    try:
        print(f"\n== antenna-set-type ==\n{client.get_antenna_set_type()}")
    except RouterError as exc:
        print(f"antenna-set-type: {exc}")

    try:
        signal = client.get_signal()
        show("signal", signal.get("raw", {}))
        print(
            "Parsed:",
            {key: signal.get(key) for key in ("rsrp", "rssi", "sinr", "rsrq", "band")},
        )
    except RouterError as exc:
        print(f"signal: {exc}")

    try:
        show("autoupdate-config", client.get_autoupdate_config())
    except RouterError as exc:
        print(f"autoupdate-config: {exc}")

    try:
        client.logout()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
