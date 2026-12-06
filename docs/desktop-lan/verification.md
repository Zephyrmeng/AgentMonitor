# AgentMonitor v0.11.0 验收记录与证据清单

本文件严格区分证据级别：`SOURCE_REVIEWED` / `UNIT_TESTED` / `INTEGRATION_TESTED` / `CI_PASSED` / `PACKAGED_SMOKE` / `MAC_INSTALL_VERIFIED` / `WINDOWS_INSTALL_VERIFIED` / `EMULATOR_VERIFIED` / `HYPEROS_DEVICE_VERIFIED`，绝不混用或将单测、CI、回环、模拟器结论外推至实体真机或正式签名环境。

## 1. 环境与基线核对（2026-12-06）

- **本地开发机**：macOS 27.2.1（Darwin 27.2.0 ARM64 Apple Silicon），Python 3.12.14，Temurin JDK 21.0.13.1，Android SDK `android-37.2` + `build-tools 36.0.0`，Android 17 ARM64 模拟器 `agent_monitor_api37`，Codex CLI `codex-cli 0.170.0`。
- **独立桌面构建环境（位于源码目录外）**：Python 3.12 + `PySide6-Essentials 6.12.1`、`PyInstaller 6.22.3`、`zeroconf 0.154.0`、`cryptography 51.0.1`、`keyring 25.7.0`、`fastapi 0.165.2`、`uvicorn 0.55.0`、`websockets 16.1.1`、`httpx 0.29.0`、`pytest 9.2.0`、`jsonschema 4.26.0`。
- **云端原生 CI 环境（GitHub Actions）**：
  - `ubuntu-24.04`（Python 3.10 & 3.12、Docker relay 镜像构建 + 实时 `/healthz` 检查、Android JDK 21 / API 37.2 + `aapt2` 权限门禁）
  - `macos-15` Apple Silicon（`Python Full Suite & Packaging` 与 `macOS Apple Silicon Desktop Package`）
  - `windows-latest` x64（`Windows x64 Desktop & Installer`：跨平台 pytest、PyInstaller onedir、Inno Setup `.exe` + 便携 `.zip`、无 Python `PATH` 隔离启动与覆盖升级冒烟）
- **CI 实跑记录（分支 `feat/desktop-lan-v0.11`，提交 `4246c0c`）**：
  - Run URL：`https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47612988494`（整体 `success`，7/7 作业全绿）
  - `Windows x64 Desktop & Installer`：`success` — 产出 `agentmonitor-windows-x64`（`119,089,795 bytes`，`sha256:3bdeb58d44b131780386987358521ce58da46032458477bc844587aa57b8e063`）
  - `macOS Apple Silicon Desktop Package`：`success` — 产出 `agentmonitor-macos-arm64`（`57,775,179 bytes`，`sha256:0705ce30ce2eff5ae7039d863b7d7eb3c30e76b75bbc9b87e0d7ee691bf14187`）
  - `Android Official-Source Build & Unit Tests (JDK 21 / API 37.2)`、`Python Full Suite & Packaging (macOS 3.12)`、`Python Relay & Protocol (Linux 3.10)`、`Python Relay & Protocol (Linux 3.12)`、`Hygiene & Static Gates`：全部 `success`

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
| A03 | 真实 Agent → 手机 | `PARTIAL / BLOCKED`（Windows 真实 Agent 与真机待补） | `MAC_INSTALL_VERIFIED`, `EMULATOR_VERIFIED`, `INTEGRATION_TESTED` | Mac 端验证真实 `codex-cli 0.170.0` 配置兼容 + 隔离 `CODEX_HOME` 写入的打包 `agent-monitor-hook` 经 Core/LAN WSS 实时送达（12 样本 P95 `314.9 ms`）；Android 17 模拟器实测接收 Codex 审批卡片展示；物理 Windows 真实 Agent 联调与 HyperOS 真机端到端待补（见 B-WIN-PHYS、B-HYPEROS） |
| A04 | 未安装或未信任 Agent | `PASS` | `UNIT_TESTED`, `MAC_INSTALL_VERIFIED` | `test_agent_manager_and_migration.py` 与 Mac 打包实测确认：未安装报 `not_installed`，Codex 启用后未写入 `config.toml` 时如实报 `awaiting_trust`，不伪造已信任 |
| A05 | 中文用户名、空格及特殊路径 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包应用在 `Agent Monitor 测试/我的 应用/AgentMonitor.app` 与中文数据/配置路径实跑通过；`test_platform_adapters.py` / `test_agent_manager_and_migration.py` 在 macOS 与 Windows CI 均使用中文空格路径通过 |
| A06 | 关闭窗口／停止／退出 | `PASS` | `UNIT_TESTED`, `MAC_INSTALL_VERIFIED`, `CI_PASSED` | `test_desktop_ui.py` 验证关闭主窗口退至托盘/菜单栏而不停核心，退出等待子进程并清理 `ipc-runtime.json`；Mac 打包实测 `POST /ipc/v1/shutdown` 退出码 0 且无孤儿进程 |
| A07 | 两实例竞争同一数据目录 | `PASS` | `MAC_INSTALL_VERIFIED`, `CI_PASSED`, `UNIT_TESTED` | Mac 打包双进程启动第二实例返回 `rc=1` 被拒；`test_platform_adapters.py` 与 `smoke_package.py` 在 macOS/Windows CI 验证 `fcntl.flock` 与 Win32 `CreateFileW(dwShareMode=0)+msvcrt.locking` 跨进程互斥 |
| A08 | 主动停止／退出后继续触发真实 Hook | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包停止监控后触发已安装打包 Hook 命令返回 `{}` 且 `outbox.sqlite` 新增 0 行；`test_desktop_core_ipc.py` 在 macOS 与 Windows CI 同项通过 |
| L01 | 电脑有线、手机 Wi-Fi（LAN 发现与可信连接） | `PASS`（跨网实体机见 B-HYPEROS） | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | Mac 打包在物理局域网地址 `192.168.31.70:8765` 启动 TLS 与 mDNS (`mdns_active=true`)，SPKI 固定握手成功；Android 17 模拟器 `FLAG_SHOW_PICKER` 系统选择器与 Pairing v2 解析实测通过；实体手机跨有线/Wi-Fi 实测待真机 |
| L02 | IP 变化、睡眠唤醒、Wi-Fi 重连 | `PASS`（协议/重绑；真机睡眠待补） | `UNIT_TESTED`, `INTEGRATION_TESTED` | `test_desktop_lan_security.py` 验证 `LanServer.rebind` 保留身份与配对；Android `LanPinningAndPairingV2Test` 与 `SyncCoordinator` 单测覆盖断线失联与重连不重配 |
| L03 | 同名设备、伪造发现结果、错误公钥 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED`, `UNIT_TESTED` | Mac 打包与单测验证错误 `device_id` 403、错误 SPKI 指纹拒绝握手不发凭据；Android `LanPinningClient` 恒定时间比对 SPKI 摘要与 `urn:uuid:<device_id>` SAN |
| L04 | 配对过期、重放和并发兑换 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | 单事务原子消费 offer、12 线程并发仅 1 次成功、重放返回 403、过期返回 403、每 IP 5/min 与全局 30/min 限流均通过 |
| L05 | 解除配对 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与 `test_desktop_lan_security.py` 实测撤销后活动 WSS 立即以 `1008` 断开，后续 REST 返回 401，其他手机连接不受影响 |
| L06 | mDNS 不可用但单播可达 | `PASS`（限 API 33–36；API 37 受系统策略约束） | `INTEGRATION_TESTED`, `EMULATOR_VERIFIED` | `LanServer` 在 mDNS 失败时保留 TLS 与配对链接生成；API 33–36 支持直接粘贴/打开 `agentmonitor://pair?v=2...`；API 37 受系统本地网络选择器约束，mDNS 不可发现时无法仅凭粘贴链接完成 LAN 配对 |
| L07 | 网络隔离、VPN、多网卡或端口冲突 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 默认过滤 VPN/Docker/Hyper-V/WireGuard/Tailscale 网卡，端口 8765 冲突回退动态端口 `0`，提供接口列表与防火墙指引（不建议全局关防火墙） |
| P01 | 局域网权限拒绝、永久拒绝、撤销 | `PASS`（系统撤权实体机待补） | `UNIT_TESTED`, `EMULATOR_VERIFIED` | Android 17 模拟器实测未经系统选择器授权时禁用确认并提示「请先通过系统选择器授权这台电脑」与恢复入口；`LanDiscoveryPolicyTest` 覆盖 API 37 拒绝/选择器取消映射至 `LanAuthorizationRequired` |
| P02 | API 33–36 与 API 37 分支 | `PASS` | `UNIT_TESTED`, `EMULATOR_VERIFIED`, `CI_PASSED` | `aapt2` 验证 Debug/Release APK 精确 9 项合并权限（源码 6 项，零 `CAMERA`，零 `ACCESS_LOCAL_NETWORK`）；API 37 模拟器实测拉起系统 `FLAG_SHOW_PICKER`；`LanDiscoveryPolicyTest` 覆盖 API 33–36 (`LEGACY_NSD`) 与 API 37 (`API37_PICKER` / `API37_APPROVED_ONLY`) 分支 |
| P03 | Mac 应用包正常启动、LAN 授权变化与更新 | `BLOCKED`（Finder 交互与官方签名） | `MAC_INSTALL_VERIFIED`, `PACKAGED_SMOKE` | 已验证打包 `Info.plist` 含 `NSLocalNetworkUsageDescription` 与 `NSBonjourServices: ["_agentmonitor._tcp"]` 及主应用/helper 同包归属；Finder 交互弹窗及 Developer ID 更新后权限保留受外部环境限制（见 B-SIGN-MAC、B-FINDER-TN3179） |
| S01 | 旧远程服务和旧配对格式 | `PASS` | `EMULATOR_VERIFIED`, `INTEGRATION_TESTED`, `CI_PASSED` | Android 17 模拟器实测 `agentmonitor://pair?v=1&...` 成功连接本地 V1 中继并展示 Codex 会话；Python 3.10/3.12 CI + Docker 实时 `/healthz` 全部通过 |
| S02 | 旧队列有积压时切换模式 | `PASS` | `INTEGRATION_TESTED`, `CI_PASSED` | `test_desktop_lan_security.py` 与 `test_desktop_core_ipc.py` 验证独立 `profiles/<id>/outbox.sqlite`，旧积压保留不改投且不阻塞新模式 |
| S03 | 快照、历史和实时流衔接 | `PASS` | `INTEGRATION_TESTED`, `UNIT_TESTED` | `android_test_harness.py --self-check`（8 夹具全过）+ Android 365 项 JVM 单测验证游标衔接、静默回放与 `(authorityId, eventId)` 去重 |
| S04 | authority 变化或身份密钥丢失 | `PASS` | `UNIT_TESTED`, `INTEGRATION_TESTED` | 服务端 `identity.py` 在配对存在且 `identity.json` 缺失时 fail-closed 拒绝静默重生；Android 端对不同 `authorityId` 重建基线与去重范围 |
| S05 | 切换期间持续入队 + 旧请求超时/迟到确认 | `PARTIAL`（防错投/防双发通过；排空瞬间采用保守丢弃） | `INTEGRATION_TESTED`, `CI_PASSED` | `profiles.py` 切换时先置 `collection_enabled=False` 给在途旧批次最多 2s 排空，超时 fail-closed 返回 `409 switch_fenced` 杜绝并发双发与错投（`test_stalled_remote_transport_cannot_overlap_lan_delivery`）；排空窗口内新到的 Hook 均返回 `{}` 暂不入队，不承诺该 ≤2s 窗口内持续入队 |
| M01 | 已有手工安装迁移 | `PASS`（手工前台重启限制已写明） | `INTEGRATION_TESTED`, `CI_PASSED` | `test_agent_manager_and_migration.py` 与 `test_desktop_core_ipc.py` 验证 WAL 在线一致备份、校验归属并停用旧 LaunchAgent、退休并备份旧版 `collector.hook_cli` 条目、导入独立远程 profile、未排空队列阻塞回滚与清空后完整回滚；注：对非 launchd 托管的手工前台脚本，无法阻止迁移后人工重新启动 |
| M02 | 正在运行且有积压时覆盖更新 | `PASS`（Windows CI 真实积压保留冒烟；macOS 人工拖放覆盖待补） | `CI_PASSED`, `PACKAGED_SMOKE` | Windows Inno Setup 含预停核心与文件解锁校验，CI `smoke_package.py windows --installer` 实测运行中核心、真实 `outbox.sqlite` 待发积压与数据目录在覆盖更新后均完整保留（后续投递需在物理机端到端复验） |
| M03 | 撤销接入、清理后台配置再卸载 | `PASS` | `MAC_INSTALL_VERIFIED`, `INTEGRATION_TESTED` | Mac 打包与单测验证撤销 Hook 只移除自有条目并保留其他 Hook，提供 `/ipc/v1/uninstall-cleanup` 显式清理入口且默认保留历史数据 |
| B01 | 锁屏、网络切换、应用重建 | `PASS`（真机见 B-HYPEROS） | `UNIT_TESTED`, `EMULATOR_VERIFIED` | Android 单元测试覆盖重建与网络切换状态，模拟器实测中继断开后 honest stale 提示 |
| B02 | FGS 超时／系统停止 | `PASS` | `UNIT_TESTED` | `MonitorForegroundService` 保持 `START_NOT_STICKY`、`onTimeout` 快速停服与 `ResumeMonitoringActivity` 恢复入口，365 JVM 单测通过 |
| B03 | 长时间锁屏观察 | `BLOCKED` | `SOURCE_REVIEWED` | 需要实体小米 17 Pro / HyperOS 4 手机息屏实测，无法由模拟器替代（见 B-HYPEROS） |
| U01 | 无配置首次启动 | `PASS` | `EMULATOR_VERIFIED` | Android 17 模拟器实测截屏确认：仅展示「连接电脑」与「体验演示」两按钮，无一屏工程配置；演示模式顶部带「样张」隔离条 |
| U02 | 离开局域网且无远程 | `PASS` | `UNIT_TESTED`, `EMULATOR_VERIFIED` | Android 17 模拟器实测断连后显示「当前无法连接」「数据已过期 · 最后更新 HH:MM」「诊断 →」，原有待审批状态不被误判完成；单测覆盖 `LEFT_LAN_NO_REMOTE` |
| U03 | 明暗主题、高 DPI、文字放大 | `PASS` | `EMULATOR_VERIFIED`, `UNIT_TESTED` | Android 17 模拟器实测浅色与深色 + `font_scale=1.30` 截屏核验零截断、按钮可见、状态配合图标+文字；桌面 Qt 离屏测试覆盖明暗与高 DPI 矢量二维码 |
| R01 | 日志、截图、诊断包脱敏 | `PASS` | `MAC_INSTALL_VERIFIED`, `UNIT_TESTED`, `CI_PASSED` | Mac 打包导出 `diagnostics.json` ZIP 与 `test_desktop_core_ipc.py` 实测无凭据、无私钥、无本机用户名路径、无项目正文；`check_public_export.py` 全仓扫描通过 |
| R02 | 发布材料一致性 | `PASS`（正式发布与签名待维护者执行） | `CI_PASSED`, `MAC_INSTALL_VERIFIED` | 版本号统一 `0.11.0`（Android `versionCode = 20`）、`THIRD_PARTY_NOTICES.md`、`packaging/licenses/` 与随产物生成的 `LGPL_CORRESPONDING_SOURCES.txt` 记录精确版本号与对应源码归档 URL；双语 README 诚实标注 Releases 尚无附件并链接至 CI 预览产物 |

## 4. 外部阻塞集中清单（按第 14.2 节格式）

1. **缺少 Apple Developer ID 证书与 notarization 凭据** → 影响验收 ID：`A01`（正式分发）、`P03`（更新后权限保留）、`R02`（正式签名） → 已完成及证据：本地与 CI `macos-15` 已构建并验证 ad-hoc 签名 `AgentMonitor-0.11.0-macos-arm64.dmg`（`codesign --verify --deep --strict` 与 `hdiutil verify` 通过，`smoke_package.py macos` 通过） → 最少外部动作：在 macOS 钥匙串导入 Developer ID Application 证书并配置 `AGENT_MONITOR_CODESIGN_IDENTITY` 及 `xcrun notarytool` 凭据后重跑 `packaging/macos/build_dmg.py` 并提交公证 → 恢复任务 ID：`T12`、`T08`（P03 更新项）。
2. **缺少 Windows Authenticode 代码签名证书** → 影响验收 ID：`A02`（SmartScreen 信任）、`R02`（正式签名） → 已完成及证据：GitHub Actions `windows-latest` 已构建未签名 `AgentMonitor-0.11.0-windows-x64-setup.exe` 与便携 `.zip` 并通过无 Python `PATH` 冒烟 → 最少外部动作：配置代码签名证书并在签发流水线对 `.exe` 与内部二进制执行 `signtool` 签名 → 恢复任务 ID：`T12`。
3. **本机无物理 Windows 11 桌面与真机 Agent 运行环境** → 影响验收 ID：`A02`（交互体验）、`A03`（Windows 真实 Agent → 手机）、`T09` 交互项 → 已完成及证据：GitHub Actions `windows-latest` 已通过全量跨平台测试（含 Win32 锁、DPAPI、PowerShell Hook 包装、Qt 离屏 UI、Inno Setup 安装与覆盖升级冒烟） → 最少外部动作：在实体 Windows 11 x64 机器下载 CI 产物 `agentmonitor-windows-x64` 运行 `AgentMonitor-0.11.0-windows-x64-setup.exe`，启用 Codex/Claude Code 并与手机完成一次局域网实测 → 恢复任务 ID：`T09`。
4. **未执行实体小米 17 Pro / HyperOS 4 手机联调与长时锁屏实测（保护用户日常主机与真机）** → 影响验收 ID：`L01`（跨网实体机）、`L02`（睡眠唤醒）、`P01`（系统撤权）、`B01`、`B03` → 已完成及证据：Android 17 ARM64 模拟器已实测首启、演示、`FLAG_SHOW_PICKER`、`v=1` 实时流、断连失联、深色 1.3× 大字号，365 项 JVM 单测通过 → 最少外部动作：使用维护者 Release Keystore 签名 `v0.11.0` Release APK 并安装到小米 17 Pro，在同局域网配对测试电脑后执行一次息屏长时观察与切出 Wi-Fi 恢复验证 → 恢复任务 ID：`T08`、`T11`。
5. **macOS Finder 图形会话首次本地网络隐私弹窗需人工点击授权** → 影响验收 ID：`P03`（Finder 交互授权/拒绝/恢复） → 已完成及证据：已核验打包产物 `Info.plist` 元数据及无终端隔离启动 → 最少外部动作：从 Finder 双击已安装的 `AgentMonitor.app`，测试系统「本地网络」弹窗的允许、拒绝与系统设置恢复流程 → 恢复任务 ID：`T08`。
6. **未授权合入 `main` 与创建公开 GitHub Release / Tag** → 影响验收 ID：公开发布交付 → 已完成及证据：全部源码、CI 流水线、文档与本地/CI 预览包均已准备在 `feat/desktop-lan-v0.11`（注意 `.github/workflows/release.yml` 当前仅发布 Android APK、notices 与 checksums，需扩展桌面 DMG/EXE/ZIP 与 `LGPL_CORRESPONDING_SOURCES.txt` 上传或手工附带） → 最少外部动作：维护者评审 PR 后合入 `main`，扩展或补充桌面附件上传并附正式签名证书打 `v0.11.0` tag 发布 Release → 恢复任务 ID：`T12`（正式发布）。
