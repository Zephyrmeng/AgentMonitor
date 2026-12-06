# Agent Monitor — Contributor & Agent Guidelines

This repository provides a strictly read-only mobile monitor (Android 13+, with Android 17 Live Updates and HyperOS 4 soft-glass/widget polish), a single-authority V1 HTTPS/WSS relay, and a macOS collector for local AI coding agents (Codex CLI/Desktop, Antigravity, and Claude Code).

## 1. Documentation Map

| Topic | Source of Truth |
| --- | --- |
| Project overview & quick start | [README.md](README.md) · [README.zh-CN.md](README.zh-CN.md) |
| V1 wire protocol, reducer & feature negotiation | [docs/event-contract.md](docs/event-contract.md) |
| Android architecture, build & test matrix | [docs/android-prototype.md](docs/android-prototype.md) |
| Soft-glass UI, Glance widgets & Live Updates | [docs/ui-soft-glass-spec.md](docs/ui-soft-glass-spec.md) |
| Self-hosting & manual collector setup | [deploy/relay/README.md](deploy/relay/README.md) · [docs/manual-setup-guide.md](docs/manual-setup-guide.md) |
| Security & disclosure model | [SECURITY.md](SECURITY.md) |

## 2. Hard Invariants

- **V1 strictly read-only**: Phone, relay, and collector must never expose remote approval, denial, cancellation, or command execution paths. Collector hooks must return neutral `{}` payloads.
- **Android permissions**: Keep `android/app/src/main/AndroidManifest.xml` at the exact 6 declared permissions (no `CAMERA`, no external storage).
- **Single-authority relay**: Keep `workers=1` and the exclusive SQLite file lock (`relay/store.py`).
- **Python 3.10+ relay compatibility**: `shared/protocol/` and `relay/` must remain compatible with Python 3.10+ (do not rely on Python 3.11+ `datetime.UTC` or raw `fromisoformat("...Z")`).
- **Code hygiene**: Keep primary source `.py`/`.kt` files (`shared/`, `relay/`, `collector/`, `android/app/src/main/`) `<= 500` lines, zero `rememberInfiniteTransition` in Compose UI, and keep `android/settings.gradle.kts` pointed at official repositories only.
- **Privacy hygiene**: Never commit personal paths, private hostnames, real tokens, keystores, SQLite files, or unredacted screenshots.

## 3. Verification Commands

- Python tests: `pytest tests/ -q`
- Loopback relay & Android structure self-check: `python scripts/android_test_harness.py --self-check`
- Android unit tests & debug build (JDK 21): `./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug`
- Public export hygiene check: `python3 scripts/check_public_export.py`

## 4. Reporting Standard

Distinguish verification scope accurately in PRs and issues: unit tests / loopback simulation / emulator / physical device. Never extrapolate emulator or unit-test results as physical-device verification.
