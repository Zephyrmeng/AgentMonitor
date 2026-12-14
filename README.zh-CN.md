<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#核心体验">核心体验</a> · <a href="#界面预览">界面预览</a> · <a href="#下载安装">下载安装</a> · <a href="#3-步开始用">3 步开始用</a> · <a href="#支持设备与助手">支持设备与助手</a> · <a href="#常见问题与外出查看">常见问题</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-zh.svg" width="100%" alt="Agent Monitor v1.3.8 — 默认只读（支持按需开启 LAN Control v2）的 Android 手机监控端，实时查看 macOS 与 Windows 上 9 款本地 AI 编程助手的进度、审批提醒与剩余额度">
</p>

# Agent Monitor

让电脑跑着长耗时的 AI 编程任务，人离开工位去倒杯水或休息时，用 Android 手机随时扫一眼它是在正常运行、停下等你确认权限、已经跑完，还是报错停住了——**不用敲命令配环境，默认严格只读**（可选按需开启局域网轻量交互控制）。

## 核心体验

- **同时看管 9 款主流 AI 编程助手**：一个软件集中展示 **Codex CLI / Desktop**、**Claude Code**、**Antigravity**、**WorkBuddy**、**Kimi Code**、**ZCode**、**Qwen Code**、**Qoder** 与 **DeepSeek Harness** 的运行状态，多窗口、多 Git 分支或子任务并行也能分清是谁在跑。
- **待审批与报错即时提醒，按紧急度自动排前**：手机总览按「待审批/新异常 → 运行中 → 最近结束」自动排序，支持 5 项状态快速筛选与多电脑 2 步快切；助手卡在权限确认或运行出错时第一时间收到通知，点开查看后自动消去未读高亮，同时如实保留失败记录。
- **超级岛实况胶囊、4 种桌面小组件与菜单栏快览**：手机端适配 Android 实况通知、小米 HyperOS 4 超级岛胶囊轮播与 **2×1、4×1、4×2、4×3** 纯白小组件（支持显示电脑简称）；电脑端同时提供轻量只读状态看板与菜单栏/托盘快览小窗（带待处理数字角标）。
- **一栏汇总 9 助手用量与最低余量预警**：手机与电脑状态页紧凑展示各助手的 5 小时 / 7 天窗口进度或今日消耗，自动标出多子池中的最低剩余额度，并支持在手机端按需开启低余量提醒、在电脑端按需勾选低频在线配额同步（默认关闭）。
- **同 Wi-Fi 扫码即连，默认只读更安心**：日常连同一 Wi-Fi 打开软件扫一次二维码即可配对，外出时也可切换至自己部署的远程服务在 4G/5G 下查看。远程中继与 V1 观察通道始终严格只读；可选的局域网交互控制（LAN Control v2，支持 DSH / CodeBuddy CLI / Claude Code）默认关闭，仅在电脑端主动开启并授予手机控制权限后才于局域网/Tailscale 生效，不上传你的代码文件与完整对话原文。

---

## 界面预览

以下电脑端与手机端截图均使用**合成演示数据**，不包含任何真实项目或个人隐私。

<table>
  <tr>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-status-light.png" width="100%" alt="Agent Monitor 电脑端浅色状态页演示图"/><br/><sub>电脑端 · 状态总览与实时动态（浅色）</sub></td>
    <td align="center" valign="top" width="50%"><img src="docs/assets/desktop-devices-dark.png" width="100%" alt="Agent Monitor 电脑端深色手机配对与连接模式页演示图"/><br/><sub>电脑端 · 扫码连接手机与模式切换（深色）</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-light.png" width="100%" alt="Agent Monitor 手机端浅色总览与额度进度演示图"/><br/><sub>手机总览与额度（浅色）</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/overview-dark.png" width="100%" alt="Agent Monitor 手机端深色总览与多助手额度抽屉展开演示图"/><br/><sub>手机总览与多助手额度（深色）</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/attention-light.png" width="100%" alt="Agent Monitor 手机端关注页待审批与失败提醒演示图"/><br/><sub>待审批与异常列表</sub></td>
    <td align="center" valign="top" width="25%"><img src="docs/assets/detail-light.png" width="100%" alt="Agent Monitor 手机端单任务详情与分支协作关系演示图"/><br/><sub>任务详情与子任务归属</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td align="center" valign="top" width="100%"><img src="docs/assets/widgets-showcase.png" width="100%" alt="Agent Monitor 手机桌面 4 种尺寸纯白小组件（活跃、待机、离线）与小米 HyperOS 4 超级岛实况胶囊预览"/><br/><sub>桌面小组件（4×3 / 4×2 / 4×1 / 2×1 活跃、待机与离线态）与 HyperOS 4 超级岛实况预览</sub></td>
  </tr>
</table>

---

## 下载安装

前往 [GitHub Releases（`v1.3.8`）](https://github.com/Zephyrmeng/AgentMonitor/releases/latest) 下载对应系统的正式版安装包。下载后建议对照同页的 `SHA256SUMS.txt` 核对文件完整性。

| 设备 | 适用系统 | 安装包文件 | 说明 |
| --- | --- | --- | --- |
| **macOS** | Apple Silicon（M 系列芯片） | `AgentMonitor-1.3.8-macos-arm64.dmg` | 打开后拖入「应用程序」即可使用（当前为开发者本地签名，首次打开请看下方放行提示） |
| **Windows** | Windows 11（64 位 `x64`） | `AgentMonitor-1.3.8-windows-x64-setup.exe` 或便携版 `AgentMonitor-1.3.8-windows-x64-portable.zip` | 无需管理员权限，装完直接可用（当前暂未附加商业证书签名） |
| **Android** | Android 13–17 手机 | `AgentMonitor-v1.3.8-release.apk` | 正式签名安装包；若此前装过开发测试版 `app-debug.apk`，请先卸载旧测试包再安装 |

<details>
<summary><strong>首次打开或安装时遇到系统安全提示怎么办？（点击展开单应用放行方法）</strong></summary>

请保持系统自带的全局安全防护开启，只按以下系统标准方式放行本应用即可：

- **macOS 15+**：将 `AgentMonitor.app` 拖入 `/Applications`（应用程序）并打开一次；弹出提示时先点 **完成（Done）**，随后前往 **系统设置 → 隐私与安全性 → 安全性**，在 `AgentMonitor` 旁点击 **仍要打开（Open Anyway）**。
- **Windows 11**：运行安装程序或便携包时若出现 SmartScreen 提示，点击 **更多信息（More info）→ 仍要运行（Run anyway）**。
- **Android / 小米 HyperOS**：安装 `AgentMonitor-v1.3.8-release.apk` 时，仅允许当前浏览器或文件管理器安装应用，并保持系统安全检测开启。

</details>

---

## 3 步开始用

日常在同一 Wi-Fi 下使用不需要服务器、Python 或任何命令行操作。首次打开电脑端时，首页也会显示 **「三步快速上手」** 引导，完成后自动收起：

1. **打开电脑端，开启监控**
   - 安装并启动 **AgentMonitor**，允许系统弹出的本地网络访问提示，点击 **`开启监控`**。
   - 平时关闭主窗口会自动退回菜单栏（macOS）或系统托盘（Windows）继续后台看管；想暂停采集时点 **`停止监控`** 或 **`退出`** 即可。
2. **启用你正在用的 AI 助手**
   - 切到 **`Agent`** 页，在电脑上已安装的 AI 助手旁点击 **`启用`**（软件只添加自己的只读观察项，并自动备份你的原配置，随时可点 **`撤销接入`** 恢复）。
   - **Codex 用户小提示**：点击启用后，还需在 Codex CLI 输入 `/hooks`，或在 Codex Desktop 打开 **Settings → Hooks** 点一次信任，状态就会变为「已连接」。
   - **可选配额同步**：想在手机上查看在线剩余配额或账户余额，可在电脑端 **`设置 → 用量与配额同步`** 中按需勾选（默认关闭）。
3. **打开手机扫一扫，连上电脑**
   - 在手机上打开 **Agent Monitor**（手边没电脑也可先点 **`体验演示`** 看看效果），点击 **`连接电脑`**。
   - 在电脑端切到 **`手机与连接`** 页，点击 **`连接手机（添加设备）`** 弹出配对二维码：
     - **Android 17 手机**：先点第 1 步 **`从局域网选择电脑`** 在系统列表中选中你的电脑，再点第 2 步 **`打开相机扫码`**；
     - **Android 13–16 手机**：直接点 **`打开相机扫码`**（不想开相机也可点扫码框底部的手动粘贴链接）。
   - 在手机上点击 **`确认连接`**，等电脑上的二维码弹窗自动关闭，就已经连好了。

---

## 支持设备与助手

### 系统与设备

| 平台 | 用途 | 当前可用状态 |
| --- | --- | --- |
| **macOS（Apple Silicon）** | 电脑监控端 | **已在实机完整验证**：日常安装升级、开机自启、菜单栏常驻、多助手接入与额度同步均可稳定使用 |
| **Android 13–17** | 手机查看端 | **已在小米 17 Pro（HyperOS 4 / Android 17）实机与模拟器完整验证**：扫码连接、超级岛实况胶囊、4 种尺寸小组件与 4G/5G 切换均已实测 |
| **Windows 11（`x64`）** | 电脑监控端 | **已在中文 Windows 11 真机与云端构建完整验证**：200% 高分屏界面、托盘快览、沙盒回环投递、多助手接入与安装/升级冒烟测试均已实测 |
| **Intel Mac / Windows 10 / Windows ARM64 / WSL2** | 暂未适配 | 当前 `v1.3.8` 未打包或未验证，暂不支持 |

### 已适配的 9 款本地 AI 编程助手

| AI 编程助手 | 状态感知与审批提醒 | 用量与配额查看 | 使用小贴士 |
| --- | --- | --- | --- |
| **Codex CLI / Desktop** | 支持 | 本地窗口/今日用量 + 可选 `app-server` 实时同步 | 首次启用后在 Codex 的 `/hooks` 或 **Settings → Hooks** 点一次信任即可 |
| **Claude Code** | 支持 | 本地今日用量 + 可选状态栏配额桥接 | 完整保留你原有的其他自定义配置 |
| **Antigravity** | 支持 | 本地用量 + 可选 `agy` CLI 配额同步 | 若未装 `agy` 命令行工具，设置页附有一键复制安装指引（与桌面版共享登录态） |
| **Kimi Code** | 支持 | 本地用量 + 可选在线配额（闲置期自动保鲜） | 可在设置页选填长效配额 Key（安全存入系统钥匙串） |
| **WorkBuddy** | 支持 | 本地会话与用量统计 | 在 **`Agent`** 页一键启用 / 撤销 |
| **Qoder** | 支持（含国际版与国内版） | 本地用量 + 可选在线配额同步 | 自动识别本机已安装的 Qoder 配置目录 |
| **ZCode** | 支持 | 本地用量 + 可选在线配额同步 | 在 **`Agent`** 页一键启用 / 撤销 |
| **Qwen Code** | 支持 | 本地会话与用量统计 | 在 **`Agent`** 页一键启用 / 撤销 |
| **DeepSeek Harness** | 支持（免插件覆盖 Web / Desktop / CLI） | 本地用量 + 可选官方余额同步 | 直接点击 **`启用`** 即可免插件只读监控；如需毫秒级工具活动增强，也可按卡片提示为指定 Profile 选装同版本桥接插件 |

完整的平台细节与测试记录可查阅 [支持矩阵](docs/desktop-lan/support-matrix.md) 与 [验收记录](docs/desktop-lan/verification.md)。

---

## 常见问题与外出查看

### 出门在外想用 4G/5G 流量查看？（可选远程中继）

默认情况下，电脑与手机走同一 Wi-Fi 直连，不需要任何外部服务器。如果你经常离开办公室或出门在外，也可以在自己的云服务器上用 Docker 部署一个轻量只读中继：

1. 按 [远程服务器手把手部署手册](docs/remote-relay-runbook.md)（或简要参考 [deploy/relay/README.md](deploy/relay/README.md)）启动你的 HTTPS 中继，并在电脑端 **`设置 → 远程自托管`** 保存地址；
2. 出门前在电脑端 **`手机与连接`** 将 **`监控模式`** 切换为 **`远程中继`**（电脑端「局域网」与「远程中继」为二选一投递模式）；
3. 点击 **`生成远程配对二维码`** 用手机扫一次，之后在外面用 4G/5G 就能随时切到远程模式查看了。

### 卸载前的一步干净清理

准备卸载电脑端前，建议先在 **`设置 → 维护与诊断`** 点击 **`卸载前清理接入与后台配置`**，软件会自动把写入各 AI 助手的观察配置与开机启动项清理干净，同时默认保留你的历史备份文件。

<details>
<summary><strong>同一 Wi-Fi 下手机搜不到或连不上电脑？（常见局域网排查）</strong></summary>

- **连了访客 Wi-Fi / 酒店或公司隔离网**：这类网络通常会禁止设备之间互相访问。请将电脑和手机连到同一个普通家用/办公 Wi-Fi，或改用远程中继。
- **电脑开了 VPN 或同时插着网线和 Wi-Fi**：虽然软件会自动跳过常见虚拟网卡，但部分 VPN 分流仍可能拦住局域网连接。可在电脑端 **`手机与连接 → 连接方式 → 局域网网卡`** 手动选中当前 Wi-Fi 的局域网 IP。
- **电脑合盖休眠了**：电脑休眠期间，手机会如实显示「未连接 / 数据已过期」和最后更新时间，不会误报任务已完成；电脑唤醒后手机会自动重连，无需重新扫码。
- **系统本地网络或防火墙未放行**：macOS 请检查 **系统设置 → 隐私与安全性 → 本地网络** 中是否开启了 **Agent Monitor**；Windows 请在系统防火墙中允许 **专用网络** 访问（切勿关闭全局防火墙）。

</details>

<details>
<summary><strong>安全与隐私是怎么保障的？（点击查看只读架构图与隐私边界）</strong></summary>

<p align="center">
  <img src="./assets/readme/architecture-zh.svg" width="100%" alt="Agent Monitor v1.3.8 单向只读架构图">
</p>

- **默认单向只读，可选局域网交互控制**：默认只读模式下，写入本地 AI 助手的观察脚本每次只向助手返回空结果 `{}`，绝不干预任务运行；远程中继与 V1 `/api/v1/commands` 始终拒绝远程控制请求（`403 READ_ONLY_V1`）。可选的 **LAN Control v2** 每次启动默认关闭，仅在电脑端主动开启且手机具备控制授权时，于局域网/Tailscale 直连下处理授权请求（DSH 批准/拒绝/提问回复；CodeBuddy CLI / Claude Code 工具审批）；关闭控制开关、禁用对应助手或停止监控会立即将相关待决与未领取请求交还本机处理，移除设备或下调权限会立即废止该设备权限及其尚未被宿主领取的决定（其余未决请求由剩余在线授权设备处理，无在线可控设备时进入最长 120 秒重连准入宽限窗口并受宿主本地 Hook 超时与续租上限约束）。
- **不传源码与对话原文**：发往手机的只有任务状态（如运行中、待审批、已完成、已失败）、分支/目录简称、工具类别与用量百分比，并对路径和敏感凭据自动脱敏。
- **点对点加密与随时解绑**：局域网连接自带独立设备证书加密校验，配对二维码 5 分钟内单次有效；你可以在电脑端 **`手机与连接`** 页随时一键移除已配对手机，连接会立即断开。
- **手机端极简权限**：Android 客户端不接入任何商业推送或统计 SDK，不申请宽泛的局域网扫描权限，相机权限也仅在你点击扫码时按需询问（拒绝后依然可以手动粘贴配对链接）。

</details>

---

## 延伸文档与开源许可

- **使用与技术文档**：[文档总索引](docs/README.md) · [支持矩阵](docs/desktop-lan/support-matrix.md) · [验收记录](docs/desktop-lan/verification.md) · [纯命令行接入指南（非桌面版用户）](docs/manual-setup-guide.md) · [事件协议说明](docs/event-contract.md) · [Android 客户端架构](docs/android-prototype.md)
- **项目与社区**：[安全政策](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [版本更新日志](CHANGELOG.md)
- **开源许可与第三方声明**：本项目原创代码采用 [MIT License](LICENSE) 开源。桌面发行包包含遵循 LGPL-3.0 的 `PySide6-Essentials`、LGPL-2.1 的 `zeroconf` 与 OpenSSL 等开源组件；Android 离线扫码使用 Apache-2.0 的 CameraX 与 ZXing Core，界面组件使用社区开源的 Apache-2.0 [Miuix](https://github.com/compose-miuix-ui/miuix)（与小米无官方隶属或背书关系）。完整第三方许可与源码获取说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 与 `packaging/licenses/`。
