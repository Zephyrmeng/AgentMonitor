# AgentMonitor v0.11.0 局域网优先与双平台桌面客户端执行计划

- **目标版本**：`v0.11.0`（Android `versionName = "0.11.0"`, `versionCode = 20`）
- **开发分支**：`feat/desktop-lan-v0.11`（基于公开仓 `main` 提交 `9fad4c4`，不改写 `main` 历史，不影响 `/Users/zephyr/Documents/Dev/AgentMonitor` 生产实例）
- **协作分工**：Antigravity 主控；`gpt-6.2-sol (high)` 负责常规实现/UI/平台适配/打包/文档；`gpt-6.2-astra (high)` 负责安全/TLS/配对/模式切换/Android 权限与独立评审
- **核心交付范围**：
  1. macOS Apple Silicon & Windows 11 x64 共用核心的 PySide6 桌面客户端（菜单栏/托盘 + 无界面核心 + 稳定无界面 `agent-monitor-hook` helper）。
  2. 局域网优先发现（mDNS / DNS-SD `_agentmonitor._tcp.local.`）、限时一次性 256-bit 秘密配对（`v=2` 兼容 `v=1`）、按设备公钥指纹绑定的本地 TLS（零全局 trust-all、零污染远程 HTTPS 客户端）、按手机独立签发只读凭据与撤销即断流。
  3. Android API 37 局域网授权（优先 `NsdManager` `DiscoveryRequest.FLAG_SHOW_PICKER`，辅以最小受控 `ACCESS_LOCAL_NETWORK` 路径）、首次“连接电脑”引导、连接状态与 Agent 状态分离、锁屏/小组件失联过期提示与诚实的 `dataSync` 前台服务边界。
  4. 纯界面 Agent 检测、受控启用、接入检查、修复与撤销（不破坏无关用户 Hook；主动停止/退出后中立返回不入队）。
  5. 现有远程自托管完全兼容、按 Profile 隔离的 Outbox 命名空间与有界原子模式切换、旧手工安装安全备份迁移。
  6. macOS `.app` / `.dmg` 与 Windows x64 用户级安装产物（通过 GitHub Actions `windows-latest` 原生构建验证）、Android APK、校验和、许可声明（含 LGPL-3.0 动态链接 `PySide6-Essentials`）与普通用户优先的新版双语 README。

## 基线与现状差异表（2026-12-06 核对）

| 检查项 | 任务书调研基线 | 当前实际状态 | 影响与处理 |
| --- | --- | --- | --- |
| 公开仓 `HEAD` | `a0e8c1c` | `9fad4c4`（已新增第 2 条提交修复 `test_collector.py` 抖动并升 `setup-java@v5`） | 基于 `9fad4c4` 创建 `feat/desktop-lan-v0.11` |
| 生产仓 `/Users/zephyr/Documents/Dev/AgentMonitor` | 未单独区分 | `bda7f98` (`v0.10.1`)，有未跟踪 `docs/reviews/`，本机 LaunchAgent 正在运行 | 仅只读复用其 `codex_task_runner.py`，严禁修改或重置 |
| 本机硬件与 OS | macOS Apple Silicon | Darwin 27.2.0 / macOS 27.2.1 ARM64，Python 3.12.14，uv 0.12.13，Temurin JDK 21 | 支持本地 macOS `.app` / `.dmg` 构建与实测 |
| Android 工具链与设备 | API 37 SDK | `android-37.2` + `build-tools` 35/36/37，含 `ACCESS_LOCAL_NETWORK` 与 `DiscoveryRequest.FLAG_SHOW_PICKER`；已有模拟器 `agent_monitor_api37` 与在线真机小米 17 Pro | 优先模拟器验证破坏性/权限/超时场景；真机只读/受控处理 |
| 代码签名凭据 | 外部条件 | 本机 `security find-identity` 为 0（无 Apple Developer ID 证书，无 Windows Authenticode 证书） | macOS 构建 ad-hoc 签名 `.app`+`.dmg`，Windows 构建未签名用户级安装包，正式签名/公证列为外部阻塞 |
| Windows 构建环境 | 外部条件 | 本机无本地 Windows VM/Docker | 利用公开仓 GitHub Actions `windows-latest` 原生构建、安装并跑无 Python PATH 冒烟测试 |
| 本机已安装 Agent | 待核对 | 本机已安装 `codex`（`/opt/homebrew/bin/codex`），未安装 `claude` CLI | Mac 真实 Agent 闭环以真实 Codex 为主，辅以隔离配置全矩阵验证 |
