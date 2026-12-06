# Agent Monitor `v0.11.0` Support Matrix & Platform Boundaries

This document tracks exact platform support, packaging layout, agent onboarding behavior, and verification scope for the `v0.11.0` desktop + LAN release line. Unverified environments are marked explicitly rather than extrapolated.

## 1. Operating Systems & Architectures

| Platform | Architecture | Installer / Artifact | Signing Status | Verification Level |
| --- | --- | --- | --- | --- |
| macOS 15+ (Apple Silicon) | `arm64` | `AgentMonitor-0.11.0-macos-arm64.dmg` (PyInstaller `onedir` `.app`) | Ad-hoc signed (`codesign --verify --deep --strict` pass; Developer ID & Apple notarization pending credentials) | `MAC_INSTALL_VERIFIED` (local outside-checkout + CJK/spaces + no-Python `PATH` + `/Applications/AgentMonitor.app` live LAN TLS/WSS E2E with physical Xiaomi 17 Pro), `CI_PASSED` (`macos-15`); redesigned Soft Glass desktop UI is `UNIT_TESTED` / build-verified and awaiting fresh interactive re-check |
| Windows 11 | `x64` | `AgentMonitor-0.11.0-windows-x64-setup.exe` (Inno Setup per-user) + `AgentMonitor-0.11.0-windows-x64-portable.zip` | Unsigned (Authenticode certificate pending credentials) | `CI_PASSED` + `PACKAGED_SMOKE` on GitHub Actions `windows-latest` (cross-platform pytest, Inno Setup build, isolated no-Python `PATH` launch & upgrade smoke); redesigned Soft Glass desktop UI is `UNIT_TESTED` / build-verified; physical Windows 11 interactive E2E pending |
| Android 13–17 | `arm64-v8a` / universal APK | `app-debug.apk` / `app-release-unsigned.apk` (`versionCode = 20`, `versionName = 0.11.0`) | Unsigned Release APK on branch (official keystore signing handled by maintainer at release time) | `UNIT_TESTED`, `CI_PASSED`, `EMULATOR_VERIFIED` (Android 17 / API 37 ARM64 emulator), `HYPEROS_DEVICE_VERIFIED` (physical Xiaomi 17 Pro `25098PN5AC`, HyperOS 4 / Android 17 / API 37: live Antigravity LAN TLS/WSS to `PROMOTED_ONGOING` Live Updates / Super Island, overview & widgets, Wi-Fi→5G offline/stale + auto-reconnect without re-pairing, lock screen & active Stop); newly added CameraX offline QR scanner & 2-step guided onboarding are `UNIT_TESTED` / build-verified and awaiting fresh Xiaomi 17 Pro re-check |
| macOS Intel | `x86_64` | Not built in `v0.11.0` | N/A | Unverified |
| Windows ARM64 / Windows 10 / WSL2 | `arm64` / `x64` | Not built / not tested | N/A | Unverified |

- **macOS secret storage boundary**: Ad-hoc preview builds store private keys in verified `0600` no-extended-ACL local storage (`secrets/`) so bundle replacement upgrades preserve LAN identity and pairings; formally Developer ID signed builds (non-ad-hoc with a real `TeamIdentifier`) persist secrets in macOS Keychain while retaining Keychain fallback read compatibility.

## 2. Local Coding Agents

| Agent | Config Path Resolution | macOS Behavior | Windows Behavior | Trust & Policy Boundaries |
| --- | --- | --- | --- | --- |
| **Codex CLI / Desktop** | `$CODEX_HOME/hooks.json` (default `~/.codex/hooks.json`) | Packaged `agent-monitor-hook` shell command with `2>/dev/null \|\| printf '{}\n'` | Trusted `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` `-NoProfile -NonInteractive -InputFormat Text -OutputFormat Text -EncodedCommand` UTF-8 wrapper invoking packaged `agent-monitor-hook.exe` | Desktop app never writes `trusted_hash` into `config.toml`; reports `awaiting_trust` whenever any managed slot lacks trust verification (even if partial events arrive) |
| **Claude Code** | `$CLAUDE_CONFIG_DIR/settings.json` (default `~/.claude/settings.json`) | Same packaged helper with neutral `{}` fallback | Same PowerShell UTF-8 wrapper | Preserves unrelated hooks and settings; surfaces error when `disableAllHooks` or `allowManagedHooksOnly` blocks user hooks |
| **Antigravity** | `~/.gemini/config/hooks.json` (`agent_monitor_desktop` group) | Same packaged helper with neutral `{}` fallback | Same PowerShell UTF-8 wrapper | Isolates desktop-managed entries in `agent_monitor_desktop` without mutating user-managed hook groups |

## 3. Android Permission & Discovery Boundaries

- **Source `AndroidManifest.xml`**: Exact **7** `uses-permission` entries (`INTERNET`, `ACCESS_NETWORK_STATE`, `POST_NOTIFICATIONS`, `POST_PROMOTED_NOTIFICATIONS`, `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_DATA_SYNC`, and on-demand `CAMERA`) plus optional `<uses-feature android:name="android.hardware.camera" android:required="false" />`.
- **Merged APK permissions**: Exact **10** entries (`aapt2` verified on both Debug and Release APKs — adding `WAKE_LOCK`, `RECEIVE_BOOT_COMPLETED`, and `dev.agentmonitor.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION`).
- **Camera & forbidden permissions**: `CAMERA` is requested strictly on demand when opening the offline in-app QR scanner (`CameraX 1.4.2` + `ZXing Core 3.5.3`, Apache-2.0, zero GMS). Declining camera permission still allows manual pairing-link paste via the bottom fallback in `QrScannerDialog` or using the phone's system scanner. Strictly **zero** `ACCESS_LOCAL_NETWORK`.
- **Discovery & onboarding branch**:
  - **Android 17 (API 37+)**: 2-step guided flow (`OnboardingConnectSheet` + `OnboardingConnectCards`) — Step 1 uses `NsdManager` `DiscoveryRequest.Builder("_agentmonitor._tcp")` with `FLAG_SHOW_PICKER` (first-time device selection) and `FLAG_USER_APPROVED_ONLY` (silent reconnect to an already-approved device); Step 2 opens the offline in-app QR scanner (`QrScannerDialog`).
  - **Android 13–16 (API 33–36)**: Direct offline in-app QR scan plus an optional collapsible `NsdManager` LAN computer list and manual pairing-link fallback.

## 4. Legacy Migration & Uninstall Guarantees

- **Legacy `AgentMonitor-P0` migration**: Previews a plan, creates a `0600` / private-ACL backup bundle (including WAL-consistent SQLite online backup), verifies and detaches only an AgentMonitor-owned LaunchAgent on macOS (or requires manual stop confirmation on Windows; manual foreground relaunches outside launchd cannot be blocked externally), retires legacy `collector.hook_cli` entries targeting the legacy outbox, copies queued records into a separate `REMOTE` profile queue, and blocks rollback while desktop-side unacknowledged records remain so pending events are not stranded.
- **Stop / Quit / Uninstall**:
  - Closing the desktop window minimizes to menu bar / system tray without stopping monitoring.
  - Clicking **Stop Monitoring** or **Quit** sets `collection_enabled = false`, tears down the core lease cleanly, and causes subsequent hook invocations to return `{}` without enqueuing.
  - Uninstalling does not delete user history or pairing backups silently; use **Disable Hooks & Clean Background Config** in Settings before removing the application bundle.
