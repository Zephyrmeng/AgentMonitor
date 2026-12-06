# Changelog

All notable changes to Agent Monitor will be documented in this file.

## [0.11.0] - Unreleased (Development Branch `feat/desktop-lan-v0.11`)

LAN-first macOS & Windows desktop client, secure SPKI-pinned local pairing, Android 17 zero-permission local discovery, and GUI agent auto-onboarding.

### Desktop Client & Cross-Platform Runtime
- **Installable macOS & Windows desktop apps (`desktop_ui/`, `packaging/`)**: Built with `PySide6-Essentials` (Qt Widgets) in PyInstaller `onedir` layout (no end-user Python, Git, Docker, or terminal required) with menu bar / system tray support, 4 plain-language pages (Status, Agents, Pair Phone, Settings), and a console-less packaged `agent-monitor-hook` helper.
- **Cross-platform adapters (`platform_adapters/`)**: Unified POSIX `fcntl.flock` and Windows `CreateFileW(dwShareMode=0)` + `msvcrt.locking` fail-closed locks, macOS Keychain / Windows DPAPI + private-ACL credential storage, same-directory atomic replace with timestamped backups, physical LAN interface filtering, and per-user autostart management.
- **GUI Agent Auto-Onboarding & Legacy Migration (`desktop_runtime/`)**: Automatic detection, enablement, health check, repair, and selective removal of AgentMonitor-owned hooks for Claude Code, Codex CLI/Desktop, and Antigravity (preserving unrelated user hooks and respecting Codex `/hooks` trust boundaries); active Stop/Quit sets `collection_enabled = false` so subsequent hooks return `{}` without enqueuing; safe backup + cutover + rollback from manual `AgentMonitor-P0` installs without dual-sending.

### LAN Discovery, Security & Pairing v2
- **Persistent ECDSA P-256 identity & local TLS (`desktop_runtime/identity.py`, `lan_server.py`)**: Self-signed leaf certificate with URI SAN `urn:uuid:<device_id>`, SPKI SHA-256 pinning, and fail-closed identity protection when pairings exist.
- **mDNS/DNS-SD & Pairing v2 (`desktop_runtime/mdns.py`, `pairing_store.py`, `pairing_uri.py`)**: `_agentmonitor._tcp.local.` advertisement with automatic port fallback, 5-minute 256-bit single-use `agentmonitor://pair?v=2&mode=lan&...` offers (keeping `v=1` remote compatibility), per-phone `amv_*` credentials stored as SHA-256 hashes, and immediate WebSocket revocation (`1008`).
- **Profile-isolated outbox & fenced switching (`desktop_runtime/profiles.py`, `core.py`)**: Separate `profiles/<profile_id>/outbox.sqlite` per LAN/REMOTE profile with 2s drain fencing (`409 switch_fenced` on stalled remote delivery).

### Android Client (`versionCode = 20`, `versionName = "0.11.0"`)
- **Android 17 zero-permission LAN discovery**: Preserves exact 6 source Manifest permissions (9 merged in APK, zero `CAMERA`, zero `ACCESS_LOCAL_NETWORK`) using `NsdManager` `DiscoveryRequest.Builder("_agentmonitor._tcp")` with `FLAG_SHOW_PICKER` and `FLAG_USER_APPROVED_ONLY`.
- **SPKI-pinned LAN client & Android Keystore**: Isolated `OkHttpClient` for LAN SPKI SHA-256 pinning (leaving remote PKI validation untouched), AES-GCM Keystore credential migration, multi-profile switching with `(authorityId, eventId)` alert deduplication, first-run "Connect Computer" / "Try Demo" onboarding, and honest stale / left-LAN / FGS timeout UI & widget states.
- **Dialog ABI hardening**: Replaced experimental Material3 `ModalBottomSheet` / `AlertDialog` with standard Compose `Dialog` containers to eliminate runtime ABI mismatch with Miuix Compose dependencies.

### Packaging, Licensing & Documentation
- Added macOS Apple Silicon `.dmg` build (`packaging/macos/build_dmg.py` with `NSLocalNetworkUsageDescription` and `NSBonjourServices`), Windows x64 Inno Setup `.exe` + portable `.zip` build (`packaging/windows/build_windows.py`), isolated no-Python-`PATH` smoke verifier (`packaging/smoke_package.py`), CI jobs (`macos-desktop-package`, `windows-desktop`), bundled LGPL-3.0/GPL-3.0/OpenSSL-3 license texts (`packaging/licenses/`), updated `THIRD_PARTY_NOTICES.md`, and user-first bilingual READMEs + support matrix.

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
