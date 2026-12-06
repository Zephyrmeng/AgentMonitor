# Changelog

All notable changes to Agent Monitor will be documented in this file.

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
