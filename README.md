# B525 Router Setup

A complete setup suite for the Huawei B525s-65a LTE router, with a Windows
desktop dashboard and an Android companion app. Both clients sign in
automatically, reuse a recent session, run first-time setup, and expose live
signal, device, band, antenna and DNS controls.

## Features

### Windows dashboard

- Automatic router sign-in with a short-lived session cache and clean logout.
- First-time Quick Setup when the router still uses its factory password:
  enables automatic firmware updates, applies the configured Wi-Fi and admin
  credentials, locks LTE Band 3 (1800 MHz), and selects the External antenna.
- Live signal gauges for RSRP, RSSI, SINR and RSRQ.
- Immediate LTE band, antenna and DNS controls, verified after each change.
- One-click router reboot from the header, with confirmation.
- Wi-Fi and Wired client counts, refreshed automatically.
- Single windowed executable; no Python installation required.

### Android app

- Full-screen dark dashboard matching the Windows layout.
- Auto Setup runs at launch and can be re-run from the main screen.
- Does not change the Wi-Fi SSID, Wi-Fi key, or router admin password.
- Locks LTE Band 3 (1800 MHz), selects the External antenna, and reads live
  signal values.
- Shows a reconnect banner and resumes setup if the router's radio restarts.
- Keeps traffic bound to the router's Wi-Fi network so Android does not fall
  back to mobile data.
- Router address and admin password can be changed in the in-app settings;
  reboot is available with confirmation.
- Built-in update checker with a Download & Install flow for new GitHub
  releases.

## Quick Start

### Windows

1. Download `dist\B525-AutoSetup.exe`.
2. Double-click the executable — no installation is required.
3. For first-time setup, connect the PC by Ethernet. Wi-Fi clients will
   disconnect briefly when the router's wireless settings are applied.

### Android

1. Download `dist\B525-Mobile.apk`.
2. Allow installation from unknown sources when prompted.
3. Connect the phone to the router's Wi-Fi network.
4. Open the app. Auto Setup starts automatically.

## Dashboard Gauges & Controls

| Gauge | Range | Unit |
|-------|-------|------|
| RSRP | `-120 .. -75` | dBm |
| RSSI | `-100 .. -50` | dBm |
| SINR | `-5 .. +25` | dB |
| RSRQ | `-20 .. -3` | dB |

Gauge fill runs from red through orange and yellow to green on a gray track.
Signal values and connected-device counts refresh every 2 seconds.

The dashboard provides three router controls, each applied immediately and
verified against the router:

- **LTE band** — Auto, 2G/3G/4G-only modes, single LTE bands, and 4G+
  carrier-aggregation combinations.
- **Antenna** — External, Internal, Auto or Mix.
- **DNS** — Auto (ISP), Google DNS, or Cloudflare DNS.

**Wi-Fi** and **Wired** badges show the number of connected clients.

## Building from Source

### Windows

Requirements: Python 3.10 or newer, plus `requests`, `pyinstaller` and
`pillow`.

```powershell
python -m pip install requests pyinstaller pillow
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

The build produces `dist\B525-AutoSetup.exe`.

### Android

See [`android/README.md`](android/README.md) for the full toolchain and build
instructions. The short version:

```powershell
$env:JAVA_HOME = "C:\path\to\jdk-17"
$env:ANDROID_HOME = "C:\path\to\android-sdk"
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
gradle :app:assembleDebug
```

The build produces `android\app\build\outputs\apk\debug\B525-Mobile.apk`.

### Configuration

The desktop client uses the values configured in `router_client.py`:

- admin password: `<configured-admin-password>`
- Wi-Fi SSID: `<configured-ssid>`
- Wi-Fi key: `<configured-wifi-key>`

Never commit real credentials to a public repository.

## Router Compatibility

Tested against a Huawei B525s-65a with:

- Software version `11.170.61.00.632`
- Web UI version `21.100.44.00.03`
- SCRAM authentication enabled

Other HiLink firmware versions may expose different fields or endpoints.
Verify compatibility before running first-time setup.
