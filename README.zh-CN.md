<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#下载安装">下载安装</a> · <a href="#三步快速上手局域网优先">三步上手</a> · <a href="#支持系统与-agent-矩阵">支持矩阵</a> · <a href="#局域网常见问题">常见问题</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-zh.svg" width="100%" alt="Agent Monitor：支持 macOS 与 Windows 桌面客户端、局域网优先且严格只读的本地 AI 编程助手 Android 监控工具">
</p>

# Agent Monitor

在同一 Wi-Fi / 局域网下，用 Android 手机实时查看电脑本地 AI 编程助手（**Codex CLI / Desktop**、**Claude Code**、**Antigravity**）的运行进展——**全程严格只读，不开放任何远程控制通路**。日常局域网使用无需安装 Python、Git、Docker 或打开终端；当 Agent 等待审批、发生失败或完成回合时，手机端及时呈现脱敏状态、通知与桌面小组件。

---

## 界面预览

以下截图均来自 Android 17 ARM64 模拟器上的**纯合成演示数据**，不包含任何真实项目名称、代码内容或凭据。

<table>
  <tr>
    <td align="center" width="25%"><img src="docs/assets/overview-light.png" width="210" alt="Agent Monitor Android 浅色总览看板与配额窗口"/><br/><sub>浅色总览与配额（演示数据）</sub></td>
    <td align="center" width="25%"><img src="docs/assets/overview-dark.png" width="210" alt="Agent Monitor Android 深色柔光玻璃总览看板"/><br/><sub>深色柔光玻璃总览（演示数据）</sub></td>
    <td align="center" width="25%"><img src="docs/assets/attention-light.png" width="210" alt="Agent Monitor 关注收件箱，展示待审批、等待答复与失败实例"/><br/><sub>关注收件箱（演示数据）</sub></td>
    <td align="center" width="25%"><img src="docs/assets/detail-light.png" width="210" alt="Agent Monitor 实例详情页，展示 Git worktree 归属与父子协作血缘"/><br/><sub>实例详情与血缘（演示数据）</sub></td>
  </tr>
</table>

---

## 下载安装

> **发布状态说明（`v0.11.0` 桌面端 + 局域网预览）**：公开 [GitHub Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) 页面当前**尚未上传任何正式二进制附件**（`v0.10.2` 为 `main` 分支源码基线）。`v0.11.0` macOS、Windows 桌面预览包与 Android 预览包（`agentmonitor-android-debug`）由 `feat/desktop-lan-v0.11` 分支的 CI 流水线自动产出（最近通过记录：[Actions Run #47613802891](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891)；**下载 GitHub Actions Artifacts 需先登录 GitHub 账号**）。多平台正式发布流水线（`.github/workflows/release.yml`）已齐备，待维护者配置正式签名凭据与真机复验后统一打 tag 发布至 Releases。

| 平台 | 支持架构 | 产物形式 | 当前状态与签名 |
| --- | --- | --- | --- |
| **Android** | Android 13+（API 33–37） | `app-debug.apk`（CI 预览）/ `app-release.apk` | CI 现已同步上传预览产物 `agentmonitor-android-debug`（`app-debug.apk`，`v0.11.0`，`versionCode = 20`，**仅供预览测试**；日后切换正式签名 Release APK 时因签名不同需先卸载旧预览版再安装）。正式签名 Release APK 待维护者签名后上传至 [Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) |
| **macOS** | Apple Silicon（`arm64`） | `AgentMonitor-0.11.0-macos-arm64.dmg` | 预览包已在本机 Apple Silicon 与 [CI `macos-15`](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891) 构建并冒烟通过（当前为 ad-hoc 签名；正式 Developer ID 签名与 Apple 公证待凭据） |
| **Windows** | Windows 11 `x64` | `AgentMonitor-0.11.0-windows-x64-setup.exe` 与便携 `.zip` | 预览包已在 [CI `windows-latest`](https://github.com/Zephyrmeng/AgentMonitor/actions/runs/47613802891) 通过 Inno Setup 构建与无 Python PATH 冒烟验证（当前未签名；Authenticode 证书待凭据） |

正式版发布后请对照随附的 `SHA256SUMS.txt` 校验文件完整性。切勿为安装预览包而全局关闭 Gatekeeper、SmartScreen、系统安全扫描或防火墙。

<details>
<summary><strong>未签名 / ad-hoc 预览包首次启动放行指南（macOS 15+ / Windows 11 / Android）</strong></summary>

当前预览构建尚未附带付费 Developer ID / Authenticode 代码签名或正式 Android 发布密钥签名。请仅通过系统自带的单应用放行流程启动，**不要关闭全局安全防护**：

- **macOS 15+**：打开 `.dmg` 并将 `AgentMonitor.app` 拖入 `/Applications`（应用程序）后首次启动；若弹出 Gatekeeper 提示，先点击 **完成（Done）**，然后打开 **系统设置 → 隐私与安全性 → 安全性**，在 `AgentMonitor` 条目旁点击 **仍要打开（Open Anyway）**。
- **Windows 11**：运行预览安装程序若弹出 Microsoft Defender SmartScreen 提示，点击 **更多信息（More info）→ 仍要运行（Run anyway）**。
- **Android / HyperOS**：安装 CI 预览产物 `app-debug.apk` 时，仅允许当前浏览器或文件管理器安装未知来源应用，并保持系统安全扫描开启。日后升级正式签名 Release APK 时需先卸载预览版再重装。

</details>

---

## 三步快速上手（局域网优先）

局域网模式不需要云服务器、Python、Git 或终端命令。桌面端首次启动后，**「状态」** 页顶部还会展示 **「三步快速上手」** 引导清单，按步完成后会自动收起：

1. **安装并启动电脑端**
   - **macOS（Apple Silicon）**：打开 `.dmg`，将 **Agent Monitor** 拖入 `/Applications`（应用程序），启动并在系统弹窗中允许本地网络访问。
   - **Windows 11（`x64`）**：运行用户级安装程序 `.exe`（无需管理员权限，安装完成默认自动启动，并支持按需勾选桌面快捷方式）；若 Windows Defender 防火墙提示，仅勾选允许「专用网络」。
   - 点击 **开启监控**（关闭主窗口默认退回菜单栏/系统托盘继续运行，macOS 点击 Dock 图标、Windows 单击托盘图标即可重新打开窗口；点击 **停止监控** 或 **退出** 才会彻底停止采集）。
2. **在桌面端启用要监控的 Agent**
   - 切到 **「Agent」** 页面，点击 **Claude Code**、**Codex CLI / Desktop** 或 **Antigravity** 旁的 **启用**。
   - 写入配置前会自动创建私密备份，且仅维护 Agent Monitor 自己注册的 Hook 条目，不影响已有其他 Hook。
   - **Codex 说明**：启用后需在 Codex CLI 打开 `/hooks` 或在 Codex Desktop 打开 **Settings → Hooks** 确认信任 Agent Monitor 条目，之后才会推送实时状态（确认前桌面端会如实显示「待信任」）。
3. **手机连接电脑**
   - 在 Android 手机打开 **Agent Monitor**（也可以先点 **体验演示** 离线查看界面）。
   - 手机点 **连接电脑**，在桌面端 **手机与连接** 页面点击 **连接手机（添加设备）**（若尚未开启监控，按钮会显示 **开启监控并连接手机** 并自动启动服务）生成一次性配对二维码：
     - **Android 17（API 37）**：按两步引导完成——第 1 步点 **从局域网选择电脑**，在系统原生设备选择器中确认目标电脑（严格不申请 `ACCESS_LOCAL_NETWORK` 全网扫描权限）；第 2 步点 **打开相机扫码** 完成扫描（`CAMERA` 仅在点击扫码时按需申请，基于 CameraX + ZXing 本地离线解码，零 GMS）。
     - **Android 13–16（API 33–36）**：直接点 **打开相机扫码** 扫描电脑二维码（同时提供可选的局域网电脑列表）。
     - 扫码后在手机确认卡片上点击 **确认连接**；**请勿提前关闭电脑端配对弹窗**（配对完成后弹窗会自动关闭）。
     - 若不愿授予相机权限，可展开扫码页底部的手动输入兜底入口粘贴 `agentmonitor://pair?...` 链接，或继续用手机系统「扫一扫」打开。

---

## 支持系统与 Agent 矩阵

详细平台边界、打包布局与卸载保障见 [docs/desktop-lan/support-matrix.md](docs/desktop-lan/support-matrix.md)。

### 操作系统支持状态

| 平台 | 定位 | 当前验证范围 |
| --- | --- | --- |
| **macOS Apple Silicon（`arm64`）** | 首选桌面端 | 已在本机与 CI `macos-15` 完成源码外无 Python `PATH` 打包启动、TLS/WSS 推送、单实例锁与优雅退出验证，并通过 `/Applications/AgentMonitor.app` 与实体小米 17 Pro 完成局域网实时流联调；柔光玻璃桌面界面与 Wave 1–3 体验改造（三步上手清单、桌面原生远程二维码、Dock 重新唤醒、应用图标与精简 DMG）已通过单测与打包冒烟（人工交互与 Finder 本地网络弹窗待复验，当前为 ad-hoc 签名） |
| **Windows 11（`x64`）** | 首选桌面端 | 已在 GitHub Actions `windows-latest` 完成跨平台单测、PyInstaller 目录打包、Inno Setup 用户级安装与无 Python `PATH` 覆盖更新冒烟；柔光玻璃桌面界面与 Wave 1–3 体验改造（单击托盘唤醒、安装完成默认启动、`.ico` 图标）已通过单测与构建校验（物理 Windows 11 实机交互待补） |
| **Android 13–17（API 33–37）** | 只读手机端 | 已通过 JVM 单测、APK 构建与 Android 17 ARM64 模拟器验证；已在实体**小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）**对接 macOS `/Applications/AgentMonitor.app` 完成端到端实测（真实 Antigravity 事件经固定 TLS/WSS 送达 HyperOS 4 `PROMOTED_ONGOING` 实况通知/超级岛、总览与桌面小组件，Wi-Fi 切 5G 诚实离线/过期与免重配自动重连，锁屏与主动停止）；应用内 CameraX 离线扫码、两步连接引导、5G 一键切远程、顶栏当前电脑指示与旧配置删除已通过单测与构建，待小米 17 Pro 新一轮真机复测 |
| **Intel Mac（`x86_64`）、Windows ARM64、Windows 10、WSL2** | 暂未验证 | 未在目标环境验证，`v0.11.0` 不承诺支持 |

### 本地编程 Agent 支持状态

| Agent | macOS | Windows | 说明 |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | Hook 自动接入、修复与撤销已验证 | PowerShell UTF-8 Hook 封装与 CI 测试已验证 | 需用户在 Codex 中通过 `/hooks` 或设置页信任 Hook；Windows 真机 Codex 联调待实体机验证 |
| **Claude Code** | Hook 自动接入、修复与撤销已验证 | Hook 接入、修复与 CI 全链路 IPC 测试已验证 | 保留无关用户 Hook；遵守 `disableAllHooks` / `allowManagedHooksOnly` 禁用策略 |
| **Antigravity** | Hook 自动接入、修复与撤销已验证 | 配置探测与 Hook 托管单测通过 | Windows 实体桌面联调待补 |

---

## 局域网常见问题

- **访客 Wi-Fi / AP 隔离**：公司、酒店或路由器的「访客网络」通常开启了客户端隔离（AP Isolation），会阻止电脑与手机互访。请切回普通私有局域网，或改用远程自托管模式。
- **VPN 与多网卡（有线 + Wi-Fi）**：默认自动过滤 VPN 与常见虚拟网卡（Docker、Hyper-V、WireGuard、Tailscale），但部分分流规则仍会影响局域网路由。可在桌面端 **手机与连接 → 连接方式 → 局域网网卡** 手动指定要监听的局域网 IPv4 地址。
- **电脑睡眠唤醒 / IP 变化**：电脑休眠或切网期间，手机端会诚实显示 **失联 / 数据已过期** 与最后更新时间，不会误判任务已完成；唤醒恢复后依托已保存的设备身份与证书指纹自动重连，无需重新配对。
- **mDNS 发现受限但 IP 可直达**：在 **Android 13–16（API 33–36）** 上，若路由器拦截组播发现，可在应用内扫码页底部展开手动输入入口直接粘贴一次性配对链接完成连接。在 **Android 17（API 37）** 上，系统要求通过原生局域网设备选择器选中电脑，若 mDNS 被拦截导致系统选择器发现不到服务，单靠粘贴配对链接无法完成 LAN 配对（需放通私有局域网 mDNS 或切换远程中继模式）。
- **系统权限与防火墙**：
  - **macOS**：若误点了拒绝，请在「系统设置 → 隐私与安全性 → 本地网络」重新开启 **Agent Monitor**。
  - **Windows**：仅需在 Windows Defender 防火墙放行「专用网络」，不要关闭全局防火墙。
  - **Android**：建议允许通知权限以接收审批/失败提醒；`CAMERA` 权限仅在点击应用内扫码时按需申请（CameraX + ZXing 本地离线解码，零 GMS），拒绝后仍可在扫码页底部手动粘贴配对链接或使用系统「扫一扫」；应用严格不申请 `ACCESS_LOCAL_NETWORK` 全网扫描权限。若 Android 17 上曾拒绝设备授权，在「连接电脑」面板重新点击 **从局域网选择电脑** 即可恢复。
- **离开家 / 切到移动网络（4G/5G）**：电脑端的 **局域网** 与 **远程中继** 是**二选一互斥投递目标**——外出使用 4G/5G 监控前，请先在电脑端 **「手机与连接 → 监控模式」** 切换为 **远程中继**。手机离开局域网且未配置远程中继时，会明确提示并给出 **配置远程中继** 快捷入口；若已保存远程配置，可直接在总览连接卡片一键点击 **切换到远程中继**。

---

## 移动网络与远程自托管（高级）

如果希望在 4G/5G 外出时也能只读查看状态，可以在自己的 Linux 服务器部署单权威 HTTPS 中继，在桌面端 **「设置 → 远程自托管」** 保存配置并切换监控模式为 **「远程中继」**（注意电脑端局域网与远程中继互斥，外出前需先在电脑端切换）。切换后可直接在桌面端 **「手机与连接」** 点击 **生成远程配对二维码**，用手机离线相机一扫直连 `v=1` 远程中继（无需运行 Python CLI）：

- **远程服务器完整操作手册（适合人 / AI Agent 逐步执行与验收）**：[docs/remote-relay-runbook.md](docs/remote-relay-runbook.md)
- **服务器中继部署速查（Docker Compose / Caddy / Nginx / systemd）**：[deploy/relay/README.md](deploy/relay/README.md)
- **无 GUI / 手工命令行接入与回滚指南（不适用于桌面客户端用户）**：[docs/manual-setup-guide.md](docs/manual-setup-guide.md)
- **干净卸载顺序**：在将 macOS 应用拖入废纸篓或运行 Windows 卸载程序前，请先在桌面端 **设置 → 维护与诊断** 中执行 **卸载前清理接入与后台配置**；卸载默认保留用户数据与备份，不静默删除历史。

---

## 架构、协议与开源声明

<p align="center">
  <img src="./assets/readme/architecture-zh.svg" width="100%" alt="Agent Monitor 单向只读遥测架构图：从本地编码 Agent 经桌面核心或自托管中继单向推送至 Android 13+ 客户端">
</p>

- **协议与安全设计**：所有本地观察 Hook 恒定中性返回 `{}`；局域网内嵌服务与远程中继均对控制入口返回 `403 READ_ONLY_V1`；局域网采用每台电脑独立的 ECDSA P-256 身份与 SPKI SHA-256 证书固定、5 分钟一次性配对码、按手机独立签发与即时撤销（WebSocket `1008`）以及 Android Keystore 加密存储。
- **开发与架构文档**：
  - [文档总索引](docs/README.md) · [V1 事件契约](docs/event-contract.md) · [Android 客户端架构](docs/android-prototype.md)
  - [桌面端与局域网架构契约](docs/desktop-lan/plan.md) · [支持矩阵](docs/desktop-lan/support-matrix.md) · [验收证据台账](docs/desktop-lan/verification.md)
- **社区与安全**：[安全政策](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [更新日志](CHANGELOG.md)
- **开源许可与第三方声明**：原创代码采用 [MIT License](LICENSE)。桌面发行包以 PyInstaller `onedir` 结构分发 LGPL-3.0（`PySide6-Essentials`）与 LGPL-2.1（`zeroconf`）组件及 OpenSSL 等依赖；Android 应用内离线扫码使用 Apache-2.0 的 CameraX 与 ZXing Core（零 GMS），柔光玻璃组件使用社区开源 [Miuix](https://github.com/compose-miuix-ui/miuix)（Apache-2.0，与小米无官方隶属或背书关系）。完整许可与第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `packaging/licenses/`。
