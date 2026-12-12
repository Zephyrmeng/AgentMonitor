# Agent Monitor — Contributor & Agent Guidelines

This repository provides a default read-only mobile monitor with optional opt-in LAN Control v2 (Android 13+, with Android 17 Live Updates and HyperOS 4 soft-glass/widget polish), a single-authority V1 HTTPS/WSS relay, and a cross-platform desktop collector for local AI coding agents (Antigravity, Codex CLI/Desktop, Claude Code, CodeBuddy CLI, WorkBuddy, Kimi Code, ZCode, Qwen Code, Qoder, and DeepSeek Harness).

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

- **V1 read-only invariant & opt-in LAN Control v2 boundary**: V1 wire observation endpoints, the remote relay (`/api/v1/commands` → `403 READ_ONLY_V1`), and observation-mode collector hooks (`{}`) must never expose remote control paths. Optional LAN Control v2 is disabled by default on every desktop startup (`ApprovalGate(enabled=False)`), restricted to explicitly authorized LAN/Tailscale devices (`control` / `answer_only` scopes), and must fail closed (`{}`) on disable, timeout, or unauthorized state.
- **Android permissions**: Keep `android/app/src/main/AndroidManifest.xml` at the exact 7 declared source permissions (including `CAMERA` for offline QR pairing; no external storage, 10 merged permissions total).
- **Deployment & local-environment confirmation**: Never install APKs onto physical phones, replace `/Applications/AgentMonitor.app`, or modify real user agent configs (`~/.codex`, `~/.claude`, `~/.gemini`, `~/.workbuddy`, `~/.kimi-code`, `~/.zcode`, `~/.qwen`, `~/.qoder`, `~/.qoder-cn`) without explicit user approval after local verification. Always pass explicit `-s emulator-XXXX` for emulator ADB operations.
- **Compose performance & rendering**:
  - Never pass `Outline.Generic` / `G2SquircleShape` to Compose `Modifier.border` (triggers full-card CPU `Alpha8` bitmap rasterization); use Miuix vector `Modifier.squircleBorder` instead.
  - Never render unbounded session/child lists inside a single `LazyColumn` `item` via `Column` + `for`; flatten into keyed `items()` segments and avoid per-row resident coroutines/animatables when idle.
- **Android AppWidget & HyperOS 4**:
  - Never call `RemoteViews.setBoolean(..., "setAutoStart", ...)` (throws `ActionException`); use separate static (`FrameLayout`) vs flipping (`ViewFlipper`) layouts.
  - Never hardcode `RemoteViews.setTextColor(int)` for themed text; use API 31+ `RemoteViews.setColor(..., "setTextColor", @ColorRes)`.
  - Every `appwidget-provider` XML must declare both `android:previewImage` (static WebP for HyperOS picker) and `android:previewLayout` (dynamic preview for AOSP/Android 12+).
- **Multi-agent hooks**:
  - Observation hook entry points must exit `0` with pure JSON `{}` and empty stderr; opt-in LAN Control v2 `PermissionRequest` bridges (CodeBuddy CLI / Claude Code) must fail closed (`{}`) when control is disabled, unconfigured, or timed out.
  - Respect host parser quirks: Kimi Code TOML `.strict()` forbids `matcher = "*"` (omit `matcher` for wildcard); Qwen Code & Qoder forbid `async: true` (prevents context injection); Claude Code forbids `WorktreeCreate`/`WorktreeRemove`/`MessageDisplay`; Codex non-trailing uninstall must preserve `{"hooks": []}` placeholder to protect `trusted_hash` indices.
- **Desktop packaging**: Whenever a new Qt submodule (e.g. `PySide6.QtSvg`) is imported by `desktop_ui/`, declare it in `packaging/agentmonitor.spec` `hiddenimports` and verify with `packaging/smoke_package.py` plus frozen offscreen render before replacing local apps.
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
