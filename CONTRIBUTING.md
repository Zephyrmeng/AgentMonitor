# Contributing to Agent Monitor

Thank you for your interest in contributing to Agent Monitor.

## Core Principles

- **V1 strictly read-only**: Do not add approval, denial, cancellation, or remote execution endpoints or UI controls.
- **No extra Android permissions**: Source `android/app/src/main/AndroidManifest.xml` must keep the exact 6 declared permissions (no `CAMERA`, no location, no storage).
- **Single-authority relay**: Relay runs as a single process (`workers=1`) with an exclusive file lock on its SQLite database.
- **File size & readability**: Keep source files under 500 lines; keep Compose UI free of `rememberInfiniteTransition`.
- **Official repositories only**: Keep `android/settings.gradle.kts` pointed at official `google()`, `mavenCentral()`, and `gradlePluginPortal()`.
- **Privacy hygiene**: Never commit personal paths, private domains, device serials, real tokens, `.jks`/`.keystore` files, or unredacted screenshots.

## Local Development Setup

### Python (Full Test Suite)

PyYAML is used by the workflow validation tests.

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[relay,desktop,dev]"
.venv/bin/pip install "PyYAML>=6,<7"
QT_QPA_PLATFORM=offscreen .venv/bin/pytest tests/ -q
.venv/bin/python scripts/android_test_harness.py --self-check
```

For relay and protocol development, use the lightweight extras in a fresh virtual environment.

```bash
.venv/bin/pip install -e ".[relay,dev]"
.venv/bin/python scripts/android_test_harness.py --self-check
```

### Android Client

Requires **JDK 21** and Android SDK **`platforms;android-37.2`** + **`build-tools;36.0.0`**.

```bash
./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug
```

## Pull Request Checklist

1. Run Python tests (`QT_QPA_PLATFORM=offscreen pytest tests/ -q`) and `scripts/android_test_harness.py --self-check`.
2. Run Android JVM tests and build (`:app:testDebugUnitTest --rerun :app:assembleDebug`).
3. Run the export hygiene check: `python3 scripts/check_public_export.py`.
4. Clearly distinguish verification scope in your PR description (unit tests / loopback simulation / emulator / physical device).
