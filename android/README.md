# B525 Mobile (Android)

The Android companion to the B525 Router Setup suite. It reuses the proven
B525 HiLink client from the Windows dashboard, with a full-screen dark WebView
and embedded Python running through Chaquopy.

## Features

- Auto Setup at launch and from the main screen.
- Signs in with the configured admin password, falling back to the router's
  factory default password.
- Does **not** change the Wi-Fi SSID, Wi-Fi key, or router admin password.
- Locks LTE Band 3 (1800 MHz), selects the External antenna, and reads live
  signal values.
- Reconnect handling: if the router drops while its radio restarts, the app
  polls for up to 35 seconds, refreshes its token, shows a banner, and resumes
  Auto Setup.
- Binds the app process to the router's Wi-Fi network so Android does not route
  router traffic over mobile data.
- Router address and admin password can be changed in the in-app settings.
  Reboot is available from settings with confirmation.
- Built-in update checker for GitHub releases, with a Download & Install flow
  and a fallback message when the phone is offline.

## Quick Start

1. Download `dist\B525-Mobile.apk`.
2. Allow installation from unknown sources when prompted.
3. Connect the phone to the router's Wi-Fi network.
4. Open the app. Auto Setup starts automatically.

## Build

Requirements:

- JDK 17
- Android SDK with platform 35 and build-tools 35.0.0
- Gradle 8.9
- Python 3.13 (Chaquopy build interpreter)
- Chaquopy 17.2.0 and Android Gradle Plugin 8.7.3 (resolved by Gradle)

Create `android/local.properties` with the SDK path (not committed):

```properties
sdk.dir=C\:\\path\\to\\android-sdk
```

The build interpreter is configured in `app/build.gradle.kts`. Adjust it if
Python 3.13 is installed elsewhere.

```powershell
$env:JAVA_HOME = "C:\path\to\jdk-17"
$env:ANDROID_HOME = "C:\path\to\android-sdk"
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
gradle :app:assembleDebug
```

The build produces `app/build/outputs/apk/debug/app-debug.apk`, then copies it
to `app/build/outputs/apk/debug/B525-Mobile.apk` as the stable artifact name.
The prebuilt copy lives in the repository's `dist\` folder.

## Notes

- Huawei routers limit repeated admin sign-ins. The app keeps one session and
  pauses retries when the router reports a lockout.
- The reboot endpoint is implemented but has not been verified against every
  firmware version.
