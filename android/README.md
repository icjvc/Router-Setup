# B525 Mobile (Android)

Standalone Android app that reuses the proven B525 HiLink client from the
Windows dashboard. The UI is a full-screen dark WebView; networking and router
logic run in embedded Python through Chaquopy.

## Artifact

```
<repository root>\dist\B525-Mobile.apk
```

- Package: `com.elliot.b525mobile`
- `minSdk 26`, `compileSdk 35`, `targetSdk 35`
- ABI: `arm64-v8a`
- Debug-signed; enable installation from unknown sources.

## Behavior

- Connect the phone to the router's Wi-Fi before opening the app.
- Auto Setup starts automatically at launch and can be re-run from the button.
- It signs in with `admin1234`, falling back to the factory `admin` password.
- It does **not** change the Wi-Fi SSID, Wi-Fi password, or admin password.
- It locks LTE Band 3 (1800 MHz), selects the External antenna, and reads live
  signal values.
- If the router drops while its radio restarts, the app polls
  `api/webserver/SesTokInfo` every 1.5 seconds for up to 35 seconds, refreshes
  the token, shows the reconnect banner, and resumes Auto Setup.
- The phone process is bound to the router's Wi-Fi network so Android does not
  route `192.168.8.1` over mobile data.
- Router address and admin password can be changed in the in-app settings.
  Reboot is available from settings with confirmation.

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
  handles lockout code `108010` by pausing retries.
- The reboot endpoint is implemented but was not verified against the live
  router during development.
