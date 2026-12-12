# B525 LTE Auto Setup

A standalone Windows dashboard for the Huawei B525s-65a. It signs in to the
router automatically, reuses a recently cached session, runs the first-time
setup when the router still uses its factory password, and shows live signal,
device, band, antenna and DNS controls.

The app is written in Python with Tkinter, performs all network work on a
background thread, and is packaged as a single windowed executable.

## Repository contents

- **Windows dashboard** — source at the repository root, built as
  `dist\B525-AutoSetup.exe`.
- **Android app** — source in `android\`, built as `dist\B525-Mobile.apk`.
  See `android\README.md` for build and usage details.

## Windows deliverable

```
dist\B525-AutoSetup.exe
```

Double-click the executable. No Python installation is required.

## Launch behavior

1. If a session was saved in the last 60 seconds, the app probes the router and
   reuses it.
2. Otherwise it signs in. The configured password `admin1234` is tried first;
   the factory default `admin` is only a fallback.
3. If `admin1234` works, the app enters dashboard mode immediately and changes
   nothing on the router.
4. If only `admin` works, the full Quick Setup runs automatically with no
   confirmation popups:
   - enables automatic firmware updates;
   - sets the primary 2.4 GHz Wi-Fi to `zain-B525-CA08` / `12345677`;
   - changes the router admin password to `admin1234`;
   - signs in again;
   - locks LTE Band 3 (1800 MHz);
   - sets both antenna ports to External.
5. The app then starts live polling and leaves the router alone.

A lockout response (`108010`) stops the login sequence immediately, so the app
never burns through repeated retries. Wait for the router's lockout timer to
expire before trying again.

### Session reuse and clean logout

The cookie and token are cached in `%TEMP%\b525_session.json` for 60 seconds.
Closing the window saves the session and starts a detached cleanup helper that
logs out after the reuse window. If the app is reopened in that window, the
cache timestamp is refreshed and the pending logout is skipped.

The cache contains the router password so an expired session can be renewed
automatically. Delete the file if you do not want it left on the computer.

## Dashboard

The window is fixed at `940x650`, cannot be resized or maximized, and shows only
Minimize and Close buttons. There is a single **Refresh** control; connection,
setup and monitoring start automatically.

### Signal gauges

| Gauge | Range | Unit |
|-------|-------|------|
| RSRP | `-120 .. -75` | dBm |
| RSSI | `-100 .. -50` | dBm |
| SINR | `-5 .. +25` | dB |
| RSRQ | `-20 .. -3` | dB |

Gauge fill runs from red through orange and yellow to green on a gray track.
Signal values and connected-device counts refresh every 2 seconds.

### Router controls

All three dropdowns apply immediately and are verified against the router:

- **LTE band** — the firmware's own list of Auto, 2G/3G/4G-only modes, single
  LTE bands and 4G+ carrier-aggregation combinations. The current mode and band
  are selected when the dashboard loads. Band 3 is stored as `LTEBand=4`.
- **Antenna** — External, Internal, Auto or Mix, written through
  `api/device/antenna_set_type`.
- **DNS** — Auto (ISP) disables manual DNS; Google DNS uses `8.8.8.8` /
  `8.8.4.4`; Cloudflare DNS uses `1.1.1.1` / `1.0.0.1`. Settings are written
  through `api/cradle/basic-info` with the firmware's whole-document RSA
  encryption.

**Wi-Fi** and **Wired** badges show the number of connected clients, refreshed
with the same 2-second polling loop.

## Important notes

- **First launch can change router settings.** The 2.4 GHz name/key, admin
  password, LTE band and antenna mode are written only when the app signs in
  with the factory `admin` password.
- The app never changes 5 GHz or guest Wi-Fi settings.
- Use an Ethernet connection when running the first-time setup. Wi-Fi devices
  on the 2.4 GHz network will disconnect when the new name/key is applied.
- If the 2.4 GHz network is disabled, setup stops with a message instead of
  silently enabling it.
- The auto-update configuration exposes only the firmware's `auto_update` and
  `ui_download` switches. The 03:00–05:00 idle update window is managed by the
  router firmware.
- Band 3 is `LTEBand=4`; `NetworkMode=03` means LTE-only.
- Router password, SSID, Wi-Fi key and other constants are defined near the top
  of `router_client.py`.

If something fails, the app shows the failing step and a readable reason. The
log is written to:

```
%LOCALAPPDATA%\B525 Auto Setup\logs\app.log
```

## Building from source

Requirements on Windows:

- Python 3.10+
- `requests`, `pyinstaller`, `pillow`

```powershell
python -m pip install requests pyinstaller pillow
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

`build.ps1` regenerates the icon when needed and produces
`dist\B525-AutoSetup.exe` with PyInstaller `--onefile --noconsole`.

## Development tools

Read-only live probe (login and GET requests only; no configuration writes):

```powershell
python tools\probe_readonly.py
```

Run the automated tests against the local mock router (no real router access):

```powershell
python -m unittest discover -s tests -v
```

Project layout:

```
main.py                  GUI entry point, logging and session-janitor mode
ui.py                    Fixed dark dashboard, gauges and router controls
flow.py                  Automatic startup and six-step Quick Setup workflow
router_client.py         HiLink client: session cache, login, tokens, RSA, APIs
tests/mock_router.py     Local HiLink mock server
tests/test_flow.py       Flow, login, session, control and parser tests
tools/make_icon.py       Icon generator
tools/probe_readonly.py  Live read-only diagnostic probe
build.ps1                PyInstaller build script
```

## Compatibility

Tested against a Huawei B525s-65a with:

- Software version `11.170.61.00.632`
- Web UI version `21.100.44.00.03`
- SCRAM login enabled
- 2.4 GHz primary SSID at index 0 in `api/wlan/multi-basic-settings`

Other HiLink firmware versions may expose different XML fields or endpoints.
The read-only probe is the safest way to check compatibility before running the
first-time setup.
