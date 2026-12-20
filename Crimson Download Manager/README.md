# Crimson Download Manager

Version 1.2.3 - macOS only for now.

A lightweight multi-connection download manager for macOS with Chrome extension integration, resumable segmented downloads, and scheduled queues.

## Install

1. Download or open `Crimson-Download-Manager-1.2.3.dmg` from this folder or the repository Releases page.
2. Drag `Crimson Download Manager.app` onto the `Applications` folder.

The app is ad-hoc signed rather than Apple-notarized, so on first launch you may need to right-click `Crimson Download Manager.app` and choose Open.

Requires macOS 10.15 or later and Python 3.8+ (Xcode Command Line Tools, Homebrew, or python.org).

## Chrome extension setup

1. Open `chrome://extensions` in Chrome (or Edge, Brave, Arc).
2. Turn on **Developer mode**.
3. Click **Load unpacked** and select the `extension` folder inside `Crimson Download Manager` (or click the globe button inside the app to reveal the bundled copy).
4. Click the Crimson toolbar icon and choose **Connect to app**, then approve the matching 4-digit code in the app window.

Firefox users can load `extension/manifest.firefox.json` temporarily from `about:debugging`.

## Build from source

Prerequisites: macOS with Xcode Command Line Tools (`xcode-select --install`) and Python 3. Editing `src/app.jsx` also requires Node.js or `esbuild` (`web/app.js` is already precompiled).

```bash
cd "Crimson Download Manager"
bash build_mac.sh
```

This builds `dist/Crimson Download Manager.app` and `dist/Crimson-Download-Manager-1.2.3.dmg`. On the first run, macOS may ask for permission for Terminal to control Finder so `create-dmg` can apply the installer window layout.

To build only the `.app`:

```bash
bash build_mac.sh app
```

To run the engine and UI directly in your browser without packaging:

```bash
bash run_dev.sh
```

## Source layout

- `mac_app.swift` - Native AppKit/WKWebView shell, single-instance handoff (`crimson://`), Python 3 discovery
- `server.py` - Download engine, TLS CA setup, queues, scheduler, local HTTP API (`127.0.0.1`)
- `Info.plist` - App bundle metadata, URL scheme, version
- `src/app.jsx` - React UI source
- `web/` - Static UI assets (`index.html`, `index.css`, precompiled `app.js`, React, icon)
- `extension/` - Manifest V3 browser extension for Chromium and Firefox
- `cacert.pem` - Mozilla CA certificate bundle packaged into the app
- `build_mac.sh`, `build_ui.sh`, `run_dev.sh` - Packaging and development scripts
- `installer/`, `tools/create-dmg/` - DMG background artwork and `create-dmg` (MIT)
- `tests/` - Engine, extension, and UI test suites

## Tests

```bash
python3 -m unittest tests.test_engine
node tests/extension_logic_test.js
python3 tests/ui_test.py
```

## License

Released under the [MIT License](LICENSE).

