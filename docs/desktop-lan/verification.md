# AgentMonitor v0.11.0 验收记录与证据清单

本文件严格区分证据级别：`SOURCE_REVIEWED` / `UNIT_TESTED` / `INTEGRATION_TESTED` / `CI_PASSED` / `PACKAGED_SMOKE` / `MAC_INSTALL_VERIFIED` / `WINDOWS_INSTALL_VERIFIED` / `EMULATOR_VERIFIED` / `HYPEROS_DEVICE_VERIFIED`，绝不混用或外推。

## 环境与基线核对（2026-12-06）

- **开发机**：macOS 27.2.1 (Darwin 27.2.0 ARM64 Apple Silicon)，Python 3.12.14，`uv 0.12.13`，Temurin JDK 21.0.13.1，Android SDK `android-37.2` + `build-tools` `35/36/37`，AVD `agent_monitor_api37`。
- **桌面构建环境（独立于源码）**：`/Users/zephyr/Documents/Dev/AgentMonitor-desktop-venv`：`PySide6-Essentials 6.12.1`、`PyInstaller 6.22.3`、`zeroconf 0.154.0`、`cryptography 51.0.1`、`keyring 25.7.0`、`fastapi 0.165.2`、`uvicorn 0.55.0`、`websockets 16.1.1`、`httpx 0.29.0`。
- **已记录外部条件**：
  - 本机无 Apple Developer ID 代码签名证书（`security find-identity` 为 0）及 Windows Authenticode 证书；将构建并验证 ad-hoc 签名 macOS `.app`/`.dmg` 与未签名 Windows 用户级安装程序，正式签名/公证标记为外部阻塞。
  - 本机无本地 Windows VM；将通过 GitHub Actions `windows-latest` 原生构建、安装并执行无 Python PATH 冒烟测试。

## 验收用例跟踪表

| ID | 场景 | 状态 | 证据级别 | 说明 / 证据位置 |
| --- | --- | --- | --- | --- |
| A01–A08 | 安装、真实接入、路径、生命周期、双实例、主动停止 | `TODO` | — | 待 T03/T07/T08/T09/T12 完成后填入 |
| L01–L07 | 局域网发现、重连、身份校验、防重放、撤销、备用导入、诊断 | `TODO` | — | 待 T04/T05/T08 完成后填入 |
| P01–P03 | Android LAN 权限分支、API 33–37、macOS 应用包 LAN 隐私 | `TODO` | — | 待 T05/T08/T12 完成后填入 |
| S01–S05 | 远程兼容、断网积压切换、同步衔接、authority 变更、迟到确认 | `TODO` | — | 待 T04/T05/T10 完成后填入 |
| M01–M03 | 手工迁移、覆盖更新、撤销与卸载顺序 | `TODO` | — | 待 T10/T12 完成后填入 |
| B01–B03 | 锁屏/切网/重建、FGS 超时、长时锁屏观察 | `TODO` | — | 待 T11 完成后填入 |
| U01–U03 | 首次引导、离开局域网失联提示、明暗/DPI/文字放大 | `TODO` | — | 待 T05/T06/T08 完成后填入 |
| R01–R02 | 脱敏日志与诊断包、发布材料一致性 | `TODO` | — | 待 T12/T13/T14 完成后填入 |
