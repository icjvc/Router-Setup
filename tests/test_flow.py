"""End-to-end tests for the setup flow against a local mock HiLink router.

Run from the project root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
for path in (ROOT, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

from flow import SetupFlow  # noqa: E402
from mock_router import MockRouter  # noqa: E402
from router_client import (  # noqa: E402
    AuthError,
    B525Client,
    TARGET_PASSWORD,
    TARGET_SSID,
    run_session_janitor,
)


class FlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.router = MockRouter().start()
        self.addCleanup(self.router.stop)

    def _run(self) -> list[dict]:
        events: list[dict] = []
        client = B525Client(self.router.url)
        flow = SetupFlow(client, events.append, threading.Event())
        flow.run()
        return events

    def test_full_quick_setup_flow(self) -> None:
        router = self.router
        before = [dict(entry) for entry in router.state.ssids]

        events = self._run()

        fatal = [event for event in events if event.get("type") == "fatal"]
        self.assertFalse(fatal, fatal)
        self.assertEqual(events[-1].get("type"), "complete")

        state = router.state
        self.assertEqual(state.password, TARGET_PASSWORD)
        self.assertEqual(state.password_changes, 1)
        self.assertIn(";enc", state.password_content_type)
        self.assertTrue(state.password_body)
        self.assertTrue(all(c in "0123456789abcdef" for c in state.password_body))

        self.assertEqual(state.ssid, TARGET_SSID)
        self.assertEqual(state.wlan_posts, 1)
        self.assertIn(";enp", state.wlan_content_type)
        self.assertTrue(state.wifi_key_encrypted)
        self.assertNotEqual(state.wifi_key_encrypted, "12345677")
        self.assertEqual(state.auto_update, "1")
        self.assertEqual(state.auto_posts, 1)

        self.assertEqual(state.mode, "03")
        self.assertEqual(state.lte_band, "4")
        self.assertEqual(state.network_band, "3FFFFFFF")
        self.assertEqual(state.band, 3)
        self.assertEqual(state.antenna, 1)

        # 5 GHz and guest networks must be byte-for-byte unchanged.
        after = state.ssids
        for index in (1, 2, 3):
            for field in ("WifiSsid", "WifiEnable", "WifiAuthmode"):
                self.assertEqual(
                    before[index][field],
                    after[index][field],
                    f"SSID {index} field {field} changed",
                )

        summary = [e for e in events if e.get("type") == "summary"][-1]["data"]
        self.assertTrue(summary["band_locked"])
        self.assertEqual(summary["serving_band"], 3)
        self.assertTrue(summary["antenna_external"])
        self.assertEqual(summary["ssid"], TARGET_SSID)
        self.assertEqual(summary["signal"]["rsrp"], -89.0)
        self.assertEqual(summary["signal"]["rssi"], -55.0)
        self.assertEqual(summary["signal"]["sinr"], 13.0)
        self.assertEqual(summary["signal"]["rsrq"], -7.0)

        steps = {e["index"]: e["state"] for e in events if e.get("type") == "step"}
        self.assertEqual(steps[1], "done")
        self.assertEqual(steps[2], "done")
        self.assertEqual(steps[3], "done")
        self.assertEqual(steps[4], "done")
        self.assertEqual(steps[5], "done")
        self.assertEqual(steps[6], "done")

    def test_already_configured_skips_quick_setup(self) -> None:
        self.router.state.password = TARGET_PASSWORD

        events = self._run()

        self.assertFalse([e for e in events if e.get("type") == "fatal"])
        steps = {e["index"]: e["state"] for e in events if e.get("type") == "step"}
        self.assertEqual(steps[2], "skipped")
        self.assertEqual(steps[3], "skipped")
        self.assertEqual(steps[4], "skipped")
        self.assertEqual(steps[5], "skipped")
        self.assertEqual(steps[6], "done")

        state = self.router.state
        self.assertEqual(state.wlan_posts, 0)
        self.assertEqual(state.auto_posts, 0)
        self.assertEqual(state.password_changes, 0)
        self.assertEqual(state.ssid, "OldRouter")
        self.assertEqual(state.lte_band, "7FFFFFFFFFFFFFFF")
        self.assertEqual(state.antenna, 0)
        self.assertEqual(state.netmode_posts, 0)
        self.assertEqual(state.antenna_posts, 0)

    def test_login_prefers_admin1234_without_extra_attempt(self) -> None:
        self.router.state.password = TARGET_PASSWORD
        client = B525Client(self.router.url, use_session_cache=False)
        password = client.login()
        self.assertEqual(password, TARGET_PASSWORD)
        self.assertEqual(self.router.state.login_challenges, 1)
        client.logout()

    def test_factory_password_falls_back_to_admin_after_one_rejection(self) -> None:
        self.router.state.password = "admin"
        client = B525Client(self.router.url, use_session_cache=False)
        password = client.login()
        self.assertEqual(password, "admin")
        self.assertEqual(self.router.state.password, "admin")
        self.assertEqual(self.router.state.login_challenges, 2)
        self.assertEqual(self.router.state.logins, 1)
        client.logout()

    def test_lockout_stops_login_sequence_immediately(self) -> None:
        self.router.state.lockout = True
        client = B525Client(self.router.url, use_session_cache=False)
        with self.assertRaises(AuthError) as caught:
            client.login()
        self.assertEqual(caught.exception.code, "108010")
        self.assertEqual(self.router.state.login_challenges, 1)

    def test_cached_session_is_reused_without_a_new_login(self) -> None:
        self.router.state.password = TARGET_PASSWORD
        with tempfile.TemporaryDirectory() as folder:
            cache = os.path.join(folder, "b525_session.json")
            first = B525Client(self.router.url, session_cache_path=cache)
            self.assertEqual(first.login(), TARGET_PASSWORD)
            self.assertEqual(self.router.state.login_challenges, 1)
            self.assertIsNotNone(first.save_session())
            first.close()

            second = B525Client(self.router.url, session_cache_path=cache)
            self.assertEqual(second.login(), TARGET_PASSWORD)
            self.assertEqual(self.router.state.login_challenges, 1)
            self.assertTrue(second.logged_in)
            second.logout()
            self.assertFalse(os.path.exists(cache))

    def test_deferred_logout_ends_the_cached_session(self) -> None:
        self.router.state.password = TARGET_PASSWORD
        with tempfile.TemporaryDirectory() as folder:
            cache = os.path.join(folder, "b525_session.json")
            client = B525Client(self.router.url, session_cache_path=cache)
            client.login()
            timestamp = client.save_session()
            self.assertIsNotNone(timestamp)
            client.close()
            self.assertTrue(self.router.state.logged_in)

            run_session_janitor(timestamp, cache, delay=0.05)

            self.assertFalse(self.router.state.logged_in)
            self.assertFalse(os.path.exists(cache))

    def test_reopened_app_keeps_the_cached_session(self) -> None:
        self.router.state.password = TARGET_PASSWORD
        with tempfile.TemporaryDirectory() as folder:
            cache = os.path.join(folder, "b525_session.json")
            client = B525Client(self.router.url, session_cache_path=cache)
            client.login()
            closed_at = client.save_session()
            client.close()
            # Simulate the app reopening and refreshing the cache timestamp.
            reopened = B525Client(self.router.url, session_cache_path=cache)
            self.assertEqual(reopened.login(), TARGET_PASSWORD)
            reopened.save_session()

            run_session_janitor(closed_at, cache, delay=0.05)

            self.assertTrue(self.router.state.logged_in)
            self.assertTrue(os.path.exists(cache))
            reopened.logout()

    def test_band_antenna_dns_and_device_controls(self) -> None:
        self.router.state.password = TARGET_PASSWORD
        client = B525Client(self.router.url, use_session_cache=False)
        client.login()
        try:
            options = client.get_band_options()
            codes = {option["code"] for option in options}
            self.assertIn("07", codes)
            self.assertIn("19", codes)
            self.assertIn("24", codes)
            self.assertIn("A0", codes)

            result = client.set_net_mode("19")
            self.assertTrue(result["applied"])
            self.assertEqual(self.router.state.mode, "03")
            self.assertEqual(self.router.state.lte_band, "5")

            result = client.set_net_mode("A3")
            self.assertEqual(self.router.state.mode, "03")
            self.assertEqual(self.router.state.lte_band, "7FFFFFFFFFFFFFFF")

            antenna = client.set_antenna_type(2)
            self.assertEqual(antenna["set_type"], 2)
            self.assertEqual(self.router.state.antennasettype, 2)
            self.assertEqual(self.router.state.antenna, 0)

            dns = client.set_dns("Google DNS")
            self.assertEqual(dns["provider"], "Google DNS")
            self.assertEqual(self.router.state.dns["dynamicsetdnsmanual"], "1")
            self.assertEqual(self.router.state.dns["dynamicprimarydns"], "8.8.8.8")
            self.assertEqual(self.router.state.dns["dynamicsecondarydns"], "8.8.4.4")
            self.assertEqual(self.router.state.dns_posts, 1)

            client.set_dns("Auto (ISP)")
            self.assertEqual(self.router.state.dns["dynamicsetdnsmanual"], "0")
            self.assertEqual(self.router.state.dns["dynamicprimarydns"], "0.0.0.0")

            devices = client.get_connected_devices()
            self.assertEqual(devices["wireless"], 2)
            self.assertEqual(devices["wired"], 1)
        finally:
            client.logout()

    def test_legacy_login_fallback(self) -> None:
        self.router.state.scram = False
        client = B525Client(self.router.url)
        password = client.login()
        self.assertEqual(password, "admin")
        self.assertFalse(client.scram_supported)
        self.assertTrue(client.logged_in)
        self.assertEqual(client.get_device_information().get("DeviceName"), "B525s-65a")
        client.close()

    def test_signal_parser_handles_units_and_missing_values(self) -> None:
        client = B525Client(self.router.url)
        client.connect()
        client.login()
        signal = client.get_signal()
        self.assertEqual(signal["rsrp"], -105.0)
        self.assertEqual(signal["rssi"], -75.0)
        self.assertEqual(signal["sinr"], 2.0)
        self.assertEqual(signal["rsrq"], -12.0)
        self.assertEqual(signal["band"], 1)
        client.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
