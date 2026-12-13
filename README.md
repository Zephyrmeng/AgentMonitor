<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="#why-agent-monitor">Highlights</a> · <a href="#interface-preview">Preview</a> · <a href="#download">Download</a> · <a href="#3-step-quick-start">3-Step Start</a> · <a href="#supported-devices--agents">Devices &amp; Agents</a> · <a href="#away-from-desk-viewing--faq">FAQ</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-en.svg" width="100%" alt="Agent Monitor v1.3.7 — default read-only mobile companion (with opt-in LAN Control v2) for watching 9 local AI coding agents on macOS and Windows from your Android phone">
</p>

# Agent Monitor

Step away from your desk while long AI coding tasks run, and glance at your Android phone anytime to see whether your agents are actively working, waiting for your approval, finished, or stuck on an error — **no terminal setup required, and strictly read-only by default** (with optional opt-in LAN Control v2).

## Why Agent Monitor

- **9 popular AI coding agents in one place**: Keep an eye on **Codex CLI / Desktop**, **Claude Code**, **Antigravity**, **WorkBuddy**, **Kimi Code**, **ZCode**, **Qwen Code**, **Qoder**, and **DeepSeek Harness** side by side, with clear branch / Git worktree and sub-task attribution when multiple sessions run in parallel.
- **Urgency-sorted alerts & 2-tap multi-computer switching**: Projects sort automatically by urgency (waiting for approval / new failures → running → recently ended) with 5 quick filter chips and a 2-tap host switcher; tapping a failed item clears its unread alert badge while keeping the historical failure status honest.
- **Super Island pills, 4 home-screen widgets & desktop menu-bar popover**: Follow live progress from Android Live Updates / Xiaomi HyperOS 4 Super Island capsules and **2×1, 4×1, 4×2, and 4×3** clean white home-screen widgets (with host short labels), plus a read-only desktop status board and menu-bar / system-tray quick popover with unread alert badges.
- **9-agent quota overview & lowest-pool warnings**: Check remaining 5-hour / 7-day quota windows or today's usage across agents on both phone and desktop, automatically highlighting the lowest remaining sub-pool with optional low-quota mobile alerts and opt-in low-frequency online quota sync (off by default).
- **Same-Wi-Fi QR pairing, read-only by default**: Pair over home or office Wi-Fi by scanning one QR code (or connect to your own optional self-hosted relay over 4G/5G when away). Remote Relay and V1 observation stay strictly read-only; optional LAN Control v2 (for DSH / CodeBuddy CLI / Claude Code) is off by default and requires explicit desktop opt-in plus device authorization, and your source files and full prompts stay on your computer.

---

## Interface Preview

All desktop and phone screenshots below show **synthetic demo data** — no private projects, local file paths, or personal credentials.

<table>
  <tr>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-status-light.png" width="100%" alt="Agent Monitor desktop Status tab in light mode with demo data"/><br/><sub>Desktop · Status Overview &amp; Live Activity (Light)</sub></td>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-devices-dark.png" width="100%" alt="Agent Monitor desktop Devices tab in dark mode showing QR phone pairing and mode switch"/><br/><sub>Desktop · QR Phone Pairing &amp; Mode Switch (Dark)</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-light.png" width="100%" alt="Agent Monitor Android Overview and quota bars in light mode"/><br/><sub>Phone Overview &amp; Quota (Light)</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-dark.png" width="100%" alt="Agent Monitor Android Overview with expanded multi-agent quota drawer in dark mode"/><br/><sub>Phone Overview &amp; Quota Drawer (Dark)</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/attention-light.png" width="100%" alt="Agent Monitor Android Attention tab showing approval and failed alerts"/><br/><sub>Approvals &amp; Alerts Inbox</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/detail-light.png" width="100%" alt="Agent Monitor Android session detail and sub-task lineage view"/><br/><sub>Session Detail &amp; Sub-Tasks</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="100%"><img src="docs/assets/widgets-showcase.png" width="100%" alt="Agent Monitor 4 home-screen widget sizes across active, standby, and offline states alongside HyperOS 4 Super Island Live Updates preview"/><br/><sub>Home-Screen Widgets (4×3 / 4×2 / 4×1 / 2×1 Active, Standby &amp; Offline) &amp; HyperOS 4 Super Island Live Updates</sub></td>
  </tr>
</table>

---

## Download

Grab the official `v1.3.7` installers for macOS, Windows, and Android from [GitHub Releases (`v1.3.7`)](https://github.com/Zephyrmeng/AgentMonitor/releases/latest). We recommend verifying your download against `SHA256SUMS.txt` attached on the same release page.

> **UI language note (`v1.3.7`)**: Both the desktop and Android apps currently display a **Simplified Chinese (`zh-CN`) interface** (English UI localization is planned for a future update). Every step below pairs the English button meaning with its exact on-screen label so it is easy to follow.

| Device | System | Official Installer | Notes |
| --- | --- | --- | --- |
| **macOS** | Apple Silicon (M-series) | `AgentMonitor-1.3.7-macos-arm64.dmg` | Drag into `/Applications` and open (ad-hoc signed; see the one-time first-open tip below) |
| **Windows** | Windows 11 (`x64`) | `AgentMonitor-1.3.7-windows-x64-setup.exe` or `AgentMonitor-1.3.7-windows-x64-portable.zip` | Per-user install, no admin rights required (currently unsigned) |
| **Android** | Android 13–17 phones | `AgentMonitor-v1.3.7-release.apk` | Official signed Release APK; if you previously installed a CI preview `app-debug.apk`, uninstall that preview build first |

<details>
<summary><strong>Seeing an OS security prompt on first open? (One-time single-app allow steps)</strong></summary>

Keep your operating system's global security protections turned on, and approve only this app through the standard system prompt:

- **macOS 15+**: Drag `AgentMonitor.app` to `/Applications` and launch it once. When Gatekeeper prompts, click **Done / 完成**, then open **System Settings → Privacy & Security → Security** and click **Open Anyway / 仍要打开** next to `AgentMonitor`.
- **Windows 11**: If Microsoft Defender SmartScreen appears on `AgentMonitor-1.3.7-windows-x64-setup.exe` or the portable ZIP, click **More info / 更多信息 → Run anyway / 仍要运行**.
- **Android / HyperOS**: When opening `AgentMonitor-v1.3.7-release.apk`, allow app installation only for your browser or file manager while keeping system security scanning enabled.

</details>

---

## 3-Step Quick Start

No cloud account, Python install, or terminal commands are needed for Wi-Fi monitoring. On first launch, the desktop app also shows a guided **`三步快速上手` (3-Step Quick Start)** card that tucks away automatically once you finish:

1. **Start the desktop app**
   - Install and open **AgentMonitor**, allow Local Network access when asked, and click **`开启监控` (Start Monitoring)**.
   - Closing the window keeps Agent Monitor running quietly in your macOS menu bar or Windows system tray; click **`停止监控` (Stop Monitoring)** or **`退出` (Quit)** whenever you want to pause collection completely.
2. **Enable your AI coding agents**
   - Switch to the **`Agent`** tab and click **`启用` (Enable)** next to any detected agent on your computer (your existing config is backed up automatically, and you can click **`撤销接入` (Disable)** anytime to restore it).
   - **Codex tip**: After clicking Enable, run `/hooks` in Codex CLI or open **Settings → Hooks** in Codex Desktop once to trust the Agent Monitor entry.
   - **Optional quota sync**: To include online quota windows or account balances on your phone, enable the sources you want under **`设置` (Settings) → `用量与配额同步` (Usage & Quota Sync)** (off by default).
3. **Scan the QR code from your Android phone**
   - Open **Agent Monitor** on Android (or tap **`体验演示` (Try Demo)** first to explore offline without a computer) and tap **`连接电脑` (Connect Computer)**.
   - On desktop, open **`手机与连接` (Devices)** and click **`连接手机（添加设备）` (Connect Phone)** to display a pairing QR code:
     - **Android 17**: Follow the 2-step sheet — tap **`从局域网选择电脑` (Choose Computer on LAN)** to pick your computer in the system list, then tap **`打开相机扫码` (Open Camera to Scan QR)**;
     - **Android 13–16**: Tap **`打开相机扫码` (Open Camera to Scan QR)** directly (or use the manual link paste option at the bottom of the scanner sheet if you prefer not to use the camera).
   - Tap **`确认连接` (Confirm Connection)** on your phone — once the desktop QR dialog closes automatically, you are ready to go.

---

## Supported Devices & Agents

### Devices & Operating Systems

| Platform | Role | Current Status |
| --- | --- | --- |
| **macOS (Apple Silicon)** | Desktop monitor | **Verified on physical Mac hardware**: clean install, drag-and-drop upgrades, menu bar operation, multi-agent hooks, and quota sync |
| **Android 13–17** | Mobile companion | **Verified on physical Xiaomi 17 Pro (HyperOS 4 / Android 17) & emulator**: QR pairing, Super Island / Live Updates, all 4 widget sizes, and 4G/5G relay switching |
| **Windows 11 (`x64`)** | Desktop monitor | **Verified on physical Windows 11 hardware & cloud CI builds**: 200% HiDPI UI, system-tray popover, sandbox loopback IPC delivery, multi-agent hooks, and installer upgrade smoke tests |
| **Intel Mac / Windows 10 / Windows ARM64 / WSL2** | Not supported | Not packaged or verified in `v1.3.7` |

### Supported Local AI Coding Agents (9)

| AI Coding Agent | Live Status & Alerts | Usage & Quota View | Helpful Notes |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | Supported | Local window/daily usage + optional `app-server` live sync | Approve trust once via `/hooks` or **Settings → Hooks** in Codex |
| **Claude Code** | Supported | Local daily usage + optional status-line quota bridge | Preserves any other custom hooks you already have |
| **Antigravity** | Supported | Local usage + optional `agy` CLI quota sync | Settings includes platform-appropriate setup guidance if `agy` CLI is not installed yet (shares login with the Antigravity desktop app) |
| **Kimi Code** | Supported | Local usage + optional online quota (keeps last window while idle) | Optional long-lived quota API key stored in your OS Keychain |
| **WorkBuddy** | Supported | Local session & usage stats | One-click Enable / Disable in the **`Agent`** tab |
| **Qoder** | Supported (Global & CN) | Local usage + optional online quota sync | Automatically detects your installed Qoder edition |
| **ZCode** | Supported | Local usage + optional online quota sync | One-click Enable / Disable in the **`Agent`** tab |
| **Qwen Code** | Supported | Local session & usage stats | One-click Enable / Disable in the **`Agent`** tab |
| **DeepSeek Harness** | Supported (Web / Desktop / CLI, plugin-free) | Local usage + optional official balance sync | Works out of the box on click **`启用` (Enable)** with zero plugins required; optional per-profile hook bridge command is shown on the card if you want tool-level events |

Detailed platform boundaries and test records are available in the [Support Matrix](docs/desktop-lan/support-matrix.md) and [Verification Ledger](docs/desktop-lan/verification.md).

---

## Away-From-Desk Viewing & FAQ

### Checking progress over 4G/5G away from Wi-Fi (Optional)

By default, your computer and phone connect directly over local Wi-Fi with zero cloud servers. If you also want to check long runs while commuting or away from home, you can host a lightweight read-only Docker relay on your own server:

1. Follow the step-by-step [Remote Server Runbook (zh-CN)](docs/remote-relay-runbook.md) or [Relay Deployment Quick Reference](deploy/relay/README.md) to start your HTTPS relay, then save it under desktop **`设置` (Settings) → `远程自托管` (Remote Self-Hosting)**;
2. Before leaving Wi-Fi, switch desktop **`手机与连接` (Devices) → `监控模式` (Monitoring Mode)** to **`远程中继` (Remote Relay)** (LAN and Remote Relay are mutually exclusive delivery modes);
3. Click **`生成远程配对二维码` (Generate Remote Pairing QR)** once to scan from your phone, and switch to your remote profile whenever you are on mobile data.

### Clean uninstall tip

Before moving `AgentMonitor.app` to Trash on macOS or running the Windows uninstaller, click **`卸载前清理接入与后台配置` (Clean Hooks & Background Config Before Uninstall)** under **`设置` (Settings) → `维护与诊断` (Maintenance & Diagnostics)** to cleanly remove all managed agent hook entries while keeping your backup files intact.

<details>
<summary><strong>Phone cannot find or connect to your computer on Wi-Fi? (Quick troubleshooting)</strong></summary>

- **Guest Wi-Fi / hotel or office isolation**: Guest networks usually block device-to-device connections. Connect both devices to a regular private Wi-Fi network, or use Remote Relay mode.
- **VPN active or multiple network adapters (Ethernet + Wi-Fi)**: Virtual adapters are skipped automatically, though some VPN split-tunnel rules can still intercept local traffic. Select your active Wi-Fi IPv4 address explicitly under desktop **`手机与连接` (Devices) → `连接方式` (Connection Mode) → `局域网网卡` (LAN Interface)**.
- **Computer asleep**: While your computer sleeps, the phone honestly displays **Disconnected / Stale** with the last update time instead of marking tasks finished, and reconnects automatically when your computer wakes up.
- **Local Network permission or firewall**: On macOS, check that **Agent Monitor** is allowed under **System Settings → Privacy & Security → Local Network**. On Windows, allow **Agent Monitor** on **Private networks** in Windows Defender Firewall (never turn off your firewall globally).

</details>

<details>
<summary><strong>How are read-only safety and privacy enforced? (Architecture diagram & privacy boundaries)</strong></summary>

<p align="center">
  <img src="./assets/readme/architecture-en.svg" width="100%" alt="Agent Monitor v1.3.7 one-way read-only architecture diagram">
</p>

- **Read-only by default, with opt-in LAN Control v2**: In the default read-only mode, local hook helpers return an empty `{}` response on every event and never interfere with your coding sessions. Both the optional remote relay and V1 `/api/v1/commands` reject control requests (`403 READ_ONLY_V1`). Optional **LAN Control v2** is disabled at every desktop startup and only handles authorized local LAN / Tailscale devices when explicitly enabled (`DSH` approve/deny/reply; `CodeBuddy CLI` / `Claude Code` tool approval/denial); disabling control or an agent, or stopping monitoring, hands affected pending and unclaimed requests back to local handling immediately, while revoking or downgrading a device immediately invalidates its authorization and any unclaimed decision it made (remaining pending requests follow any other authorized online device, or the bounded 120-second reconnect-admission grace window and host hook timeout/lease lifecycle when no controllable phone remains online).
- **No source code or raw prompts transmitted**: Only high-level run state (running, waiting for approval, completed, failed), short workspace/branch labels, tool categories, and quota percentages are sent to your phone, with automatic path and secret redaction.
- **Encrypted pairing & instant revocation**: Direct Wi-Fi traffic is encrypted and pinned to your computer's device certificate using single-use 5-minute pairing QR codes; removing a phone in desktop **`手机与连接` (Devices)** disconnects it immediately.
- **Minimal mobile permissions**: The Android app includes zero analytics or push SDKs, requests no broad local-network scanning permission, and asks for camera access only when you tap the built-in QR scanner (manual link paste works without camera access).

</details>

---

## Docs & Open-Source Licenses

- **Guides & Architecture**: [Documentation Index](docs/README.md) · [Support Matrix](docs/desktop-lan/support-matrix.md) · [Verification Ledger](docs/desktop-lan/verification.md) · [Headless CLI Setup Guide (non-desktop users)](docs/manual-setup-guide.md) · [Event Contract](docs/event-contract.md) · [Android Architecture](docs/android-prototype.md)
- **Project & Community**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- **Licenses & Third-Party Notices**: Original code is released under the [MIT License](LICENSE). Desktop packages bundle LGPL-3.0 (`PySide6-Essentials`), LGPL-2.1 (`zeroconf`), OpenSSL, and other open-source components; Android offline QR scanning uses Apache-2.0 CameraX and ZXing Core, and UI components use the community Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix) library (not affiliated with or endorsed by Xiaomi). Full notices and corresponding-source details are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and `packaging/licenses/`.
