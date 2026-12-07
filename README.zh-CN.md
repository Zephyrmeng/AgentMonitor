<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#界面预览">界面预览</a> · <a href="#下载安装">下载安装</a> · <a href="#三步快速上手">快速上手</a> · <a href="#架构与只读安全边界">架构与安全</a> · <a href="#支持矩阵">支持矩阵</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-zh.svg" width="100%" alt="Agent Monitor — 局域网优先、严格只读的 macOS / Windows 柔光玻璃桌面端与 Android 13–17 手机监控端，支持 9 款本地 AI 编程助手">
</p>

# Agent Monitor

在同一 Wi-Fi / 局域网下，用 Android 手机实时查看 **9** 款本地 AI 编程助手（**Codex CLI / Desktop**、**Claude Code**、**Antigravity**、**WorkBuddy**、**Kimi Code**、**ZCode**、**Qwen Code**、**Qoder**、**DeepSeek Harness**）的运行进展——**全程严格只读，不开放任何远程控制通路**。日常局域网使用无需安装 Python、Git、Docker 或打开终端；当 Agent 等待审批、失败或完成回合时，手机端即时展示脱敏状态、多 Agent 用量/配额进度、通知、超级岛 / 实况通知与 2×1 / 4×1 / 4×2 / 4×3 桌面小组件，外出时也可切换至自托管 HTTPS 远程中继在 4G/5G 下只读监控。

---

## 界面预览

以下双端截图全部使用**纯合成演示数据**，不包含任何真实项目名称、本地路径、代码内容或凭据。

<table>
  <tr>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-status-light.png" width="100%" alt="Agent Monitor 桌面端浅色柔光玻璃状态页，展示监控状态、已接入 Agent、已配对手机与合成演示实时事件流"/><br/><sub>桌面端状态总览与实时事件流（浅色 · 柔光玻璃 · 演示数据）</sub></td>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-devices-dark.png" width="100%" alt="Agent Monitor 桌面端深色柔光玻璃手机与连接页，展示相机离线扫码配对、已配对设备与局域网或远程中继切换（合成演示数据）"/><br/><sub>桌面端手机配对与局域网 / 远程切换（深色 · 柔光玻璃 · 演示数据）</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-light.png" width="100%" alt="Agent Monitor Android 浅色总览看板与配额窗口（合成演示数据）"/><br/><sub>Android 浅色总览与配额（演示数据）</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-dark.png" width="100%" alt="Agent Monitor Android 深色柔光玻璃总览看板（合成演示数据）"/><br/><sub>Android 深色柔光玻璃总览（演示数据）</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/attention-light.png" width="100%" alt="Agent Monitor Android 关注收件箱，展示待审批、等待答复与失败实例（合成演示数据）"/><br/><sub>关注收件箱（演示数据）</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/detail-light.png" width="100%" alt="Agent Monitor Android 实例详情页，展示 Git worktree 归属与父子协作血缘（合成演示数据）"/><br/><sub>实例详情与血缘（演示数据）</sub></td>
  </tr>
</table>

---

## 下载安装

前往 [GitHub Releases（`v1.0.0`）](https://github.com/Zephyrmeng/AgentMonitor/releases/latest) 直接下载 macOS、Windows 与 Android 各端正式安装包，并对照随附的 `SHA256SUMS.txt` 校验完整性（同页附带 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`macos-signature.txt` 与双平台 `LGPL_CORRESPONDING_SOURCES-*.txt`）。

> **界面语言说明（`v1.0.0`）**：桌面端与 Android 客户端当前界面均为**简体中文（`zh-CN`）**，双语界面本地化计划于后续版本提供。

| 平台 | 支持架构 | 官方 Release 产物 | 当前状态与签名 |
| --- | --- | --- | --- |
| **macOS** | Apple Silicon（`arm64`） | `AgentMonitor-1.0.0-macos-arm64.dmg` | 已在本地 Apple Silicon 实机与 CI `macos-15` 通过；当前为 **ad-hoc 签名**（Apple Developer ID 签名与公证待凭据） |
| **Windows** | Windows 11（`x64`） | `AgentMonitor-1.0.0-windows-x64-setup.exe` 与 `AgentMonitor-1.0.0-windows-x64-portable.zip` | 已在 CI `windows-latest` 构建并冒烟通过；当前**未签名**（Authenticode 证书与物理 Windows 11 人工交互待补） |
| **Android** | Android 13–17（API 33–37） | `AgentMonitor-v1.0.0-release.apk`（`versionCode = 21`） | **正式签名 Release APK**（已发布至 [Releases](https://github.com/Zephyrmeng/AgentMonitor/releases/latest)，`apksigner` SHA-256 证书指纹 `bf734aa4cd17267c3772670e0b6a3ba3bbe3463bc254abfbe3b56720c417609a`）；若此前安装过旧 CI 预览 `app-debug.apk`，需先卸载后再安装 |

安装前请对照 `SHA256SUMS.txt` 校验文件完整性。切勿为运行未签名或 ad-hoc 构建而全局关闭 Gatekeeper、SmartScreen、系统安全扫描或防火墙。

<details>
<summary><strong>macOS 15+ ad-hoc / Windows 11 未签名 / Android 侧载单应用放行指南</strong></summary>

请仅通过系统自带的单应用放行流程完成首次启动或侧载安装，**保持全局安全防护开启**：

- **macOS 15+（ad-hoc）**：打开 `AgentMonitor-1.0.0-macos-arm64.dmg` 并将 `AgentMonitor.app` 拖入 `/Applications`（应用程序）后启动一次；若弹出 Gatekeeper 提示，先点 **完成（Done）**，再打开 **系统设置 → 隐私与安全性 → 安全性**，在 `AgentMonitor` 条目旁点击 **仍要打开（Open Anyway）**。
- **Windows 11（未签名）**：若运行 `AgentMonitor-1.0.0-windows-x64-setup.exe` 或便携包时弹出 Microsoft Defender SmartScreen 提示，点击 **更多信息（More info）→ 仍要运行（Run anyway）**。
- **Android / HyperOS（侧载）**：安装 `AgentMonitor-v1.0.0-release.apk` 时，仅允许当前浏览器或文件管理器安装未知来源应用，并保持系统安全扫描开启；若此前装过旧 CI 预览 `app-debug.apk`，需先卸载旧预览包再安装正式签名包。

</details>

---

## 三步快速上手

局域网模式不需要云服务器、Python、Git 或终端命令。首次启动后，桌面端 **「状态」** 页顶部还会展示 **「三步快速上手」** 清单，按步完成后自动收起：

1. **安装并启动电脑端**
   - **macOS（Apple Silicon）**：打开 `.dmg`，将 `AgentMonitor.app` 拖入 `/Applications`（应用程序），启动并在系统弹窗中允许本地网络访问。
   - **Windows 11（`x64`）**：运行用户级 `.exe` 安装程序（无需管理员权限，安装完成默认启动并支持可选桌面快捷方式）；若 Windows Defender 防火墙提示，仅允许「专用网络」。
   - 点击 **开启监控**。关闭窗口默认退回菜单栏 / 系统托盘继续运行（macOS 点击 Dock 图标、Windows 单击托盘图标可重新唤起窗口）；点击 **停止监控** 或 **退出** 才会彻底停止采集。
2. **在桌面端启用 Agent**
   - 切到 **「Agent」** 页，点击已安装的本地编程助手（**Codex CLI / Desktop**、**Claude Code**、**Antigravity**、**WorkBuddy**、**Kimi Code**、**ZCode**、**Qwen Code**、**Qoder** 或 **DeepSeek Harness**）旁的 **启用**。
   - 写入前自动生成 `0600` 时间戳备份，且仅维护 Agent Monitor 自己注册的 Hook 条目；如需低频同步在线配额（默认关闭），可在 **「设置 → 用量与配额同步」** 按源开启。
   - **Codex 信任步骤**：启用后需在 Codex CLI 运行 `/hooks` 或在 Codex Desktop 打开 **Settings → Hooks** 信任 Agent Monitor 条目后才会推送实时状态（信任前桌面端会如实显示「待信任」）。
3. **连接 Android 手机**
   - 在手机打开 **Agent Monitor**（也可先点 **体验演示** 离线浏览）。
   - 手机点 **连接电脑**，在桌面端 **「手机与连接」** 页点击 **连接手机（添加设备）**（停服态显示 **开启监控并连接手机** 并自动启服）生成一次性配对二维码：
     - **Android 17（API 37）**：按两步引导完成——第 1 步点 **从局域网选择电脑**，在系统原生设备选择器中批准目标电脑（严格不申请 `ACCESS_LOCAL_NETWORK`）；第 2 步点 **打开相机扫码** 完成扫描（`CAMERA` 仅按需申请，CameraX + ZXing 本地离线解码，零 GMS）。
     - **Android 13–16（API 33–36）**：直接点 **打开相机扫码**（同时提供可选局域网电脑列表）。
   - 在手机确认卡片点击 **确认连接**，完成前请勿关闭电脑端配对弹窗（配对成功后会自动关闭）。如不愿授权相机，可展开扫码页底部手动输入兜底入口粘贴 `agentmonitor://pair?...`，或使用手机系统「扫一扫」。

---

## 架构与只读安全边界

<p align="center">
  <img src="./assets/readme/architecture-zh.svg" width="100%" alt="Agent Monitor 单向严格只读遥测架构图：从本地编码 Agent 经桌面局域网 TLS 或可选自托管 HTTPS 中继单向推送至 Android 13–17 客户端">
</p>

- **严格单向只读**：本地观察 Hook 恒定中性返回 `{}`；内嵌局域网服务与可选远程中继均对控制端点返回 `403 READ_ONLY_V1`，手机配对层直接拒绝写入凭据 `amc_*`。
- **局域网证书固定与可撤销配对**：每台电脑持有独立 ECDSA P-256 身份与 SPKI SHA-256 证书固定，配对码 5 分钟有效且单次消费（`v=2`），按手机独立签发查看凭据并支持即时撤销（活动 WebSocket 立即以 `1008` 断开）。
- **最小权限与密钥隔离**：Android 源码精确 **7** 项权限（Debug 与 Release 合并 APK 均为精确 **10** 项），`CAMERA` 仅在离线扫码时按需申请，严格**零 `ACCESS_LOCAL_NETWORK`**、零 GMS；手机凭据存入 Android Keystore，macOS ad-hoc 签名构建采用经校验的 `0600` 本地密钥存储，覆盖升级不丢配对且无 Keychain 锁死。
- **独立队列与停服围栏**：局域网与远程中继各自维护独立 `profiles/<id>/outbox.sqlite` 队列并在切换时执行排空围栏；点击停止监控或退出时立即置 `collection_enabled = false`，后续 Hook 直接中性返回不入队。

---

## 支持矩阵

完整平台边界、打包结构与验收证据见 [docs/desktop-lan/support-matrix.md](docs/desktop-lan/support-matrix.md) 与 [docs/desktop-lan/verification.md](docs/desktop-lan/verification.md)。

### 操作系统支持状态

| 平台 | 定位 | 当前验证状态 |
| --- | --- | --- |
| **macOS Apple Silicon（`arm64`）** | 首选桌面端 | **已实机通过**：干净卸载态经 `.dmg` 拖入 `/Applications/AgentMonitor.app` 全新安装、首次启动、三步上手、9 款 Agent 彩晕卡片与可选配额设置页、ad-hoc 覆盖升级保留本地 `0600` 密钥与配对（无 Keychain 锁死），以及连接 Antigravity 与 Codex；CI `macos-15` 通过。Developer ID 签名与 Apple 公证待证书 |
| **Windows 11（`x64`）** | 首选桌面端 | **仅 CI 与打包冒烟通过**：GitHub Actions `windows-latest` 原生构建、跨平台单测、Inno Setup 用户安装与便携 `.zip`、无 Python `PATH` 启动与覆盖升级冒烟通过；未签名，物理 Windows 11 真机人工交互待补 |
| **Android 13–17（API 33–37）** | 只读手机端 | **已实机通过**：实体 **小米 17 Pro（`25098PN5AC`，HyperOS 4 / Android 17）** 实测应用内 CameraX + ZXing 离线扫码两步配对、SPKI 固定局域网实时流、总览一体化顶卡与多 Agent 配额栏、HyperOS 4 超级岛 / 实况通知、2×1 / 4×1 / 4×2 / 4×3 纯白小组件、Wi-Fi↔5G 自动重连，以及外出 5G 切远程中继扫码连入自建中继；Android 17 模拟器与 JVM 单测通过 |
| **Intel Mac（`x86_64`）、Windows ARM64、Windows 10、WSL2** | 未验证 | 未构建或未实测，`v1.0.0` 不承诺支持 |

### 本地编程 Agent 支持状态

| Agent | macOS | Windows | 说明 |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | Hook 接入、修复、撤销与实机联动已通过 | PowerShell UTF-8 Hook 封装与 CI 测试已通过 | 覆盖 10 项生命周期事件；需在 Codex 中通过 `/hooks` 或 **Settings → Hooks** 确认信任；支持可选 `codex app-server` 速率限制同步；物理 Windows 实机联调待补 |
| **Claude Code** | Hook 接入、修复与撤销已通过 | Hook 托管与 CI IPC 闭环测试已通过 | 保留无关用户 Hook；遇到 `disableAllHooks` / `allowManagedHooksOnly` 策略时卡片直接提示；支持可选 `statusLine` 链式配额桥接 |
| **Antigravity** | Hook 接入、修复、撤销与实机联动已通过 | 配置探测与 Hook 管理单测已通过 | 支持本地会话用量探测与可选 `agy` CLI 配额同步；物理 Windows 桌面联调待补 |
| **WorkBuddy / Kimi Code / ZCode / Qwen Code / Qoder** | Hook 生命周期、本地用量探测与离屏 UI 已通过 | Hook 配置与适配器单测已通过 | 原子 `0600` 备份与无损卸载；支持可选 Kimi 钥匙串长效 Key 与闲置期配额缓存保鲜；物理 Windows 实机联调待补 |
| **DeepSeek Harness** | 双文件 Cordis Hook 生命周期、打包 Helper 冒烟与单测已通过 | 适配器、双文件事务与打包 Helper 冒烟已通过 | 需在 `~/.dsh` 本地安装官方 `@deepseek/cordis-plugin-hooks` 桥接包；原子托管 `cordis.patch.yml` 与 `agent-monitor-hooks.json` |

**自动化回归基线**：Python 全量回归 `722 passed`（另加桌面 PySide6 离屏测试套件 `68 passed`），Android JVM 单测 `475 passed`，Debug 与 Release APK 均为精确 `10` 项合并权限（源码 `7` 项，严格零 `ACCESS_LOCAL_NETWORK`），`android_test_harness.py --self-check` 与 `check_public_export.py` 全绿。

---

## 局域网排查与远程自托管

<details>
<summary><strong>局域网排查常见问题（访客 Wi-Fi、VPN、休眠/换 IP、mDNS、防火墙、离开局域网）</strong></summary>

- **访客 Wi-Fi / AP 隔离**：酒店、办公区或路由器的「访客网络」常开启客户端隔离阻止设备互访。请切回普通私有 Wi-Fi/局域网，或切换远程自托管模式。
- **VPN 与多网卡（有线 + Wi-Fi）**：默认跳过 VPN 及 Docker / Hyper-V / WireGuard / Tailscale 等虚拟网卡，但分流规则仍可能影响路由；可在桌面端 **「手机与连接 → 连接方式 → 局域网网卡」** 手动指定活跃局域网 IPv4。
- **电脑休眠 / IP 变化**：电脑休眠或换网期间，手机端诚实显示 **失联 / 数据已过期** 及最后更新时间，不误判任务已完成；唤醒后凭已固定的证书指纹自动重连，无需重新配对。
- **mDNS 受限但 IP 可直达**：**Android 13–16** 可在应用内扫码页底部展开手动输入入口粘贴配对链接；**Android 17** 受系统策略约束，必须通过原生局域网设备选择器选中电脑，若 mDNS 被拦截导致找不到服务，请放通私有局域网 mDNS 或改用远程中继。
- **系统权限与防火墙**：
  - **macOS**：若误拒本地网络权限，在 **系统设置 → 隐私与安全性 → 本地网络** 重新开启 **Agent Monitor**。
  - **Windows**：在 Windows Defender 防火墙仅放行「专用网络」，不要关闭全局防火墙。
  - **Android**：保持通知权限开启；`CAMERA` 仅点击离线扫码时按需申请（拒绝后仍可手动粘贴链接或用系统扫一扫），应用严格不申请 `ACCESS_LOCAL_NETWORK`。Android 17 若误拒设备授权，重新点击 **从局域网选择电脑** 即可恢复。
- **离开家 / 切换 4G/5G**：电脑端 **局域网** 与 **远程中继** 是**二选一互斥投递目标**——外出前请先在电脑端 **「手机与连接 → 监控模式」** 切至 **远程中继**。手机离开局域网时，总览连接卡片会直接提供 **切换到远程中继**（或未配置时的 **配置远程中继**）快捷入口。

</details>

### 4G/5G 远程自托管（可选）

外出在 4G/5G 下只读查看状态，可在自己的 Linux 服务器部署单权威 Docker HTTPS 中继，在桌面端 **「设置 → 远程自托管」** 保存配置。由于电脑端局域网与远程中继互斥，外出前请先将 **「监控模式」** 切为 **远程中继**，随后在桌面端 **「手机与连接」** 点击 **生成远程配对二维码**，手机离线相机一扫直连只读 `v=1` 中继（无需运行 Python CLI）：

- **远程服务器完整操作手册（适合人 / AI Agent 逐步执行）**：[docs/remote-relay-runbook.md](docs/remote-relay-runbook.md)
- **服务器中继部署速查（Docker Compose / Caddy / Nginx / systemd）**：[deploy/relay/README.md](deploy/relay/README.md)
- **无 GUI / 手工命令行接入与回滚指南（不适用于桌面客户端用户）**：[docs/manual-setup-guide.md](docs/manual-setup-guide.md)
- **干净卸载顺序**：将 macOS 应用拖入废纸篓或运行 Windows 卸载程序前，请先执行桌面端 **「设置 → 维护与诊断 → 卸载前清理接入与后台配置」**（默认保留用户历史与备份，不静默清空）。

---

## 文档导航、安全与开源许可

- **文档导航**：[文档总索引](docs/README.md) · [V1 事件契约](docs/event-contract.md) · [Android 客户端架构](docs/android-prototype.md) · [桌面端与局域网架构契约](docs/desktop-lan/plan.md) · [支持矩阵](docs/desktop-lan/support-matrix.md) · [验收证据台账](docs/desktop-lan/verification.md)
- **项目与安全**：[安全政策](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [更新日志](CHANGELOG.md)
- **开源许可与第三方声明**：原创代码采用 [MIT License](LICENSE)。桌面发行包以 PyInstaller `onedir` 布局分发 LGPL-3.0（`PySide6-Essentials`）、LGPL-2.1（`zeroconf`）与 OpenSSL 等组件；Android 应用内离线扫码采用 Apache-2.0 的 CameraX 与 ZXing Core（零 GMS），柔光玻璃界面使用社区开源 Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix)（与小米无官方隶属或背书关系）。完整许可与声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `packaging/licenses/`。
