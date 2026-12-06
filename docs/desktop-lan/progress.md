# AgentMonitor v0.11.0 执行进度与契约记录

- **开发分支**：`feat/desktop-lan-v0.11`（基线 `main = 9fad4c4458c0ae44f5ba8ac6451ab471301b68e0`）
- **最后更新**：2026-12-06

## 模型实际调用记录

所有 Codex 执行均通过项目级入口 `scripts/codex_task_runner.py` 显式指定模型与 `--effort high`，绝未静默降级或替换模型；仅已拿到 `observable_config_receipt.verified == true` 的调用记为已核验。

| 任务 ID | 请求模型 | 实际执行模型（回执核验） | 思考强度 | 模式 | 状态 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| `T01-ASTRA-CONTRACT` (`t01-astra-contract-bf337837`) | `gpt-6.2-astra` | `gpt-6.2-astra` (`verified: true`, session `01a24971-4525-7e42-a131-2f4c78e7f824`) | `high` | `read` | `DONE` | 产出完整 P0 6 域架构与安全契约 |
| `T00-SOL-INVENTORY` (`t00-sol-inventory-48979b72`) | `gpt-6.2-sol` | `gpt-6.2-sol` (`verified: true`, session `01a24971-4602-7cd1-bf94-fd2e302635b7`) | `high` | `read` | `DONE` | 产出 POSIX/Windows 差异清单、4 Agent 接入矩阵与打包许可核查 |
| `T03-T04-CORE` (`t03-t04-core-e8bc2d7a`) | `gpt-6.2-sol` | `gpt-6.2-sol`（1500s 超时前完成全部 34 文件写入，主控对齐 `/api/v1/pair/redeem` 后全量 594 pytest + 8 harness 通过并合入 `b1448a3`） | `high` | `write` | `DONE` | 已通过 Astra 独立安全评审并闭环全部 6 项 `MUST_FIX` |
| `T05-T11-ANDROID` (`t05-t11-android-4e5acb57`) | `gpt-6.2-sol` | `gpt-6.2-sol` (`verified: true`, session `01a24979-c377-7a31-a147-edd6cfa3ece6`) | `high` | `write` | `DONE` | 合入 `90300d3`；经 Astra 评审闭环 4 项 `MUST_FIX`（`0a7924a`）及模拟器实测修复 `Dialog` ABI（`d00414e`） |
| `REVIEW-T05-ANDROID` (`review-t05-android-e407d4ec`) | `gpt-6.2-astra` | `gpt-6.2-astra` (`verified: true`, session `01a2498f-265c-7a71-a3a2-6b41a075866d`) | `high` | `read` | `DONE` | 独立评审 `90300d3`：4 `MUST_FIX` + 6 `SHOULD_FIX` 均已在 `0a7924a` 闭环 |
| `REVIEW-T03-T04-CORE` (`review-t03-t04-core-7c285aa5`) | `gpt-6.2-astra` | `gpt-6.2-astra` (`verified: true`) | `high` | `read` | `DONE` | 独立评审 `b1448a3`：6 `MUST_FIX` + 3 `SHOULD_FIX` 均已在 `0a7924a` 闭环 |
| `T06-T12-UI-PKG` (`t06-t12-ui-pkg-cb687c56`) | `gpt-6.2-sol` | `gpt-6.2-sol` (`verified: true`) | `high` | `write` | `DONE` | PySide6 4 页桌面 UI/托盘 + macOS/Windows 打包、许可与 CI（合入 `74e7de8`） |
| `T07-T10-CORE-IPC` (`t07-t10-core-ipc-cb23c845`) | `gpt-6.2-sol` | `gpt-6.2-sol` (`verified: true`) | `high` | `write` | `DONE` | Agent 自动接入、旧安装迁移、脱敏诊断与无界面核心 IPC（合入 `7f44b93` / `d11e7e2`） |
| `T14-ASTRA-FINAL-AUDIT` (`t14-astra-final-audit-529b025f`) | `gpt-6.2-astra` | `gpt-6.2-astra` (`verified: true`, session `01a249da-1ad1-7910-8cad-72ac00632ac6`) | `high` | `read` | `DONE` | 独立评审 `218ba3a`：检出 8 `MUST_FIX` + 4 `SHOULD_FIX`，已全部在本轮闭环并重过全套本地门禁与 7/7 CI |

## 8. 冻结的本地 GUI ↔ Core IPC 契约（`127.0.0.1:0`）

- 运行文件：`<data_dir>/ipc-runtime.json`（POSIX `0600` / Windows 私密 ACL），内容 `{"port": int, "bearer": str, "pid": int, "launch_id": str, "version": "0.11.0"}`。
- 安全校验：所有 `/ipc/v1/*` 路由必须验证 `Authorization: Bearer <bearer>`、Host 为 `127.0.0.1:<port>`、且无 `Origin` 头（拒绝浏览器跨域请求）。
- 核心接口（均返回 JSON；错误统一 `{"code": str, "message": str, "action": str, "retryable": bool}`）：
  - `GET /ipc/v1/status` → `{monitoring, mode, active_profile_id, device_id, display_name, lan_running, lan_host, lan_port, lan_fp, mdns_active, paired_phone_count, agents_connected, recent_events, last_error, core_pid, restart_count, version}`
  - `POST /ipc/v1/monitoring/start` / `POST /ipc/v1/monitoring/stop` / `POST /ipc/v1/shutdown`
  - `GET /ipc/v1/agents` → `{"agents": [{id, name, installed, status, detail, config_path, can_enable, can_repair, can_disable, last_signal_at, guidance}]}`（`status` 取值：`not_installed | not_enabled | awaiting_trust | connected_idle | connected_active | error`）
  - `POST /ipc/v1/agents/{agent_id}/enable` / `check` / `repair` / `disable`
  - `GET /ipc/v1/phones` → `{"phones": [{phone_id, device_name, created_at, last_seen_at, revoked_at}], "active_offer": {uri, exp, device_id, name, host, port, fp} | null}`
  - `POST /ipc/v1/pair/start` → `{"uri": str, "exp": int, "device_id": str, "name": str, "host": str, "port": int, "fp": str}`
  - `POST /ipc/v1/pair/cancel` → `{"cancelled": true}`
  - `POST /ipc/v1/phones/{phone_id}/revoke` → `{"revoked": true, "disconnected_streams": int}`
  - `GET /ipc/v1/network/interfaces` → `{"interfaces": [{name, ip, is_default, is_virtual}], "selected_ip": str, "diagnostics": [str]}`
  - `POST /ipc/v1/network/interface` (`{"ip": str}`) → `{"selected_ip": str, "lan_port": int}`
  - `GET /ipc/v1/profiles` → `{"active_profile_id": str, "profiles": [...]}`
  - `POST /ipc/v1/profiles/switch` (`{"profile_id": str}`) → `{"active_profile_id": str, "mode": str}`
  - `POST /ipc/v1/profiles/remote` (`{"endpoint": str, "write_token": str, "viewer_token": str?, "label": str?, "test_only": bool?}`) → `{"ok": bool, "profile_id": str?, "detail": str}`
  - `GET /ipc/v1/migration/detect` / `POST /ipc/v1/migration/plan` / `POST /ipc/v1/migration/apply` / `POST /ipc/v1/migration/rollback`
  - `GET /ipc/v1/settings` / `POST /ipc/v1/settings` (`{"autostart": bool?, "theme": "system"|"light"|"dark"?, "display_name": str?}`)
  - `POST /ipc/v1/diagnostics/export` → `{"path": str, "redacted": true}`
  - `POST /ipc/v1/uninstall-cleanup` → `{"removed_agents": [str], "autostart_removed": bool, "preserved_data": true}`
  - `GET /ipc/v1/updates/check` → `{"current_version": str, "latest_version": str?, "release_url": str, "update_available": bool}`

## 已冻结 P0 核心接口契约（Astra T01 审定）

1. **持久设备身份与本地 TLS**：
   - `device_id`（小写 UUIDv4）+ ECDSA `secp256r1` 私钥（存平台安全凭据库）+ 10 年自签 X.509 v3 叶证书（`CA=false`, `digitalSignature`, EKU `serverAuth`, URI SAN `urn:uuid:<device_id>`）。
   - 指纹：`fp = "sha256:" + base64url_nopad(SHA256(DER SubjectPublicKeyInfo))`（前缀后精确 43 字符）；若 `identity.json` 缺失且存在已配对记录则 fail-closed 拒绝静默重生。
   - Android LAN 客户端按 `(profile_id, device_id, fp, selectedNetwork, endpoint)` 构建独立 `OkHttpClient`（专用 `X509TrustManager` + `HostnameVerifier`，恒定时间校验 SPKI 摘要与 UUID SAN），不触碰远程默认 `RelayStreamClient.http`/`wsHttp`。
2. **GUI IPC 与 LAN 物理隔离**：
   - GUI IPC 绑定 `127.0.0.1:0` 独立路由器 + 每启动 32B 随机 bearer 写入 `0600`/私密 ACL runtime 文件；拒绝非 loopback Host 与浏览器 Origin。
   - LAN 路由器仅暴露最小 `/healthz`、`POST /api/v1/pair/redeem`（强制绑定并校验 `device_id`）、`GET /api/v1/snapshot`、`GET /api/v1/events`、`WS /ws/v1/stream`、`POST /api/v1/commands`（未认证 401、认证后恒定 403 `READ_ONLY_V1`）；LAN 事件由同进程 `Relay.ingest` 直接入库，不向局域网开放 `POST /api/v1/events` 或管理路由。
3. **配对 v2（`agentmonitor://pair?v=2&...`）与撤销即断流**：
   - 精确 8 键：`v=2`, `mode=lan`, `device_id`, `name`（1–40 code points）, `host`, `port`（1–65535）, `fp`, `secret`（32B base64url, 43 chars）, `exp`（UTC Unix sec, +300s）；完全兼容 `v=1` 远程配对码；所有查看端入口均大小写无关拦截 `amc_*` / `amc1-*`。
   - `POST /api/v1/pair/redeem`（限 1 KiB、每 IP 5/min & 全局 30/min 限流）在单 SQLite 写事务中原子消费单次 offer 并签发独立 `phone_id` + `amv_<43 chars>`（服务端仅存 `SHA-256(token)`）。
   - 撤销手机在统一鉴权门下同步删除 hash 并强制终止该 `phone_id` 全部活动 WebSocket（`1008` + 取消发送任务），不影响其他手机。
4. **mDNS / DNS-SD**：
   - 服务类型 `_agentmonitor._tcp.local.`；TXT 仅含 `v=1`, `did=<device_id>`, `name=<public alias>`, `fp=<12-char prefix|none>`；默认物理默认路由网卡（过滤 loopback/VPN/虚拟网卡）；默认端口 `8765`，冲突自动回退端口 `0` 并发布实际绑定端口；拒绝任何 `is_unspecified` 绑定地址。
5. **Profile、命名空间隔离 Outbox 与模式切换**：
   - 每个 profile 拥有独立队列 `profiles/<profile_id>/outbox.sqlite` 且禁止修改已有 UUID 的目标地址/authority；核心以同目录原子替换发布 `runtime-state.json`（含 `collection_enabled`, `active_profile_id`, `generation`, `launch_id`）。
   - Helper 在短跨进程路由锁下读取状态并校验核心存活后才入队；停机/退出/状态异常静默输出 `{}\n` 并退出 0 不创建队列。切换模式先置禁用、给在途批次最多 2s 排空并只向旧库 ACK；若超 2s 仍未排空则 fail-closed 返回 `409 switch_fenced` 不启动第二发送器。
6. **Android API 37 策略与 6 权限保持**：
   - 保持源码 Manifest 精确 6 权限（合并 APK 精确 9 权限，零 `CAMERA`，零 `ACCESS_LOCAL_NETWORK`）：API 37 使用 `DiscoveryRequest.Builder("_agentmonitor._tcp").setFlags(FLAG_SHOW_PICKER)` 首次选择与 `FLAG_USER_APPROVED_ONLY` 重连；API 33–36 使用经典 `NsdManager` 发现或用户确认局域网地址 + 同一全指纹校验。
   - `dataSync` 前台服务保持 `START_NOT_STICKY` 与 `onTimeout` 快速停止并显式标注失联/过期，绝不伪装实时或推算 Agent 停止。
   - 弹窗采用标准 Compose `Dialog` 避免 Material3 实验性 `ModalBottomSheet` 与 Miuix Compose 运行时 ABI 冲突。
7. **Windows 跨进程锁、凭据与打包 helper**：
   - 跨进程独占锁：POSIX `fcntl.flock`，Windows `CreateFileW(OPEN_ALWAYS, dwShareMode=0)` + `_open_osfhandle` + `msvcrt.locking(LK_NBLCK, 1)`，缺失即 fail-closed。
   - 凭据：macOS Keychain / Windows DPAPI（`CryptProtectData` + `CRYPTPROTECT_UI_FORBIDDEN`, 无 `LOCAL_MACHINE`）+ 句柄校验受控文件（含 `FILE_READ_ATTRIBUTES`）；Android 用 Android Keystore AES-GCM 加密迁移 `viewer_token`。
   - 打包 helper：`agent-monitor-hook[.exe] --source <src> --state <abs-state-file>`；Windows Hook 包装器使用 `powershell.exe -NoProfile -NonInteractive -InputFormat Text -OutputFormat Text -EncodedCommand` 并设置 `$ProgressPreference='SilentlyContinue'` 杜绝 CLIXML stderr 噪声。

## 任务看板

| ID | 任务 | 依赖 | 状态 | 执行模型 | 说明 / 证据 |
| --- | --- | --- | --- | --- | --- |
| T00 | 基线、环境、双模型调用验证 | 无 | `DONE` | 主 Agent + Astra + Sol | 双模型实调回执核验通过；独立桌面构建 venv 与 SDK 37.2 就绪 |
| T01 | P0 架构与安全契约 | T00 | `DONE` | `gpt-6.2-astra` (`high`) | 完整 6 域契约已冻结 |
| T02 | P0 关键原型（打包 helper / 锁 / LAN / API 37） | T00 | `DONE` | 主 Agent + Sol | 打包 helper、Win32/POSIX 锁、LAN TLS Pinning 与 API 37 `FLAG_SHOW_PICKER` 均已实跑验证 |
| T03 | 共享运行核心、配置、安全存储与跨平台适配骨架 | T01 | `DONE` | `gpt-6.2-sol` (`high`) + Astra 评审 | `platform_adapters/`、`relay/store.py`、`desktop_runtime/profiles.py`（`b1448a3` / `0a7924a` / `255e99c`） |
| T04 | 内置 LAN 服务、mDNS、v2 配对、独立凭据与撤销 | T01, T03 | `DONE` | `gpt-6.2-sol` (`high`) + Astra 评审 | `desktop_runtime/{identity,pairing_store,lan_server,mdns}.py` + `relay/` 撤销断流（`b1448a3` / `0a7924a`） |
| T05 | Android API 37 发现、TLS Pinning、v2 配对与首次引导 | T01, T03 | `DONE` | `gpt-6.2-sol` (`high`) + Astra 评审 | 保持 6/9 权限 + Keystore + `FLAG_SHOW_PICKER` + `Dialog` ABI 修复（`90300d3` / `0a7924a` / `d00414e`） |
| T06 | PySide6 桌面 4 页 UI、托盘/菜单栏与诊断 | T03 | `DONE` | `gpt-6.2-sol` (`high`) | 14 个 `desktop_ui/` 模块 + 离屏 Qt 闭环测试（`74e7de8`） |
| T07 | Agent 自动接入、稳定 helper、修复与撤销 | T02, T03 | `DONE` | `gpt-6.2-sol` (`high`) | `desktop_runtime/{agent_manager,hook_entry}.py` + Windows PowerShell CLIXML 修复（`7f44b93` / `4246c0c`） |
| T08 | Mac 局域网真实闭环与打包验证 | T04-T07 | `DONE`（外部人工项单列） | 主 Agent 集成验收 | 源码外中文空格路径无 Python `PATH` 打包 `.app` + LAN TLS/WSS + Android 17 模拟器实测通过；Finder 交互弹窗与真机项单列外部阻塞 |
| T09 | Windows 局域网真实闭环与打包验证 | T04-T07 | `DONE`（物理机项单列） | Sol + GitHub Actions `windows-latest` | GitHub Actions `windows-latest` 全量跨平台测试、PyInstaller onedir、Inno Setup `.exe` + 便携 `.zip` 与无 Python `PATH` 覆盖更新冒烟全绿；物理 Windows 桌面与真实 Agent 交互单列外部阻塞 |
| T10 | 远程 GUI、模式切换队列隔离与旧安装迁移 | T01, T03 | `DONE` | Astra 评审 + Sol 实现 | `desktop_runtime/migration.py` + `409 switch_fenced` 隔离切换与回滚验证通过 |
| T11 | Android 长期锁屏、失联提示与后台边界 | T01, T05 | `DONE`（真机项单列） | Astra 评审 + Sol/主 Agent 验证 | FGS 超时恢复、失联/过期状态卡与模拟器验证通过；HyperOS 4 实体真机长时锁屏单列外部阻塞 |
| T12 | 双平台安装、更新、卸载、CI 与发布材料 | T03+ | `DONE`（正式签名待凭据） | Sol + 主 Agent | macOS `.dmg`、Windows `.exe`/`.zip`、Android APK、LGPL/OpenSSL 许可声明与 7 路 CI 流水线就绪 |
| T13 | 普通用户优先双语 README、支持矩阵与故障指引 | T06+ | `DONE` | 主 Agent 产品改写 + 自动化审计 | `README.md`、`README.zh-CN.md`、`docs/desktop-lan/support-matrix.md`、`CHANGELOG.md` 均过 `audit_readme.py` 与 hygiene 门禁 |
| T14 | 独立回归评审与最终交付报告 | 全部 | `IN_PROGRESS` | 主 Agent + `gpt-6.2-astra` (`high`) | 即将执行冻结提交最终 Astra 独立评审并输出交付报告 |
