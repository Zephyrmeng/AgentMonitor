# AgentMonitor v0.11.0 验收记录与证据清单

本文件严格区分证据级别：`SOURCE_REVIEWED` / `UNIT_TESTED` / `INTEGRATION_TESTED` / `CI_PASSED` / `PACKAGED_SMOKE` / `MAC_INSTALL_VERIFIED` / `WINDOWS_INSTALL_VERIFIED` / `EMULATOR_VERIFIED` / `HYPEROS_DEVICE_VERIFIED`，绝不混用或将单测、CI、回环、模拟器结论外推至实体真机或正式签名环境。

## 1. 环境与基线核对（2026-12-06）

- **本地开发机**：macOS 27.2.1（Darwin 27.2.0 ARM64 Apple Silicon），Python 3.12.14，Temurin JDK 21.0.13.1，Android SDK `android-37.2` + `build-tools 36.0.0`，Android 17 ARM64 模拟器 `agent_monitor_api37`，Codex CLI `codex-cli 0.170.0`。
- **独立桌面构建环境（位于源码目录外）**：Python 3.12 + `PySide6-Essentials 6.12.1`、`PyInstaller 6.22.3`、`zeroconf 0.154.0`、`cryptography 51.0.1`、`keyring 25.7.0`、`fastapi 0.165.2`、`uvicorn 0.55.0`、`websockets 16.1.1`、`httpx 0.29.0`、`pytest 9.2.0`、`jsonschema 4.26.0`。
- **云端原生 CI 环境（GitHub Actions）**：
  - `ubuntu-24.04`（Python 3.10 & 3.12、Docker relay 镜像构建 + 实时 `/healthz` 检查、Android JDK 21 / API 37.2 + `aapt2` 10 项权限门禁 + `agentmonitor-android-debug` 预览 APK 上传）
  - `macos-15` Apple Silicon（`Python Full Suite & Packaging` 与 `macOS Apple Silicon Desktop Package`）
  - `windows-latest` x64（`Windows x64 Desktop & Installer`：跨平台 pytest、PyInstaller onedir、Inno Setup `.exe` + 便携 `.zip`、无 Python `PATH` 隔离启动与覆盖升级冒烟）
  - 多平台发布编排（`.github/workflows/release.yml`）：`build-android`（签名 Release APK）+ `build-macos`（`.dmg`）+ `build-windows`（`setup.exe` + 便携 `.zip`）并行构建后由 `publish-release` 汇总统一 `SHA256SUMS.txt`、许可与按平台拆分的 `LGPL_CORRESPONDING_SOURCES-*.txt` 发布至 GitHub Releases（待维护者配置正式签名凭据并打 tag 实跑）。
- **既有 CI 实跑基线（分支 `feat/desktop-lan-v0.11`，提交 `4246c0c`，Wave 1–3 UX 改造前基线）**：
  - Run URL：`https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47612988494`（整体 `success`，7/7 作业全绿）
  - `Windows x64 Desktop & Installer`：`success` — 产出 `agentmonitor-windows-x64`（`119,089,795 bytes`，`sha256:3bdeb58d44b131780386987358521ce58da46032458477bc844587aa57b8e063`）
  - `macOS Apple Silicon Desktop Package`：`success` — 产出 `agentmonitor-macos-arm64`（`57,775,179 bytes`，`sha256:0705ce30ce2eff5ae7039d863b7d7eb3c30e76b75bbc9b87e0d7ee691bf14187`）
  - `Android Official-Source Build & Unit Tests (JDK 21 / API 37.2)`、`Python Full Suite & Packaging (macOS 3.12)`、`Python Relay & Protocol (Linux 3.10)`、`Python Relay & Protocol (Linux 3.12)`、`Hygiene & Static Gates`：全部 `success`
- **实体小米 17 Pro 真机验证（2026-12-06）**：
  - 设备与宿主：实体 **Xiaomi 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17 / API 37）** 对接 macOS `/Applications/AgentMonitor.app`。
  - 实测通过范围：`A03`（真实 Antigravity 事件经 SPKI 固定 LAN TLS/WSS 送达 HyperOS 4 `PROMOTED_ONGOING` Live Updates / 超级岛、总览看板与桌面小组件）、`L01`/`L02`/`U02`（关闭 Wi-Fi 切 5G 诚实离线/过期提示 + 恢复 Wi-Fi 免重配自动重连）、`B01`/`B03`/`A08`（锁屏观察与主动停止）。
  - 真机捕获并修复的 2 个缺陷：
    1. `LanPinningClient.kt`：`redeemPairingOffer` 在主线程关闭 TLS socket 触发 `NetworkOnMainThreadException` → 已修复切离主线程关闭。
    2. `OnboardingConnectSheet.kt`：`decorFitsSystemWindows = false` 下的软键盘底部留白与状态栏重叠 → 已修复安全区与 IME 边距适配。
- **本轮新增改动当前验证边界（严格诚实，不外推至实体真机或尚未触发的远端 CI）**：
  - **发布流水线与安装包打磨（Wave 1 & 3）**：全平台 `.github/workflows/release.yml` 三端矩阵与汇总 `SHA256SUMS.txt`、`.github/workflows/ci.yml` 上传 `agentmonitor-android-debug` 预览 APK、`packaging/assets/AgentMonitor.icns` 与 `.ico` 品牌图标、macOS 干净 DMG 根目录（`macos-signature.txt` 移入 `AgentMonitor.app/Contents/Resources/`）、Windows Inno Setup 默认勾选启动与可选桌面图标 → 当前为 **YAML 静态校验 + 本地 macOS `build_dmg.py` / `smoke_package.py` 打包冒烟**，Windows CI 与 tag Release 实跑待推送触发。
  - **桌面端 Soft Glass 与 Wave 1–3 UX 改造**：`desktop_ui/` 双明暗柔光画布与控件、LAN 扫码弹窗 3 步防误关引导与弱化「取消本次配对」、停服态「开启监控并连接手机」自动启服、原生远程 `v=1` 二维码弹窗（仅读 `amv_*` 并带长期凭据警示）、远程配置按域名原位更新/删除/域名默认标签与中文错误提示、冷启动「三步快速上手」清单与 Codex `awaiting_trust` 诚实展示、彻底移除旧版手工迁移 UI/代码并将诊断抽屉迁入「设置 → 维护与诊断」、macOS Dock 重新唤醒（`ApplicationActivate`）+ Windows 单击托盘 + 首次隐藏提示 + 仅 macOS 顶栏菜单 → 当前为 **`UNIT_TESTED` / 打包冒烟验证**，待实体 macOS 交互复核与物理 Windows 11 实机复测。
  - **Android 端离线扫码与 Wave 2–3 UX 改造**：CameraX 1.4.2 + ZXing Core 3.5.3（Apache-2.0，零 GMS；源码精确 7 项 / 合并 APK 精确 10 项权限，严格零 `ACCESS_LOCAL_NETWORK`）、两步连接引导与底部手动兜底、Android 13–16 局域网列表选中反馈、总览顶栏当前电脑名与模式指示、修复诊断页活跃配置回退陈旧远程域名、5G/离线总览一键切换远程中继与免停服编辑保存、跨平台「电脑端」文案清理、非激活历史配置删除（同步清理 Keystore 凭据）、超级岛/实时通知权限缺失与误划除恢复引导条 → 当前为 **`UNIT_TESTED` / 构建验证**，待在实体小米 17 Pro 完成新一轮真机复测。
  - **macOS 签名感知密钥存储**：ad-hoc 预览包将私钥存入经校验的 `0600` 无扩展 ACL 本地存储（保留既有 Keychain 回退读取兼容）以在覆盖升级时保留局域网身份与配对，仅非 ad-hoc 且含真实 `TeamIdentifier` 的正式 Developer ID 签名构建写入 macOS Keychain → 当前为 **`UNIT_TESTED`**，待新版 ad-hoc `AgentMonitor.app` 覆盖升级实测复验。

## 2. 实测性能、延迟与资源占用

- **前台 LAN 实时事件时延（打包 `AgentMonitor.app` 置于源码外中文+空格路径，`PATH=/usr/bin:/bin` 无 Python，同机单调时钟测量）**：
  - 样本：12 条紧急/状态跃迁事件（`PermissionRequest` → `approval.requested` 与 `Stop` → `turn.ended`，经实际安装到隔离 `CODEX_HOME/hooks.json` 的打包 `agent-monitor-hook` shell 命令 → Outbox → Core → Pinned LAN HTTPS/WSS 推送至已配对客户端）
  - 实测结果：`min = 118.6 ms`、**`P50 = 146.1 ms`**、**`P95 = 314.9 ms`**、`max = 314.9 ms`（远优于 P95 ≤ 3000 ms 目标）
  - 注：普通事件按契约经 10s 合并窗口推送；后台/锁屏推送受 Android 系统 Doze 与厂商策略约束，不套用前台时延结论。
- **桌面核心资源占用（Apple Silicon macOS，`AgentMonitor --core`，`ps -o pcpu,rss` 实测）**：
  - 空闲监听：`72.48 MB RSS`、`0.6% CPU`
  - 活跃（LAN TLS + mDNS 广播 + 连续事件流推送）：`81.08 MB RSS`、`1.0% CPU`

## 3. 核心验收用例矩阵（A01–R02）

| ID | 场景 | 状态 | 证据级别 | 实际验证说明与证据 |
| --- | --- | --- | --- | --- |
| A01 | 干净 Mac 安装 | `PASS`（正式签名见阻塞 B-SIGN-MAC） | `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE`, `CI_PASSED` | 本机将 `dist/AgentMonitor.app` 复制至源码外临时路径并在 `PATH=/usr/bin:/bin` 下启动核心与 helper 成功；`packaging/smoke_package.py macos` 验证 `Info.plist` 声明与 `codesign --verify --deep --strict`；CI `macos-15` 同项通过 |
| A02 | 干净 Windows 安装 | `PASS`（物理机体验见阻塞 B-WIN-PHYS） | `CI_PASSED`, `PACKAGED_SMOKE` | GitHub Actions `windows-latest` 原生构建 `AgentMonitor-0.11.0-windows-x64-setup.exe` 与便携 `.zip`，`smoke_package.py windows` 在无 Python `PATH` 隔离目录下完成启动、单实例与安装程序覆盖升级冒烟（不要求 WSL） |
| A03 | 真实 Agent → 手机 | `PARTIAL`（macOS + 小米 17 Pro 实机通过；物理 Windows 11 真实 Agent 待补） | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `EMULATOR_VERIFIED`, `INTEGRATION_TESTED` | 已实测 macOS `/Applications/AgentMonitor.app` 将真实 Antigravity 事件经 SPKI 固定 LAN TLS/WSS 送达实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / API 37）的 `PROMOTED_ONGOING` Live Updates / 超级岛、总览看板与桌面小组件；Mac 端另验证真实 `codex-cli 0.170.0` 配置兼容（12 样本 P95 `314.9 ms`）；物理 Windows 11 真实 Agent 联调待补，本轮新增 CameraX 离线扫码与 Soft Glass 桌面 UI 待实体机新一轮复测 |
| A04 | 未安装或未信任 Agent | `PASS` | `UNIT_TESTED`, `MAC_INSTALL_VERIFIED` | `test_agent_manager_and_migration.py` 与 Mac 打包实测确认：未安装报 `not_installed`，Codex 启用后未写入 `config.toml` 时如实报 `awaiting_trust`，不伪造已信任 |
| A05 | 中文用户名、空格及特殊路径 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包应用在 `Agent Monitor 测试/我的 应用/AgentMonitor.app` 与中文数据/配置路径实跑通过；`test_platform_adapters.py` / `test_agent_manager_and_migration.py` 在 macOS 与 Windows CI 均使用中文空格路径通过 |
| A06 | 关闭窗口／停止／退出 | `PASS`（新增 Dock/托盘唤醒为单测验证） | `UNIT_TESTED`, `MAC_INSTALL_VERIFIED`, `CI_PASSED` | `test_desktop_ui.py` 验证关闭主窗口退至托盘/菜单栏而不停核心、macOS `ApplicationActivate` Dock 重新唤醒、Windows 单击托盘恢复与退出清理 `ipc-runtime.json`；Mac 打包实测 `POST /ipc/v1/shutdown` 退出码 0 且无孤儿进程 |
| A07 | 两实例竞争同一数据目录 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包双进程启动第二实例返回 `rc=1` 被拒；`test_platform_adapters.py` 与 `smoke_package.py` 在 macOS/Windows CI 验证 `fcntl.flock` 与 Win32 `CreateFileW(dwShareMode=0)+msvcrt.locking` 跨进程互斥 |
| A08 | 主动停止／退出后继续触发真实 Hook | `PASS` | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与实体小米 17 Pro 对接 `/Applications/AgentMonitor.app` 实测主动停止监控行为正常；停止后触发已安装打包 Hook 命令返回 `{}` 且 `outbox.sqlite` 新增 0 行；`test_desktop_core_ipc.py` 在 macOS 与 Windows CI 同项通过 |
| L01 | 电脑有线、手机 Wi-Fi（LAN 发现与可信连接） | `PASS`（实体机 LAN 联调通过；新增应用内 CameraX 扫码待真机复测） | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | 已在实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / API 37）与 macOS `/Applications/AgentMonitor.app` 完成真实 LAN SPKI 固定 TLS/WSS 配对与实时流验证，并捕获修复 `LanPinningClient.kt` 主线程关闭 TLS socket 引发的 `NetworkOnMainThreadException` 与 `OnboardingConnectSheet.kt` 的 IME/状态栏边距缺陷；本轮新增应用内 CameraX + ZXing 离线扫码与两步引导目前为 `UNIT_TESTED` / 构建验证，待实体机新一轮复测 |
| L02 | IP 变化、睡眠唤醒、Wi-Fi 重连 | `PASS`（Wi-Fi↔5G 实机免重配重连通过） | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `INTEGRATION_TESTED` | 实体小米 17 Pro 实测关闭 Wi-Fi 切 5G 后诚实显示离线/过期，恢复 Wi-Fi 后依托已保存身份与证书指纹自动重连免重配；`test_desktop_lan_security.py` 与 Android 单测覆盖 `LanServer.rebind` 与断线重连 |
| L03 | 同名设备、伪造发现结果、错误公钥 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED`, `UNIT_TESTED` | Mac 打包与单测验证错误 `device_id` 403、错误 SPKI 指纹拒绝握手不发凭据；Android `LanPinningClient` 恒定时间比对 SPKI 摘要与 `urn:uuid:<device_id>` SAN |
| L04 | 配对过期、重放和并发兑换 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | 单事务原子消费 offer、12 线程并发仅 1 次成功、重放返回 403、过期返回 403、每 IP 5/min 与全局 30/min 限流均通过 |
| L05 | 解除配对 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与 `test_desktop_lan_security.py` 实测撤销后活动 WSS 立即以 `1008` 断开，后续 REST 返回 401，其他手机连接不受影响 |
| L06 | mDNS 不可用但单播可达 | `PASS`（限 API 33–36；API 37 受系统策略约束） | `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | `LanServer` 在 mDNS 失败时保留 TLS 与配对链接生成；API 33–36 支持直接粘贴/打开 `agentmonitor://pair?v=2...`；API 37 受系统本地网络选择器约束，mDNS 不可发现时无法仅凭粘贴链接完成 LAN 配对 |
| L07 | 网络隔离、VPN、多网卡或端口冲突 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 默认过滤 VPN/Docker/Hyper-V/WireGuard/Tailscale 网卡，端口 8765 冲突回退动态端口 `0`，提供接口列表与防火墙指引（不建议全局关防火墙） |
| P01 | 局域网权限拒绝、永久拒绝、撤销 | `PASS`（系统撤权实体机待补） | `UNIT_TESTED`, `EMULATOR_VERIFIED` | Android 17 模拟器实测未经系统选择器授权时禁用确认并提示「请先通过系统选择器授权这台电脑」与恢复入口；`LanDiscoveryPolicyTest` 覆盖 API 37 拒绝/选择器取消映射至 `LanAuthorizationRequired` |
| P02 | API 33–36 与 API 37 分支 | `PASS`（新增 CameraX 离线扫码分支待实体机复测） | `UNIT_TESTED`, `EMULATOR_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `CI_PASSED` | `aapt2` 验证 Debug/Release APK 精确 **10** 项合并权限（源码 `AndroidManifest.xml` 精确 **7** 项，含按需 `CAMERA` + `<uses-feature android:name="android.hardware.camera" android:required="false" />`，严格**零 `ACCESS_LOCAL_NETWORK`**）；API 37 模拟器与实体小米 17 Pro 实测系统 `FLAG_SHOW_PICKER`；`LanDiscoveryPolicyTest` 与 `QrCodeDecoderTest` 覆盖 API 33–36 与 API 37 分支及离线二维码解码，新两步扫码流程待实体机复测 |
| P03 | Mac 应用包正常启动、LAN 授权变化与更新 | `BLOCKED`（Finder 交互与官方签名） | `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE` | 已验证打包 `Info.plist` 含 `NSLocalNetworkUsageDescription` 与 `NSBonjourServices: ["_agentmonitor._tcp"]` 及主应用/helper 同包归属；Finder 交互弹窗及 Developer ID 更新后权限保留受外部环境限制（见 B-SIGN-MAC、B-FINDER-TN3179） |
| S01 | 旧远程服务和旧配对格式 | `PASS` | `EMULATOR_VERIFIED`, `INTEGRATION_TESTED`, `CI_PASSED` | Android 17 模拟器实测 `agentmonitor://pair?v=1&...` 成功连接本地 V1 中继并展示 Codex 会话；Python 3.10/3.12 CI + Docker 实时 `/healthz` 全部通过 |
| S02 | 旧队列有积压时切换模式 | `PASS` | `INTEGRATION_TESTED`, `CI_PASSED` | `test_desktop_lan_security.py` 与 `test_desktop_core_ipc.py` 验证独立 `profiles/<id>/outbox.sqlite`，旧积压保留不改投且不阻塞新模式 |
| S03 | 快照、历史和实时流衔接 | `PASS` | `INTEGRATION_TESTED`, `UNIT_TESTED` | `android_test_harness.py --self-check`（8 夹具全过）+ Android 全量 JVM 单测验证游标衔接、静默回放与 `(authorityId, eventId)` 去重 |
| S04 | authority 变化或身份密钥丢失 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 服务端 `identity.py` 在配对存在且 `identity.json` 缺失时 fail-closed 拒绝静默重生；Android 端对不同 `authorityId` 重建基线与去重范围 |
| S05 | 切换期间持续入队 + 旧请求超时/迟到确认 | `PARTIAL`（防错投/防双发通过；排空瞬间采用保守丢弃） | `INTEGRATION_TESTED`, `CI_PASSED` | `profiles.py` 切换时先置 `collection_enabled=False` 给在途旧批次最多 2s 排空，超时 fail-closed 返回 `409 switch_fenced` 杜绝并发双发与错投（`test_stalled_remote_transport_cannot_overlap_lan_delivery`）；排空窗口内新到的 Hook 均返回 `{}` 暂不入队，不承诺该 ≤2s 窗口内持续入队 |
| M01 | 已有手工安装迁移 | `REMOVED / N/A`（Wave 2 已精简移除） | `SOURCE_REVIEWED`, `UNIT_TESTED` | 为避免对全新桌面用户造成界面干扰，`v0.11.0` UX 改造已彻底移除桌面内置 `AgentMonitor-P0` 旧版迁移 UI、IPC 端点与 `desktop_runtime/migration.py`；无 GUI 手工安装与回滚仅独立保留在 `docs/manual-setup-guide.md` 并在文档顶部醒目标注不可与 `AgentMonitor.app` 并行运行 |
| M02 | 正在运行且有积压时覆盖更新 | `PASS`（Windows CI 真实积压保留冒烟；macOS 人工拖放覆盖待补） | `CI_PASSED`, `PACKAGED_SMOKE` | Windows Inno Setup 含预停核心与文件解锁校验，CI `smoke_package.py windows --installer` 实测运行中核心、真实 `outbox.sqlite` 待发积压与数据目录在覆盖更新后均完整保留（后续投递需在物理机端到端复验） |
| M03 | 撤销接入、清理后台配置再卸载 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与单测验证撤销 Hook 只移除自有条目并保留其他 Hook，提供 `/ipc/v1/uninstall-cleanup` 显式清理入口且默认保留历史数据 |
| B01 | 锁屏、网络切换、应用重建 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `EMULATOR_VERIFIED` | 已在实体小米 17 Pro（HyperOS 4 / API 37）实测锁屏观察与 Wi-Fi/5G 网络切换恢复；Android 单元测试与模拟器覆盖进程重建与 honest stale 提示 |
| B02 | FGS 超时／系统停止 | `PASS` | `UNIT_TESTED` | `MonitorForegroundService` 保持 `START_NOT_STICKY`、`onTimeout` 快速停服与 `ResumeMonitoringActivity` 恢复入口，Android 全量 JVM 单测通过 |
| B03 | 长时间锁屏观察 | `PASS`（锁屏观察与主动停止已实机通过；跨小时超长息屏可持续回归） | `HYPEROS_DEVICE_VERIFIED`, `SOURCE_REVIEWED` | 已在实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）实测锁屏下的 `PROMOTED_ONGOING` 实况通知 / 超级岛展示与主动停止行为 |
| U01 | 无配置首次启动 | `PASS`（桌面三步清单为单测验证） | `EMULATOR_VERIFIED`, `UNIT_TESTED` | Android 17 模拟器实测截屏确认：仅展示「连接电脑」与「体验演示」两按钮，无一屏工程配置，演示模式顶部带「样张」隔离条；桌面端新增冷启动「三步快速上手」清单与停服态一键「开启监控并连接手机」已通过桌面单测 |
| U02 | 离开局域网且无远程 / 切 5G 远程 | `PASS`（5G 快捷切远程与桌面原生远程二维码为单测验证） | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `EMULATOR_VERIFIED` | 已在实体小米 17 Pro 与 Android 17 模拟器实测关闭 Wi-Fi 切 5G / 断连后诚实显示离线与「数据已过期 · 最后更新 HH:MM」，原有状态不被误判完成，切回 Wi-Fi 后免重配自动重连；新增总览 5G 一键「切换到远程中继」/「配置远程中继」、非激活配置删除、桌面原生远程 `v=1` 二维码与按域名原位更新/删除已通过单测与构建，待实机复测 |
| U03 | 明暗主题、高 DPI、文字放大 | `PASS`（重设计 Soft Glass 与 Wave 1–3 桌面 UI 为单测/构建通过，待实体桌面交互复核） | `EMULATOR_VERIFIED`, `UNIT_TESTED` | Android 17 模拟器实测浅色与深色 + `font_scale=1.30` 截屏核验零截断、按钮可见、状态配合图标+文字；重设计的桌面 Soft Glass + Animate UI 双明暗主题、胶囊导航、三步上手清单、移入设置的诊断抽屉、白框二维码弹窗与非 macOS 去重菜单栏已通过桌面单测与构建，待实体 macOS/Windows 交互复核 |
| R01 | 日志、截图、诊断包脱敏 | `PASS` | `MAC_INSTALL_VERIFIED`, `UNIT_TESTED`, `CI_PASSED` | Mac 打包导出 `diagnostics.json` ZIP 与 `test_desktop_core_ipc.py` 实测无凭据、无私钥、无本机用户名路径、无项目正文；`check_public_export.py` 全仓扫描通过 |
| R02 | 发布材料一致性 | `PASS`（正式发布与签名待维护者执行） | `CI_PASSED`, `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE` | 版本号统一 `0.11.0`（Android `versionCode = 20`）、`THIRD_PARTY_NOTICES.md`（含 CameraX 1.4.2 与 ZXing Core 3.5.3）、`packaging/licenses/` 与 `LGPL_CORRESPONDING_SOURCES.txt` 完整一致；`.github/workflows/release.yml` 已补齐 Android/macOS/Windows 三端构建与统一 `SHA256SUMS.txt` 发布，`.github/workflows/ci.yml` 新增上传 `agentmonitor-android-debug` 预览 APK，并补齐 `.icns`/`.ico` 图标与干净 macOS DMG；源码 7 项 / 合并 APK 10 项权限门禁与文档对齐；双语 README 诚实标注 Releases 尚无附件、预览包登录下载与单应用合规放行指南、`v0.11.0` 简体中文 UI 说明并区分已实机验证与待复测范围 |

## 4. 外部阻塞集中清单（按第 14.2 节格式）

1. **缺少 Apple Developer ID 证书与 notarization 凭据** → 影响验收 ID：`A01`（正式分发）、`P03`（更新后权限保留）、`R02`（正式签名） → 已完成及证据：本地与 CI `macos-15` 已构建并验证 ad-hoc 签名 `AgentMonitor-0.11.0-macos-arm64.dmg`（`codesign --verify --deep --strict` 与 `hdiutil verify` 通过，`smoke_package.py macos` 通过，Wave 3 已合入 `.icns` 图标与干净 DMG 根目录） → 最少外部动作：在 macOS 钥匙串导入 Developer ID Application 证书并配置 `AGENT_MONITOR_CODESIGN_IDENTITY` 及 `xcrun notarytool` 凭据后重跑 `packaging/macos/build_dmg.py` 并提交公证 → 恢复任务 ID：`T12`、`T08`（P03 更新项）。
2. **缺少 Windows Authenticode 代码签名证书** → 影响验收 ID：`A02`（SmartScreen 信任）、`R02`（正式签名） → 已完成及证据：GitHub Actions `windows-latest` 已构建未签名 `AgentMonitor-0.11.0-windows-x64-setup.exe` 与便携 `.zip` 并通过无 Python `PATH` 冒烟（Wave 3 已补充默认启动、可选桌面图标与 `.ico` 图标） → 最少外部动作：配置代码签名证书并在签发流水线对 `.exe` 与内部二进制执行 `signtool` 签名 → 恢复任务 ID：`T12`。
3. **本机无物理 Windows 11 桌面与真机 Agent 运行环境** → 影响验收 ID：`A02`（交互体验）、`A03`（Windows 真实 Agent → 手机）、`U03`（重设计 Soft Glass 与 Wave 1–3 桌面 UI 物理机复核）、`T09` 交互项 → 已完成及证据：GitHub Actions `windows-latest` 已通过基线跨平台测试（含 Win32 锁、DPAPI、PowerShell Hook 包装、Qt 离屏 UI、Inno Setup 安装与覆盖升级冒烟），本轮 Soft Glass 与 Wave 1–3 桌面改造已通过单测与构建校验 → 最少外部动作：在实体 Windows 11 x64 机器运行新版 `AgentMonitor-0.11.0-windows-x64-setup.exe`，复核安装向导默认启动、单击托盘唤醒、桌面界面、启用 Codex/Claude Code 并与手机完成一次局域网实测 → 恢复任务 ID：`T09`。
4. **新增 CameraX 离线扫码与 Wave 2–3 Android 体验改造的新一轮实体小米 17 Pro 复测及 Release 签名包复验待补** → 影响验收 ID：`L01`（新两步扫码流）、`P01`（系统撤权恢复）、`P02`（相机按需授权与拒权兜底）、`U02`（5G 快捷切远程与配置删除）、`R02`（签名 Release APK 复验） → 已完成及证据：`v0.11.0` 基础 LAN SPKI TLS/WSS、真实 Antigravity 事件流送达 HyperOS 4 `PROMOTED_ONGOING` Live Updates / 超级岛、总览与小组件、Wi-Fi↔5G 离线/过期与免重配自动重连、锁屏与主动停止均已在实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）上实测通过，并修复了主线程关闭 TLS socket 与 IME 边距 2 个真机缺陷；新增的 CameraX 1.4.2 + ZXing Core 3.5.3 离线扫码、两步连接卡片、5G 一键切远程、顶栏当前电脑指示、非激活配置删除与超级岛恢复引导条目前为 `UNIT_TESTED` / 构建验证 → 最少外部动作：将最新构建（及正式 Keystore 签名的 Release APK）安装到实体小米 17 Pro，复测两步连接、桌面原生远程二维码扫码、5G 快捷切远程、相机按需授权/拒权手动兜底及系统撤权恢复 → 恢复任务 ID：`T08`、`T11`。
5. **macOS Finder 图形会话首次本地网络隐私弹窗与重设计 Soft Glass / Wave 1–3 桌面 UI 需人工交互复核** → 影响验收 ID：`P03`（Finder 交互授权/拒绝/恢复）、`U03`（macOS 真机界面交互） → 已完成及证据：已核验打包产物 `Info.plist` 元数据、无终端隔离启动、干净 DMG 打包冒烟与 `/Applications/AgentMonitor.app` 联调实测，Soft Glass 与 Wave 1–3 桌面 UI 已通过单测与打包冒烟 → 最少外部动作：从 Finder 挂载最新 `.dmg` 拖入 `/Applications` 并双击启动，复核系统「本地网络」弹窗、Dock 图标唤醒、三步上手清单、远程二维码弹窗及浅深色交互手感 → 恢复任务 ID：`T08`。
6. **未授权合入 `main` 与创建公开 GitHub Release / Tag** → 影响验收 ID：公开发布交付 → 已完成及证据：全部源码、CI 流水线（含 `agentmonitor-android-debug` 预览产物上传）、多平台 `.github/workflows/release.yml`（Android 签名 Release APK + macOS `.dmg` + Windows `setup.exe`/便携 `.zip` + 统一 `SHA256SUMS.txt`）、文档与本地/CI 预览包均已准备在 `feat/desktop-lan-v0.11` → 最少外部动作：维护者评审 PR 后合入 `main`，确认签名密钥 Secrets 已配置并打 `v0.11.0` tag 触发正式 Release 发布 → 恢复任务 ID：`T12`（正式发布）。
