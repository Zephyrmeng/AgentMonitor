# AgentMonitor v0.11.0 验收记录与证据清单

本文件严格区分证据级别：`SOURCE_REVIEWED` / `UNIT_TESTED` / `INTEGRATION_TESTED` / `CI_PASSED` / `PACKAGED_SMOKE` / `MAC_INSTALL_VERIFIED` / `WINDOWS_INSTALL_VERIFIED` / `EMULATOR_VERIFIED` / `HYPEROS_DEVICE_VERIFIED`，绝不混用或将单测、CI、回环、模拟器结论外推至实体真机或正式签名环境。

## 1. 环境与基线核对（2026-12-06）

- **本地开发机**：macOS 27.2.1（Darwin 27.2.0 ARM64 Apple Silicon），Python 3.12.14，Temurin JDK 21.0.13.1，Android SDK `android-37.2` + `build-tools 36.0.0`，Android 17 ARM64 模拟器 `agent_monitor_api37`，Codex CLI `codex-cli 0.170.0`。
- **独立桌面构建环境（位于源码目录外）**：Python 3.12 + `PySide6-Essentials 6.12.1`、`PyInstaller 6.22.3`、`zeroconf 0.154.0`、`cryptography 51.0.1`、`keyring 25.7.0`、`fastapi 0.165.2`、`uvicorn 0.55.0`、`websockets 16.1.1`、`httpx 0.29.0`、`pytest 9.2.0`、`jsonschema 4.26.0`。
- **最新自动化回归基线（`v0.11.0` 发布基线）**：
  - Python 全量回归：**`631 passed`**
  - Android JVM 单元测试：**`374 passed`**
  - Android APK 权限门禁（`aapt2`）：Debug 与 Release APK 均为精确 **10** 项合并权限（源码 `AndroidManifest.xml` 精确 **7** 项，含按需 `CAMERA` 与可选硬件声明，严格**零 `ACCESS_LOCAL_NETWORK`**）
  - 协议与导出卫生门禁：`android_test_harness.py --self-check` 通过、`check_public_export.py` 通过
- **云端原生 CI 环境（GitHub Actions）**：
  - `ubuntu-24.04`（Python 3.10 & 3.12、Docker relay 镜像构建 + 实时 `/healthz` 检查、Android JDK 21 / API 37.2 + `aapt2` 10 项权限门禁 + `agentmonitor-android-debug` 预览 APK 上传）
  - `macos-15` Apple Silicon（`Python Full Suite & Packaging` 与 `macOS Apple Silicon Desktop Package`）
  - `windows-latest` x64（`Windows x64 Desktop & Installer`：跨平台 pytest、PyInstaller onedir、Inno Setup `.exe` + 便携 `.zip`、无 Python `PATH` 隔离启动与覆盖升级冒烟）
  - 多平台发布编排（`.github/workflows/release.yml`）：已配置维护者 Android Release 签名密钥，随 `v0.11.0` tag 由 `build-android`（`AgentMonitor-v0.11.0-release.apk`，正式签名 Release APK）+ `build-macos`（`AgentMonitor-0.11.0-macos-arm64.dmg`，ad-hoc 签名）+ `build-windows`（`AgentMonitor-0.11.0-windows-x64-setup.exe` 与 `AgentMonitor-0.11.0-windows-x64-portable.zip`，未签名）并行构建，并由 `publish-release` 汇总 9 项附件（含 `macos-signature.txt`、`LICENSE`、`THIRD_PARTY_NOTICES.md`、`LGPL_CORRESPONDING_SOURCES-macos-arm64.txt`、`LGPL_CORRESPONDING_SOURCES-windows-x64.txt`）与统一 `SHA256SUMS.txt` 发布至 GitHub Releases。
- **既有 CI 实跑参考（`feat/desktop-lan-v0.11`，提交 `4246c0c`）**：
  - Run URL：`https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47612988494`（7/7 作业全绿，含 `agentmonitor-windows-x64` 与 `agentmonitor-macos-arm64` 打包产物与无 Python `PATH` 冒烟）。
- **本轮实测通过 —— 实体 macOS Apple Silicon（`/Applications/AgentMonitor.app`）**：
  - 从干净卸载态挂载 `.dmg` 拖入 `/Applications/AgentMonitor.app` 全新安装、首次启动、Soft Glass 界面与「三步快速上手」清单全流程实测通过；
  - 新版跨平台 84% 纯平哑光圆润图标（macOS Dock 图标与菜单栏单色 Template 图标）实测通过；
  - ad-hoc 构建覆盖升级保留经校验的本地 `0600` 密钥与已配对设备（无 macOS Keychain CDHash 锁死）实测通过；
  - 连接真实 **Antigravity** 与 **Codex** 会话并向实体手机推送状态实测通过。
- **本轮实测通过 —— 实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17 / API 37）**：
  - 应用内 CameraX 1.4.2 + ZXing Core 3.5.3 离线扫码两步配对（系统原生局域网选择器 + 应用内离线扫码）实机通过；
  - 局域网 SPKI 固定 TLS/WSS 实时流、HyperOS 4 `PROMOTED_ONGOING` Live Updates / 超级岛、总览看板与桌面小组件实机通过；
  - Wi-Fi → 5G 诚实离线/过期提示、恢复 Wi-Fi 免重配自动重连、锁屏观察与主动停止实机通过；
  - 外出 5G 切换远程中继并扫码连入自建 HTTPS 远程中继实机通过；
  - 新版 84% 纯平哑光桌面启动图标（Adaptive + Monochrome）与 HyperOS 4 超级岛单色小图标实机通过；
  - 此前真机捕获并已修复的两个缺陷：
    1. `LanPinningClient.kt`：`redeemPairingOffer` 在主线程关闭 TLS socket 触发 `NetworkOnMainThreadException` → 已修复切离主线程关闭。
    2. `OnboardingConnectSheet.kt`：`decorFitsSystemWindows = false` 下的软键盘底部留白与状态栏重叠 → 已修复安全区与 IME 边距适配。
- **仍诚实标注的未完成项与支持边界（严禁外推）**：
  - **物理 Windows 11 `x64` 真机人工交互待补**：目前仅通过 GitHub Actions `windows-latest` 原生构建、Inno Setup 用户级打包、跨平台单测与无 Python `PATH` 启动/覆盖升级冒烟，尚未在实体 Windows 11 桌面完成人工交互与真实 Agent 联调；
  - **桌面端正式代码签名证书待配**：Apple Developer ID 签名/公证与 Windows Authenticode 证书尚未配置（`v0.11.0` macOS `.dmg` 为 ad-hoc 签名，Windows 安装程序与便携包为未签名）；Android 端已配置维护者正式 Release 签名密钥（`apksigner` SHA-256 证书指纹 `bf734aa4cd17267c3772670e0b6a3ba3bbe3463bc254abfbe3b56720c417609a`），随 `v0.11.0` tag 经 `release.yml` 签发正式 `AgentMonitor-v0.11.0-release.apk`；
  - **不支持平台边界**：Intel Mac（`x86_64`）、Windows ARM64、Windows 10 与 WSL2 未构建也未验证，`v0.11.0` 不承诺支持。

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
| A01 | 干净 Mac 安装 | `PASS`（正式签名见阻塞 #1） | `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE`, `CI_PASSED` | 本轮已从干净卸载态挂载 `.dmg` 拖入 `/Applications/AgentMonitor.app` 完成全新安装、首次启动、三步上手清单及 84% 纯平哑光 Dock / 菜单栏图标实测；另通过源码外无 Python `PATH` 隔离启动、`codesign --verify --deep --strict` 与 CI `macos-15` 验证 |
| A02 | 干净 Windows 安装 | `PASS`（物理机交互见阻塞 #3） | `CI_PASSED`, `PACKAGED_SMOKE` | GitHub Actions `windows-latest` 原生构建 `AgentMonitor-0.11.0-windows-x64-setup.exe` 与便携 `.zip`，`smoke_package.py windows` 在无 Python `PATH` 隔离目录下完成启动、单实例与安装程序覆盖升级冒烟（不要求 WSL）；物理 Windows 11 人工交互待补 |
| A03 | 真实 Agent → 手机 | `PARTIAL`（macOS + 小米 17 Pro 实机通过；物理 Windows 11 真实 Agent 待补） | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `EMULATOR_VERIFIED`, `INTEGRATION_TESTED` | 已实测 macOS `/Applications/AgentMonitor.app` 连接真实 **Antigravity** 与 **Codex**，经 SPKI 固定 LAN TLS/WSS 将状态实时送达实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / API 37）的 `PROMOTED_ONGOING` Live Updates / 超级岛、总览看板与桌面小组件（12 样本 P95 `314.9 ms`）；物理 Windows 11 真实 Agent 联调待补 |
| A04 | 未安装或未信任 Agent | `PASS` | `UNIT_TESTED`, `MAC_INSTALL_VERIFIED` | `test_agent_manager_and_migration.py` 与 Mac 实测确认：未安装报 `not_installed`，Codex 启用后未写入 `config.toml` 时如实报 `awaiting_trust`，不伪造已信任 |
| A05 | 中文用户名、空格及特殊路径 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包应用在 `Agent Monitor 测试/我的 应用/AgentMonitor.app` 与中文数据/配置路径实跑通过；`test_platform_adapters.py` / `test_agent_manager_and_migration.py` 在 macOS 与 Windows CI 均使用中文空格路径通过 |
| A06 | 关闭窗口／停止／退出 | `PASS`（Windows 单击托盘物理机复核待补） | `MAC_INSTALL_VERIFIED`, `UNIT_TESTED`, `CI_PASSED` | macOS 实测关窗保留菜单栏监控与 Dock 重新唤醒；`test_desktop_ui.py` 验证 Windows 单击托盘恢复与退出清理 `ipc-runtime.json`；Mac 打包实测 `POST /ipc/v1/shutdown` 退出码 0 且无孤儿进程 |
| A07 | 两实例竞争同一数据目录 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包双进程启动第二实例返回 `rc=1` 被拒；`test_platform_adapters.py` 与 `smoke_package.py` 在 macOS/Windows CI 验证 `fcntl.flock` 与 Win32 `CreateFileW(dwShareMode=0)+msvcrt.locking` 跨进程互斥 |
| A08 | 主动停止／退出后继续触发真实 Hook | `PASS` | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与实体小米 17 Pro 对接 `/Applications/AgentMonitor.app` 实测主动停止监控行为正常；停止后触发已安装打包 Hook 命令返回 `{}` 且 `outbox.sqlite` 新增 0 行；`test_desktop_core_ipc.py` 在 macOS 与 Windows CI 同项通过 |
| L01 | 电脑有线、手机 Wi-Fi（LAN 发现与可信连接） | `PASS` | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | 实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / API 37）与 macOS `/Applications/AgentMonitor.app` 实机通过应用内 CameraX + ZXing 离线扫码两步配对及 SPKI 固定 LAN TLS/WSS 实时流，已修复主线程关闭 TLS socket 与 IME 边距缺陷 |
| L02 | IP 变化、睡眠唤醒、Wi-Fi 重连 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `INTEGRATION_TESTED` | 实体小米 17 Pro 实测关闭 Wi-Fi 切 5G 后诚实显示离线/过期，恢复 Wi-Fi 后依托已保存身份与证书指纹自动重连免重配；`test_desktop_lan_security.py` 与 Android 单测覆盖 `LanServer.rebind` 与断线重连 |
| L03 | 同名设备、伪造发现结果、错误公钥 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED`, `UNIT_TESTED` | Mac 打包与单测验证错误 `device_id` 403、错误 SPKI 指纹拒绝握手不发凭据；Android `LanPinningClient` 恒定时间比对 SPKI 摘要与 `urn:uuid:<device_id>` SAN |
| L04 | 配对过期、重放和并发兑换 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | 单事务原子消费 offer、12 线程并发仅 1 次成功、重放返回 403、过期返回 403、每 IP 5/min 与全局 30/min 限流均通过 |
| L05 | 解除配对 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与 `test_desktop_lan_security.py` 实测撤销后活动 WSS 立即以 `1008` 断开，后续 REST 返回 401，其他手机连接不受影响 |
| L06 | mDNS 不可用但单播可达 | `PASS`（限 API 33–36；API 37 受系统策略约束） | `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | `LanServer` 在 mDNS 失败时保留 TLS 与配对链接生成；API 33–36 支持直接粘贴/打开 `agentmonitor://pair?v=2...`；API 37 受系统本地网络选择器约束，mDNS 不可发现时无法仅凭粘贴链接完成 LAN 配对 |
| L07 | 网络隔离、VPN、多网卡或端口冲突 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 默认过滤 VPN/Docker/Hyper-V/WireGuard/Tailscale 网卡，端口 8765 冲突回退动态端口 `0`，提供接口列表与防火墙指引（不建议全局关防火墙） |
| P01 | 局域网权限拒绝、永久拒绝、撤销 | `PASS`（系统撤权专项待发布签名包实机复核） | `UNIT_TESTED`, `EMULATOR_VERIFIED` | Android 17 模拟器实测未经系统选择器授权时禁用确认并提示「请先通过系统选择器授权这台电脑」与恢复入口；`LanDiscoveryPolicyTest` 覆盖 API 37 拒绝/选择器取消映射至 `LanAuthorizationRequired` |
| P02 | API 33–36 与 API 37 分支 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `EMULATOR_VERIFIED`, `CI_PASSED` | `aapt2` 验证 Debug/Release APK 精确 **10** 项合并权限（源码 `AndroidManifest.xml` 精确 **7** 项，含按需 `CAMERA` + `<uses-feature android:name="android.hardware.camera" android:required="false" />`，严格**零 `ACCESS_LOCAL_NETWORK`**）；实体小米 17 Pro 实测 API 37 系统 `FLAG_SHOW_PICKER` + CameraX/ZXing 离线扫码两步配对；`LanDiscoveryPolicyTest` 与 `QrCodeDecoderTest` 覆盖双分支与解码路径 |
| P03 | Mac 应用包正常启动、LAN 授权变化与更新 | `PARTIAL`（ad-hoc 全新安装与覆盖保留密钥已实测；Developer ID 更新后权限保留见阻塞 #1） | `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE` | 已实测从干净卸载态经 `.dmg` 拖入 `/Applications/AgentMonitor.app` 首次启动与 ad-hoc 覆盖升级保留本地 `0600` 密钥与配对（无 Keychain 锁死）；`Info.plist` 含 `NSLocalNetworkUsageDescription` 与 `NSBonjourServices: ["_agentmonitor._tcp"]`；Developer ID 正式签名更新后的系统隐私授权保留待证书配置后复验 |
| S01 | 旧远程服务和旧配对格式 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `EMULATOR_VERIFIED`, `INTEGRATION_TESTED`, `CI_PASSED` | 实体小米 17 Pro 实测外出 5G 切换远程中继并扫码连入自建 HTTPS 远程中继；Android 17 模拟器与 Python 3.10/3.12 CI + Docker 实时 `/healthz` 全部通过 |
| S02 | 旧队列有积压时切换模式 | `PASS` | `INTEGRATION_TESTED`, `CI_PASSED` | `test_desktop_lan_security.py` 与 `test_desktop_core_ipc.py` 验证独立 `profiles/<id>/outbox.sqlite`，旧积压保留不改投且不阻塞新模式 |
| S03 | 快照、历史和实时流衔接 | `PASS` | `INTEGRATION_TESTED`, `UNIT_TESTED` | `android_test_harness.py --self-check` 通过 + Android 全量 JVM 单测（`374 passed`）验证游标衔接、静默回放与 `(authorityId, eventId)` 去重 |
| S04 | authority 变化或身份密钥丢失 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 服务端 `identity.py` 在配对存在且 `identity.json` 缺失时 fail-closed 拒绝静默重生；Android 端对不同 `authorityId` 重建基线与去重范围 |
| S05 | 切换期间持续入队 + 旧请求超时/迟到确认 | `PARTIAL`（防错投/防双发通过；排空瞬间采用保守丢弃） | `INTEGRATION_TESTED`, `CI_PASSED` | `profiles.py` 切换时先置 `collection_enabled=False` 给在途旧批次最多 2s 排空，超时 fail-closed 返回 `409 switch_fenced` 杜绝并发双发与错投（`test_stalled_remote_transport_cannot_overlap_lan_delivery`）；排空窗口内新到的 Hook 均返回 `{}` 暂不入队，不承诺该 ≤2s 窗口内持续入队 |
| M01 | 已有手工安装迁移 | `REMOVED / N/A`（Wave 2 已精简移除） | `SOURCE_REVIEWED`, `UNIT_TESTED` | 为避免对全新桌面用户造成界面干扰，`v0.11.0` UX 改造已彻底移除桌面内置 `AgentMonitor-P0` 旧版迁移 UI、IPC 端点与 `desktop_runtime/migration.py`；无 GUI 手工安装与回滚仅独立保留在 `docs/manual-setup-guide.md` 并在文档顶部醒目标注不可与 `AgentMonitor.app` 并行运行 |
| M02 | 正在运行且有积压时覆盖更新 | `PASS`（macOS ad-hoc 覆盖保留密钥与配对已实测；Windows 为 CI 积压冒烟） | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `PACKAGED_SMOKE` | macOS Apple Silicon 实测 ad-hoc 覆盖升级保留本地 `0600` 密钥与已配对设备（无 Keychain CDHash 锁死）；Windows Inno Setup 含预停核心与文件解锁校验，CI `smoke_package.py windows --installer` 实测运行中核心与真实 `outbox.sqlite` 待发积压在覆盖更新后均完整保留（物理 Windows 11 待补） |
| M03 | 撤销接入、清理后台配置再卸载 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与单测验证撤销 Hook 只移除自有条目并保留其他 Hook，提供 `/ipc/v1/uninstall-cleanup` 显式清理入口且默认保留历史数据 |
| B01 | 锁屏、网络切换、应用重建 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `EMULATOR_VERIFIED` | 已在实体小米 17 Pro（HyperOS 4 / API 37）实测锁屏观察与 Wi-Fi/5G 网络切换恢复；Android 单元测试与模拟器覆盖进程重建与 honest stale 提示 |
| B02 | FGS 超时／系统停止 | `PASS` | `UNIT_TESTED` | `MonitorForegroundService` 保持 `START_NOT_STICKY`、`onTimeout` 快速停服与 `ResumeMonitoringActivity` 恢复入口，Android 全量 JVM 单测（`374 passed`）通过 |
| B03 | 长时间锁屏观察 | `PASS`（锁屏观察与主动停止已实机通过；跨小时超长息屏可持续回归） | `HYPEROS_DEVICE_VERIFIED`, `SOURCE_REVIEWED` | 已在实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）实测锁屏下的 `PROMOTED_ONGOING` 实况通知 / 超级岛展示与主动停止行为 |
| U01 | 无配置首次启动 | `PASS` | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `EMULATOR_VERIFIED`, `UNIT_TESTED` | macOS 实测从干净卸载态全新安装后的冷启动与「三步快速上手」清单；Android 17 模拟器与实体小米 17 Pro 实测两步配对引导与离线体验演示入口 |
| U02 | 离开局域网且无远程 / 切 5G 远程 | `PASS` | `HYPEROS_DEVICE_VERIFIED`, `UNIT_TESTED`, `EMULATOR_VERIFIED` | 实体小米 17 Pro 实测关闭 Wi-Fi 切 5G 诚实离线/过期提示、恢复 Wi-Fi 免重配自动重连，以及外出 5G 切换远程中继并扫码连入自建中继；相关配置切换与清理均覆盖单测 |
| U03 | 明暗主题、高 DPI、文字放大与视觉图标 | `PASS`（macOS + 小米 17 Pro 已实机通过；物理 Windows 11 界面待补） | `MAC_INSTALL_VERIFIED`, `HYPEROS_DEVICE_VERIFIED`, `EMULATOR_VERIFIED`, `UNIT_TESTED` | macOS 实测 Soft Glass 桌面界面与新版 84% 纯平哑光 Dock / 菜单栏图标；实体小米 17 Pro 实测新版 84% 哑光桌面图标与超级岛单色图标；Android 17 模拟器验证浅色/深色 + `font_scale=1.30` 零截断；物理 Windows 11 界面复核待补 |
| R01 | 日志、截图、诊断包脱敏 | `PASS` | `MAC_INSTALL_VERIFIED`, `UNIT_TESTED`, `CI_PASSED` | Mac 打包导出 `diagnostics.json` ZIP 与 `test_desktop_core_ipc.py` 实测无凭据、无私钥、无本机用户名路径、无项目正文；`check_public_export.py` 全仓扫描通过 |
| R02 | 发布材料一致性 | `PASS`（桌面正式签名见阻塞 #1/#2） | `CI_PASSED`, `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE` | 版本号统一 `0.11.0`（Android `versionCode = 20`）、已配置维护者 Android Release 签名密钥用于随 `v0.11.0` tag 签发 `AgentMonitor-v0.11.0-release.apk`、Python `631 passed`、Android `374 passed`、Debug & Release APK 精确 10 合并权限（源码 7 项，严格零 `ACCESS_LOCAL_NETWORK`）、`android_test_harness.py --self-check` 与 `check_public_export.py` 全绿；跨平台 84% 纯平哑光图标套件、双语 README 与 `release.yml` 9+1 产物清单、许可与 `THIRD_PARTY_NOTICES.md` 对齐，诚实保留桌面未签名与未验证平台边界 |

## 4. 外部阻塞集中清单

1. **缺少 Apple Developer ID 证书与 notarization 凭据** → 影响验收 ID：`A01`（正式公证分发）、`P03`（Developer ID 覆盖更新后隐私授权保留）、`R02`（桌面正式签名） → 已完成及证据：本地 Apple Silicon 已实测干净卸载态 `.dmg` 拖入 `/Applications/AgentMonitor.app` 全新安装、84% 纯平哑光图标与 ad-hoc 覆盖升级保留本地 `0600` 密钥与配对（无 Keychain 锁死），CI `macos-15` 通过 → 最少外部动作：在 macOS 钥匙串导入 Developer ID Application 证书并配置 `AGENT_MONITOR_CODESIGN_IDENTITY` 及 `xcrun notarytool` 凭据后重跑 `packaging/macos/build_dmg.py` 并提交公证 → 恢复任务 ID：`T12`、`T08`（P03 正式签名更新项）。
2. **缺少 Windows Authenticode 代码签名证书** → 影响验收 ID：`A02`（SmartScreen 信任）、`R02`（桌面正式签名） → 已完成及证据：GitHub Actions `windows-latest` 已构建未签名 `AgentMonitor-0.11.0-windows-x64-setup.exe` 与 `AgentMonitor-0.11.0-windows-x64-portable.zip` 并通过无 Python `PATH` 启动与覆盖升级冒烟（已合入默认启动、可选桌面图标与 84% `.ico` 图标） → 最少外部动作：配置代码签名证书并在签发流水线对 `.exe` 与内部二进制执行 `signtool` 签名 → 恢复任务 ID：`T12`。
3. **本机无物理 Windows 11 `x64` 桌面与真机 Agent 运行环境** → 影响验收 ID：`A02`（人工交互体验）、`A03`（Windows 真实 Agent → 手机）、`U03`（Windows 桌面界面复核）、`T09` 交互项 → 已完成及证据：GitHub Actions `windows-latest` 已通过跨平台测试（含 Win32 锁、DPAPI、PowerShell Hook 包装、Qt 离屏 UI、Inno Setup 安装与无 Python `PATH` 覆盖升级冒烟） → 最少外部动作：在实体 Windows 11 `x64` 机器运行 `AgentMonitor-0.11.0-windows-x64-setup.exe`，复核安装向导、单击托盘唤醒、桌面界面、启用 Codex/Claude Code/Antigravity 并与手机完成局域网实测 → 恢复任务 ID：`T09`。
4. **正式签名 Release APK 实体机侧载与系统撤权边缘项复核** → 影响验收 ID：`P01`（系统撤权恢复实机专项） → 已完成及证据：维护者 Android Release 签名密钥已配置并随 `v0.11.0` tag 由 `release.yml` 签发 `AgentMonitor-v0.11.0-release.apk`（`apksigner` 校验与 10 项合并权限门禁均纳入流水线）；实体小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）已实机通过应用内 CameraX + ZXing 离线扫码两步配对、局域网实时流与 HyperOS 4 超级岛/小组件、Wi-Fi↔5G 离线/过期与免重配自动重连、外出 5G 切换远程中继并扫码连入自建中继，以及新版 84% 哑光桌面图标与超级岛单色图标 → 最少外部动作：从 `v0.11.0` Release 下载 `AgentMonitor-v0.11.0-release.apk`（先卸载旧 debug 预览包）安装至实体机，补做系统撤权恢复边缘项复核 → 恢复任务 ID：`T11`。
