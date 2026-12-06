# Changelog

All notable changes to Agent Monitor will be documented in this file.

## [0.11.0] - Unreleased (Development Branch `feat/desktop-lan-v0.11`)

LAN-first macOS & Windows Soft Glass desktop client, secure SPKI-pinned local pairing with offline in-app QR scanning, Android 17 system-picker local discovery (zero `ACCESS_LOCAL_NETWORK`), and GUI agent auto-onboarding.

### Desktop Client & Cross-Platform Runtime
- **Installable macOS & Windows desktop apps (`desktop_ui/`, `packaging/`)**: Built with `PySide6-Essentials` (Qt Widgets) in PyInstaller `onedir` layout (no end-user Python, Git, Docker, or terminal required) with menu bar / system tray support, 4 plain-language pages (Status, Agents, Devices & Connection, Settings), and a console-less packaged `agent-monitor-hook` helper.
- **Soft Glass + Animate UI desktop redesign (`desktop_ui/theme.py`, `motion.py`, `controls.py`, `qr_widget.py`)**: Aligned the macOS & Windows UI with Android's Soft Glass design system — dual light/dark ambient canvases (`#EEF3FA` / `#0B1018` with cool/warm radial glows), floating gliding capsule navigation (`SlidingCapsuleNav`), press-scale buttons (`0.97`, `SoftGlassButton`), animated capsule switches (`SoftGlassSwitch`), collapsible diagnostics drawer (`AnimatedCollapsible`), crisp white-framed QR pairing dialog with animated copy feedback (`AnimatedCopyButton`), and full reduced-motion + keyboard navigation support.
- **Cross-platform adapters (`platform_adapters/`)**: Unified POSIX `fcntl.flock` and Windows `CreateFileW(dwShareMode=0)` + `msvcrt.locking` fail-closed locks, macOS Keychain / Windows DPAPI + private-ACL credential storage, same-directory atomic replace with timestamped backups, physical LAN interface filtering, and per-user autostart management.
- **GUI Agent Auto-Onboarding & Legacy Migration (`desktop_runtime/`)**: Automatic detection, enablement, health check, repair, and selective removal of AgentMonitor-owned hooks for Claude Code, Codex CLI/Desktop, and Antigravity (preserving unrelated user hooks and respecting Codex `/hooks` trust boundaries); active Stop/Quit sets `collection_enabled = false` so subsequent hooks return `{}` without enqueuing; safe backup + cutover + rollback from manual `AgentMonitor-P0` installs without dual-sending.

### LAN Discovery, Security & Pairing v2
- **Persistent ECDSA P-256 identity & local TLS (`desktop_runtime/identity.py`, `lan_server.py`)**: Self-signed leaf certificate with URI SAN `urn:uuid:<device_id>`, SPKI SHA-256 pinning, and fail-closed identity protection when pairings exist.
- **mDNS/DNS-SD & Pairing v2 (`desktop_runtime/mdns.py`, `pairing_store.py`, `pairing_uri.py`)**: `_agentmonitor._tcp.local.` advertisement with automatic port fallback, 5-minute 256-bit single-use `agentmonitor://pair?v=2&mode=lan&...` offers (keeping `v=1` remote compatibility), per-phone `amv_*` credentials stored as SHA-256 hashes, and immediate WebSocket revocation (`1008`).
- **Profile-isolated outbox & fenced switching (`desktop_runtime/profiles.py`, `core.py`)**: Separate `profiles/<profile_id>/outbox.sqlite` per LAN/REMOTE profile with 2s drain fencing (`409 switch_fenced` on stalled remote delivery).

### Android Client (`versionCode = 20`, `versionName = "0.11.0"`)
- **Offline in-app QR scanning & Android 17 system-picker LAN discovery**: Added offline in-app QR scanning using CameraX 1.4.2 (`androidx.camera:camera-{core,camera2,lifecycle,view}:1.4.2`) and ZXing Core 3.5.3 (`com.google.zxing:core:3.5.3`, Apache-2.0, zero GMS). Source `AndroidManifest.xml` declares exact **7** permissions (adding on-demand `android.permission.CAMERA` plus optional `<uses-feature android:name="android.hardware.camera" android:required="false" />`; **10** merged in Debug & Release APKs, strictly zero `ACCESS_LOCAL_NETWORK`). Android 17 discovery continues to use `NsdManager` `DiscoveryRequest.Builder("_agentmonitor._tcp")` with `FLAG_SHOW_PICKER` and `FLAG_USER_APPROVED_ONLY`.
- **2-step guided onboarding & scanner fallback (`OnboardingConnectSheet.kt`, `OnboardingConnectCards.kt`, `QrScannerDialog.kt`, `SettingsPairingSection.kt`)**: Redesigned connection onboarding into a clear Mac + phone 2-step flow (Android 17: Step 1 choose computer in system picker → Step 2 scan QR in-app; Android 13–16: direct in-app QR scan + optional LAN list), moved manual pairing-link paste to a subtle bottom fallback inside `QrScannerDialog.kt`, and removed duplicate legacy pairing buttons from `SettingsPairingSection.kt`.
- **SPKI-pinned LAN client & Android Keystore**: Isolated `OkHttpClient` for LAN SPKI SHA-256 pinning (leaving remote PKI validation untouched), AES-GCM Keystore credential migration, multi-profile switching with `(authorityId, eventId)` alert deduplication, first-run "Connect Computer" / "Try Demo" onboarding, and honest stale / left-LAN / FGS timeout UI & widget states.
- **Physical-device bug fixes (Xiaomi 17 Pro / HyperOS 4 / Android 17)**: Fixed `LanPinningClient.kt` `NetworkOnMainThreadException` when closing TLS sockets on the main thread during `redeemPairingOffer`, and fixed `OnboardingConnectSheet.kt` IME bottom gap and status-bar overlap under `decorFitsSystemWindows = false`.
- **Dialog ABI hardening**: Replaced experimental Material3 `ModalBottomSheet` / `AlertDialog` with standard Compose `Dialog` containers to eliminate runtime ABI mismatch with Miuix Compose dependencies.

### Packaging, Licensing & Documentation
- Added macOS Apple Silicon `.dmg` build (`packaging/macos/build_dmg.py` with `NSLocalNetworkUsageDescription` and `NSBonjourServices`), Windows x64 Inno Setup `.exe` + portable `.zip` build (`packaging/windows/build_windows.py`), isolated no-Python-`PATH` smoke verifier (`packaging/smoke_package.py`), CI jobs (`macos-desktop-package`, `windows-desktop`), bundled LGPL-3.0/GPL-3.0/OpenSSL-3 license texts (`packaging/licenses/`), updated `THIRD_PARTY_NOTICES.md` (including CameraX 1.4.2 and ZXing Core 3.5.3), synchronized 7-source / 10-merged permission gates (`check_public_export.py` & CI `aapt2`), and user-first bilingual READMEs + support matrix + verification ledger.

## [0.10.2] - 2026-12-06

First public open-source release under the MIT License.

### Security & Self-Hosting
- **Minimal anonymous `/healthz`**: Unauthenticated `/healthz` now returns only `{"status":"ok","read_only":true}`; detailed authority, cursor, and heartbeat diagnostics require a valid Bearer token.
- **Docker Compose self-hosting**: Added hardened `deploy/relay/Dockerfile`, `deploy/relay/docker-compose.yml`, `deploy/relay/Caddyfile.example`, native `*_FILE` Docker Secrets support (`relay/cli.py`), and an exclusive SQLite process lock (`relay/store.py`) preventing split-brain dual instances.
- **Write-token guard in pairing**: Both `collector/pairing.py` and Android `PairingUriParser.kt` reject collector write tokens using the `amc_*` prefix in read-only pairing URIs.
- **Python packaging & Release signing**: Added root `pyproject.toml` with CLI entry points and external environment-variable Release signing in `android/app/build.gradle.kts` (R8 disabled for initial public release stability).
- **CI/CD & hygiene**: Added GitHub Actions CI (`ci.yml`), tagged Release workflow (`release.yml`), MIT `LICENSE`, `THIRD_PARTY_NOTICES.md`, `SECURITY.md`, bilingual READMEs, and `scripts/check_public_export.py`.

### Core Features Included in Initial Public Baseline
- **Read-only V1 protocol & relay**: Single-authority SQLite relay with `X-Agent-Monitor-Features: display_titles,live_telemetry` forward-compatible negotiation, 403 `READ_ONLY_V1` control block, and strict Python 3.10+ UTC compatibility.
- **Multi-agent macOS collector**: Read-only observation hooks for Codex CLI/Desktop, Antigravity, and Claude Code (with atomic `0600` backup/rollback installer defaulting to `--dry-run`), Git linked worktree attribution, fail-safe `lsof` stale Codex liveness probe, 8 sanitized `ActivityKind` states, and bounded local Codex quota/token usage probing.
- **Zero-camera QR pairing**: Pure standard-library terminal UTF-8 QR code generator (`agentmonitor://pair?v=1&...`) with Android system scanner deep link / clipboard import and manual host confirmation.
- **Android 13+ client (HyperOS 4 & Android 17 Live Updates optimized)**: Soft-glass Compose UI (using community Miuix library), 4×3 and 4×2 Glance desktop widgets, dynamic 5-state status notifications / Live Updates, forward-compatible lenient decoding, and performance-refactored runtime (off-main-thread sync/IO, coalesced persistence, notification/widget deduplication, `@Immutable` list projections, and `graphicsLayer`/`drawWithCache` rendering).
