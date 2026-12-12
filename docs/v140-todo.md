# Agent Monitor v1.4.0 架构演进与长周期验证待办清单

> 整理自 `v1.3.4` 审计后分批排期：需跨端协议协商、存储结构迁移或原生 Windows/耐久设备验证的工作统一沉淀于本清单，不混入 `v1.3.5` 补丁版。

---

## 1. F05 — Relay L3 完整保留窗口、Checkpoint 与墓碑归档架构

- **设计规格**：[v140-relay-retention-spec.md](v140-relay-retention-spec.md)
- **核心任务**：
  1. 新建 `shared/protocol/_retention.py`（严格兼容 Python 3.10+，禁用 `datetime.UTC` 与原始 `fromisoformat("...Z")`），保持 `shared/protocol/reducer.py` `<= 500` 行；
  2. 在 `relay/store.py` 落地 `projection_checkpoint` 单行表、事务内滑动窗口裁剪 `events`、WAL/空闲页控制与 `min_retained_cursor` 持久化；
  3. 实现有界 `event_id` 去重窗口、per-epoch `_high_seq` / `pruned_seq_floor` 水位，以及 `> 48h` 已结束 `_Run` 紧凑墓碑（防迟到重放诈尸 + `MAX_SNAPSHOT_RUNS` 快照上限兜底）；
  4. 在 `relay/stream.py` 接入 `_reset_reason = "cursor_pruned"`，并在 Android [MonitorEventModels.kt](../android/app/src/main/java/dev/agentmonitor/MonitorEventModels.kt) `ResetReason` 补充 `CURSOR_PRUNED`；
  5. 同步支持桌面端 `desktop_runtime/_status_board.py` Checkpoint 读取与 [event-contract.md](event-contract.md) 文档更新。

## 2. F02 Phase B（可选）— 跨端 `liveness_state` 探针覆盖度协议扩展

- **前提**：先在真实环境验证 `v1.3.5`（Phase A：Win32 进程租约 + `30min`/`2h` 展示提示）的运行效果；若仍需要显式区分各会话探针覆盖可信度，再启动本 L3 协议扩展。
- **核心任务**：
  1. 沿 `X-Agent-Monitor-Features` 特性协商机制扩展可选 `Run.liveness_state`（`"verified"` / `"unverified"` / `"stale_suspect"`）；
  2. 在 `project_snapshot_for_features` 中为未协商该特性的旧版 V1 客户端自动剥离新键，严守旧封闭 `schema.json`；
  3. 桌面看板与 Android 端依据 `liveness_state` 区分“高可信存活”“管理员权限/未知态”“长期静默待确认”。

## 3. Windows 11 物理机专项与多端耐久实测

1. **Windows 11 原生强杀与多会话验收**：
   - 验证交互式 `codex.exe`、`npm @openai/codex`（`codex-x86_64-pc-windows-msvc.exe`）、`codex exec` 与 Codex Desktop 多会话并发时，对单会话执行 `taskkill /F /PID` 后在 1 个 liveness 周期（30–45s）内精准收敛该会话、且不误杀其他存活会话或长耗时工具子进程；
   - 验证管理员权限 Codex vs 普通权限监控端（`ERROR_ACCESS_DENIED`）的 fail-safe 行为。
2. **长期耐久与功耗基准**：
   - 在 Docker Compose `mem_limit: 256m` 下运行真实正常负载及连续压测观察周期，记录 SQLite 体积、RSS 稳态水位、Checkpoint 裁剪耗时与冷启动恢复时间；
   - 联动验证 Mac 休眠唤醒、Android 锁屏/省电模式、Wi-Fi 与 4G/5G 切换、厂商小组件与 HyperOS 4 超级岛恢复表现。
