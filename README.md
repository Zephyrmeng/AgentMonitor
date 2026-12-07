<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="#interface-preview">Preview</a> · <a href="#download">Download</a> · <a href="#3-step-quick-start">Quick Start</a> · <a href="#architecture--read-only-guarantees">Architecture</a> · <a href="#supported-platforms--agents">Support Matrix</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-en.svg" width="100%" alt="Agent Monitor — strictly read-only LAN-first macOS and Windows Soft Glass desktop client with Android 13–17 companion app for 9 local AI coding agents">
</p>

# Agent Monitor

Watch **9** local AI coding agents (**Codex CLI / Desktop**, **Claude Code**, **Antigravity**, **WorkBuddy**, **Kimi Code**, **ZCode**, **Qwen Code**, **Qoder**, and **DeepSeek Harness**) from your Android phone on the same Wi-Fi/LAN — **strictly read-only**, with no remote control channel and no terminal, Python, Git, or Docker needed for everyday LAN monitoring. When an agent requests approval, fails, or finishes a turn, your phone shows sanitized run status, multi-agent quota usage, notifications, Live Updates / Super Island pills, and 2×1 / 4×1 / 4×2 / 4×3 home-screen widgets; an optional self-hosted HTTPS relay supports read-only 4G/5G monitoring away from home.

---

## Interface Preview

All screenshots below use **synthetic demo data** only — no private repository names, local paths, prompts, or credentials.

<table>
  <tr>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-status-light.png" width="100%" alt="Agent Monitor desktop Soft Glass Status tab in light mode showing monitoring status, connected agents, paired phone count, and live event feed with synthetic demo data"/><br/><sub>Desktop Status &amp; Live Event Feed (Light · Soft Glass · Demo Data)</sub></td>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-devices-dark.png" width="100%" alt="Agent Monitor desktop Soft Glass Devices tab in dark mode showing offline QR phone pairing, paired device list, and LAN or Remote Relay mode switch with synthetic demo data"/><br/><sub>Desktop Device Pairing &amp; LAN / Remote Switch (Dark · Soft Glass · Demo Data)</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-light.png" width="100%" alt="Agent Monitor Android overview deck and quota bars in light mode with synthetic demo data"/><br/><sub>Android Overview &amp; Quota (Light · Demo)</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-dark.png" width="100%" alt="Agent Monitor Android soft-glass dark overview deck with synthetic demo data"/><br/><sub>Android Soft-Glass Overview (Dark · Demo)</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/attention-light.png" width="100%" alt="Agent Monitor Android attention inbox showing approval requested, awaiting reply, and failed runs with synthetic demo data"/><br/><sub>Attention Inbox (Light · Demo)</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/detail-light.png" width="100%" alt="Agent Monitor Android run detail view with Git worktree attribution and parent-child lineage with synthetic demo data"/><br/><sub>Run Detail &amp; Lineage (Light · Demo)</sub></td>
  </tr>
</table>

---

## Download

Download the official `v1.0.0` packages for macOS, Windows, and Android directly from [GitHub Releases (`v1.0.0`)](https://github.com/Zephyrmeng/AgentMonitor/releases/latest), and verify every download against the attached `SHA256SUMS.txt` (published alongside `LICENSE`, `THIRD_PARTY_NOTICES.md`, `macos-signature.txt`, and platform-specific `LGPL_CORRESPONDING_SOURCES-*.txt`).

> **UI language note (`v1.0.0`)**: Both the desktop and Android clients currently ship with a **Simplified Chinese (`zh-CN`) UI**; bilingual UI localization is planned for a future release. Control names below pair English descriptions with their exact Chinese UI labels (e.g., `开启监控 (Start Monitoring)`).

| Platform | Target | Official Release Asset | Status & Signing |
| --- | --- | --- | --- |
| **macOS** | Apple Silicon (`arm64`) | `AgentMonitor-1.0.0-macos-arm64.dmg` | Real-device verified on Apple Silicon & CI `macos-15`; **ad-hoc signed** (Developer ID signing & Apple notarization pending credentials) |
| **Windows** | Windows 11 (`x64`) | `AgentMonitor-1.0.0-windows-x64-setup.exe` & `AgentMonitor-1.0.0-windows-x64-portable.zip` | Built & smoke-tested on CI `windows-latest`; **unsigned** (Authenticode certificate & physical Windows 11 manual interactive check pending) |
| **Android** | Android 13–17 (API 33–37) | `AgentMonitor-v1.0.0-release.apk` (`versionCode = 21`) | **Signed Release APK** published on [Releases](https://github.com/Zephyrmeng/AgentMonitor/releases/latest) (verifiable with `apksigner`, SHA-256 cert `bf734aa4cd17267c3772670e0b6a3ba3bbe3463bc254abfbe3b56720c417609a`); uninstall any older CI preview `app-debug.apk` first before installing |

Always verify downloaded assets against `SHA256SUMS.txt` before installing. Never disable Gatekeeper, SmartScreen, system security scanning, or firewalls globally to run unsigned or ad-hoc builds.

<details>
<summary><strong>First-launch single-app allow guide (macOS 15+ ad-hoc / Windows 11 unsigned / Android sideloading)</strong></summary>

Allow only this single app through your OS's standard prompt while keeping global protections enabled:

- **macOS 15+ (ad-hoc)**: Mount `AgentMonitor-1.0.0-macos-arm64.dmg`, drag `AgentMonitor.app` to `/Applications`, and launch it once. When Gatekeeper alerts, click **Done / 完成**, then open **System Settings → Privacy & Security → Security** and click **Open Anyway / 仍要打开** for `AgentMonitor`.
- **Windows 11 (unsigned)**: If Microsoft Defender SmartScreen prompts on `AgentMonitor-1.0.0-windows-x64-setup.exe` or the portable package, click **More info / 更多信息 → Run anyway / 仍要运行**.
- **Android / HyperOS (sideloading)**: When installing `AgentMonitor-v1.0.0-release.apk`, allow unknown-app installation only for your browser or file manager while keeping system security scanning on. If you previously installed an older CI preview `app-debug.apk`, uninstall it first before installing the signed Release APK.

</details>

---

## 3-Step Quick Start

No cloud account, Python runtime, Git checkout, or terminal commands are needed for LAN mode. On first launch, the desktop **`状态` (Status)** tab shows an interactive **`三步快速上手` (3-Step Quick Start)** checklist that hides automatically once completed:

1. **Install and start the desktop app**
   - **macOS (Apple Silicon)**: Open the `.dmg`, drag `AgentMonitor.app` to `/Applications`, launch it, and allow Local Network access when prompted.
   - **Windows 11 (`x64`)**: Run the per-user `.exe` installer (no admin rights required; launches automatically on finish with an optional desktop shortcut) and allow **Private networks** if Windows Defender Firewall prompts.
   - Click **`开启监控` (Start Monitoring)**. Closing the window minimizes to the menu bar / system tray without stopping collection (click the macOS Dock icon or single-click the Windows tray icon to reopen); click **`停止监控` (Stop Monitoring)** or **`退出` (Quit)** to stop cleanly.
2. **Enable your coding agents**
   - Open the **`Agent`** tab and click **`启用` (Enable)** next to any detected local agent (**Codex CLI / Desktop**, **Claude Code**, **Antigravity**, **WorkBuddy**, **Kimi Code**, **ZCode**, **Qwen Code**, **Qoder**, or **DeepSeek Harness**).
   - Existing hook configs are backed up (`0600`) before edits, and Agent Monitor only manages its own entries. Optional low-frequency online quota sync (default off) can be toggled under **`设置` (Settings) → `用量与配额同步` (Usage & Quota Sync)**.
   - **Codex trust step**: After enabling Codex hooks, open `/hooks` in Codex CLI or **Settings → Hooks** in Codex Desktop and trust the Agent Monitor entry so lifecycle events flow (until trusted, desktop honestly shows `待信任 (awaiting trust)`).
3. **Pair your Android phone**
   - Launch **Agent Monitor** on Android (or tap **`体验演示` (Try Demo)** to preview offline without a computer).
   - Tap **`连接电脑` (Connect Computer)** on Android, then open desktop **`手机与连接` (Devices)** and click **`连接手机（添加设备）` (Connect Phone)** (or **`开启监控并连接手机` (Start Monitoring & Connect Phone)** when stopped) to show a one-time pairing QR code:
     - **Android 17 (API 37)**: Follow the 2-step guided sheet — **Step 1** tap **`从局域网选择电脑` (Choose Computer on LAN)** to approve your computer in the system local-network picker (zero `ACCESS_LOCAL_NETWORK`), then **Step 2** tap **`打开相机扫码` (Open Camera to Scan QR)** (on-demand `CAMERA`, offline CameraX + ZXing, zero GMS).
     - **Android 13–16 (API 33–36)**: Tap **`打开相机扫码` (Open Camera to Scan QR)** directly (an optional LAN computer list is also provided).
   - Tap **`确认连接` (Confirm Connection)** on Android — keep the desktop pairing dialog open until pairing completes automatically. If you prefer not to grant camera permission, expand the manual fallback at the bottom of the scanner sheet to paste `agentmonitor://pair?...`, or use your phone's system scanner.

---

## Architecture & Read-Only Guarantees

<p align="center">
  <img src="./assets/readme/architecture-en.svg" width="100%" alt="Agent Monitor one-way strictly read-only telemetry architecture from local coding agents via desktop LAN TLS or optional self-hosted HTTPS relay to the Android 13–17 client">
</p>

- **Strictly one-way & read-only**: Local observation hooks always return neutral `{}`; both the embedded LAN server and optional remote relay reject command endpoints with `403 READ_ONLY_V1`, and Android rejects write-scoped `amc_*` collector tokens during pairing.
- **SPKI-pinned LAN identity & revocable pairing**: Each computer holds a persistent ECDSA P-256 identity with SPKI SHA-256 certificate pinning, 5-minute single-use pairing offers (`v=2`), and per-phone viewer tokens revocable immediately (active WebSocket closes with `1008`).
- **Least-privilege permissions & isolated secrets**: Android declares exact **7** manifest permissions (**10** merged in Debug & Release APKs), requests `CAMERA` strictly on demand for offline QR decoding, requests **zero `ACCESS_LOCAL_NETWORK`** and **zero GMS**, and stores phone credentials in Android Keystore. On macOS, ad-hoc signed builds persist local keys with verified `0600` permissions so drag-and-drop upgrades keep pairings without Keychain CDHash lockout.
- **Profile-isolated queues & fenced stop/switch**: LAN and Remote Relay maintain separate `profiles/<id>/outbox.sqlite` queues with drain fencing during mode switches; clicking Stop or Quit immediately sets `collection_enabled = false` so hooks drop events cleanly.

---

## Supported Platforms & Agents

Full platform boundaries, packaging layout, and verification evidence are maintained in [docs/desktop-lan/support-matrix.md](docs/desktop-lan/support-matrix.md) and [docs/desktop-lan/verification.md](docs/desktop-lan/verification.md).

### Operating Systems

| Platform | Role | Verification Status |
| --- | --- | --- |
| **macOS Apple Silicon (`arm64`)** | Primary desktop client | **Real-device verified**: fresh install from clean uninstall via `.dmg` drag to `/Applications/AgentMonitor.app`, first launch, 3-step onboarding, 9-agent tinted-halo cards & opt-in quota settings, ad-hoc overwrite upgrade preserving local `0600` secrets & pairings (zero Keychain lockout), and live Antigravity + Codex monitoring; also verified on CI `macos-15`. Developer ID signing & Apple notarization pending credentials |
| **Windows 11 (`x64`)** | Primary desktop client | **CI & packaged smoke verified only**: native `windows-latest` build, cross-platform tests, Inno Setup user installer + portable `.zip`, and no-Python-`PATH` launch/upgrade smoke pass. Physical Windows 11 manual interactive testing and Authenticode signing pending |
| **Android 13–17 (API 33–37)** | Read-only mobile client | **Real-device verified** on physical **Xiaomi 17 Pro (`25098PN5AC`, HyperOS 4 / Android 17)**: in-app CameraX + ZXing offline QR 2-step pairing, SPKI-pinned LAN live stream, unified Overview deck & multi-agent quota dock, HyperOS 4 Super Island / Live Updates, 2×1 / 4×1 / 4×2 / 4×3 pure-white Glance widgets, Wi-Fi↔5G reconnection, and 5G switch to self-hosted remote relay via QR scan; Android 17 emulator & JVM suites pass |
| **Intel Mac (`x86_64`), Windows ARM64, Windows 10, WSL2** | Unverified | Not built or verified — not claimed as supported in `v1.0.0` |

### Local Coding Agents

| Agent | macOS | Windows | Notes |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | Hook setup, repair, disable & live run verified | PowerShell UTF-8 hook wrapper & CI tests verified | 10 lifecycle events; requires user trust in Codex (`/hooks` or **Settings → Hooks**); optional `codex app-server` rate-limit sync; physical Windows live run pending |
| **Claude Code** | Hook setup, repair & disable verified | Hook management & CI IPC loop verified | Preserves unrelated hooks; surfaces `disableAllHooks` / `allowManagedHooksOnly` policy blocks; optional `statusLine` chain-wrap quota bridge |
| **Antigravity** | Hook setup, repair, disable & live run verified | Config detection & hook unit tests verified | Local brain telemetry + optional `agy` CLI quota sync; physical Windows desktop live run pending |
| **WorkBuddy / Kimi Code / ZCode / Qwen Code / Qoder** | Hook lifecycle, local usage probes & offscreen UI verified | Hook config & adapter unit tests verified | Atomic `0600` backup/restore; optional Kimi Keychain API key & cached idle-OAuth quota preservation; physical Windows live runs pending |
| **DeepSeek Harness** | Dual-file Cordis hook lifecycle, packaged helper smoke & unit tests verified | Adapter, dual-file transaction & packaged helper smoke verified | Requires local `@deepseek/cordis-plugin-hooks` bridge in `~/.dsh`; manages `cordis.patch.yml` + `agent-monitor-hooks.json` atomically |

**Automated regression baseline**: Python full suite `722 passed` (plus desktop PySide6 offscreen suite `68 passed`), Android JVM unit tests `475 passed`, Debug & Release APKs verified at exact `10` merged permissions (`7` in source manifest, zero `ACCESS_LOCAL_NETWORK`), `android_test_harness.py --self-check` pass, and `check_public_export.py` pass.

---

## LAN Troubleshooting & Remote Self-Hosting

<details>
<summary><strong>LAN Troubleshooting FAQ (Guest Wi-Fi, VPN, sleep/IP change, mDNS, firewall, leaving LAN)</strong></summary>

- **Guest Wi-Fi / AP isolation**: Hotel, office, or router "Guest" networks often block peer-to-peer LAN traffic. Switch both devices to a regular private Wi-Fi/LAN, or use Remote Relay mode.
- **VPN or multiple network interfaces (Ethernet + Wi-Fi)**: VPNs and virtual adapters (Docker, Hyper-V, WireGuard, Tailscale) are skipped by default, though split-tunnel routing can still interfere. Pick your active LAN IPv4 explicitly under desktop **`手机与连接` (Devices) → `连接方式` (Connection Mode) → `局域网网卡` (LAN Interface)**.
- **Computer sleep / IP change**: While the computer sleeps or switches IP, Android honestly shows **Disconnected / Stale** with the last update timestamp instead of marking runs finished, and auto-reconnects on wake using the pinned certificate without re-pairing.
- **mDNS blocked with direct IP reachable**: On **Android 13–16**, expand the manual fallback at the bottom of the in-app QR scanner sheet to paste the pairing link directly. On **Android 17**, the OS requires approving the computer through the system local-network picker; if mDNS is blocked so the picker cannot discover the service, enable mDNS on your private LAN or use Remote Relay mode.
- **Permissions & firewall**:
  - **macOS**: Re-enable **Agent Monitor** under **System Settings → Privacy & Security → Local Network** if declined.
  - **Windows**: Allow **Agent Monitor** on **Private networks** only in Windows Defender Firewall; never disable the firewall globally.
  - **Android**: Keep notifications enabled. `CAMERA` is requested strictly on demand for offline scanning (declining still allows manual link paste or system scanner), and Agent Monitor never requests `ACCESS_LOCAL_NETWORK`. On Android 17, tap **`从局域网选择电脑` (Choose Computer on LAN)** again to restore authorization.
- **Leaving LAN for mobile data (4G/5G)**: Desktop **LAN (`局域网`)** and **Remote Relay (`远程中继`)** are **mutually exclusive delivery targets** — switch desktop **`手机与连接` (Devices) → `监控模式` (Monitoring Mode)** to **`远程中继` (Remote Relay)** before leaving home. On Android, off-LAN states surface one-tap **`切换到远程中继` (Switch to Remote Relay)** (or **`配置远程中继` (Configure Remote Relay)** if none is saved yet).

</details>

### 4G/5G Remote Self-Hosting (Optional)

For read-only monitoring over 4G/5G away from your LAN, deploy the optional single-authority Docker relay on your own Linux server behind HTTPS/TLS and save it in desktop **`设置` (Settings) → `远程自托管` (Remote Self-Hosting)**. Because desktop LAN and Remote Relay are mutually exclusive delivery targets, switch desktop **`监控模式` (Monitoring Mode)** to **`远程中继` (Remote Relay)** before leaving home, then click **`生成远程配对二维码` (Generate Remote Pairing QR)** on **`手机与连接` (Devices)** to scan the read-only `v=1` QR code directly from Android (zero Python CLI required):

- **Step-by-step remote relay runbook (Human & AI Agent friendly, zh-CN)**: [docs/remote-relay-runbook.md](docs/remote-relay-runbook.md)
- **Relay deployment quick reference (Docker Compose, Caddy/Nginx, systemd)**: [deploy/relay/README.md](deploy/relay/README.md)
- **Headless / manual CLI setup & rollback (not for desktop app users)**: [docs/manual-setup-guide.md](docs/manual-setup-guide.md)
- **Clean uninstall order**: Before dragging `AgentMonitor.app` to Trash (macOS) or running the Windows uninstaller, run **`卸载前清理接入与后台配置` (Clean Hooks & Background Config Before Uninstall)** in desktop **`设置` (Settings) → `维护与诊断` (Maintenance & Diagnostics)** (user history and backups are preserved by default).

---

## Documentation, Security & Licenses

- **Docs**: [Documentation Index](docs/README.md) · [V1 Event Contract](docs/event-contract.md) · [Android Architecture](docs/android-prototype.md) · [Desktop + LAN Plan](docs/desktop-lan/plan.md) · [Support Matrix](docs/desktop-lan/support-matrix.md) · [Verification Ledger](docs/desktop-lan/verification.md)
- **Project & Security**: [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
- **Licenses & Third-Party Notices**: Original code is licensed under the [MIT License](LICENSE). Desktop `onedir` bundles ship LGPL-3.0 (`PySide6-Essentials`), LGPL-2.1 (`zeroconf`), OpenSSL, and other third-party components; Android offline QR scanning uses Apache-2.0 CameraX and ZXing Core (zero GMS), and soft-glass UI components use the community Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix) library (not affiliated with or endorsed by Xiaomi). Full notices and license texts are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and `packaging/licenses/`.
