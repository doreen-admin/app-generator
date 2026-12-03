# Mobile App: Building an Executable

How to turn the generated Expo app (`mobile/`, see [mobile-app.md](mobile-app.md)) into an installable
Android `.apk`, what iOS needs, how the app finds its API, and the release settings that give the app its own
identity, icon, EAS project and build profiles (`x-generator.mobile`, Issue #987).

Each step carries a label:

- **verified**: run end to end on a Linux (WSL2) host while writing this page.
- **read**: taken from the linked official documentation or from the generator source, not run.
- **not run**: described, never executed.

## Routes by goal

The sections below are ordered by topic, not by task. Pick the goal, then read only the sections its row
names, in that order. Every route starts with [Before any route](#before-any-route-generate-mobile).

| Goal | Read, in order | Expo account | Status |
|---|---|---|---|
| Develop: run the app on a phone without building it (Expo Go) | [Expo Go against a development server](#expo-go-against-a-development-server), [Pointing the app at an API](#pointing-the-app-at-an-api) | No | Not run as a whole |
| Develop: debug APK on the Android emulator, JavaScript from Metro | [Host setup](#host-setup-ubuntu-on-wsl2), [Android `.apk`](#android-apk) (debug rows), [Debug APK against a local server](#debug-apk-against-a-local-server), [Using the emulator](#using-the-emulator) | No | Verified |
| Develop: development build (`expo-dev-client`) | [Release settings](#release-settings-x-generatormobile) (`development_client`), [Development build](#development-build-not-run) | Only for the EAS route | Not run |
| Test: release APK sideloaded on a device or emulator | [Host setup](#host-setup-ubuntu-on-wsl2), [Release settings](#release-settings-x-generatormobile) (at least `android_package`), [Android `.apk`](#android-apk), [Release APK against a deployed API](#release-apk-against-a-deployed-api), [Installing on an Android phone](#installing-on-an-android-phone-not-run) | No | Verified up to the build; the start against a deployed API is not run |
| Test: internal build for testers from EAS (`preview` profile) | [Release settings](#release-settings-x-generatormobile), [EAS Build uploads](#eas-build-uploads-gitignored-mobile), [EAS Build instead of a local build](#eas-build-instead-of-a-local-build-not-run) | Yes | Not run |
| Release: Play Store and App Store (`production` profile) | [Release settings](#release-settings-x-generatormobile), [Checklist before a store release](#checklist-before-a-store-release), [App Store and TestFlight with EAS](#app-store-and-testflight-with-eas-not-run) | Yes | Not run |

A local Gradle build (the first four rows) has no store-ready signing key and no build numbering: its APK is
signed with the debug keystore and keeps version code 1 (see [Android `.apk`](#android-apk)). Store builds go
through EAS.

## Before any route: generate `mobile/`

`mobile/` exists only after the schema turns it on and `generate-code` runs. The steps, in this order:

1. Set `x-generator.mobile.enabled: true` in the schema ([mobile-app.md](mobile-app.md#turning-generation-on)).
2. Add the release settings the route needs ([Release settings](#release-settings-x-generatormobile)). They
   go in **before** `expo prebuild`: the application id, icon, splash and plugins are copied into the native
   project when it is generated.
3. Run `npm run generate-code` from the repository root.
4. `cd mobile && npm install`. `mobile/` is its own npm project.

In a consumer repository the generator lives in the `app-generator/` submodule, so the commands run from
`app-generator/` and the app is `app-generator/mobile/`. Every command on this page that says "from `mobile/`"
means that directory.

`mobile/app.json`, `mobile/app.config.js` and `mobile/eas.json` are generated output, and the next
`generate-code` overwrites a hand edit. Change the schema instead.

**After changing a release setting**, run `generate-code` again and regenerate the native project with
`npx expo prebuild --platform android --clean`. Without `--clean`, an `android/` directory from an earlier run
keeps the old application id, icon and plugins (read: <https://docs.expo.dev/workflow/prebuild/>; not run).

## Host setup (Ubuntu on WSL2)

The tools are installed by hand. They are not npm packages, so there is no `package.json` line to bump: the JDK
and system libraries come from apt (root), the Android SDK from Google's `sdkmanager`, and the SDK versions are
dictated by the React Native version in `mobile/package.json`. No setup script is generated; follow these
steps once per host. All steps below are verified unless marked otherwise.

### 1. JDK

```bash
sudo apt install default-jdk        # Ubuntu 26.04: openjdk-25-jdk
echo 'export JAVA_HOME=/usr/lib/jvm/java-25-openjdk-amd64' >> ~/.bashrc
```

Gradle 9.4 runs on JDK 25. React Native documents JDK 17; try it if a build fails with a Java error.

Set `JAVA_HOME` in `~/.bashrc`, not by `source /etc/environment`. That file holds a full
`PATH="/usr/local/sbin:..."` line, so sourcing it **replaces** `PATH` in the current shell and drops nvm's
`~/.nvm/versions/node/*/bin`: `npm` and `node` are "not found" until a new terminal is opened.

### 2. Android command-line tools

Download "Command line tools only" for Linux from <https://developer.android.com/studio#command-tools>.

```bash
sudo apt install unzip
mkdir -p ~/Android/Sdk/cmdline-tools
unzip commandlinetools-linux-*_latest.zip -d ~/Android/Sdk/cmdline-tools
mv ~/Android/Sdk/cmdline-tools/cmdline-tools ~/Android/Sdk/cmdline-tools/latest
```

Add to `~/.bashrc`:

```bash
export ANDROID_HOME=$HOME/Android/Sdk
export PATH="$ANDROID_HOME/emulator:$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$PATH"
```

Then **open a new terminal**. A terminal opened before the edit has no `sdkmanager` on `PATH`.

- Do not `apt install sdkmanager` to fix "command not found". That package is a different program, and run as
  `sudo sdkmanager` it is the one that runs (sudo's own `PATH`). The SDK lives in a directory you own
  (`~/Android/Sdk`), and Google's `sdkmanager` needs no `sudo` there.
- Do not `apt install google-android-emulator-installer` either. It puts `/usr/bin/emulator` (an SDK under
  `/usr/lib/android-sdk`) ahead of `$ANDROID_HOME/emulator`, so `emulator -avd` starts the wrong emulator.
  `type -a sdkmanager emulator` must list `~/Android/Sdk/...` first.

### 3. SDK packages

The versions come from React Native's version catalog. Read them after `npm install` in `mobile/`:

```bash
grep -E '^(minSdk|targetSdk|compileSdk|buildTools|ndk) *=' mobile/node_modules/react-native/gradle/libs.versions.toml
```

For React Native 0.88 (Expo 58) that is compileSdk 37, targetSdk 36, minSdk 24, build tools 37.0.0. The NDK version
is `27.1.12297006`.

```bash
sdkmanager "platform-tools" "platforms;android-37.0" "build-tools;37.0.0" "ndk;27.1.12297006"
sdkmanager --licenses
```

- The platform package is named `platforms;android-37.0`, not `platforms;android-37`. Check the exact name with
  `sdkmanager --list | grep 'platforms;android-37'`.
- Run `sdkmanager --licenses` **after** installing and accept every license. Running it only before the
  install was not enough.
- With the licenses accepted, Gradle downloads what the build needs beyond this list on the first build (on
  this host: `build-tools;36.0.0` and `cmake;3.22.1`).

### 4. Emulator

```bash
sdkmanager "emulator" "system-images;android-36;google_apis;x86_64"
sudo apt install libpulse0                    # qemu-system-x86_64 fails to load libpulse.so.0 without it
sudo usermod -aG kvm $USER                    # then, in Windows PowerShell: wsl --shutdown
avdmanager create avd -n pixel36 -k "system-images;android-36;google_apis;x86_64" -d pixel_7
```

- An x86_64 emulator needs hardware acceleration: read and write access to `/dev/kvm` (group `kvm`). WSL2
  exposes `/dev/kvm` as `root:kvm`. The new group takes effect after `wsl --shutdown` and a new WSL session.
  Without it the emulator stops with `x86_64 emulation currently requires hardware acceleration!`. Software
  emulation (`-accel off`) did not finish booting in 23 minutes and is not usable.
- `avdmanager` prints `Error: Could not load devices from .../system-images/android-36/google_apis/x86_64/devices.xml`.
  Phone images ship no `devices.xml`, and the AVD is created anyway. Check with `emulator -list-avds`.
- On a host whose user is not in the `kvm` group, only the APK build works.

## Android `.apk`

The build needs no Expo account and no external build service. It uses the JDK, the Android SDK and NDK
from Google's hosts, and Gradle.

| Step | Command (from `mobile/`) | Status |
|---|---|---|
| Install dependencies | `npm install` | verified |
| Generate the native project | `npx expo prebuild --platform android` (add `--clean` after a release setting changed, see [Before any route](#before-any-route-generate-mobile)) | verified without `--clean` |
| Build a release APK | `cd android && ./gradlew assembleRelease` | verified: `BUILD SUCCESSFUL in 15m 5s`, 547 tasks, cold Gradle home |
| Build a debug APK | `cd android && ./gradlew assembleDebug -PreactNativeArchitectures=x86_64` | verified: 12m 13s, 80 MB |
| Start the emulator | `emulator -avd pixel36 &`, then `adb devices` lists `emulator-5554` | verified |
| Install on an emulator or device | `adb install -r android/app/build/outputs/apk/release/app-release.apk` | verified |
| Launch and reach the login screen | start the app on the device | verified for the debug APK with Metro; the release APK against a deployed HTTPS API is not run yet (see [below](#release-apk-against-a-deployed-api)) |

Facts about the result:

- The release APK is `android/app/build/outputs/apk/release/app-release.apk`, 65,160,862 bytes, application id
  `com.anonymous.generatedapp`, version code 1, version name 1.0.0 (verified).
- `expo prebuild` writes `android/app/build.gradle` so the release build is signed with the debug keystore
  (`signingConfig signingConfigs.debug`, verified by reading the generated file). Such an APK installs
  by sideloading but cannot be uploaded to the Play Store. A store release needs its own keystore: build it
  with the EAS `production` profile, which creates and keeps the keystore (`eas credentials`; see
  [Checklist before a store release](#checklist-before-a-store-release)), or configure an upload keystore in
  the native project by hand (not covered here).
- A local Gradle build does not read `mobile/eas.json`. The `env` of a build profile, including
  `api_base_url`, applies to EAS Build only; a local build takes `EXPO_PUBLIC_API_BASE_URL` from `mobile/.env`
  or the shell (see [Release APK against a deployed API](#release-apk-against-a-deployed-api)).
- A debug APK loads its JavaScript from a running Metro server (`npx expo start` plus
  `adb reverse tcp:8081 tcp:8081`). A release APK carries the bundled JavaScript and starts on its own:
  it needs neither Metro nor `adb reverse`.
- Pass `-PreactNativeArchitectures=x86_64` for an x86_64 emulator; omit it for a build that covers every device
  architecture (larger and slower).
- The build host needs about 12 GB for the SDK and NDK and 3.5 GB for the Gradle home.
- Without `x-generator.mobile.android_package` every generated app has the same application id (see
  [Release settings](#release-settings-x-generatormobile)), so installing the APK of one consumer project replaces
  the app of another on the same device.
- A local Gradle build keeps version code 1: build numbers are counted by EAS (`appVersionSource: remote`), not
  written to `app.json`. A store upload needs an EAS build, or a version code set by hand in the native project.

### Installing on an Android phone (not run)

Sideload the release APK: connect the phone with USB debugging enabled and run `adb install`, or copy the file
to the phone and open it after allowing installs from that source. Expo describes the same two routes for an
internal-distribution APK: <https://docs.expo.dev/build/internal-distribution/> (read). From WSL2, a USB phone
needs `usbipd-win` on the Windows side; Android 11+ wireless debugging (`adb pair`, `adb connect`) avoids USB.

### Using the emulator

The emulator runs inside WSL2. WSLg shows its window on the Windows desktop, and `adb` finds it without any
connect step. Use ports 5554 to 5584 for the emulator console so `adb devices` finds it.

Text input:

- **The on-screen keyboard does not open in most text fields; only a small vertical toolbar (microphone,
  backspace, check, emoji, menu) appears. Password fields get the full keyboard.** This is Gboard's stylus
  handwriting mode ("Write in text fields", on by default on Android 14+), which the emulator's pointer input
  triggers. Password fields are excluded from handwriting, which is why they behave. It is not an app bug.
  Turn it off:
  ```bash
  adb shell settings put secure stylus_handwriting_enabled 0
  ```
  The menu button on the toolbar also switches back to the keyboard for the moment.
- The AVD is created with `hw.keyboard=no`, so the PC keyboard does not type into the app. Set `hw.keyboard=yes`
  in `~/.android/avd/<name>.avd/config.ini` and restart the emulator to type with the PC keyboard.
- The emulator shares the host clipboard; Gboard offers its content as a suggestion.

When the app closes right after it starts, read the reason with `adb logcat -d -b crash`. A JavaScript error is
reported as `com.facebook.react.common.JavascriptException: Error: <message>`.

### EAS Build instead of a local build (not run)

`eas build --platform android --profile preview` builds on Expo's servers and needs an Expo account. The
generated `mobile/eas.json` has the profile (see [Release settings](#release-settings-x-generatormobile)); the
upload needs a repository-root `.easignore`, see [EAS Build uploads](#eas-build-uploads-gitignored-mobile). `distribution: "internal"` makes the build an APK instead of an
AAB (read: <https://docs.expo.dev/build/internal-distribution/>). `eas build --local` runs the same build on
the host.

### Development build (not run)

A development build is the app with `expo-dev-client`: it carries the app's own native modules, like a release
build, and loads its JavaScript from Metro, like the debug APK. Use it where Expo Go falls short (a native module
Expo Go lacks, Face ID, the app's own icon and application id). The steps are read from
<https://docs.expo.dev/develop/development-builds/create-a-build/>; none is run here.

1. Set `development_client: true` in `x-generator.mobile`, optionally with `api_base_url.development`, then
   `generate-code` and `npm install` in `mobile/`. This adds `expo-dev-client` to `mobile/package.json` and the
   `development` profile to `mobile/eas.json`.
2. Build it, by either route:
   - Locally (no Expo account): `npx expo prebuild --platform android --clean`, then
     `cd android && ./gradlew assembleDebug -PreactNativeArchitectures=x86_64` and `adb install` as for the
     debug APK. `npx expo run:android` does the prebuild, build and install in one step.
   - On EAS: `eas build --platform android --profile development` (needs the
     [`.easignore`](#eas-build-uploads-gitignored-mobile) and an Expo account). The `development` profile's
     `env` sets the API URL only for this build.
3. Start Metro with `npx expo start` from `mobile/` and open the app. With `expo-dev-client` installed,
   `expo start` serves the development build instead of Expo Go, which is why `development_client` is off by
   default.

The API URL follows [Debug APK against a local server](#debug-apk-against-a-local-server): set it where Metro
starts.

## iOS (future steps, not run)

Producing and installing an iOS build is not covered by a verified run. These are the routes and what each needs
(all read):

| Route | Who can install | Needs | Source |
|---|---|---|---|
| App Store | Anyone; Apple states no device or user limit for it | Paid Apple Developer Program membership, an app record in App Store Connect, an App Store build, App Review | <https://docs.expo.dev/submit/ios/>, <https://docs.expo.dev/build/setup/> |
| TestFlight | Up to 100 internal testers (members of the team in App Store Connect) and up to 10,000 external testers (by email or public link); a tester installs on up to 30 devices | The same App Store build uploaded to App Store Connect; the first build shared with external testers needs Beta App Review | <https://developer.apple.com/testflight/> |
| Ad hoc build installed on registered iPhones | Only registered devices | Paid Apple Developer Program membership, the device UDID registered with `eas device:create`, an EAS build; a new device needs a rebuild or `eas build:resign` | <https://docs.expo.dev/build/internal-distribution/> |
| Local iOS build | Depends on the distribution chosen when archiving | A Mac with Xcode | <https://docs.expo.dev/get-started/set-up-your-environment/> |
| Expo Go on the iPhone against a development server | Developers only; see [Expo Go](#expo-go-against-a-development-server) | Per Expo's current setup page, an Apple Developer Program membership and TestFlight | <https://docs.expo.dev/get-started/set-up-your-environment/> |

**The 100-device limit applies to ad hoc distribution only**, not to the App Store or TestFlight. Apple: "Members of
the Apple Developer Program [...] can register up to 100 of the following devices, per product family, per
membership year" (<https://developer.apple.com/help/account/devices/devices-overview/>). Disabling a device during
the year does not give the slot back; the count is restored at the start of the next membership year.

### App Store and TestFlight with EAS (not run)

The App Store does not need a local build or a Mac. EAS Build makes the build on Expo's macOS servers, and EAS
Submit uploads it to App Store Connect; Expo: "Expo Submit works on macOS, Linux, and Windows, so you don't need a
Mac to ship iOS builds" (read: <https://docs.expo.dev/submit/ios/>).

```bash
eas build --platform ios --profile production      # App Store build on Expo's servers
eas submit --platform ios                          # upload to App Store Connect
# or both in one step
eas build --platform ios --profile production --auto-submit
```

- `eas submit` asks for the Apple ID on its first run. Without a prompt (CI), give `ascAppId` (the app's Apple ID
  from App Store Connect, General Information) and either an App Store Connect API key (`ascApiKeyPath`,
  `ascApiKeyIssuerId`, `ascApiKeyId`) or `appleId` with `EXPO_APPLE_APP_SPECIFIC_PASSWORD` in the `submit` profile
  of `eas.json` (read).
- The uploaded build appears in App Store Connect. Add testers there for TestFlight, or submit it for App Review
  for the App Store. The same build serves both.
- `eas build --local` and archiving in Xcode are the alternatives; both need a Mac.
- The app needs `ios_bundle_identifier`, `eas.project_id` and `eas.owner` in `x-generator.mobile`, and an
  `api_base_url.production` (or the variable set on EAS); see [Release settings](#release-settings-x-generatormobile).

### Expo Go against a development server

Expo Go installs nothing of the app on the phone. Metro, started on the development host with `npx expo start`,
sends the JavaScript to Expo Go, and `EXPO_PUBLIC_API_BASE_URL` is inlined into that JavaScript
(see [Pointing the app at an API](#pointing-the-app-at-an-api)). **The API URL is therefore set where Metro starts,
not on the phone**, and Metro has to keep running while the app is used, even when the API is deployed in the cloud.

```bash
# from mobile/, API deployed (for example on Vercel)
npm install
EXPO_PUBLIC_API_BASE_URL=https://<your-app>.vercel.app npx expo start --tunnel
```

Then scan the QR code: with Expo Go on Android, with the camera app on iOS. Not run as a whole; the facts below are
read unless marked otherwise.

- Two connections must work: phone to Metro (the JavaScript) and phone to the API (sign-in and data). A cloud API
  only solves the second.
- Metro serves over the LAN by default. A host in WSL2 sits behind NAT, so a phone usually cannot reach it by the
  LAN address; `--tunnel` serves Metro through ngrok and needs `npm i -g @expo/ngrok` once. Tunnel URLs are public
  and slower (read: <https://docs.expo.dev/more/expo-cli/>).
- The value can also go in `mobile/.env` (`EXPO_PUBLIC_API_BASE_URL=https://...`). Expo CLI loads `.env` files
  and inlines `EXPO_PUBLIC_` variables into the bundle unless `EXPO_NO_DOTENV` / `EXPO_NO_CLIENT_ENV_VARS` is set
  (read). After changing the value, restart Metro; add `--clear` if the old value is still used (not run).
- Expo Go runs the bundle with `__DEV__` true, so the `https://` check in `lib/api-base.ts` does not apply; a
  deployed API is HTTPS anyway. A local API over plain HTTP works only where the phone can reach it.
- The rules of [Pointing the app at an API](#pointing-the-app-at-an-api) apply: no trailing `/`, and a deployment
  behind Vercel Deployment Protection rejects the requests.
- Install Expo Go on Android from the Play Store. On iOS, Expo's setup page requires an Apple Developer Program
  membership: add yourself as an internal tester of Expo Go in App Store Connect and install it through TestFlight,
  or build it with `npx eas-cli@latest go` (read: <https://docs.expo.dev/get-started/set-up-your-environment/>).
- Expo Go must support the app's Expo SDK (58, `package.json.jinja2`). Which SDKs a given Expo Go supports is not
  stated on the pages above; check the version shown in Expo Go.
- Expo calls Expo Go "limited and not useful for building production-grade projects". It is for development only,
  not a way to distribute the app.

Expo Go cannot check an app that needs native modules outside Expo Go's bundled set. The generated app uses
`expo-secure-store`, `expo-local-authentication` and `expo-document-picker`; check the SDK version of the app against
the Expo Go version before relying on it. A development build covers all of them.

Expo Go does not apply the biometric lock to the refresh token: its own `Info.plist` has no
`NSFaceIDUsageDescription`, so `lib/token-storage.ts` stores and reads the token unlocked when
`Constants.executionEnvironment` is `storeClient`. Sign-in works there, but Face ID cannot be checked in Expo Go.
A standalone or development build locks the token as usual; `expo prebuild --platform ios` writes
`NSFaceIDUsageDescription` into its `Info.plist` through the `expo-secure-store` plugin in `app.json`.

## Pointing the app at an API

`EXPO_PUBLIC_API_BASE_URL` is the only API setting (`lib/api-base.ts`). Expo inlines it into the JavaScript
bundle when the app is bundled, so set it for the build (or for Metro), not on the phone.

- A build that is not a development build throws at start when the value does not begin with `https://`. A
  release APK therefore needs an HTTPS URL. A release APK built without the value closes right after start with
  `EXPO_PUBLIC_API_BASE_URL must be https:// in production` in `adb logcat -b crash` (verified).
- The URL must be reachable from the phone. `localhost` on a phone is the phone itself.
- Do not end the value with `/`. The code appends paths such as `/api/mobile/auth/token`, so a trailing slash
  produces `//api/...`.
- Native iOS and Android requests are not subject to CORS ([mobile-app.md](mobile-app.md#running-and-testing));
  CORS applies only to the Expo web bundle in a browser.
- Login uses the mobile token routes under `/api/mobile/auth/`; see [mobile-app.md](mobile-app.md#authentication).
  The deployment must include them, and a Vercel deployment behind Deployment Protection rejects the app's requests (read).

### Debug APK against a local server

Verified: the debug APK on the emulator signed in to and used a local server. The commands below are the
documented way to do it (read); the exact URL used in that run is not recorded.

The debug APK gets its JavaScript, and with it the URL, from Metro, so changing the URL needs no rebuild,
only a Metro restart. A debug build allows plain HTTP (`usesCleartextTraffic` in the debug manifest).

```bash
# from mobile/, with the web app running on port 3000 of the WSL host
EXPO_PUBLIC_API_BASE_URL=http://10.0.2.2:3000 npx expo start
adb reverse tcp:8081 tcp:8081
```

`10.0.2.2` is the emulator's alias for the host's `localhost`. Alternatively run `adb reverse tcp:3000 tcp:3000` and use
`http://localhost:3000`.

### Release APK against a deployed API

Write the URL to `mobile/.env`, which the Expo CLI reads when it bundles:

```bash
echo 'EXPO_PUBLIC_API_BASE_URL=https://staging.example.com' > mobile/.env
cd mobile/android
./gradlew :app:createBundleReleaseJsAndAssets --rerun assembleRelease
```

**Gradle does not treat `mobile/.env` as an input of the bundle task.** After changing only `.env`, a plain
`./gradlew assembleRelease` can keep the previous `index.android.bundle` and the previous APK (verified: the
bundle and APK were older than `.env`, and the URL was not in the bundle). `--rerun` forces the bundle task to run
again (not run yet). If that does not help, delete `android/app/build` and build again.

Check the URL is in the APK before installing it:

```bash
unzip -p app/build/outputs/apk/release/app-release.apk assets/index.android.bundle | strings | grep -c staging.example.com
```

A count of 0 means the bundle does not carry the URL, and the app will close at start.

To test a release APK against a local server, put an HTTPS tunnel (for example cloudflared or ngrok) in
front of it and build with the tunnel's URL (not run).

## Release settings (`x-generator.mobile`)

Every key below is optional. An absent key is left out of the generated files, so a schema that sets only
`enabled: true` gets the development app: no Expo account link, no update checks, no development-client
dependency, and the API URL from `mobile/.env` or the shell. Add the keys when the app is to be shipped.
`code_generator/mobile_release.py` builds the files, `validate.py` (`_validate_mobile_block`) checks the keys.

```yaml
x-generator:
  mobile:
    enabled: true
    slug: acme-orders                    # Expo slug and URL scheme; default generated-app
    version: 1.2.0                       # user-facing version; default 1.0.0
    android_package: com.acme.orders
    ios_bundle_identifier: com.acme.orders
    icon: assets/mobile/icon.png         # repository path, copied to mobile/assets/icon.png
    splash:
      image: assets/mobile/splash.png    # copied to mobile/assets/splash.png
      background_color: "#ffffff"        # default #ffffff
      image_width: 200                   # default 200
    eas:
      project_id: 0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b   # from `eas init` or expo.dev
      owner: acme                        # Expo account or organization
    updates:
      enabled: true                      # over-the-air updates; needs eas.project_id
    development_client: true             # adds expo-dev-client and the `development` profile
    api_base_url:
      development: http://10.0.2.2:3000  # needs development_client: true
      preview: https://staging.acme.example
      production: https://orders.acme.example
```

| Key | Written to | When absent |
|---|---|---|
| `slug` | `app.json` `slug`, `scheme` | `generated-app` |
| `version` | `app.json` `version` | `1.0.0`. Raise it for a store release: App Store Connect accepts no new build for a version already released |
| `android_package` | `app.json` `android.package` | `expo prebuild` writes `com.anonymous.generatedapp` (verified); every generated app gets the same id. Play does not let the id change after the first upload |
| `ios_bundle_identifier` | `app.json` `ios.bundleIdentifier` | An iOS build cannot be signed |
| `icon` | `mobile/assets/icon.png`, `app.json` `icon` | The default Expo launcher icon (verified: `ic_launcher.webp`) |
| `splash` | `mobile/assets/splash.png`, the `expo-splash-screen` plugin entry, the `expo-splash-screen` dependency | The default splash screen |
| `eas.project_id` | `app.json` `extra.eas.projectId` | `eas build` asks to link a project and writes `app.json`, which the next `generate-code` overwrites |
| `eas.owner` | `app.json` `owner` | The logged-in Expo account |
| `updates.enabled` | `app.json` `runtimeVersion: { policy: appVersion }`, `updates.url`; `channel` on every profile; the `expo-updates` dependency | No over-the-air updates, no update check at start |
| `development_client` | the `expo-dev-client` dependency, the `development` profile | No development build. Kept off by default because `expo start` opens a development build instead of Expo Go once `expo-dev-client` is installed |
| `api_base_url.<profile>` | `eas.json` `build.<profile>.env.EXPO_PUBLIC_API_BASE_URL` | The profile sets no URL; set it as an EAS environment variable, in `mobile/.env`, or in the shell |

The image paths are relative to the repository root, must be `.png` inside the repository, and must exist when
`generate-code` runs (it stops otherwise). The images in `mobile/assets/` are generated output: `npm run cleanup`
removes them, and dropping the key removes the copy on the next run. `api_base_url` values follow
[Pointing the app at an API](#pointing-the-app-at-an-api): no trailing `/`, and `https://` for `preview` and
`production`, which are not development builds.

### What is never in the schema

- **The display name.** `mobile/app.config.js` sets `name` from `NEXT_PUBLIC_APP_TITLE`, the variable that titles
  the Web app (`lib/site-config.ts`); unset, `app.json`'s `Generated App` stays. The header, the home screen and the
  login screen read the same name (`APP_TITLE` in `lib/nav.ts`, from `Constants.expoConfig.name`). The value is read
  when the app is bundled or prebuilt, so set it where that happens: `mobile/.env` for a local build (Expo CLI loads
  it; the repository-root `.env` is not read), the build profile's `env` or an EAS environment variable for EAS
  Build. Whether `mobile/.env` reaches `app.config.js` is read from Expo's docs, not run; check with
  `npx expo config` in `mobile/`.
- **Build numbers.** `eas.json` sets `cli.appVersionSource: remote` and `autoIncrement: true` on the `production`
  profile, so EAS keeps `ios.buildNumber` / `android.versionCode` and raises them on every production build
  (read: <https://docs.expo.dev/build-reference/app-versions/>). Values in `app.json` would be ignored, so none are
  written. A project that already uploaded builds sets the current number once with `eas build:version:set`.
- **Signing keys and store credentials.** The Android keystore, the Apple certificates and profiles, and the
  `submit` profile's `ascAppId` / API key are secrets: let EAS manage them (`eas credentials`) or keep them outside
  the repository. The generated `submit.production` profile is empty.

### Generated `eas.json`

| Profile | Contents | Use |
|---|---|---|
| `development` (only with `development_client`) | `developmentClient: true`, `distribution: internal` | A development build that loads JavaScript from Metro |
| `preview` | `distribution: internal`, `android.buildType: apk` | An installable APK / ad hoc build for testers |
| `production` | `autoIncrement: true` | Store builds (an AAB on Android) |

Each profile gets `channel: <profile name>` when `updates.enabled` is set, and `env.EXPO_PUBLIC_API_BASE_URL` when
`api_base_url` names it. Dev and production builds share one application id; installing both side by side is not
supported.

### EAS Build uploads (gitignored `mobile/`)

EAS CLI uploads what Git tracks: by default it applies `.gitignore`, and `mobile/*` is gitignored here, so the
generated app would not reach the build server. A `.easignore` replaces every `.gitignore` for the upload and is
read only from the **repository root**, even when `eas.json` sits in `mobile/` (read:
<https://docs.expo.dev/build-reference/easignore/>). Copy `.gitignore` to `.easignore`, then add after its rules:

```gitignore
!/mobile/*
/mobile/node_modules/
/mobile/android/
/mobile/ios/
.git
```

Run `generate-code` before `eas build`, and check the archive with
`eas build:inspect --platform android --stage archive --output ./eas-archive`. The generator does not write
`.easignore`: it would have to copy the consumer's `.gitignore` on every run. Not run yet.

### Checklist before a store release

1. Set `slug`, `version`, `android_package`, `ios_bundle_identifier`, `icon` and `splash`, then `generate-code`.
2. Install EAS CLI and sign in (`npm i -g eas-cli`, `eas login`; read: <https://docs.expo.dev/build/setup/>), then
   `eas init` in `mobile/` (or create the project on expo.dev) and copy the project id and owner into `eas`;
   run `generate-code` again.
3. Set `NEXT_PUBLIC_APP_TITLE` and the production API URL (`api_base_url.production` or an EAS environment variable).
4. Add the repository-root `.easignore` above.
5. `eas build --platform all --profile production`, then `eas submit` (see
   [App Store and TestFlight with EAS](#app-store-and-testflight-with-eas-not-run)). Not run end to end.
