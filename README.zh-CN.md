<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#快速上手">快速上手</a> · <a href="#系统架构">系统架构</a> · <a href="#验证范围说明">验证范围</a> · <a href="https://github.com/Zephyrmeng/AgentMonitor/releases">Releases</a>
</p>

<p align="center">
  <img src="./assets/readme/hero-zh.svg" width="100%" alt="Agent Monitor：面向 macOS 本地 Codex、Antigravity 与 Claude Code 的严格只读 Android 监控客户端与自托管中继">
</p>

# Agent Monitor

在手机上实时掌握 Mac 本地 AI 编程助手（**Codex CLI / Desktop**、**Antigravity 含子 Agent / Swarm** 与 **Claude Code**）的运行状态——**全程严格只读，不开放任何远程控制通路**。当 Agent 等待人工审批、发生失败或完成回合时，你可以在手机总览、通知 / Android 17 Live Updates 超级岛与桌面 Glance 小组件中查看脱敏后的项目进展、细粒度活动态与本地配额窗口。

---

## 真实界面预览（纯合成模拟器数据）

<table>
  <tr>
    <td align="center" width="25%"><img src="docs/assets/overview-light.png" width="210" alt="Agent Monitor Android 浅色总览看板与配额窗口"/><br/><sub>浅色总览与配额看板</sub></td>
    <td align="center" width="25%"><img src="docs/assets/overview-dark.png" width="210" alt="Agent Monitor Android 深色柔光玻璃总览看板"/><br/><sub>深色柔光玻璃总览</sub></td>
    <td align="center" width="25%"><img src="docs/assets/attention-light.png" width="210" alt="Agent Monitor 关注收件箱，展示待审批、等待答复与失败实例"/><br/><sub>关注收件箱（待批 / 失败）</sub></td>
    <td align="center" width="25%"><img src="docs/assets/detail-light.png" width="210" alt="Agent Monitor 实例详情页，展示 Git worktree 归属与父子协作血缘"/><br/><sub>实例详情与协作血缘</sub></td>
  </tr>
</table>

---

## 为什么坚持 V1 严格只读

只读并非界面层隐藏按钮，而是落实在协议、密钥、中继与系统权限四层边界上的硬约束：

| 安全边界 | 落地机制 |
| --- | --- |
| **无远程控制通路** | `POST /api/v1/commands` 未认证请求返回 `401 Unauthorized`，所有已认证请求（无论 `amv_*` 或 `amc_*`）恒定返回 `403 READ_ONLY_V1`；本机观察 Hook 恒定中性返回 `{}`。 |
| **采集密钥与查看密钥隔离** | Mac 采集器使用 `amc_*` 写密钥上报事件（`POST /api/v1/events`）；配对环节仅将只读查看密钥（推荐 `amv_*`，兼容历史无前缀查看密钥）下发至手机，`collector.pairing` 与 Android `RelayConfig.parse()` 均拦截 `amc_*` / `amc1-*` 前缀。 |
| **零 `CAMERA` 权限扫码** | 纯 Python 标准库在终端渲染紧凑 UTF-8 二维码（`agentmonitor://pair?v=1&...`），用手机系统「扫一扫」调起并在设置页二次确认目标域名。源码 `AndroidManifest.xml` 保持精确 **6 项权限**（合并 APK 9 项，零 `CAMERA`）。 |
| **单权威防分裂中继** | FastAPI + SQLite 锁定单进程 `workers=1` 并由规范化路径的 `flock` 进程独占锁保护；匿名 `GET /healthz` 仅返回 `{"status":"ok","read_only":true}`（异常返回 `503`），不暴露在线时长与宿主机信息。 |
| **多源 macOS 本地采集** | 自动归属 Git linked worktree 至主仓；Fail-Safe `lsof` 进程存活探针清理崩溃/强杀残留的僵尸 Codex 会话；支持 8 类脱敏活动态（思考/阅读/检索/编辑/执行/测试/浏览/委派）与本地只读 Codex 5 小时 / 7 天配额摘要。 |
| **原生 Android 13+ 客户端** | 面向 Android 17 Live Updates 与 HyperOS 4 柔光玻璃及超级岛深度适配（基于社区开源 [Miuix](https://github.com/compose-miuix-ui/miuix) Apache-2.0 库，与小米无官方隶属或背书关系），提供 4×3 / 4×2 Glance 小组件、后台 IO 与 `@Immutable` 行级跳重组。 |

---

## 系统架构

<p align="center">
  <img src="./assets/readme/architecture-zh.svg" width="100%" alt="Agent Monitor 单向架构图：macOS 本地采集器通过 amc_* 写密钥向 TLS 前端后的单权威 FastAPI 与 SQLite 中继上报脱敏事件，中继再通过 amv_* 查看密钥经 HTTPS 与 WSS 单向推送给 Android 13+ 只读客户端">
</p>

全部遥测数据严格自左向右单向流动：本地观察 Hook 经 `collector/redactor.py` 脱敏写入有界 SQLite Outbox，`collector.sender` 使用 `amc_*` 批量上报至单权威中继，中继通过 `X-Agent-Monitor-Features: display_titles,live_telemetry` 向前兼容协商扩展字段，Android 客户端仅凭 `amv_*` 获取快照并订阅 `/ws/v1/stream` 增量推送。

---

## 快速上手

### 路径 A：2 分钟离线体验界面（无需服务器）

1. 前往 [GitHub Releases](https://github.com/Zephyrmeng/AgentMonitor/releases) 下载签名版 Release APK（可对照 `SHA256SUMS.txt` 校验）并安装到 Android 13+ 手机。
2. 打开 App → **设置 → 系统材质状态与样张演练**，开启内置样张即可完全离线体验总览看板、关注收件箱、详情血缘与通知效果。

### 路径 B：10 分钟完整自托管端到端部署

**前提条件**：一台可运行 Docker Compose 的 Linux 服务器，以及一个指向它的独立 HTTPS 根域名（如 `https://monitor.example.com`）。签名版 Release APK 强制可信 HTTPS/WSS，禁用明文 `http://127.0.0.1`。

#### 1. 在 Linux 服务器启动加固版单权威中继

完整 Caddy / Nginx 与 `systemd` 模板见 [deploy/relay/README.md](deploy/relay/README.md)：

```bash
git clone https://github.com/Zephyrmeng/AgentMonitor.git
cd AgentMonitor

mkdir -p deploy/relay/secrets && chmod 700 deploy/relay/secrets
printf 'amc_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/collector_token.secret
printf 'amv_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/viewer_tokens.secret
sudo chown 10001:10001 deploy/relay/secrets/*.secret && sudo chmod 0600 deploy/relay/secrets/*.secret

docker compose -f deploy/relay/docker-compose.yml up -d --build
```

使用 [deploy/relay/Caddyfile.example](deploy/relay/Caddyfile.example) 或 [deploy/relay/nginx-agent-monitor-relay.conf.template](deploy/relay/nginx-agent-monitor-relay.conf.template) 在 `127.0.0.1:8765` 前端终止 TLS `:443`。

#### 2. 配置 macOS 共享采集环境并扫码配对手机（所有 Agent 共用）

无论接入 Claude Code、Codex 还是 Antigravity，均共用同一本地状态目录、`mapping.json` 与 `collector.sender` 发送守护：

```zsh
git clone https://github.com/Zephyrmeng/AgentMonitor.git
cd AgentMonitor
python3.12 -m venv .venv && .venv/bin/pip install -e ".[relay]"

STATE="$HOME/Library/Application Support/AgentMonitor-P0"
mkdir -p "$STATE/logs" && chmod 700 "$STATE" "$STATE/logs"

# 以 0600 权限交互式写入密钥，避免明文进入 shell 历史记录
read -rs "AMC?粘贴采集器 amc_* 密钥: " && echo
(umask 077 && printf '%s\n' "$AMC" > "$STATE/relay-write.secret"); unset AMC
read -rs "AMV?粘贴查看端 amv_* 密钥: " && echo
(umask 077 && printf '%s\n' "$AMV" > "$STATE/relay-viewer-remote.secret"); unset AMV
(umask 077 && printf '{"workspaces":{},"aliases":{"project":{}},"codex_sessions":{},"max_queue_size":4096}\n' > "$STATE/mapping.json")

# 终端打印零 CAMERA 权限二维码，用手机自带「扫一扫」完成配对
.venv/bin/python -m collector.pairing \
  --endpoint https://monitor.example.com \
  --token-file "$STATE/relay-viewer-remote.secret" \
  --label "My Mac"
```

先在前台启动 `collector.sender` 并发送一条合成事件做冒烟验证（确认联通后可按 [docs/manual-setup-guide.md](docs/manual-setup-guide.md) 切为本机 LaunchAgent 常驻）：

```zsh
# 终端 1：启动单实例外发守护
AGENT_MONITOR_WRITE_BEARER_FILE="$STATE/relay-write.secret" \
  .venv/bin/python -IB -m collector.sender \
  --db "$STATE/outbox.sqlite" \
  --endpoint https://monitor.example.com/api/v1/events

# 终端 2：投入一条合成事件，随后在手机端（或已认证 /api/v1/snapshot）确认该会话出现
cd AgentMonitor
STATE="$HOME/Library/Application Support/AgentMonitor-P0"
printf '{"hook_event_name":"SessionStart","session_id":"smoke-01","cwd":"/tmp/demo-app"}\n' | \
  .venv/bin/python -IB -m collector.hook_cli claude_code "$STATE/outbox.sqlite" "$STATE/mapping.json"
```

#### 3. 接入本机编码 Agent（默认先 `--dry-run` 预览，支持一键回滚）

- **Claude Code**：先运行 `.venv/bin/python -m collector.hook_installer install --target ~/.claude/settings.json` 预览变更，确认无误再加 `--apply`（自动创建 `0600` 备份，支持 `uninstall` 一键恢复）。
- **Codex CLI / Desktop 与 Antigravity**：参见 [docs/manual-setup-guide.md](docs/manual-setup-guide.md)（含合成事件冒烟验证步骤）与 [collector/install_plan/INSTALL_AND_ROLLBACK.md](collector/install_plan/INSTALL_AND_ROLLBACK.md)。

---

## 验证范围说明

本项目严格区分不同验证层次，不跨环境外推结论：

| 层次 | 当前状态 | 核验范围与说明 |
| --- | --- | --- |
| 协议、中继与采集器（`v0.10.2`） | 单测 + 回环 HTTPS/WSS + Wheel 烟测通过 | `568` 项 Python `pytest`（含跨进程 `flock`、符号链接防分裂、匿名 `/healthz` 最小化与 `amc_*`/`amv_*` 脱敏）、8 组夹具 `android_test_harness.py --self-check`、仓库外 wheel `hook_cli` 真实入队 |
| Android JVM 单测与 APK（`v0.10.2`） | JVM 单测（`343/343`）+ Debug / Release 构建通过 | `lintVitalRelease` 通过；源码 Manifest 精确 6 项 / 合并 APK 精确 9 项权限（零 `CAMERA`）；全仓 `.kt <= 500` 行；零 `rememberInfiniteTransition`；首发暂不开启 R8 |
| Android 17 ARM64 模拟器 | `v0.10.1` 等价性与 `gfxinfo` 对比通过 | 核验 8 页浅/深色 UI 一致、切样张折叠展开、停止监控归零通知零泄漏及 `Slow UI thread` / Java Heap 下降 |
| HyperOS 4 实体真机 | `v0.9.6` 真机验收通过 | 公网 5G / Wi-Fi 全链路、Live Updates 超级岛、锁屏通知卡与 4×3 / 4×2 双小组件已完成小米 17 Pro / HyperOS 4 真机验收；签名 Release `v0.10.2` 真机复验单独推进 |

---

## 文档与开源协议

- **核心文档**：[文档总索引](docs/README.md) · [V1 事件契约](docs/event-contract.md) · [macOS 接入指南](docs/manual-setup-guide.md) · [中继自托管指南](deploy/relay/README.md) · [Android 客户端架构](docs/android-prototype.md)
- **社区协作**：[安全政策](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [更新日志](CHANGELOG.md)
- **许可声明**：本项目原创代码采用 [MIT License](LICENSE) 开源；APK 与容器涉及的第三方运行库、二进制与测试依赖声明（含 Apache-2.0、BSD-3-Clause、PSF-2.0、EPL-1.0，以及 OkHttp 内置 Public Suffix List 与 Python `certifi` 的 MPL-2.0 声明）详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
