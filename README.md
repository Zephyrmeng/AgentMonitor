<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="#download">Download</a> · <a href="#3-step-quick-start">Quick Start</a> · <a href="#supported-platforms--agents">Support Matrix</a> · <a href="#lan-troubleshooting">LAN FAQ</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-en.svg" width="100%" alt="Agent Monitor: strictly read-only Android phone monitor with macOS and Windows desktop clients for Codex, Antigravity, and Claude Code">
</p>

# Agent Monitor

Watch your local AI coding agents (**Codex CLI / Desktop**, **Claude Code**, and **Antigravity**) from your Android phone on the same Wi-Fi/LAN — **strictly read-only**, with no remote control channel and no terminal, Python, Git, or Docker required for everyday LAN use. When an agent pauses for approval, fails, or finishes a turn, your phone shows sanitized run status, notifications, and home-screen widgets.

---

## Interface Preview

Screenshots below use **synthetic demo data** captured on an Android 17 ARM64 emulator (no private repository names, prompts, or credentials).

<table>
  <tr>
    <td align="center" width="25%"><img src="docs/assets/overview-light.png" width="210" alt="Agent Monitor Android overview deck and quota bars in light mode"/><br/><sub>Overview &amp; Quota (Light · Demo Data)</sub></td>
    <td align="center" width="25%"><img src="docs/assets/overview-dark.png" width="210" alt="Agent Monitor Android overview deck with soft-glass dark styling"/><br/><sub>Soft-Glass Overview (Dark · Demo Data)</sub></td>
    <td align="center" width="25%"><img src="docs/assets/attention-light.png" width="210" alt="Agent Monitor attention inbox showing approval requested, awaiting reply, and failed runs"/><br/><sub>Attention Inbox (Demo Data)</sub></td>
    <td align="center" width="25%"><img src="docs/assets/detail-light.png" width="210" alt="Agent Monitor run detail screen with Git worktree attribution and parent-child lineage"/><br/><sub>Run Detail &amp; Lineage (Demo Data)</sub></td>
  </tr>
</table>

---

## Download

> **Release status (`v0.11.0` Desktop + LAN preview)**: The public [GitHub Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) page currently has **no published binary releases yet** (`v0.10.2` is the source baseline on `main`). `v0.11.0` desktop preview builds are generated on the `feat/desktop-lan-v0.11` branch CI workflow (latest verified run: [Actions Run #47613802891](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891), containing macOS and Windows artifacts), while Android APKs are built in CI and locally awaiting maintainer signing and public release publication.

| Platform | Architecture | Package | Status & Signing |
| --- | --- | --- | --- |
| **Android** | Android 13+ (API 33–37) | `app-release.apk` / `app-debug.apk` | Built and verified on CI & locally (`v0.11.0`, `versionCode = 20`); unsigned Release APK pending maintainer keystore signing before upload to [Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) |
| **macOS** | Apple Silicon (`arm64`) | `AgentMonitor-0.11.0-macos-arm64.dmg` | Preview artifact built & smoke-tested on local Apple Silicon and [CI `macos-15`](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891) (ad-hoc signed; Developer ID signing & Apple notarization pending credentials) |
| **Windows** | Windows 11 `x64` | `AgentMonitor-0.11.0-windows-x64-setup.exe` & portable `.zip` | Preview artifact built & smoke-tested on [CI `windows-latest`](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891) with Inno Setup (unsigned; Authenticode certificate pending credentials) |

Always verify downloaded release files against `SHA256SUMS.txt` once published. Do not disable Gatekeeper, SmartScreen, or system firewalls globally to install test builds.

---

## 3-Step Quick Start (Same Wi-Fi / LAN)

No cloud account, Python installation, Git checkout, or terminal commands are needed for LAN mode:

1. **Install and open the desktop app**
   - **macOS (Apple Silicon)**: Open the `.dmg`, drag **Agent Monitor** to Applications, launch it, and allow Local Network access when prompted.
   - **Windows 11 (x64)**: Run the user-level setup `.exe` (no administrator rights required), launch **Agent Monitor**, and allow private-network access if Windows Defender Firewall prompts.
   - Click **Start Monitoring** (it stays in the menu bar / system tray when you close the window; choose **Stop** or **Quit** to halt collection cleanly).
2. **Enable your coding agents in the GUI**
   - Open the **Agents** tab in the desktop app and click **Enable** next to **Claude Code**, **Codex CLI / Desktop**, or **Antigravity**.
   - Agent Monitor backs up existing hook files before editing and only touches its own registered entries.
   - **Codex note**: After enabling Codex hooks, open `/hooks` or **Settings → Hooks** in Codex and trust the Agent Monitor entry so Codex begins emitting lifecycle events.
3. **Connect your Android phone**
   - Open **Agent Monitor** on Android (or tap **Try Demo** first to explore offline without a computer).
   - Tap **Connect Computer**, then open the desktop **Devices** tab and click **Connect Phone (Add Device)** to show a one-time pairing QR code:
     - **Android 17 (API 37)**: Follow the 2-step guided sheet — **Step 1** tap **Choose Computer on LAN** to approve your computer in the system local-network picker (no blanket `ACCESS_LOCAL_NETWORK` permission), then **Step 2** tap **Open Camera to Scan QR** (`CAMERA` is requested strictly on demand for offline CameraX + ZXing scanning, zero GMS).
     - **Android 13–16 (API 33–36)**: Tap **Open Camera to Scan QR** directly (with an optional LAN computer list).
     - Prefer not to grant camera permission? Expand the subtle manual link fallback at the bottom of the scanner sheet to paste `agentmonitor://pair?...`, or open it via your phone's system scanner.

---

## Supported Platforms & Agents

Full capability details, packaging layout, and migration rules are tracked in [docs/desktop-lan/support-matrix.md](docs/desktop-lan/support-matrix.md).

### Operating Systems

| Platform | Target | Current Verification Status |
| --- | --- | --- |
| **macOS Apple Silicon (`arm64`)** | Primary desktop client | Verified locally & on CI `macos-15` (packaged `.app`/`.dmg` outside checkout, no Python on `PATH`, ad-hoc signed) and real-device verified via `/Applications/AgentMonitor.app` against Xiaomi 17 Pro; redesigned Soft Glass desktop UI is unit-tested & build-verified (interactive & Finder TN3179 re-check pending) |
| **Windows 11 (`x64`)** | Primary desktop client | Built and smoke-tested on CI `windows-latest` (cross-platform tests, PyInstaller onedir, Inno Setup user installer, no-Python-`PATH` launch & upgrade smoke); redesigned Soft Glass desktop UI is unit-tested & build-verified (physical Windows 11 interactive test pending) |
| **Android 13–17 (API 33–37)** | Read-only mobile client | Unit tests, APK builds & Android 17 ARM64 emulator verified; physical **Xiaomi 17 Pro (`25098PN5AC`, HyperOS 4 / Android 17)** verified against macOS `/Applications/AgentMonitor.app` (live Antigravity LAN TLS/WSS to HyperOS 4 Live Updates / Super Island, overview & widgets, Wi-Fi→5G offline/stale + auto-reconnect without re-pairing, lock screen & active Stop); newly added CameraX offline QR scanner & 2-step guided onboarding are unit-tested & build-verified, awaiting fresh Xiaomi 17 Pro re-check |
| **Intel Mac (`x86_64`), Windows ARM64, Windows 10, WSL2** | Not yet verified | Unverified — not claimed as supported in `v0.11.0` |

### Local Coding Agents

| Agent | macOS | Windows | Notes |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | Hook onboarding, repair & disable verified | PowerShell UTF-8 hook wrapper & CI tests verified | Requires user trust confirmation in Codex (`/hooks` or Settings → Hooks); Windows real-app live run pending physical Windows test |
| **Claude Code** | Hook onboarding, repair & disable verified | Hook onboarding, repair & CI IPC loop verified | Preserves unrelated hooks; respects `disableAllHooks` / `allowManagedHooksOnly` policies |
| **Antigravity** | Hook onboarding, repair & disable verified | Config detection & hook management unit-tested | Live Windows desktop client verification pending physical Windows test |

---

## LAN Troubleshooting

- **Guest Wi-Fi / AP isolation**: Hotel, office, or router "Guest" networks often block device-to-device traffic (AP/client isolation). Switch both computer and phone to your regular private Wi-Fi/LAN, or use remote self-hosted mode.
- **VPN or multiple network interfaces (wired + Wi-Fi)**: VPN tunnels and virtual adapters (Docker, Hyper-V, WireGuard, Tailscale) are skipped by default, but split-tunnel routing can still block LAN reachability. Open desktop **Settings → Network** to pick the active LAN IPv4 address explicitly.
- **Computer sleep & wake / IP change**: While the computer sleeps or its IP changes, the phone shows **Disconnected / Stale** with the last update timestamp rather than marking runs finished. After wake, Android reconnects using the saved device identity and certificate fingerprint without re-pairing.
- **mDNS blocked but direct IP reachable**: On **Android 13–16 (API 33–36)**, if your router blocks multicast mDNS discovery, expand the manual pairing-link fallback at the bottom of the in-app QR scanner sheet to paste the one-time pairing link directly. On **Android 17 (API 37)**, the OS requires selecting your computer through the system local-network service picker; if mDNS discovery is blocked so the picker cannot find the service, a pasted link alone cannot complete LAN pairing (enable mDNS on your private LAN or use Remote Relay mode).
- **System permissions & firewall**:
  - **macOS**: If you declined Local Network access, re-enable **Agent Monitor** in **System Settings → Privacy & Security → Local Network**.
  - **Windows**: Allow **Agent Monitor** on **Private networks** only in Windows Defender Firewall; never disable the firewall globally.
  - **Android**: Keep notifications enabled for alerts. `CAMERA` is requested strictly on demand when opening the offline in-app QR scanner (CameraX + ZXing, zero GMS); declining it still lets you paste the pairing link manually or use your system scanner. Agent Monitor never requests `ACCESS_LOCAL_NETWORK`. On Android 17, if device authorization was declined or revoked, tap **Choose Computer on LAN** again in the connection sheet.
- **Leaving home / mobile data (4G/5G)**: LAN mode only reaches your computer while on the same local network. When you leave Wi-Fi without a remote profile, the phone explicitly shows **Offline (left LAN)** with the last snapshot time. Switch to a **Remote Relay** profile if you need cellular access.

---

## Mobile Data & Remote Self-Hosting (Advanced)

If you want read-only monitoring over 4G/5G away from your LAN, you can run the optional single-authority Docker relay on your own Linux server behind HTTPS/TLS and add it as a **Remote** profile in the desktop app and Android app:

- **Full step-by-step remote relay runbook (Human & AI Agent friendly, 中文)**: [docs/remote-relay-runbook.md](docs/remote-relay-runbook.md)
- **Relay deployment quick reference (Docker Compose, Caddy/Nginx, systemd)**: [deploy/relay/README.md](deploy/relay/README.md)
- **Manual setup & rollback guide**: [docs/manual-setup-guide.md](docs/manual-setup-guide.md)
- **Migrating from manual `v0.10.x` CLI/LaunchAgent installs**: Open desktop **Settings → Legacy Migration** to preview a backup plan, cleanly stop and detach the managed LaunchAgent, retire legacy `collector.hook_cli` entries targeting the legacy outbox, and copy your remote profile and pending queue with rollback support (note: manual foreground scripts restarted outside launchd cannot be blocked externally).
- **Uninstalling cleanly on macOS / Windows**: First click **Disable Hooks & Clean Background Config** inside desktop Settings before dragging `AgentMonitor.app` to Trash (macOS) or running the Windows uninstaller; user history and backups are preserved by default unless you choose to remove them.

---

## Architecture, Protocol & Legal

<p align="center">
  <img src="./assets/readme/architecture-en.svg" width="100%" alt="One-way read-only telemetry architecture from local coding agents to the Android client">
</p>

- **Read-only by design**: Local hooks always return neutral `{}`; the embedded LAN service and optional remote relay reject all command endpoints with `403 READ_ONLY_V1`; LAN connections use per-computer ECDSA P-256 identity with SPKI SHA-256 certificate pinning, time-limited single-use pairing codes, per-phone revocable viewer tokens, and isolated Android Keystore storage.
- **Developer & Architecture Docs**:
  - [Documentation Index](docs/README.md) · [V1 Event Contract](docs/event-contract.md) · [Android Architecture](docs/android-prototype.md)
  - [Desktop + LAN Design & IPC Contract](docs/desktop-lan/plan.md) · [Support Matrix](docs/desktop-lan/support-matrix.md) · [Verification Ledger](docs/desktop-lan/verification.md)
- **Community & Security**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- **Licenses & Notices**: Original code is licensed under the [MIT License](LICENSE). Desktop bundles ship LGPL-3.0 (`PySide6-Essentials`) and LGPL-2.1 (`zeroconf`) in PyInstaller `onedir` layout alongside OpenSSL and other third-party components; Android offline QR scanning uses Apache-2.0 CameraX and ZXing Core (zero GMS), and soft-glass UI components use the community Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix) library (not affiliated with or endorsed by Xiaomi). Full license texts and notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and `packaging/licenses/`.
